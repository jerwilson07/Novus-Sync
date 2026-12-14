import tempfile
import unittest
from pathlib import Path
from copy import deepcopy
from ranking_membership_observations import record_observation,exact_observation,normalize_observation
from ranking_registry import GROUP_ID
from novus_roles import GUILD_ID

class MembershipObservationTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/"observations.sqlite3"
        self.snapshot={"schema_version":2,"guild_id":GUILD_ID,"group_id":GROUP_ID,
            "generated_at":1000,"complete":True,"active_discord_ids":[10],
            "trial_discord_ids":[20],"links":[{"discord_id":10,"wom_id":1,"primary":True},
            {"discord_id":20,"wom_id":2,"primary":True}]}

    def test_exact_only_no_inferred_continuity(self):
        self.assertEqual(record_observation(self.path,self.snapshot,now=1000),"recorded")
        self.assertEqual(record_observation(self.path,self.snapshot,now=1001),"unchanged")
        self.assertEqual(exact_observation(self.path,1000)["links"],[[10,1,True,"member"],[20,2,True,"trial"]])
        self.assertIsNone(exact_observation(self.path,1001))
        changed=deepcopy(self.snapshot)
        changed["generated_at"]=1001
        self.assertEqual(record_observation(self.path,changed,now=1001),"throttled")
        changed["generated_at"]=1900
        changed["links"][0]["wom_id"]=3
        self.assertEqual(record_observation(self.path,changed,now=1900),"recorded")
        self.assertEqual(exact_observation(self.path,1000)["links"][0][1],1)
        self.assertIsNone(exact_observation(self.path,1800))

    def test_conflict_stale_and_ambiguous_records_rejected(self):
        record_observation(self.path,self.snapshot,now=1000)
        changed=deepcopy(self.snapshot)
        changed["links"][0]["wom_id"]=3
        with self.assertRaises(ValueError):
            record_observation(self.path,changed,now=1000)
        with self.assertRaises(ValueError):
            record_observation(self.path,self.snapshot,now=1121)
        changed["links"][0]["wom_id"]=2
        with self.assertRaises(ValueError):
            normalize_observation(changed)
        changed=deepcopy(self.snapshot)
        changed["links"].pop()
        with self.assertRaises(ValueError):
            normalize_observation(changed)
