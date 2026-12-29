import time
from datetime import timedelta

from cryptography.fernet import Fernet
from django.conf import settings
from django.contrib.auth.models import Group
from django.contrib.gis.db import models
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Q
from django.db.models.expressions import F, Func
from django.db.models.fields import BooleanField
from django.utils import timezone
from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _
from extras.managers import ChoiceManager
from extras.models import ChoiceModel
from extras.validators import geometry_is_empty
from PIL import Image
from registry.enums.service import (AuthTypeEnum, SecureableWFSOperationEnum,
                                    SecureableWMSOperationEnum)
from registry.models.service import (CatalogueService, FeatureType, Layer,
                                     WebFeatureService, WebMapService)
from registry.tasks.security import async_analyze_log
from requests.auth import HTTPDigestAuth
from system.retention_selection import select_eligible


def key_file_path(instance, filename):
    # file will be uploaded to MEDIA_ROOT/ext_auth_keys/service_authentication_<id>/<filename>
    return "ext_auth_keys/{0}/{1}".format(instance.pk, filename)


class ServiceAuthentication(models.Model):
    username = models.CharField(
        max_length=255,
        verbose_name=_("username"),
        help_text=_("the username used for the authentication."),
    )
    password = models.CharField(
        max_length=500,
        verbose_name=_("password"),
        help_text=_("the password used for the authentication."),
    )
    # FUTURE: use IntegerChoices instead
    auth_type = models.CharField(
        max_length=100,
        choices=AuthTypeEnum.choices,
        verbose_name=_("authentication type"),
        help_text=_("kind of authentication mechanism shall used."),
    )
    key_file = models.FileField(
        upload_to=key_file_path, editable=False, max_length=1024
    )

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if self._state.adding and not self.key_file:
            key = Fernet.generate_key()
            self.key_file.save(
                name=f'{time.strftime("%Y_%m_%d-%I_%M_%S_%p")}.key',
                content=ContentFile(key),
                save=False,
            )
            self.__encrypt()
            super().save(*args, **kwargs)
        else:
            # We check if password has become changed. If not we need to get the old password from the ciphered password
            # by set the decrypted password to the current ServiceAuthentication object.
            old_self = self.__class__.objects.get(pk=self.pk)
            if old_self.password == self.password:
                password = self.decrypt_password()
                self.password = password
            self.__encrypt()
            super().save(*args, *kwargs)

    def delete(self, *args, **kwargs):
        """Overwrites default delete function

        Removes local stored file if it exists!

        Args;
            using:
            keep_parents:
        Returns:
            the deleted object
        """
        self.key_file.delete(save=False)
        return super().delete(*args, **kwargs)

    @property
    def key(self):
        try:
            with open(self.key_file.path, "r") as key_file:
                key_string = key_file.read()
                return key_string
        except FileNotFoundError:
            return None

    def __encrypt(self):
        """Encrypt the login credentials using the stored key

        Returns:
            None
        """
        cipher_suite = Fernet(self.key)
        self.username = cipher_suite.encrypt(self.username.encode("ascii")).decode(
            "ascii"
        )
        self.password = cipher_suite.encrypt(self.password.encode("ascii")).decode(
            "ascii"
        )

    def decrypt_password(self):
        cipher_suite = Fernet(self.key)
        return cipher_suite.decrypt(self.password.encode("ascii")).decode("ascii")

    def decrypt(self):
        """Decrypt the login credentials using the stored key

        Returns:
            username, password (tuple): the username and password in clear text
        """
        if self.key:
            cipher_suite = Fernet(self.key)
            password = cipher_suite.decrypt(self.password.encode("ascii")).decode(
                "ascii"
            )
            username = cipher_suite.decrypt(self.username.encode("ascii")).decode(
                "ascii"
            )
            return username, password
        return None, None

    def get_auth_for_request(self):
        username, password = self.decrypt()
        if self.auth_type == AuthTypeEnum.BASIC.value:
            auth = (username, password)
        elif self.auth_type == AuthTypeEnum.DIGEST.value:
            auth = HTTPDigestAuth(username=username, password=password)
        else:
            auth = None
        return auth


SERVICE_AUTH_HELP_TEXT = _("the optional authentication type and credentials to request the service.")


class WebMapServiceAuthentication(ServiceAuthentication):
    service = models.OneToOneField(
        to=WebMapService,
        verbose_name=_("web map service"),
        help_text=SERVICE_AUTH_HELP_TEXT,
        related_query_name="auth",
        related_name="auth",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
    )


