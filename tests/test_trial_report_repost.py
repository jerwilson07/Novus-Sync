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


class TrialReportOverflowTests(unittest.TestCase):
    def fixture(self, detail):
        from cogs.trial_progress_cog import REPORT_COMMANDS
        members=[SimpleNamespace(id=123,display_name="Actual RSN",mention="<@123>")]
        footer=report_footer("2026-12-15")
        content=f"## {TITLE}\n<@&789>\n\n### Raid Prep Program\n**<@123>**\n{detail}\n\n{REPORT_COMMANDS}\n\n{footer}"
        return content,members,footer

    def test_normal_overflow_renders_progress_and_preserves_links(self):
        from cogs.trial_progress_cog import overflow_report, REVIEW_LINK
        data=self.fixture("Progress "+("x"*2100)+"\n"+REVIEW_LINK)
        header,pages=overflow_report(*data)
        self.assertEqual(len(pages),1)
        cards=pages[0]
        self.assertEqual(len(cards),1)
        self.assertEqual(cards[0].title,"Raid Prep Program")
        self.assertEqual(cards[0].colour.value,0xD2AA7A)
        self.assertIn("**Actual RSN**",cards[0].description)
        self.assertIn(REVIEW_LINK,cards[0].description)
        self.assertNotIn("<@123>",header)
        self.assertNotIn("<@&789>",header)
        self.assertNotIn("<@&789>",cards[0].description)
        self.assertIn(data[-1],header)
        scheduled_header,_=overflow_report(*data,ping_members=True)
        self.assertIn("<@123>",scheduled_header)
        self.assertNotIn("<@&789>",scheduled_header)

    def test_report_without_staff_row_preserves_first_section(self):
        from cogs.trial_progress_cog import overflow_report
        content,members,footer=self.fixture("Progress")
        header,pages=overflow_report(content.replace("<@&789>\n",""),members,footer)
        self.assertEqual(pages[0][0].title,"Raid Prep Program")
        self.assertIn("Progress",pages[0][0].description)
        self.assertNotIn("<@&",header)

    def test_large_report_paginates_without_losing_progress(self):
        from cogs.trial_progress_cog import overflow_report
        data=self.fixture("x"*6500)
        header,pages=overflow_report(*data)
        self.assertGreater(len(pages),1)
        self.assertIn("View full progress",header)
        self.assertNotIn("attached",header)
        combined="".join(e.description for page in pages for e in page)
        self.assertIn("Actual RSN",combined)
        self.assertEqual(combined.count("x"),6500)
        for page in pages:
            self.assertLessEqual(len(page),10)
            self.assertLessEqual(sum(len(e) for e in page),6000)
            self.assertTrue(all(len(e.description)<=4096 for e in page))
