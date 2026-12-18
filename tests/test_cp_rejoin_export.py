import datetime as dt
import sqlite3
import tempfile
import unittest
from pathlib import Path
from cp_rejoin_evidence import initialize,GUILD_ID,GROUP_ID
from cp_rejoin_export import read_document

class ExportTests(unittest.TestCase):
    def test_readonly_complete_held_and_stale(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"wom_multi.db"
            now=int(dt.datetime(2026,12,20,tzinfo=dt.timezone.utc).timestamp())
            with sqlite3.connect(path) as db:
                db.execute("CREATE TABLE guild_configs(guild_id INTEGER,group_id INTEGER)")
                db.execute("INSERT INTO guild_configs VALUES (?,?)",(GUILD_ID,GROUP_ID))
                for t in ("links","alt_links"):
                    db.execute(f"CREATE TABLE {t}(guild_id INTEGER,discord_id INTEGER,wom_id INTEGER)")
                initialize(db.cursor())
                capture=dt.datetime.fromtimestamp(now-30,dt.timezone.utc).isoformat()
                db.execute("INSERT INTO cp_rejoin_capture_state VALUES (1,?)",(capture,))
                for did,wid in [(10,101),(20,102)]:
                    db.execute("INSERT INTO cp_member_rejoin_evidence VALUES (?,?,?,?,?)",(did,wid,capture,capture,"fixture"))
                db.execute("INSERT INTO cp_rejoin_evidence_holds VALUES (?,?,?)",(20,"historical_ownership_or_episode_conflict",capture))
            result=read_document(path,"a"*32,now)
            self.assertTrue(result["complete"])
            self.assertEqual(result["held_members"],1)
            self.assertEqual(result["schema_version"],2)
            self.assertEqual(result["hold_reasons"],{"historical_ownership_or_episode_conflict":1})
            self.assertEqual(result["recorded_bindings"],0)
            self.assertEqual([r["discord_id"] for r in result["episodes"]],[10])
            self.assertEqual(result["nonce"],"a"*32)
            with self.assertRaises(ValueError):
                read_document(path,"a"*32,now+7300)