class WebFeatureServiceAuthentication(ServiceAuthentication):
    service = models.OneToOneField(
        to=WebFeatureService,
        verbose_name=_("web feature service"),
        help_text=SERVICE_AUTH_HELP_TEXT,
        related_query_name="auth",
        related_name="auth",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
    )


class CatalogueServiceAuthentication(ServiceAuthentication):
    service = models.OneToOneField(
        to=CatalogueService,
        verbose_name=_("web feature service"),
        help_text=SERVICE_AUTH_HELP_TEXT,
        related_query_name="auth",
        related_name="auth",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
    )


class WebMapServiceOperation(ChoiceModel):
    CHOICES = SecureableWMSOperationEnum.choices
    value = models.PositiveSmallIntegerField(
        primary_key=True,
        choices=CHOICES,
        verbose_name=_("operation"),
        help_text=_("the operation which is allowed for this wms")
    )

    objects = ChoiceManager()


class WebFeatureServiceOperation(ChoiceModel):
    CHOICES = SecureableWFSOperationEnum.choices
    value = models.PositiveSmallIntegerField(
        primary_key=True,
        choices=CHOICES,
        verbose_name=_("operation"),
        help_text=_("the operation which is allowed for this wfs")
    )

    objects = ChoiceManager()


class AllowedOperation(models.Model):
    """A AllowedOperation represents a security configuration for a given :class:`registry.models.service.Service`.

    :attr operations:  :class:`django.db.models.fields.related.ManyToManyField` field to configure allowed OGC
                       operations.
    :attr allowed_groups: :class:`django.db.models.fields.related.ManyToManyField` field to configure allowed groups to
                          access the configured service.
    :attr allowed_area: (optional) :class:`django.contrib.gis.db.models.fields.MultiPolygonField` to configure an
                        allowed area. If set, only the configured area is allowed to request.
    :attr description: :class:`django.db.models.fields.CharField` short description for better administrating different
                       :class:`~AllowedOperation` instances.

    One allowed operation is a configuration to allow
        * a set of :class:`django.contrib.auth.models.Group`
        * to access a set of :class:`registry.models.service.Layer` or :class:`registry.models.FeatureType`
        * for one configured :class:`registry.models.service.Service`
        * limited by the configured :class:`registry.models.security.WebMapServiceOperation` or :class:`registry.models.security.WebFeatureServiceOperation`
        * and (optional) limited by a configured :class:`django.contrib.gis.geos.MultiPolygon`

    .. warning::
        IF there are two :class:`~AllowedOperation` instances for the same set of ``operations`` and ``allowed_groups``
        and one has no allowed area configured the one with ``allowed_area=None`` allows all areas.

    """

    allowed_groups = models.ManyToManyField(
        to=Group,
        blank=True,
        related_name="%(class)s_allowed_operations",
        related_query_name="%(class)s_allowed_operation",
    )
    allowed_area = models.MultiPolygonField(
        null=True, blank=True, validators=[geometry_is_empty]
    )
    description = models.CharField(
        max_length=512,
        default="",
        verbose_name=_("description"),
        help_text=_(
            "a short description what this allowed operation controls."),
    )

    class Meta:
        abstract = True
        constraints = [
            models.CheckConstraint(
                name="%(app_label)s_%(class)s_allowed_area_not_empty",
                condition=Func(
                    F("allowed_area"),
                    function="NOT st_isempty",
                    output_field=BooleanField(),
                ),
            ),
        ]

    def __str__(self):
        return f"AllowedOperation ({self.pk}) for service {self.secured_service_id}"


