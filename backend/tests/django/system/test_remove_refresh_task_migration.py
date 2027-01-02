"""Nothing schedules or answers the refresh of the statistics anymore.

The scheduled refresh of the statistics materialized views is retired: the
``PeriodicTask`` row a deployment once carried is gone with the clean reinstall
of the 0.x history reset, and the task body it named must stay gone too, so a
stale row nowhere finds something to run over it.
"""

from django.test import SimpleTestCase


class RefreshTaskRetirementTest(SimpleTestCase):
    """The task the periodic task named is gone from the module it lived in.

    The module answers again, because the sweep of the slow request dumps of
    #888 is filed in it, so what has to stay away is the task itself: a
    deployment which still carries a stale row of the schedule must not find a
    body to run over it.
    """

    def test_nothing_refreshes_the_statistics_anymore(self):
        import system.tasks

        self.assertFalse(hasattr(system.tasks, 'refresh_materialized_views'))
