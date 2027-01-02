from django.core.exceptions import FieldDoesNotExist
from django.db import models
from django.db.models import Exists, F, OuterRef, Q, Window
from django.db.models.functions import RowNumber
from notify.managers import BackgroundProcessManager


def _newest_ids_per_group(queryset, group_field: str,
                          time_field: str = "date_created"):
    """Primary keys of the newest row of every group, answered by one query.

    The same ranking rule ``registry.querys.alerts.newest_run`` applies per
    service — a ``RowNumber`` window partitioned per group over the time
    column, the row numbered 1 being the newest. Retention spells its holds
    with it rather than carrying a second definition of "newest" (#1397).

    Args:
        queryset: the rows to rank, of one concrete model
        group_field (str): the column the rows are grouped in, as a field
            path relative to the model (``setting``, or
            ``setting__service_id`` for a group one step further up)
        time_field (str): the column which decides which row is the newest

    Returns:
        QuerySet: the primary keys of the newest row of every group
    """
    ranked = queryset.annotate(
        _retention_rank=Window(
            expression=RowNumber(),
            partition_by=[F(group_field)],
            order_by=F(time_field).desc(),
        ))
    return ranked.filter(_retention_rank=1).values("pk")


class MonitoringRunQuerySet(models.QuerySet):
    """QuerySet for all `MonitoringRun` models which annotates the success
    state of the runs based on the results of the probes of the run.
    """

    def for_monitoring_task(self):
        """Read plan of the ``run_{wms,wfs,csw}_monitoring`` tasks for one run.

        The tasks read the run's own columns and its ``setting``: the setting
        is what they ask for the probes to dispatch, so it is the only
        relation joined in. The probe lists themselves stay lazy reads of the
        setting's two probe relations — they are read once per kind and their
        relation names differ per concrete model, so they do not belong into a
        plan shared by all run models (#1397, cf. the monitoring family of
        ``celery-task-orm-audit``).

        Cardinality: 1 row (the tasks select one run by pk). Every concrete
        run model resolves the join against its own ``setting`` relation, the
        base model has no ``setting`` field and answers none.
        """
        return self.select_related("setting")

    def with_is_successful(self):
        """Annotate the success state of the runs, based on the results of
        the probes of the run.

        Every probe check which is described by the `failing_probe_checks()`
        of the run model is annotated with the name of the check. The run is
        successful if none of this checks matched a result.
        """
        failing_probe_checks = self.model.failing_probe_checks()
        annotations = {
            annotation: Exists(
                result_model.objects.filter(
                    run_id=OuterRef('pk')
                ).filter(query)
            )
            for annotation, (result_model, query)
            in failing_probe_checks.items()
        }
        failing = None
        for annotation in failing_probe_checks:
            check = models.Q(**{annotation: True})
            failing = check if failing is None else failing | check
        queryset = self.annotate(**annotations)
        if failing is None:
            return queryset.annotate(success=models.Value(True))
        return queryset.annotate(success=~failing)

    def get_open(self):
        """The runs which have not closed — the carrier of live work.

        A run is terminal only once ``finish_run`` has written its
        ``date_done``; until then it carries dispatched or delayed probes
        and its retry window, and the background process still reporting it
        makes it live work even when the date was written by the closing of
        a probe-less run.
        """
        return self.filter(
            Q(date_done__isnull=True)
            | Q(background_process__status__in=BackgroundProcessManager.ACTIVE_STATUS))

    def get_closed(self):
        """The runs which have closed — the complement of :meth:`get_open`."""
        return self.exclude(
            Q(date_done__isnull=True)
            | Q(background_process__status__in=BackgroundProcessManager.ACTIVE_STATUS))

    def holding_retention(self) -> tuple:
        """The named holds which monitoring retention must not take (#1504).

        Every hold is a reader which still needs the row, spelled by the very
        rule that reader applies so the fire and the screens it serves cannot
        hold two definitions of "newest run" (#1397):

        *   an open run is live work — dispatched or delayed probes, the
            running process and the retry window of a failed probe;
        *   the newest run of a setting answers the run list and the top-N
            of #1030, and the newest *closed* one answers the schedule
            warnings, which are read while a newer run is still open;
        *   the newest failing run of a service is the rule of
            ``registry.querys.alerts.newest_run``, which keeps the alert
            state of a long-inactive service alive;
        *   a run whose results still name a stored response body waits for
            the artifact sweep of #682, so deleting the row never orphans
            the file — the result rows themselves are never selected, they
            die with the run by CASCADE, because ``with_is_successful``
            derives the health of a run from them and deleting them apart
            from a kept run would fabricate health.

        Returns:
            tuple: ``(reason, Q)`` pairs in the shape
                :func:`system.retention_selection.select_eligible` guards
                with, the reason naming the hold in the preview of #1499.
        """
        return (
            ("run which has not closed: dispatched or delayed probes, the "
             "open process and its retry window (#1504)",
             Q(pk__in=self.get_open().values("pk"))),
            ("newest run of the setting: the run list and the top-N of "
             "#1030",
             Q(pk__in=_newest_ids_per_group(self.all(), "setting"))),
            ("newest closed run of the setting: the schedule warnings read "
             "it even while a newer run is open",
             Q(pk__in=_newest_ids_per_group(self.get_closed(), "setting"))),
            ("newest failing run of the service: the rule of "
             "registry/querys/alerts.py newest_run, keeping the alert state "
             "of a long-inactive service",
             Q(pk__in=_newest_ids_per_group(
                 self.with_is_successful().filter(success=False),
                 "setting__service_id"))),
            ("run whose results still name a stored response body: the "
             "artifact sweep of #682 takes the bytes back before the row "
             "may go, never the other way round (#1501)",
             self._holding_response_bodies()),
        )

    def _holding_response_bodies(self):
        """The condition naming the runs which still hold a stored response body.

        A run carries no file column of its own — the bodies live in the
        ``response_body`` of its probe results. Which reverse relations those
        are differs per concrete run model, so they are taken from the
        model's own metadata and recognised by the inherited ``response_body``
        column rather than by a name which would have to be kept in step with
        the result models (#1397).

        Returns:
            Q: matching the runs with a stored body, naming the empty set
                when the model has no body-carrying result relation, since
                :meth:`holding_retention` combines it as a guard
        """
        with_bodies = None
        for relation in self.model._meta.related_objects:
            try:
                related_model = relation.related_model
                related_model._meta.get_field("response_body")
            except FieldDoesNotExist:
                continue
            # the same rule the sweep itself applies, spelled once in
            # ``ProbeResultQuerySet.with_stored_response_body``; EXISTS rather
            # than the reverse join, since one run dispatches many probes and
            # a joined guard would count such a run once per stored body in
            # the row counts of ``system.retention_selection``
            query = Q(Exists(
                related_model.objects.filter(
                    **{relation.field.name: OuterRef("pk")})
                .with_stored_response_body()))
            with_bodies = query if with_bodies is None else with_bodies | query
        # an empty Q() would match every row and an empty disjunction match
        # none of the intended ones, so name the empty set explicitly
        return Q(pk__in=[]) if with_bodies is None else with_bodies