class AllowedWebMapServiceOperation(AllowedOperation):
    operations = models.ManyToManyField(
        to=WebMapServiceOperation,
        related_name="allowed_operations",
        related_query_name="allowed_operation",
    )
    secured_service = models.ForeignKey(
        to=WebMapService,
        on_delete=models.CASCADE,
        related_name="allowed_operations",
        related_query_name="allowed_operation",
        verbose_name=_("secured service"),
        help_text=_(
            "the service where some layers or feature types are secured of."),
    )
    secured_layers = models.ManyToManyField(
        to=Layer,
        related_name="allowed_operations",
        related_query_name="allowed_operation",
        verbose_name=_("secured layers"),
        help_text=_(
            "Select one or more layers. Note that all sub layers of a "
            "selected layer will also be secured."
        ),
    )

    class Meta(AllowedOperation.Meta):
        ordering = ['-secured_service']
    # FUTURE: only complete subtrees shall be part of the m2m secured_layers field
    # constraints = {
    #     models.CheckConstraint(
    #         name="%(app_label)s_%(class)s_log_response_without_camouflage",
    #         condition=Q(camouflage=True, log_response=True) | Q(
    #             camouflage=True, log_response=False) | Q(camouflage=False, log_response=False)
    #     ),
    # }

    def save(self, *args, **kwargs):
        """Custom save function to update related :class:`registry.models.security.ProxySetting` instance.
        IF there is a related :class:`registry.models.security.ProxySetting` instance, the
        :attr:`.ProxySetting.camouflage` attribute is updated to the value ``True``
        ELSE we create a new :class:`registry.models.security.ProxySetting` instance with the initial
        ``camouflage=True`` attribute.

        """
        super().save(*args, **kwargs)
        # Note: only use update if ProxySetting has NOT a custom save function. .update() is a bulk function which
        # does NOT call save() or triggers signals
        proxy_setting = WebMapServiceProxySetting.objects.filter(
            secured_service=self.secured_service
        ).update(camouflage=True)
        if proxy_setting == 0:
            WebMapServiceProxySetting.objects.create(
                secured_service=self.secured_service, camouflage=True
            )


class AllowedWebFeatureServiceOperation(AllowedOperation):
    operations = models.ManyToManyField(
        to=WebFeatureServiceOperation,
        related_name="allowed_operations",
        related_query_name="allowed_operation",
    )
    secured_service = models.ForeignKey(
        to=WebFeatureService,
        on_delete=models.CASCADE,
        related_name="allowed_operations",
        related_query_name="allowed_operation",
        verbose_name=_("secured service"),
        help_text=_(
            "the service where some layers or feature types are secured of."),
    )
    secured_feature_types = models.ManyToManyField(
        to=FeatureType,
        related_name="allowed_operations",
        related_query_name="allowed_operation",
        verbose_name=_("secured feature types"),
        help_text=_("Select one or more feature types."),
    )

    class Meta(AllowedOperation.Meta):
        ordering = ['-secured_service']
        # DEPRECATED_FIXME: there must be a constraint, which prevent to create this object, if the referenced secured_service is not secureable.
        #  If the wfs does not support And filter, we can't secure it!
        # Reason: And filter is default operation which shall be supported by any wfs

    def save(self, *args, **kwargs):
        """Custom save function to update related :class:`registry.models.security.ProxySetting` instance.
        IF there is a related :class:`registry.models.security.ProxySetting` instance, the
        :attr:`.ProxySetting.camouflage` attribute is updated to the value ``True``
        ELSE we create a new :class:`registry.models.security.ProxySetting` instance with the initial
        ``camouflage=True`` attribute.

        """
        super().save(*args, **kwargs)
        # Note: only use update if ProxySetting has NOT a custom save function. .update() is a bulk function which
        # does NOT call save() or triggers signals
        proxy_setting = WebFeatureServiceProxySetting.objects.filter(
            secured_service=self.secured_service
        ).update(camouflage=True)
        if proxy_setting == 0:
            WebFeatureServiceProxySetting.objects.create(
                secured_service=self.secured_service, camouflage=True
            )


class ProxySetting(models.Model):
    camouflage = models.BooleanField(
        default=False,
        verbose_name=_("camouflage"),
        help_text=_(
            "if true, all related xml documents are secured, by replace all "
            "hostname/internet addresses of the related service by the hostname of"
            " the current mr. map instance."
        ),
    )
    log_response = models.BooleanField(
        default=False,
        verbose_name=_(
            "log response",
        ),
        help_text=_(
            "if true, all responses of the related service will be logged."),
    )

    class Meta:
        abstract = True
        constraints = [
            models.CheckConstraint(
                name="%(app_label)s_%(class)s_log_response_without_camouflage",
                condition=Q(camouflage=True, log_response=True)
                | Q(camouflage=True, log_response=False)
                | Q(camouflage=False, log_response=False),
            ),
        ]

    def clean(self):
        if self.log_response and not self.camouflage:
            raise ValidationError(
                {
                    "camouflage": _(
                        "log response without active camouflage is not supported."
                    )
                }
            )
        if not self.camouflage and self.secured_service.allowed_operations.exists():
            url = f"{AllowedOperation.get_table_url()}?id__in="
            for pk in self.secured_service.allowed_operations.all().values_list(
                "pk", flat=True
            ):
                if url.endswith("?id__in="):
                    url += f"{pk}"
                else:
                    url += f",{pk}"
            raise ValidationError(
                {
                    "camouflage": format_html(
                        str(
                            _(
                                "There are configured allowed operation objects. Camouflage cannot"
                                " be disabled. See all allowed operations <a href={url}>here</a>."
                            )
                        ),
                        url=url,
                    )
                }
            )


