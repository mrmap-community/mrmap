from celery import shared_task
from django.conf import settings
from logging import Logger
from MrMap import celery_queues

from extras.tasks import SingletonTask

logger: Logger = settings.ROOT_LOGGER


@shared_task(name="async_analyze_log")
def async_analyze_log(http_response_log_id, response_log_model, **kwargs):
    """Analyze the content of one response the security proxy logged.

    One message per logged response is the intent and not an oversight (#1459).
    Everything this task does belongs to a single row: what it counts are the
    pixels of the map which that one response returned, and the row it may
    write is the analyzed log which is a one-to-one of that same response.
    There is no statement across responses to compute, so a task for a pending
    set would still do this work row by row inside itself, while adding the two
    things the present hand-off needs neither of: a query collecting the rows
    which are not analyzed yet, and a schedule running it. It would also trade
    the isolation of one message per response -- the picture which cannot be
    decoded costs one message today -- for one slot holding the whole pending
    set. The hand-off is ``HttpResponseLog.save`` on commit, so the message
    exists exactly for a row which is visible, and the volume is bounded by the
    operator: only a service whose proxy setting asks for its responses to be
    logged produces these messages at all.

    Args:
        http_response_log_id (int): primary key of the logged response
        response_log_model (str): label of the response log model the row belongs
            to. The log models are abstract base classes with one concrete model
            per service type, so the primary key alone does not say which table to
            read and an abstract model cannot be instantiated (#1153)

    Returns:
        bool: whether the analysis computed something to store
    """
    from django.apps import apps

    response_log = apps.get_model(response_log_model).objects.get(
        pk=http_response_log_id)

    # the analysis of a response belongs to the service type which answered it,
    # so its model is the one which answers for this response
    analyzed_log_model = response_log._meta.get_field(
        "analyzed_response").related_model
    analyzed_response_log = analyzed_log_model(response=response_log)
    analyzed_response_log.analyze_response()

    if analyzed_response_log.entity_count is None:
        # the analysis found nothing to count: the response is no image, or the
        # analysis of this service type is not implemented yet. A row without a
        # count is no statement, so nothing is stored.
        return False

    analyzed_response_log.save()
    return True


@shared_task(queue=celery_queues.DB_ROUTINES, bind=True, base=SingletonTask)
def delete_expired_proxy_log_bodies(self, *args, **kwargs):
    """Takes the logged proxy bodies whose raw retention has passed back.

    Runs as a singleton on the ``db-routines`` queue like the other
    housekeeping: two sweeps over the same files have nothing to add to each
    other. Only the raw payloads leave — the request and response rows stay
    with their expired stamp, so the proxy log keeps answering what was
    proxied by whom and when while the body is answered as gone from its
    retention moment on (#1506). The deletion goes through the ledger of
    #1501, which is what keeps a name another row still names from being
    taken; a sweep interrupted mid-page is simply found again by the next
    fire.
    """
    from registry.models.security import (
        WebFeatureServiceHttpRequestLog, WebFeatureServiceHttpResponseLog,
        WebMapServiceHttpRequestLog, WebMapServiceHttpResponseLog)

    purged = {}
    for model in (WebMapServiceHttpRequestLog, WebMapServiceHttpResponseLog,
                  WebFeatureServiceHttpRequestLog,
                  WebFeatureServiceHttpResponseLog):
        purged[model.__name__] = model.purge_expired_bodies()
    total = sum(purged.values())
    logger.info(
        "Security proxy log bodies: %s bodies purged (%s).",
        total, ", ".join(f"{name} {count}" for name, count in purged.items()))
    return {"purged": purged, "total": total}
