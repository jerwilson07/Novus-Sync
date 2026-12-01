import unittest
from cogs.raid_elder_cog import criteria,tally,requested_raids,rubric,evaluation_pages,resume_page,requires_elder_role

class ElderTests(unittest.TestCase):
    def test_count(self):
        self.assertEqual(len(criteria("tob")),43)
        self.assertLess(len(rubric("tob")),6000)
    def test_detection(self):
        self.assertEqual(requested_raids("Raids You Wish to Teach: TOB, CoX"),["tob"])
        self.assertEqual(requested_raids("Raids You Wish to Teach:\nTheatre of Blood"),["tob"])
        self.assertEqual(requested_raids("I enjoy ToB"),[])
        self.assertEqual(requested_raids("Raids You Wish to Teach: HMT / hard mode ToB"),[])
        self.assertEqual(requested_raids("Raids You Wish to Teach: not ToB"),[])
    def test_tally(self):
        v={str(i):"1" for i in range(43)}
        self.assertEqual(tally("tob",v),(43,43,100,"Approve"))
        v["0"]="na"
        v["1"]="na"
        self.assertIsNone(tally("tob",v))
        v["1"]="0.5"
        self.assertEqual(tally("tob",v)[:2],(41.5,42))
        v.pop("2")
        self.assertIsNone(tally("tob",v))
    def test_threshold(self):
        v={str(i):"1" for i in range(43)}
        for i in range(4):
            v[str(i)]="0"
        self.assertEqual(tally("tob",v)[3],"Approve")
        v["4"]="0"
        self.assertEqual(tally("tob",v)[3],"Additional Trial")
        for i in range(9):
            v[str(i)]="0"
        self.assertEqual(tally("tob",v)[3],"Do Not Approve")

    def test_encounter_pages(self):
        pages=evaluation_pages("tob")
        self.assertEqual([i for _,_,_,indices in pages for i in indices],list(range(43)))
        self.assertLessEqual(len(pages),25)
        for section,_,_,indices in pages:
            self.assertLessEqual(len(indices),3)
            self.assertTrue(all(criteria("tob")[i][0]==section for i in indices))
        self.assertEqual(resume_page("tob",{}),0)
        self.assertEqual(resume_page("tob",{str(i):"1" for i in range(6)}),2)

    def test_role_grant_guard(self):
        self.assertTrue(requires_elder_role({"decision":"Approve","details":{"test":False}}))
        self.assertFalse(requires_elder_role({"decision":"Approve","details":{"test":True}}))
        self.assertFalse(requires_elder_role({"decision":"Approve","details":{}}))
        for decision in ("Additional Trial","Do Not Approve",None):
            self.assertFalse(requires_elder_role({"decision":decision,"details":{"test":False}}))