class WebMapServiceProxySetting(ProxySetting):
    secured_service = models.OneToOneField(
        to=WebMapService,
        on_delete=models.CASCADE,
        related_name="proxy_setting",
        related_query_name="proxy_setting",
        verbose_name=_("service"),
        help_text=_("the security proxy settings for this service."),
    )


class WebFeatureServiceProxySetting(ProxySetting):
    secured_service = models.OneToOneField(
        to=WebFeatureService,
        on_delete=models.CASCADE,
        related_name="proxy_setting",
        related_query_name="proxy_setting",
        verbose_name=_("service"),
        help_text=_("the security proxy settings for this service."),
    )


def request_body_path(instance, filename):
    # file will be uploaded to MEDIA_ROOT/security_proxy/logs/requests/service_<id>/<username>/<filename>
    return "security_proxy/logs/requests/service_{0}/{1}/{2}".format(
        instance.service.id, instance.user.username, filename
    )


#: the days a logged raw request body or response content may stand before
#: the body purge of #1506 takes the file back while the row stays: the
#: provisional raw payload TTL the issue names, and always the shorter of the
#: two promises — the row age of the retention policies outlives it, and the
#: guards of the selections keep that ordering true whatever an operator sets.
SECURITY_PROXY_WMS_BODY_RETENTION_DAYS = max(1, int(getattr(
    settings, "SECURITY_PROXY_WMS_BODY_RETENTION_DAYS", 7)))
SECURITY_PROXY_WFS_BODY_RETENTION_DAYS = max(1, int(getattr(
    settings, "SECURITY_PROXY_WFS_BODY_RETENTION_DAYS", 7)))

#: the window in which a logged response may still be waited an analysis for.
#: ``async_analyze_log`` is one plain message per response with no attempt
#: ledger of its own (#1330), so "the analysis still runs" can only be
#: answered as "young enough to still run"; a response older than this is
#: judged by what it left — the analyzed row or its deliberate absence, since
#: a response which was never analyzed (a non-image, an unimplemented
#: service-type analysis) must not stand forever.
SECURITY_PROXY_ANALYSIS_HOLD_SECONDS = max(0, int(getattr(
    settings, "SECURITY_PROXY_ANALYSIS_HOLD_SECONDS", 3600)))

#: rows per page of the body purge; the page is also the statement bound of
#: the sweep, like the probe artifact sweep of #1394
SECURITY_PROXY_BODY_PURGE_PAGE_SIZE = 500


def _body_within_retention(*, body_field, expired_field, time_field, cutoff,
                           body_days):
    """The guard holding rows whose raw body still stands within its own TTL.

    The bound reads the fire's cutoff and the configured body age, never the
    policy's row age: taking a row whose file is still inside the promised
    raw retention would take the file back with it — the ledger removes it
    with the row — and the raw TTL is the shorter promise of #1506. This is
    what keeps that promise true even when an operator ages the rows below
    the bodies.

    Reading the name as "greater than empty" is what makes the guard ask for a
    row which actually names a file: a row which never logged a body carries
    either null or the empty string a blank ``FileField`` stores, and neither
    stands for a file which could be taken.
    """
    return Q(**{
        f"{body_field}__gt": "",
        f"{expired_field}__isnull": True,
        f"{time_field}__gte": cutoff - timedelta(days=int(body_days)),
    })


