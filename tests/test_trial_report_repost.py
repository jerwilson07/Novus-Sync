import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock
from cogs.trial_progress_cog import scheduled_replacement, report_footer, ensure_report_pin, TITLE

class TrialReportRepostTests(unittest.TestCase):
    def test_replacement_once_each_schedule_without_age_or_chat_threshold(self):
        self.assertTrue(scheduled_replacement(True,False,None,12))
        self.assertTrue(scheduled_replacement(True,False,(11,),12))
        self.assertFalse(scheduled_replacement(True,False,(12,),12))
        self.assertFalse(scheduled_replacement(True,True,None,12))
        self.assertFalse(scheduled_replacement(False,False,None,12))
    def test_refresh_date(self):
        self.assertEqual(report_footer("2026-12-02"),"-# Last updated: December 2, 2026")

class PinTests(unittest.IsolatedAsyncioTestCase):
    async def test_pin_must_be_confirmed(self):
        msg=SimpleNamespace(id=1,author=SimpleNamespace(id=2),content=f"## {TITLE}\nreport",pinned=False,pin=AsyncMock())
        confirmed=SimpleNamespace(id=1,author=msg.author,content=msg.content,pinned=True)
        hub=SimpleNamespace(fetch_message=AsyncMock(return_value=confirmed))
        self.assertTrue(await ensure_report_pin(hub,msg,2))
        msg.pin.assert_awaited_once()
        confirmed.pinned=False
        self.assertFalse(await ensure_report_pin(hub,msg,2))
    async def test_unrelated_message_never_pinned(self):
        msg=SimpleNamespace(id=1,author=SimpleNamespace(id=2),content="Resources",pinned=False,pin=AsyncMock())
        self.assertFalse(await ensure_report_pin(None,msg,2))
        msg.pin.assert_not_awaited()


class TwiceWeeklyScheduleTests(unittest.TestCase):
    def test_thursday_sunday_2pm_eastern_in_winter_and_summer(self):
        import datetime as dt
        from zoneinfo import ZoneInfo
        from cogs.trial_progress_cog import due
        et=ZoneInfo("America/New_York")
        for start in (dt.date(2026,12,7),dt.date(2027,7,5)):
            for offset in range(7):
                day=start+dt.timedelta(days=offset)
                before=dt.datetime.combine(day,dt.time(13,59),et)
                scheduled=dt.datetime.combine(day,dt.time(14),et)
                self.assertFalse(due(before.astimezone(dt.timezone.utc)))
                self.assertEqual(due(scheduled.astimezone(dt.timezone.utc)), day.weekday() in (3,6))
                self.assertEqual(due((scheduled+dt.timedelta(hours=8)).astimezone(dt.timezone.utc)), day.weekday() in (3,6))

    def test_quiet_refresh_never_suppresses_scheduled_replacement(self):
        self.assertFalse(scheduled_replacement(True,True,None,12))
        self.assertTrue(scheduled_replacement(True,False,None,12))
