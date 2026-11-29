import unittest,datetime as dt,uuid
from cogs.blert_weekly_cog import summarize,weekly_boundary,ET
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
    def test_sunday_noon_boundary(self):
        t=dt.datetime(2026,11,29,11,tzinfo=ET)
        self.assertEqual(weekly_boundary(t).day,22)
        self.assertEqual(weekly_boundary(t+dt.timedelta(hours=1)).day,29)