def _purge_expired_bodies(model, *, body_field, expired_field, time_field,
                          body_days, cutoff, extra_hold=None) -> int:
    """Clears one proxy log model's expired bodies, in bounded pages.

    Returns:
        int: how many rows of this model were cleared

    Each page registers its files as durable deletion intents of the #1501
    ledger and clears its rows with ONE update: the revalidation of the
    ledger is what keeps a name which another row still names from being
    taken — a bare ``storage.delete`` would not ask — and an intent left
    open by a refusing storage is its own retry. The row survives with its
    explicit expired stamp, so the log keeps answering what was proxied when
    while the raw payload is answered as gone from its retention moment on.
    A row under an audit hold keeps its body: the hold says the operator
    wants the evidence, not just the row. ``extra_hold`` is a hold read
    through a related row — a response whose request is held belongs to the
    held exchange just like one holding the flag itself. A crash between the
    two sides of a page is found by the next fire: a file which survived its
    intent is taken again, one which is already gone marks its row cleared
    just the same.
    """
    from system.media_lifecycle import (
        MediaLifecycleConfig, delete_intents, resolve_storage)
    from system.models import PendingMediaDeletion

    # the default storage, asked per fire like the row sweep does: the ledger
    # records the storage class of the intent and refuses to delete from a
    # storage which is not the live default anymore
    storage = resolve_storage()
    origin = f"{model._meta.label}.{body_field} body purge (#1506)"
    named = model.objects.filter(
        retention_hold=False,
        # the same reading of the name as the guard of the selections: only a
        # row which names a file has a file to take back
        **{f"{body_field}__gt": "",
           f"{expired_field}__isnull": True,
           f"{time_field}__lt": cutoff - timedelta(days=int(body_days))},
    )
    if extra_hold is not None:
        named = named.exclude(extra_hold)
    named = named.order_by("pk").values_list("pk", body_field)
    purged = 0
    while True:
        # what a page clears drops out of the plan's filter, so the sweep
        # walks forward by clearing — no separate cursor
        page = list(named[:SECURITY_PROXY_BODY_PURGE_PAGE_SIZE])
        if not page:
            break
        intents = []
        with transaction.atomic():
            # the intent and the cleared row are one decision: a row which
            # names no file must never be committed without the ledger
            # knowing which file that was
            for name in {name for _pk, name in page}:
                intent, due_now = PendingMediaDeletion.register_removal(
                    name=name, storage=storage, origin=origin)
                if due_now:
                    intents.append(intent)
            model.objects.filter(pk__in=[pk for pk, _name in page]).update(
                **{body_field: None, expired_field: timezone.now()})
        # only now, with the rows committed as naming nothing, may the
        # storage be touched — the revalidation of the flush reads the live
        # rows and would otherwise find the page's own names again
        if intents:
            delete_intents(intents,
                           config=MediaLifecycleConfig.from_settings())
        purged += len(page)
        if len(page) < SECURITY_PROXY_BODY_PURGE_PAGE_SIZE:
            # a short page is the last one — reading after it would ask the
            # table one more SELECT to learn what the LIMIT already answered
            break
    return purged


class HttpRequestLog(models.Model):
    timestamp = models.DateTimeField(db_index=True)
    elapsed = models.DurationField()
    method = models.CharField(max_length=20)
    url = models.URLField(max_length=4096)
    # null is the state the body purge of #1506 leaves behind: the file is
    # gone under the raw payload TTL and the row names no storage anymore
    body = models.FileField(upload_to=request_body_path, max_length=1024,
                            null=True)
    headers = models.JSONField(default=dict)
    user = models.ForeignKey(
        to=settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="%(class)s_http_request_logs",
        related_query_name="%(class)shttp_request_log",
    )
    is_test_request = models.BooleanField(
        default=False,
        verbose_name=_("is test request"),
        help_text=_("indicates if this request was processed in test-as-user mode"),
    )
    test_user = models.ForeignKey(
        to=settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="%(class)s_test_http_request_logs",
        related_query_name="%(class)stest_http_request_log",
        verbose_name=_("test user"),
        help_text=_("the user context used for testing; null if not a test request"),
    )
    #: when the body purge took the raw request body back (#1506). This is
    #: the explicit answer to "the raw payload is gone" — deliberately NOT an
    #: absent file name, which is also what "never logged a body" would look
    #: like — so an auditor reads an expired body as expired and not as
    #: missing data
    body_expired_at = models.DateTimeField(null=True, editable=False)
    #: the operator's audit hold: a held row is named by no retention
    #: selection at all, whatever its age, until the hold is released
    retention_hold = models.BooleanField(default=False)

    # the raw payload TTL in days of this service type's bodies: every
    # concrete model sets it from its own knob (#1506), so a model which
    # forgets it fails loudly rather than purging under another promise

    class Meta:
        abstract = True

    @property
    def body_expired(self):
        """Whether the raw request body was taken back under the raw TTL."""
        return self.body_expired_at is not None

    def delete(self, *args, **kwargs):
        # the purge leaves no file behind, and deleting a row whose body was
        # never logged or was taken back must not stumble over the absent file
        if self.body:
            self.body.delete(save=False)
        d = super().delete(*args, **kwargs)
        return d

    @classmethod
    def for_retention(cls, *, cutoff, age_seconds=None, cap=None, floor=0,
                      limit=None, pks=None, scope_offset=0):
        """The logged requests one bounded retention batch may consider (#1506).

        Returns:
            system.retention_selection.RetentionSelection: the eligible ids
            and the counts of what each hold answered.

        The arithmetic — age, the floor, the stable ``(timestamp, pk)`` order,
        the paging — is :func:`system.retention_selection.select_eligible`;
        what is this table's business lives here as the holds, each named so
        the preview can tell an operator why a row stayed:

        *   the request whose response still stands is held, so enabling this
            policy alone can never run against the ``PROTECT`` between
            response and request — #1506's deletion order (analysis, then
            response, then request) is true per policy, not only in registry
            order. A request whose response row is gone is a closed case: its
            analysis, if one ever existed, went with it.
        *   a body still inside its own raw TTL stays: the row policy would
            take the file with the row through the ledger, and the raw
            retention is the shorter promise.
        *   an audit hold is the operator speaking for the evidence; no
            selection names a held row.
        """
        return select_eligible(
            cls.objects.all(),
            scope_field=None,
            time_field="timestamp",
            protected=(
                ("request whose response still stands: the child leaves "
                 "first under the PROTECT, so this policy never deletes "
                 "against it",
                 Q(response__isnull=False)),
                ("request whose raw body still stands within its own "
                 "retention: the row policy would take the file with the "
                 "row, and the raw TTL is the shorter promise (#1506)",
                 _body_within_retention(
                     body_field="body", expired_field="body_expired_at",
                     time_field="timestamp", cutoff=cutoff,
                     body_days=cls.body_retention_days)),
                ("request under an audit hold",
                 Q(retention_hold=True)),
            ),
            # the fire is for the whole table: no newest row is spared,
            # an aged-out proxy log may be emptied entirely (#1506)
            keep_newest=0,
            cutoff=cutoff, age_seconds=age_seconds, cap=cap, floor=floor,
            limit=limit, pks=pks, scope_offset=scope_offset)

    @classmethod
    def purge_expired_bodies(cls, *, cutoff=None) -> int:
        """Takes the expired raw request bodies of this model back (#1506).

        Returns:
            int: how many rows had their body cleared; the rows themselves
            stay, so the log keeps answering what was proxied when
        """
        if cutoff is None:
            cutoff = timezone.now()
        return _purge_expired_bodies(
            cls, body_field="body", expired_field="body_expired_at",
            time_field="timestamp",
            body_days=cls.body_retention_days, cutoff=cutoff)


