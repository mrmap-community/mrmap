from django.db import models
from extras.managers import DefaultHistoryManager
from mptt2.enums import Position
from mptt2.managers import TreeManager


class MapContextManager(DefaultHistoryManager, models.Manager):
    pass


class MapContextLayerManager(DefaultHistoryManager, TreeManager):
    pass


class MapContextEntryManager(DefaultHistoryManager, TreeManager):

    def insert_node(self, node, target=None, position: Position = Position.LAST_CHILD):
        """Insert ``node`` relative to ``target`` by ``position``.

        mptt2 calculates the shift of the insertion from the tree values held
        in the in-memory target, so a target which was not re-read since a
        sibling was inserted relative to it shifts the rows by the outdated
        values and the new node lands before its existing siblings. Insert
        relative to the target's persisted values instead.
        """
        if target is not None and target.pk is not None:
            target = self.get(pk=target.pk)
        return super().insert_node(node=node, target=target, position=position)


class MapContextOfferingManager(DefaultHistoryManager, models.Manager):
    pass


class MapContextOperationManager(DefaultHistoryManager, models.Manager):
    pass