class ProbeQuerySet(models.QuerySet):
    """QuerySet for all `Probe` models."""

    def for_probe_execution(self):
        """Read plan of the ``run_probe_check`` task for one probe.

        The task executes the probe of the given pk; its body reads the
        probe's own columns, its ``setting`` and the setting's ``service``,
        because the service's client is what the probe request is built on
        and sent through — and building that session reads the service's
        optional ``auth`` row. All of it rides the by-pk fetch (#1393, cf.
        the monitoring family of ``celery-task-orm-audit``).

        The ``layers`` M2M of a GetMap probe is deliberately not prefetched:
        its rows are only needed inside ``build_request``, which reads them
        once through its own scoped CTE plan — a separate worker executing
        one probe has no use for a wider parent read.

        Cardinality: 1 row (the task selects one probe by pk). Every concrete
        probe model resolves the join against its own ``setting`` relation,
        the base model has no ``setting`` field and answers none; the
        service's ``auth`` is the optional reverse side of a OneToOne, so it
        left-joins and keeps raising ``ObjectDoesNotExist`` for a service
        without stored credentials.
        """
        return self.select_related("setting__service__auth")


class ProbeManager(models.Manager):
    """Manager for all `Probe` models, which provide the task-specific read
    plan of the probe execution.
    """

    def get_queryset(self):
        return ProbeQuerySet(self.model, using=self._db)

    def for_probe_execution(self):
        """Queryset of this model's probes with the read plan of the probe
        execution task (see `ProbeQuerySet.for_probe_execution`)."""
        return self.get_queryset().for_probe_execution()


class MonitoringRunManager(models.Manager):
    """Manager for all `MonitoringRun` models, which provide the annotated
    queries for the success state of the runs.
    """

    def get_queryset(self):
        return MonitoringRunQuerySet(self.model, using=self._db)

    def for_monitoring_task(self):
        """Queryset of this model's runs with the read plan of the monitoring
        tasks (see `MonitoringRunQuerySet.for_monitoring_task`)."""
        return self.get_queryset().for_monitoring_task()

    def with_is_successful(self):
        """QuerySet of all runs of this model with annotated success state."""
        return self.get_queryset().with_is_successful()

    def holding_retention(self):
        """The named holds of monitoring retention for this model's runs
        (see `MonitoringRunQuerySet.holding_retention`)."""
        return self.get_queryset().holding_retention()


class ProbeResultQuerySet(models.QuerySet):
    """QuerySet for all `ProbeResult` models which carries the read plan of
    the retention sweep over the stored response artifacts.
    """

    def with_stored_response_body(self):
        """The results which still name a stored response body.

        A ``FileField`` spells "no file" with an empty string, and the sweep
        clears a taken body back to ``NULL``; neither holds a file, so only a
        row naming a path still does. The one spelling of that rule, shared
        by the retention hold of #1504 and the cleanup sweep of #1394.
        """
        return self.exclude(response_body='').exclude(response_body=None)

    def for_cleanup_batch(self):
        """Read plan of the artifact retention sweep for one result model.

        The projection of ``purge_expired_probe_response_artifacts``: the
        rows which still name a stored body, answered as
        ``("pk", "response_body")`` pairs. The sweep needs the name to take
        the file back and the pk to clear the row - never the check answers
        or the hydrated row (#1394, cf. the monitoring family of
        ``celery-task-orm-audit``).

        Cardinality: the expired rows of one model, which the sweep windows
        with ``[:N]`` as a named call-site operation; the plan stays lazy
        and chainable, so the sweep still filters its retention cutoff on
        top. Every concrete result model resolves it against its own table,
        which carries the inherited ``response_body`` column.
        """
        return self.with_stored_response_body().values_list(
            'pk', 'response_body')


class ProbeResultManager(models.Manager):
    """Manager for all `ProbeResult` models, which provides the read plan of
    the retention sweep over the stored response artifacts.
    """

    def get_queryset(self):
        return ProbeResultQuerySet(self.model, using=self._db)

    def for_cleanup_batch(self):
        """Queryset of this model's results which still name a stored body
        (see `ProbeResultQuerySet.for_cleanup_batch`)."""
        return self.get_queryset().for_cleanup_batch()
