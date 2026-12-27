import unittest
from types import SimpleNamespace as NS
from novus_roles import GUILD_ID,ROLE_IDS,TENURE_NAMES,TENURE_IDS,CP_TENURE_NAMES,CP_TENURE_IDS
from cp_cohort_pilot import eligibility

class CPExistingRanksTests(unittest.TestCase):
    def test_upper_roles_are_pinned_but_not_legacy_writable(self):
        expected={"templar":1581963954723356773,"sovereign":1581964662847836160,"ascendant":1581964748151324762}
        self.assertEqual({r:ROLE_IDS[r] for r in expected},expected)
        self.assertEqual(len(TENURE_NAMES),6)
        self.assertEqual(len(CP_TENURE_NAMES),9)
        self.assertFalse(TENURE_IDS & set(expected.values()))
        self.assertTrue(set(expected.values()) <= CP_TENURE_IDS)

    def test_cp_evidence_recognizes_existing_upper_ranks_and_flags_duplicate(self):
        def member(did,*names):
            return NS(id=did,bot=False,roles=[NS(id=ROLE_IDS[n]) for n in ("member","verified",*names)])
        guild=NS(id=GUILD_ID,chunked=True,members=[
            member(1,"templar"),member(2,"sovereign"),member(3,"ascendant"),member(4,"paladin","templar")])
        self.assertEqual(eligibility(guild),{1:("member","templar"),2:("member","sovereign"),
                                            3:("member","ascendant"),4:("member",None)})
