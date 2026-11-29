import unittest,datetime as dt,uuid
from cogs.blert_weekly_cog import summarize,weekly_boundary,ET,report_embed,BlertWeeklyCog
class BlertWeeklyTests(unittest.TestCase):
    def test_unique_runs_only_linked_members(self):
        start=dt.datetime(2026,11,22,17,tzinfo=dt.timezone.utc)
        end=start+dt.timedelta(days=7)
        row={"uuid":str(uuid.uuid4()),"type":1,"mode":11,"status":1,"startTime":start.isoformat(),"totalDeaths":0,"party":[{"currentUsername":"Main","deaths":[]},{"currentUsername":"Alt","deaths":[]}]}
        foreign={**row,"uuid":str(uuid.uuid4()),"party":[{"currentUsername":"other","deaths":[]}]}
        mixed={**row,"uuid":str(uuid.uuid4()),"status":3,"totalDeaths":1,"party":[{"currentUsername":"Main","deaths":[]},{"currentUsername":"outsider","deaths":[1]}]}
        data=summarize([row,row,foreign,mixed],{"main":1,"alt":1},start,end)
        self.assertEqual(data["totals"]["attempts"],2)
        self.assertEqual(data["totals"]["deathless"],1)
        self.assertEqual(data["participants"],1)
        self.assertEqual(data["member_deaths"],0)
        self.assertEqual(data["all_clan"],1)
        self.assertEqual(data["mixed"],1)
    def test_solo_runs_do_not_change_raid_totals(self):
        start=dt.datetime(2026,11,22,17,tzinfo=dt.timezone.utc)
        end=start+dt.timedelta(days=7)
        row={"uuid":str(uuid.uuid4()),"type":4,"mode":0,"status":1,"startTime":start.isoformat(),"totalDeaths":0,"party":[{"currentUsername":"Main","deaths":[]}]}
        wipe={**row,"uuid":str(uuid.uuid4()),"type":5,"status":3,"totalDeaths":1,"party":[{"currentUsername":"Main","deaths":[1]}]}
        data=summarize([row,wipe,row],{"main":1},start,end)
        self.assertEqual(data["totals"]["attempts"],0)
        self.assertEqual(data["groups"]["Colosseum"]["completed"],1)
        self.assertEqual(data["groups"]["Inferno"]["wipes"],1)
        self.assertEqual(data["solo_participants"],1)
        self.assertEqual(data["member_death_samples"],0)
        self.assertEqual(data["all_clan"],0)
    def test_recording_coverage_deduplicates_raid_and_solo_members(self):
        start=dt.datetime(2026,11,22,17,tzinfo=dt.timezone.utc)
        end=start+dt.timedelta(days=7)
        row={"uuid":str(uuid.uuid4()),"type":1,"mode":11,"status":1,"startTime":start.isoformat(),"totalDeaths":0,"party":[{"currentUsername":"Main","deaths":[]},{"currentUsername":"Second","deaths":[]}]}
        solo={**row,"uuid":str(uuid.uuid4()),"type":4,"mode":0,"party":[{"currentUsername":"Alt","deaths":[]}]}
        other_solo={**solo,"uuid":str(uuid.uuid4()),"party":[{"currentUsername":"Third","deaths":[]}]}
        data=summarize([row,row,solo,other_solo],{"main":1,"alt":1,"second":2,"third":3},start,end)
        self.assertEqual(data["participants"],2)
        self.assertEqual(data["solo_participants"],2)
        self.assertEqual(data["recorded_members"],3)
    def test_supported_encounters_visible_and_unsupported_omitted(self):
        from types import SimpleNamespace
        start=dt.datetime(2026,11,22,17,tzinfo=dt.timezone.utc)
        end=start+dt.timedelta(days=7)
        data=summarize([],{},start,end)
        data.update(scanned=1,accounts=1,failed=0)
        guild=SimpleNamespace(icon=SimpleNamespace(url="https://example.com/icon.png"))
        embed=report_embed(guild,None,data,start,end,True,"preview")
        fields={f.name:f.value for f in embed.fields}
        self.assertIn("**ToB HM**  ·  0 clears / 0 recorded attempts",fields["◈  RAIDS"])
        self.assertNotIn("CoX",fields["◈  RAIDS"])
        self.assertNotIn("ToA",fields["◈  RAIDS"])
        self.assertIn("**Inferno**  ·  0 clears / 0 recorded attempts",fields["◈  SOLO PvM"])
        self.assertIn("**Doom of Mokhaiotl**  ·  0 recorded attempts",fields["◈  SOLO PvM"])
        data["failed"]=1
        partial=report_embed(guild,None,data,start,end,True,"preview")
        self.assertIn("partial coverage",next(f.value for f in partial.fields if f.name=="◈  RAIDS"))
    def test_doom_is_solo_not_raid(self):
        start=dt.datetime(2026,11,22,17,tzinfo=dt.timezone.utc)
        end=start+dt.timedelta(days=7)
        row={"uuid":str(uuid.uuid4()),"type":6,"mode":0,"status":1,"startTime":start.isoformat(),"totalDeaths":0,"party":[{"currentUsername":"Main","deaths":[]}]}
        data=summarize([row],{"main":1},start,end)
        self.assertEqual(data["groups"]["Doom of Mokhaiotl"]["attempts"],1)
        self.assertEqual(data["totals"]["attempts"],0)
        self.assertEqual(data["recorded_members"],1)
    def test_coverage_label_is_concise(self):
        from types import SimpleNamespace
        start=dt.datetime(2026,11,22,17,tzinfo=dt.timezone.utc)
        end=start+dt.timedelta(days=7)
        data=summarize([],{},start,end)
        data.update(scanned=138,accounts=138,failed=0,recorded_members=24,full_members=126)
        guild=SimpleNamespace(icon=SimpleNamespace(url="https://example.com/icon.png"))
        embed=report_embed(guild,None,data,start,end,True,"preview")
        coverage=next(f.value for f in embed.fields if f.name=="◈  BLERT COVERAGE")
        self.assertIn("24/126",coverage)
        self.assertIn("19.0%",coverage)
        self.assertIn("Unique members with recorded encounters this week.",coverage)
        self.assertNotIn("plugin installs",coverage)
    def test_both_discord_deliveries_are_paused(self):
        import asyncio
        from types import SimpleNamespace
        # If either delivery proceeds, invalid arguments will fail immediately.
        async def check():
            for preview in (True,False):
                await BlertWeeklyCog.deliver(SimpleNamespace(),None,None,None,None,"paused",preview)
        asyncio.run(check())
    def test_sunday_noon_boundary(self):
        t=dt.datetime(2026,11,29,11,tzinfo=ET)
        self.assertEqual(weekly_boundary(t).day,22)
        self.assertEqual(weekly_boundary(t+dt.timedelta(hours=1)).day,29)
