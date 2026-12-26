import unittest
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace as NS
from rank_recovery_snapshot import build_snapshot,verify_snapshot,digest,TRACKED,RANK_IDS,GUILD_ID

class RoleRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.now=datetime.now(timezone.utc)
        self.roles=[NS(id=rid,name=name,position=i,managed=False) for i,(name,rid) in enumerate(TRACKED.items())]
        self.roles.append(NS(id=GUILD_ID,name="@everyone",position=0,managed=False))
        self.by_id={r.id:r for r in self.roles}
    def member(self,did,names,bot=False):
        return NS(id=did,bot=bot,roles=[self.by_id[GUILD_ID]]+[self.by_id[TRACKED[n]] for n in names])
    def test_all_nine_rank_roles_and_former_holders_preserved(self):
        ranks=[n for n,i in TRACKED.items() if i in RANK_IDS]
        members=[self.member(i+1,[n]) for i,n in enumerate(ranks)]
        members += [self.member(100,["member"]),self.member(101,["trial member"]),self.member(102,[])]
        out=build_snapshot(GUILD_ID,len(members),members,self.roles,now=self.now)
        result=verify_snapshot(out,now=self.now)
        self.assertEqual(result["tracked_members"],11)
        self.assertEqual(result["fetched_members"],12)
        self.assertFalse(result["off_volume_provenance_verified"])
        self.assertTrue(result["role_integrity_verified"])
        self.assertEqual({r for row in out["snapshot"]["assignments"] for r in row["role_ids"]}&{str(x) for x in RANK_IDS},{str(x) for x in RANK_IDS})
        self.assertEqual(out,build_snapshot(GUILD_ID,len(members),list(reversed(members)),list(reversed(self.roles)),now=self.now))
    def test_missing_scope_duplicate_and_tampering_fail(self):
        members=[self.member(1,["ascendant"])]
        for total,rows,roles in [(2,members,self.roles),(2,members*2,self.roles),(1,members,self.roles[:-2]+self.roles[-1:])]:
            with self.assertRaises(ValueError):build_snapshot(GUILD_ID,total,rows,roles,now=self.now)
        out=build_snapshot(GUILD_ID,1,members,self.roles,now=self.now)
        with self.assertRaises(ValueError):verify_snapshot(out,now=self.now+timedelta(hours=25))
        out["snapshot"]["assignments"][0]["role_ids"]=[str(TRACKED["squire"])]
        with self.assertRaises(ValueError):verify_snapshot(out,now=self.now)
        out["snapshot"]["assignments"][0]["discord_id"]="01"
        out["sha256"]=digest(out["snapshot"])
        with self.assertRaises(ValueError):verify_snapshot(out,now=self.now)
