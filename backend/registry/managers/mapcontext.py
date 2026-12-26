from django.db import models
from extras.managers import DefaultHistoryManager
from mptt2.managers import TreeManager


class MapContextManager(DefaultHistoryManager, models.Manager):
    pass


class MapContextLayerManager(DefaultHistoryManager, TreeManager):
    pass


class MapContextEntryManager(DefaultHistoryManager, TreeManager):
    pass


class MapContextOfferingManager(DefaultHistoryManager, models.Manager):
    pass


class MapContextOperationManager(DefaultHistoryManager, models.Manager):
    pass
