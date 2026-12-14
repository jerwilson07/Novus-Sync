import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock
from novus_scheduler_health import check_schedulers

def loop(running=False,failed=False):
    item=MagicMock()
    item.is_running.return_value=running
    item.failed.return_value=failed
    return item

class SchedulerHealthTests(unittest.TestCase):
    def test_only_failed_allowlisted_tasks_restart(self):
        cog=SimpleNamespace(safe=loop(failed=True), other=loop(failed=True),
                            cancelled=loop(), running=loop(running=True))
        names=("safe","other","cancelled","running","missing")
        attempts={}
        with self.assertLogs("novus.health",level="WARNING"):
            states=check_schedulers(cog,names,{"safe","cancelled","running"},attempts,now=100)
        self.assertEqual(states,{"safe":"restart_requested","other":"failed","cancelled":"stopped",
                                 "running":"running","missing":"missing"})
        cog.safe.start.assert_called_once()
        cog.other.start.assert_not_called()
        cog.cancelled.start.assert_not_called()
        cog.running.start.assert_not_called()
        self.assertEqual(attempts,{"safe":100})

    def test_restart_is_rate_limited_even_when_start_raises(self):
        cog=SimpleNamespace(safe=loop(failed=True))
        cog.safe.start.side_effect=RuntimeError("unavailable")
        attempts={}
        with self.assertLogs("novus.health",level="ERROR"):
            check_schedulers(cog,("safe",),{"safe"},attempts,now=100)
        check_schedulers(cog,("safe",),{"safe"},attempts,now=3699)
        cog.safe.start.assert_called_once()
        with self.assertLogs("novus.health",level="ERROR"):
            check_schedulers(cog,("safe",),{"safe"},attempts,now=3700)
        self.assertEqual(cog.safe.start.call_count,2)
