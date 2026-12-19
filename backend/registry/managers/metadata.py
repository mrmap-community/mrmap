from logging import Logger
from django.conf import settings
from django.db import models
from registry.querys.dcat import DcatRecordQuerySet
from registry.querys.metadata import (MetadataContactQuerySet,
                                      MetadataRelationQuerySet,
                                      TimeExtentQuerySet)
from extras.managers import UniqueConstraintDefaultValueManager


logger: Logger = settings.ROOT_LOGGER


class KeywordManager(models.Manager):
    """Needed to insert fixtures without pk by there natural key attribute"""

    def get_by_natural_key(self, keyword):
        return self.get(keyword=keyword)


class DatasetMetadataRecordManager(UniqueConstraintDefaultValueManager):
    """The manager of the dataset metadata records.

    It asked the searchable projection of the records to be refreshed after every bulk
    write, which the harvest of a catalogue did on every document. The searchable
    representation of a record is a column of the record since #854, so there is
    nothing left to refresh and nothing left here but the behaviour of the base.
    """


class ServiceMetadataRecordManager(UniqueConstraintDefaultValueManager):
    # see DatasetMetadataRecordManager
    pass


class DcatRecordManager(UniqueConstraintDefaultValueManager):
    """Manager which exposes the selection policy of the DCAT catalogue, see
        :class:`registry.querys.dcat.DcatRecordQuerySet`.

    It is the second, named manager of ``DatasetMetadataRecord`` (``dcat_records``):
    the default manager stays untouched, every DCAT serialisation reaches the
    policy through this one.
    """

    def get_queryset(self):
        return DcatRecordQuerySet(self.model, using=self._db)

    def with_dcat_evidence(self):
        return self.get_queryset().with_dcat_evidence()

    def with_dcat_identity(self):
        return self.get_queryset().with_dcat_identity()

    def publication_evidenced(self):
        return self.get_queryset().publication_evidenced()

    def viewable_by(self, user):
        return self.get_queryset().viewable_by(user)

    def from_organization(self, organization):
        return self.get_queryset().from_organization(organization)

    def open_data(self):
        return self.get_queryset().open_data()

    def complete(self):
        return self.get_queryset().complete()

    def canonical(self):
        return self.get_queryset().canonical()

    def exportable(self, user=None):
        return self.get_queryset().exportable(user=user)

    def excluded(self, user=None):
        return self.get_queryset().excluded(user=user)


class ApplicationMetadataRecordManager(UniqueConstraintDefaultValueManager):
    # see DatasetMetadataRecordManager
    pass


class TimeExtentManager(models.Manager):

    def get_queryset(self):
        return TimeExtentQuerySet(self.model, using=self._db)

    def with_effective_timerange(self):
        return self.get_queryset().with_effective_timerange()

    def with_string_representation(self):
        return self.get_queryset().with_string_representation()


class MetadataRelationManager(models.Manager):
    """ Manager which exposes the coupling policy of MrMap, see
        :class:`registry.querys.metadata.MetadataRelationQuerySet`.
    """

    def get_queryset(self):
        return MetadataRelationQuerySet(self.model, using=self._db)

    def imported_evidence(self):
        return self.get_queryset().imported_evidence()

    def local_only(self):
        return self.get_queryset().local_only()

    def publishable(self):
        return self.get_queryset().publishable()


class MetadataContactManager(UniqueConstraintDefaultValueManager):
    """ Manager which exposes the reuse answer of MrMap's contacts, see
        :class:`registry.querys.metadata.MetadataContactQuerySet`.

    It extends the manager the model already used: the contact rows are
    identified by ALL their fields, so the default filling of that base
    stays in charge of what POST writes.
    """

    def get_queryset(self):
        return MetadataContactQuerySet(self.model, using=self._db)

    def with_usage_count(self):
        return self.get_queryset().with_usage_count()
