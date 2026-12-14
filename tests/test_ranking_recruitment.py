import sqlite3
import unittest
from datetime import datetime,timezone
from ranking_recruitment import explicit_referrer,record_candidate

class RecruitmentCandidateTests(unittest.TestCase):
    def test_explicit_identity_only(self):
        did=123456789012345678
        for value in (str(did),f"<@{did}>",f"<@!{did}>"):
            self.assertEqual(explicit_referrer(value),did)
        for value in ("Vecs","Discord","Reddit",f"Friend {did}",f"<@{did}> <@{did}>"):
            self.assertIsNone(explicit_referrer(value))

    def test_durable_approval_and_duplicate_identity_protection(self):
        conn=sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.execute("CREATE TABLE application_final_approvals(channel_id INTEGER,message_id INTEGER,reviewer_id INTEGER,approved_at TEXT)")
        conn.execute("CREATE TABLE application_form_submissions(channel_id INTEGER,report_id INTEGER,applicant_id INTEGER,response_id INTEGER)")
        at=datetime.now(timezone.utc).isoformat()
        conn.execute("INSERT INTO application_final_approvals VALUES (1,2,99,?)",(at,))
        conn.execute("INSERT INTO application_form_submissions VALUES (1,2,10,3)")
        args=dict(applicant_id=10,recruiter_id=20,channel_id=1,report_id=2,response_id=3,reviewer_id=99,
                  approved_at=at,applicant_wom_id=100,recruiter_wom_id=200)
        self.assertEqual(record_candidate(conn,**args),"recorded")
        self.assertEqual(record_candidate(conn,**args),"unchanged")
        self.assertEqual(record_candidate(conn,**dict(args,recruiter_id=30,recruiter_wom_id=300)),"conflict")
        for invalid in (dict(args,recruiter_id=10),dict(args,response_id=4),dict(args,reviewer_id=98),dict(args,recruiter_wom_id=100)):
            with self.assertRaises(ValueError):
                record_candidate(conn,**invalid)
