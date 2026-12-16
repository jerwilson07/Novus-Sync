import datetime as dt
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cogs import application_cog as app


class ApprovalJournalTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path=Path(temp.name)/"approvals.db"
        self.mock=patch.object(app,"db",lambda:sqlite3.connect(self.path))
        self.mock.start()
        self.addCleanup(self.mock.stop)
        with sqlite3.connect(self.path) as db:
            db.execute("CREATE TABLE bot_stats (key TEXT PRIMARY KEY,value TEXT)")
        app.initialize()

    def authorize(self,reviewer=40,episode=5,required={1,2,3}):
        app.record_approval_intent(10,20,30,reviewer,"rpp",episode,"vecs",
                                   required,{4,5},False)

    def test_bare_intent_is_not_authorization(self):
        with sqlite3.connect(self.path) as db:
            db.execute("INSERT INTO application_approval_journal VALUES (?,?,?,?,?,?,?,?)",
                       (10,20,30,40,"rpp",5,"vecs",dt.datetime.now(dt.timezone.utc).isoformat()))
        self.assertEqual(app.pending_authorized_approvals(),[])
        self.authorize()
        self.assertEqual(len(app.pending_authorized_approvals()),1)

    def test_replay_and_conflicting_reviewer_or_plan(self):
        self.authorize()
        self.authorize()
        self.assertEqual(len(app.pending_authorized_approvals()),1)
        with self.assertRaises(ValueError): self.authorize(reviewer=99)
        with self.assertRaises(ValueError): self.authorize(required={1,2,6})
        with self.assertRaises(ValueError): self.authorize(episode=6)

    def test_roles_must_match_and_authorization_must_be_current(self):
        self.authorize()
        row=app.pending_authorized_approvals()[0]
        required,forbidden,stamp=row[7],row[8],row[10]
        now=dt.datetime.now(dt.timezone.utc)
        self.assertTrue(app.authorized_roles_confirmed(required,forbidden,{1,2,3,9},stamp,now))
        self.assertFalse(app.authorized_roles_confirmed(required,forbidden,{1,2},stamp,now))
        self.assertFalse(app.authorized_roles_confirmed(required,forbidden,{1,2,3,4},stamp,now))
        self.assertFalse(app.authorized_roles_confirmed(required,forbidden,{1,2,3},stamp,now+dt.timedelta(days=2)))

    def test_finalization_queues_welcome_and_graduation_and_clears_journal(self):
        self.authorize()
        app.save_final_approval(10,20,40,"rpp",trial_episode_id=5,applicant_id=30)
        self.assertEqual(app.final_approval(10,20),(40,"rpp"))
        self.assertEqual(app.pending_deliveries(),[(10,20)])
        self.assertEqual(app.pending_authorized_approvals(),[])
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("SELECT episode_id,applicant_id FROM trial_graduation_hub_delivery").fetchall(),[(5,30)])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM application_approval_journal").fetchone()[0],0)
