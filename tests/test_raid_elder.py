import unittest
import sqlite3
import datetime as dt
import json
from cogs.raid_elder_cog import criteria,tally,requested_raids,rubric,evaluation_pages,resume_page,requires_elder_role,rubric_text,scoring_for,initialize_evaluation_db,schedule_retrial,parse_trial_date

class ElderTests(unittest.TestCase):
    def test_count(self):
        self.assertEqual(len(criteria("tob")),43)
        self.assertLess(len(rubric("tob")),6000)
    def test_detection(self):
        self.assertEqual(requested_raids("Raids You Wish to Teach: TOB, CoX"),["tob","cox"])
        self.assertEqual(requested_raids("Raids You Wish to Teach:\nTheatre of Blood"),["tob"])
        self.assertEqual(requested_raids("I enjoy ToB"),[])
        self.assertEqual(requested_raids("Raids You Wish to Teach: HMT / hard mode ToB"),["tob"])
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

    def test_chambers_template(self):
        items=criteria("cox")
        self.assertEqual(len(items),59)
        self.assertEqual(sum(na for _,_,na in items),5)
        self.assertEqual(len(evaluation_pages("cox")),25)
        self.assertEqual([i for _,_,_,indices in evaluation_pages("cox") for i in indices],list(range(59)))
        self.assertLessEqual(len(rubric_text("cox")),4000)
        self.assertLess(len(rubric("cox")),6000)
        self.assertIn("Olm",scoring_for("cox"))
        self.assertNotIn("Verzik",scoring_for("cox"))

    def test_chambers_detection(self):
        for name in ("CoX","CM CoX","CoX CM","CM","CMCoX","Chambers of Xeric","Chambers of Xeric Challenge Mode","CoX / CM"):
            self.assertEqual(requested_raids("Raids You Wish to Teach: "+name),["cox"])
        self.assertEqual(requested_raids("Raids You Wish to Teach: ToB, CM CoX"),["tob","cox"])
        self.assertEqual(requested_raids("Raids You Wish to Teach: HMT"),["tob"])
        self.assertEqual(requested_raids("Raid KC / Experience: 200 CoX"),[])

    def test_chambers_thresholds(self):
        v={str(i):"1" for i in range(59)}
        for i in range(5):
            v[str(i)]="0"
        v["5"]="0.5"
        self.assertEqual(tally("cox",v)[:2],(53.5,59))
        self.assertEqual(tally("cox",v)[3],"Approve")
        v["5"]="0"
        self.assertEqual(tally("cox",v)[3],"Additional Trial")
        v={str(i):"1" for i in range(59)}
        v["0"]=v["3"]="na"
        for i in range(4,10):
            v[str(i)]="0"
        self.assertEqual(tally("cox",v)[:2],(51,57))
        self.assertEqual(tally("cox",v)[3],"Additional Trial")
        v["4"]="na"
        self.assertIsNone(tally("cox",v))

    def test_schedule_retrial(self):
        conn=sqlite3.connect(":memory:")
        initialize_evaluation_db(conn)
        conn.execute("INSERT INTO elder_eval(channel_id,raid,applicant,rubric_id,ratings,decision,report_id,details) VALUES (?,?,?,?,?,?,?,?)",(1,"cox",2,3,'{"0":"1"}',"Additional Trial",4,'{"evaluator":5}'))
        self.assertTrue(schedule_retrial(conn,1,"cox",1,"2026-12-15"))
        self.assertFalse(schedule_retrial(conn,1,"cox",1,"2026-12-16"))
        row=conn.execute("SELECT attempt,ratings,decision,report_id,scheduled_date FROM elder_eval").fetchone()
        self.assertEqual(row,(2,"{}",None,None,"2026-12-15"))
        saved=json.loads(conn.execute("SELECT snapshot FROM elder_eval_archive").fetchone()[0])
        self.assertEqual(saved["report_id"],4)
        self.assertEqual(saved["ratings"],'{"0":"1"}')
        self.assertFalse(schedule_retrial(conn,1,"cox",2,"2026-12-17"))
        conn.close()

    def test_schedule_date(self):
        today=dt.date(2026,11,30)
        self.assertEqual(parse_trial_date("2026-12-01",today),"2026-12-01")
        for bad in ("2026-11-30","2026-11-29","2026-02-30","tomorrow"):
            with self.assertRaises(ValueError):
                parse_trial_date(bad,today)

    def test_shared_raid_format_aliases(self):
        for name in ("ToB", "HMT", "Hard Mode ToB", "ToB HM", "HMT or ToB", "Theatre of Blood Hard Mode", "hmtob"):
            self.assertEqual(requested_raids("Raids You Wish to Teach: "+name),["tob"])
        for name in ("CoX or CM", "CM / CoX", "Challenge Mode CoX"):
            self.assertEqual(requested_raids("Raids You Wish to Teach: "+name),["cox"])
        self.assertEqual(requested_raids("Raids You Wish to Teach: HMT, ToB, CoX, CM"),["tob","cox"])
        self.assertEqual(requested_raids("Raid KC / Experience: 500 HMT"),[])