class WebMapServiceHttpRequestLog(HttpRequestLog):
    service = models.ForeignKey(
        to=WebMapService,
        on_delete=models.PROTECT,
        related_name="http_request_logs",
        related_query_name="http_request_log",
    )
    body_retention_days = SECURITY_PROXY_WMS_BODY_RETENTION_DAYS


class WebFeatureServiceHttpRequestLog(HttpRequestLog):
    service = models.ForeignKey(
        to=WebFeatureService,
        on_delete=models.PROTECT,
        related_name="http_request_logs",
        related_query_name="http_request_log",
    )
    body_retention_days = SECURITY_PROXY_WFS_BODY_RETENTION_DAYS


def response_content_path(instance, filename):
    # file will be uploaded to MEDIA_ROOT/security_proxy/logs/responses/service_<id>/<username>/<filename>
    return "security_proxy/logs/responses/service_{0}/{1}/{2}".format(
        instance.request.service.id, instance.request.user.username, filename
    )


class HttpResponseLog(models.Model):
    status_code = models.IntegerField(default=0)
    reason = models.CharField(max_length=50)
    elapsed = models.DurationField()
    headers = models.JSONField(default=dict)
    url = models.URLField(max_length=4096)
    # null is the state the body purge of #1506 leaves behind: the file is
    # gone under the raw payload TTL and the row names no storage anymore
    content = models.FileField(
        upload_to=response_content_path, max_length=1024, null=True)
    #: when the body purge took the logged response content back (#1506) —
    #: the explicit expired representation, same reasoning as the request's
    #: stamp: an auditor reads an expired body as expired, not as missing
    content_expired_at = models.DateTimeField(null=True, editable=False)
    #: the operator's audit hold: a held row is named by no retention
    #: selection at all, whatever its age, until the hold is released
    retention_hold = models.BooleanField(default=False)

    # the raw payload TTL in days of this service type's contents: every
    # concrete model sets it from its own knob (#1506)

    class Meta:
        abstract = True

    @property
    def content_expired(self):
        """Whether the raw response content was taken back under the TTL."""
        return self.content_expired_at is not None

    def save(self, *args, **kwargs):
        adding = False
        if self._state.adding:
            adding = True
        super().save(*args, **kwargs)
        if adding:
            # The label of the concrete model belongs in the task: the response
            # logs are one concrete model per service type, so the primary key
            # alone does not say which table the row is in (#1153). Nothing else
            # is carried -- a task which had to look a user up here would fail
            # the commit which answers the proxied request.
            #
            # One message for this row, and this row only (#1459): the analysis
            # counts the content of the one response which is stored here, so
            # the commit which made the row visible is the moment it has to run
            # at, and no collected pending set is needed for that. The intent,
            # and what a task over a pending set would cost, are on the task.
            transaction.on_commit(
                lambda: async_analyze_log.apply_async(
                    args=(self.pk, self._meta.label_lower),
                )
            )

    def delete(self, *args, **kwargs):
        # the purge leaves no file behind, and deleting a row whose content
        # was taken back must not stumble over the absent file
        if self.content:
            self.content.delete(save=False)
        return super().delete(*args, **kwargs)

    @classmethod
    def for_retention(cls, *, cutoff, age_seconds=None, cap=None, floor=0,
                      limit=None, pks=None, scope_offset=0):
        """The logged responses one bounded retention batch may consider (#1506).

        Returns:
            system.retention_selection.RetentionSelection: the eligible ids
            and the counts of what each hold answered.

        A response log carries no timestamp of its own: the request it
        answers does, so the age bound and the ``(request__timestamp, pk)``
        order read the joined column — one response per request makes the
        join one row per row. The holds, each named for the preview:

        *   the response whose analysis still stands is held: the ``PROTECT``
            between analysis and response takes the child first, so this
            policy alone never deletes against it — #1506's deletion order
            holds per policy, not only in registry order.
        *   a response which may still be waited an analysis for is live
            work. ``async_analyze_log`` is one plain message with no attempt
            ledger (#1330), so "still running" can only be "young enough to
            still run"; past the window a response is judged by what it
            left, since one which was never analyzed — a non-image, a
            service type with nothing to count — must not stand forever.
        *   a content still inside its own raw TTL keeps its row: the row
            policy would take the file with the row through the ledger, and
            the raw retention is the shorter promise.
        *   an audit hold is the operator speaking for the evidence. A held
            response keeps its request too — the request row is the
            provenance anchor of the held evidence — and a request under a
            hold keeps its response, so the whole exchange is read together.
        """
        return select_eligible(
            cls.objects.all(),
            scope_field=None,
            time_field="request__timestamp",
            protected=(
                ("response whose analysis still stands: the child leaves "
                 "first under the PROTECT, so this policy never deletes "
                 "against it",
                 Q(analyzed_response__isnull=False)),
                ("response which may still be waited an analysis for: the "
                 "analysis of a young response is live work (#1330)",
                 Q(analyzed_response__isnull=True,
                   request__timestamp__gte=cutoff - timedelta(
                       seconds=SECURITY_PROXY_ANALYSIS_HOLD_SECONDS))),
                ("response whose raw content still stands within its own "
                 "retention: the row policy would take the file with the "
                 "row, and the raw TTL is the shorter promise (#1506)",
                 _body_within_retention(
                     body_field="content", expired_field="content_expired_at",
                     time_field="request__timestamp", cutoff=cutoff,
                     body_days=cls.body_retention_days)),
                ("response under an audit hold",
                 Q(retention_hold=True)),
                ("response whose request is under an audit hold: the "
                 "response belongs to the held exchange",
                 Q(request__retention_hold=True)),
            ),
            # the fire is for the whole table: no newest row is spared,
            # an aged-out proxy log may be emptied entirely (#1506)
            keep_newest=0,
            cutoff=cutoff, age_seconds=age_seconds, cap=cap, floor=floor,
            limit=limit, pks=pks, scope_offset=scope_offset)

    @classmethod
    def purge_expired_bodies(cls, *, cutoff=None) -> int:
        """Takes the expired raw response contents of this model back (#1506).

        Returns:
            int: how many rows had their content cleared; the rows and their
            analyzed rows stay, so the log and its counts keep answering what
            was proxied when

        A content under an audit hold of its own, or of the request it
        answers, keeps its file: the purge holds exactly what the selection
        of the same row holds.
        """
        if cutoff is None:
            cutoff = timezone.now()
        return _purge_expired_bodies(
            cls, body_field="content", expired_field="content_expired_at",
            time_field="request__timestamp",
            body_days=cls.body_retention_days, cutoff=cutoff,
            extra_hold=Q(request__retention_hold=True))


