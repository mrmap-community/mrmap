from django.db.models import Q
from django.utils.translation import gettext_lazy as _
from django_filters import (BooleanFilter, ChoiceFilter, Filter,
                            NumberFilter)
from django_filters.filterset import FilterSet
from registry.models.service import (CatalogueService, FeatureType, Layer,
                                     WebFeatureService, WebMapService)
from registry.querys.historical import with_delta_size, with_prev_record_id


class HistoricalFilterSet(FilterSet):
    delta = ChoiceFilter(
        choices=(("None", "None"),),
        method="filter_delta",
        help_text=_("Returns records without a previous historical record."),
    )
    delta_size__gt = NumberFilter(
        method="filter_delta_size_gt",
        # what this filter answers is the alias of the queryset, not a field of
        # the model, and saying so keeps the schema from reading the name as a
        # field of the resource: since #856 the diff size is a column of the
        # audit table, which the resource does not answer, and a filter named
        # after it would be advertised as a lookup of that field
        field_name="_delta_size",
        min_value=0,
        help_text=_(
            "Returns records with more than this many changed fields."),
    )

    changed_or_created = BooleanFilter(
        method="filter_changed_or_created",
        help_text=_(
            "Returns creation records or records with changed fields. "
            "False leaves the queryset unchanged."),
    )

    changed_or_deleted = BooleanFilter(
        method="filter_changed_or_deleted",
        help_text=_(
            "Returns deleted records or records with changed fields. "
            "False leaves the queryset unchanged."),
    )

    class Meta:
        fields = {
            "id": ["exact", "in"],
            "history_relation": ["exact"],
            "history_type": ["exact", "in"],
            "history_change_reason": [
                "exact", "iexact", "icontains", "contains", "in",
            ],
            "history_date": ["exact", "gte", "lte", "range"],
        }

    def filter_delta(self, queryset, name, value):
        return queryset.filter(prev_record_id__isnull=True)

    def filter_delta_size_gt(self, queryset, name, value):
        return with_delta_size(queryset).filter(_delta_size__gt=value)

    def filter_changed_or_created(self, queryset, name, value):
        if not value:
            return queryset
        return with_delta_size(queryset).filter(
            Q(_delta_size__gt=0) | Q(history_type="+")
        )

    def filter_changed_or_deleted(self, queryset, name, value):
        if not value:
            return queryset
        return with_delta_size(queryset).filter(
            Q(_delta_size__gt=0) | Q(history_type="-")
        )


class WebMapServiceHistoricalFilterSet(HistoricalFilterSet):
    class Meta(HistoricalFilterSet.Meta):
        model = WebMapService.change_log.model


class LayerHistoricalFilterSet(HistoricalFilterSet):
    change_type = ChoiceFilter(
        choices=(("modified", _("Changed")), ("unchanged", _("Unchanged")),
                 ("removed", _("Deleted")), ("added", _("Added"))),
        method="filter_change_type",
        help_text=_("Filter layer history by the kind of recorded change."),
    )

    def filter_change_type(self, queryset, name, value):
        if value == "removed":
            return queryset.filter(history_type="-")
        # a row without a predecessor reads as the creation of the object,
        # even when it was written without a "+" marker, e.g. an audit hold
        added = Q(history_type="+") | Q(prev_record_id__isnull=True)
        if value == "added":
            return queryset.exclude(history_type="-").filter(added)
        queryset = with_delta_size(queryset.filter(history_type="~").exclude(added))
        return queryset.filter(**{
            "_delta_size__gt" if value == "modified" else "_delta_size": 0,
        })

    class Meta(HistoricalFilterSet.Meta):
        model = Layer.change_log.model
        fields = {
            **HistoricalFilterSet.Meta.fields,
            "service": ["exact"],
        }


class WebFeatureServiceHistoricalFilterSet(HistoricalFilterSet):
    class Meta(HistoricalFilterSet.Meta):
        model = WebFeatureService.change_log.model


class FeatureTypeHistoricalFilterSet(HistoricalFilterSet):
    class Meta(HistoricalFilterSet.Meta):
        model = FeatureType.change_log.model
        fields = {
            **HistoricalFilterSet.Meta.fields,
            "service": ["exact"],
        }


class CatalogueServiceHistoricalFilterSet(HistoricalFilterSet):
    class Meta(HistoricalFilterSet.Meta):
        model = CatalogueService.change_log.model


class HistoryFilter(Filter):
    """Answer which history rows of one object record which kind of change.

    Unlike :attr:`LayerHistoricalFilterSet.change_type` this filter annotates
    the queryset it is handed, so it also answers from a bare history
    manager which no view pre-annotated. The categories follow what the
    audit trail itself wrote -- the marker of ``simple_history`` and the
    diff size of the insert trigger -- because retention (#1502) may thin
    the chain: a row must not read as the creation of the object only
    because the row before it is gone, and an orphaned snapshot is neither
    an addition nor an update which changed nothing.

    - ``added`` and ``removed`` are only what ``simple_history`` marked;
    - ``modified`` is every snapshot row which differs from its surviving
      predecessor, plus the orphaned rows;
    - ``unchanged`` is every surviving snapshot row, i.e. the audit view
      as a whole, which contains the modified rows of a thinned trail.
    """

    def filter_change_type(self, queryset, name, value):
        # the name is fixed by django-filter's method= contract and unused here
        del name
        if not value or value == "all":
            return queryset
        if value in ("modified", "unchanged"):
            if "prev_record_id" not in queryset.query.annotations:
                queryset = with_prev_record_id(queryset)
            if "_delta_size" not in queryset.query.annotations:
                queryset = with_delta_size(queryset)
        if value == "added":
            return queryset.filter(history_type="+")
        if value == "removed":
            return queryset.filter(history_type="-")
        if value == "modified":
            return queryset.filter(
                Q(history_type="~", prev_record_id__isnull=True)
                | (Q(history_type="~")
                   & ~Q(_delta_size=0) & ~Q(_delta_size__isnull=True))
            )
        if value == "unchanged":
            return queryset.filter(history_type="~")
        return queryset
