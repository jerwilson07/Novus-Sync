import unittest
from cogs.raid_elder_cog import criteria,tally,requested_raids,rubric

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