class WebMapServiceHttpResponseLog(HttpResponseLog):
    request = models.OneToOneField(
        to=WebMapServiceHttpRequestLog,
        on_delete=models.PROTECT,
        related_name="response",
        related_query_name="response",
    )
    body_retention_days = SECURITY_PROXY_WMS_BODY_RETENTION_DAYS


class WebFeatureServiceHttpResponseLog(HttpResponseLog):
    request = models.OneToOneField(
        to=WebFeatureServiceHttpRequestLog,
        on_delete=models.PROTECT,
        related_name="response",
        related_query_name="response",
    )
    body_retention_days = SECURITY_PROXY_WFS_BODY_RETENTION_DAYS


class AnalyzedResponseLog(models.Model):
    entity_count = models.FloatField(
        help_text="Stores the response entity count. "
        "For WMS this will be the indiscreet number of megapixels that are "
        "returned by the service. "
        "For WFS this will be discrete number of feature types that are returned"
        " by the service."
    )
    entity_total_count = models.FloatField(
        help_text="Stores the response entity total count. "
        "For WMS this will be the indiscreet number of megapixels that are"
        " returned by the service. "
        "For WFS this will be discrete number of feature types that are "
        "returned by the service."
    )

    @classmethod
    def for_retention(cls, *, cutoff, age_seconds=None, cap=None, floor=0,
                      limit=None, pks=None, scope_offset=0):
        """The analyzed responses one bounded retention batch may consider.

        Returns:
            system.retention_selection.RetentionSelection: the eligible ids
            and the counts of what each hold answered.

        The analysis is the leaf of the proxy log chain — nothing under it
        to lose a ``PROTECT`` against, which is why the registry deletes
        analyses first and why this policy alone is safe whatever the state
        of its parents. It carries no timestamp of its own: the moment the
        exchange happened is its request's, so the age bound and the
        ``(request__timestamp, pk)`` order read the two joined columns. The
        holds are the audit holds of that exchange: a persisted analysis row
        is a finished analysis (the task saves it once, complete), so an
        analysis of a held exchange belongs to the held evidence and stays
        with it, and nothing else holds an analysis from its age.
        """
        return select_eligible(
            cls.objects.all(),
            scope_field=None,
            time_field="response__request__timestamp",
            protected=(
                ("analysis of a response under an audit hold: the counts "
                 "belong to the held evidence",
                 Q(response__retention_hold=True)),
                ("analysis of a request under an audit hold: the counts "
                 "belong to the held exchange",
                 Q(response__request__retention_hold=True)),
            ),
            # the fire is for the whole table: no newest row is spared,
            # an aged-out proxy log may be emptied entirely (#1506)
            keep_newest=0,
            cutoff=cutoff, age_seconds=age_seconds, cap=cap, floor=floor,
            limit=limit, pks=pks, scope_offset=scope_offset)


