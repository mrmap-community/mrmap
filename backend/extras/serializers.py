import datetime
import logging
import zoneinfo
from operator import itemgetter

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.gis.geos import GEOSGeometry
from django.core.exceptions import ValidationError as DjangoValidationError
from django.urls import resolve
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from guardian.core import ObjectPermissionChecker
from rest_framework.fields import UUIDField
from rest_framework_gis.fields import GeometryField
from rest_framework_json_api.relations import \
    SerializerMethodResourceRelatedField
from rest_framework_json_api.serializers import (ModelSerializer,
                                                 SerializerMethodField,
                                                 ValidationError)

logger = logging.getLogger(__name__)


class StringRepresentationSerializer(ModelSerializer):
    string_representation = SerializerMethodField(read_only=True)

    class Meta:
        abstract = True

    def get_string_representation(self, obj) -> str:
        return str(obj)


# FUTURE: Split this into two classes one which implements the get_perm_checker function and one which implements the allowed_actions field
class ObjectPermissionCheckerSerializer(ModelSerializer):
    allowed_actions = SerializerMethodField(
        read_only=True,
        help_text="the actions the requesting user may take on this object, "
                  "answered by the permission facade of #734 (#738)")

    class Meta:
        abstract = True

    def get_perm_checker(self):
        perm_checker = self.context.get('perm_checker', None)
        if not perm_checker:
            perm_checker = self._perm_checker_of_view_or_request()
        if not perm_checker and 'request' in self.context:
            # fallback with slow solution if no perm_checker is in the context
            perm_checker = ObjectPermissionChecker(
                user_or_group=self.context['request'].user)

            extra = {}
            request = self.context.get("request")
            if request:
                view, _, _ = resolve(request.path)
                extra.update(
                    {
                        "structured_data": {
                            "metaSDID@django": {
                                "view_name": view.__name__
                            }
                        }
                    }
                )

            settings.ROOT_LOGGER.warning(
                msg="slow handling of object permissions detected. Optimize your view by adding a permchecker.",
                extra=extra
            )
        return perm_checker

    def _perm_checker_of_view_or_request(self):
        """Find a permission checker that is already built for this request.

        The json:api renderer creates the serializers of included resources with
        the context of the renderer, which only knows the view and not the
        serializer context of the endpoint. The checker of the view is therefore
        only usable for objects of the model of the endpoint, because it only
        knows the permissions of the objects of the endpoint. For all other
        objects one checker is shared for the whole request, so that the
        permissions of an object that is included more than once are only
        determined once.
        """
        view = self.context.get('view', None)
        view_checker = getattr(view, 'perm_checker', None)
        if view_checker is not None and getattr(view, 'perm_checker_model', None) is not None \
                and getattr(view, 'perm_checker_model', None) is getattr(self.Meta, 'model', None):
            return view_checker

        request = self.context.get('request', None)
        user = getattr(request, 'user', None)
        if user is not None:
            shared_checker = getattr(request, 'shared_perm_checker', None)
            if shared_checker is None:
                shared_checker = ObjectPermissionChecker(user_or_group=user)
                setattr(request, 'shared_perm_checker', shared_checker)
            return shared_checker
        return None

    def get_allowed_actions(self, obj) -> list:
        # the hint and the endpoint ask the same question of the same
        # facade; the checker of the request stays the loader (#734).
        # The trio of hints it replaces - can_edit, can_delete,
        # is_accessible - is retired by #738 into this one answer.
        from extras.permissions import allowed_actions

        request = self.context.get('request', None)
        user = getattr(request, 'user', None)
        return allowed_actions(user, obj, checker=self.get_perm_checker())


class HistoryInformationSerializer(ModelSerializer):
    created_at = SerializerMethodField()
    last_modified_at = SerializerMethodField()

    created_by = SerializerMethodResourceRelatedField(
        model=get_user_model(),
        required=False,
    )
    last_modified_by = SerializerMethodResourceRelatedField(
        model=get_user_model(),
        required=False,
    )

    class Meta:
        abstract = True

    def get_created_at(self, instance) -> datetime.datetime:
        return instance.first_history[0].history_date if hasattr(instance, 'first_history') and instance.first_history and len(instance.first_history) == 1 else None

    def get_last_modified_at(self, instance) -> datetime.datetime:
        return instance.last_history[0].history_date if hasattr(instance, 'last_history') and instance.last_history and len(instance.last_history) == 1 else None

    def get_created_by(self, instance):
        return instance.first_history[0].history_user if hasattr(instance, 'first_history') and instance.first_history and len(instance.first_history) == 1 else None

    def get_last_modified_by(self, instance):
        return instance.last_history[0].history_user if hasattr(instance, 'last_history') and instance.last_history and len(instance.last_history) == 1 else None