class WebMapServiceAnalyzedResponseLog(AnalyzedResponseLog):
    response = models.OneToOneField(
        to=WebMapServiceHttpResponseLog,
        on_delete=models.PROTECT,
        related_name="analyzed_response",
        related_query_name="analyzed_response",
    )

    def analyze_response(self):
        # the analysis counts the pixels of the map which was returned. A logged
        # response which is no image -- the document of a GetFeatureInfo, an
        # exception report, or a remote service which never answered at all --
        # carries nothing to count, and the counts stay unset for it (#1153).
        if not self.response.content:
            return
        try:
            img = Image.open(self.response.content.open(mode="rb"))
            tmp = Image.new("RGBA", img.size, (255, 255, 255, 255))
            tmp.paste(img)
            img = tmp

            # Get alpha channel pixel values as list
            all_pixel_vals = list(img.getdata(3))
            # Count all alpha pixel (value == 0)
            num_alpha_pixels = all_pixel_vals.count(0)

            # Compute data pixels
            self.entity_count = round(
                (len(all_pixel_vals) - num_alpha_pixels) / 1000000, 4)
            # Compute full image pixel count (including transparent pixels)
            self.entity_total_count = round((img.height * img.width) / 1000000, 4)
        except OSError:
            return

        # FUTURE: implement GetFeatureInfo analyzing


class WebFeatureServiceAnalyzedResponseLog(AnalyzedResponseLog):
    response = models.OneToOneField(
        to=WebFeatureServiceHttpResponseLog,
        on_delete=models.PROTECT,
        related_name="analyzed_response",
        related_query_name="analyzed_response",
    )

    def analyze_response(self):
        # FUTURE: implement csv analyzing
        # FUTURE: implement kml analyzing
        # FUTURE: implement geojson analyzing
        # FUTURE: implement xml/gml analyzing
        pass