class CheckConstraintSerializerMixin:
    """Ask the model about its own ``Meta.constraints`` while the request is validated.

    Django evaluates check constraints in :meth:`django.db.models.Model.full_clean`, which a
    DRF ``ModelSerializer`` never calls. Without this the constraint is only met or violated by
    the row the database writes, and a violated one surfaces as an ``IntegrityError`` with an
    HTTP 500 (#1148). Applying the validated data to an instance and validating its constraints
    answers the same payload with a 400 naming the violated constraint.

    A condition which is a database function (:class:`django.db.models.Func`, as in
    ``NOT st_isempty``) is answered by the same query too, but it can only name the constraint. A
    single field whose value that function looks at is better served by a validator next to the
    field: it names the member the client has to fix and costs no query, see
    :mod:`extras.validators`.
    """

    def validate(self, attrs):
        attrs = super().validate(attrs)
        try:
            self.pending_instance(attrs).validate_constraints()
        except DjangoValidationError as error:
            # the messages of Django's constraints name the violated constraint, which is what a
            # client of a refused combination can act on; the code says why, as every other
            # refusal of these endpoints does
            raise ValidationError(error.messages, code="invalid")
        return attrs

    def pending_instance(self, attrs):
        """The object as the write would leave it: the loaded values of the object under update
        with the validated data applied.

        Values which are not concrete fields are left out: a related collection cannot be
        assigned to an object without a row, and a check constraint cannot span one either.
        """
        opts = self.Meta.model._meta
        instance = self.Meta.model()
        if self.instance is not None:
            for field in opts.concrete_fields:
                if field.attname in self.instance.__dict__:
                    instance.__dict__[field.attname] = self.instance.__dict__[field.attname]
        concrete_fields = {field.name for field in opts.concrete_fields}
        for name, value in attrs.items():
            if name in concrete_fields:
                setattr(instance, name, value)
        return instance


class SystemInfoSerializerMixin:
    def get_root_meta(self, _resource, _many):

        return {
            "system_time": timezone.localtime(timezone.now())
        }


class TimeUntilNextRunMixin:
    time_until_next_run = SerializerMethodField(label=_("time until next run"))

    def get_time_until_next_run(self, obj):
        # aktuelle lokale Zeit
        now_local = timezone.localtime(timezone.now())

        # Zeitzone aus Crontab (oder fallback UTC)
        tz = obj.crontab.timezone if obj.crontab is not None else zoneinfo.ZoneInfo(
            "UTC")

        # Jetzt in Crontab-Zeitzone konvertieren
        now_tz = now_local.astimezone(tz)

        schedule = obj.crontab.schedule if obj.crontab is not None else None

        remaining = schedule.remaining_estimate(
            now_tz) if schedule is not None else None
        if remaining is None:
            # A schedule which answers no next run answers nothing - and never a
            # word. A translated word inside the JSON:API answer of an English
            # deployment is a bug on its own right: no client can translate it,
            # and the screen which shows the attribute names its empty (#1082).
            return None

        total_seconds = int(remaining.total_seconds())
        hours, remainder = divmod(total_seconds, 3600)
        minutes, seconds = divmod(remainder, 60)

        parts = []
        if hours > 0:
            parts.append(f"{hours}h")
        if minutes > 0:
            parts.append(f"{minutes}min")
        parts.append(f"{seconds}s")

        return " ".join(parts)


#: The audit-row serializer moved here from ``registry/serializers/historical.py``
#: with #741: a changelog answers the same questions whatever model it trails, and
#: the role tables of ``accounts`` needed the same answer without importing the
#: registry's api. Everything below is unchanged by the move.
class HistorySerializerMixin(
        SystemInfoSerializerMixin,
        ModelSerializer):
    id = UUIDField(source='history_id')
    history_type = SerializerMethodField()
    delta = SerializerMethodField()

    class Meta:
        abstract = True
        # delta_size is the count the per-day statistics aggregate (see the
        # registry migration 0025); what this api answers about an audit row is
        # delta below, the changed fields with their old and new values, so the
        # count is not asked for and stays out of the resource
        exclude = ('history_id', 'delta_size')

    def get_history_type(self, obj):
        if obj.history_type == '+':
            return "created"
        elif obj.history_type == '~':
            return "updated"
        elif obj.history_type == '-':
            return "deleted"

    def get_delta(self, obj):
        if hasattr(obj, "prev_prefetched_record"):
            prev_record = obj.prev_prefetched_record
        else:
            logger.warning(
                "prev_prefetched_record not present, using fallback prev_record"
            )
            prev_record = obj.prev_record
        if prev_record:
            model_delta = obj.diff_against(prev_record)
            changes = []
            for change in model_delta.changes:
                changes.append(
                    {"field": change.field,
                     "old": self._serialize_delta_value(change.old),
                     "new": self._serialize_delta_value(change.new)})

            # otherwise the order is not fix and reproducible for test cases
            sorted_changes = sorted(changes, key=itemgetter('field'))
            return sorted_changes

    def _serialize_delta_value(self, value):
        if isinstance(value, GEOSGeometry):
            return GeometryField().to_representation(value)
        return value
