import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from cp_migration_audit import (
    POLICY_COMMIT, REFRESH_WINDOW_SECONDS, claim_refresh, refresh_id,
    refresh_once, select_report, store_report,
)

NOW=1798250400
BASE="20261221-audit1"

def report(stamp,status="diagnostic_candidate"):
    return {"policy_commit":POLICY_COMMIT,"diagnostic_only":True,
            "started_at":stamp,"roster_revalidated_at":stamp,
            "summary":{"authorized_role_changes":0,"final_placements":0},
            "members":[{"status":status}],"unlinked_members":[]}


class ScopedRefreshTests(unittest.TestCase):
    def setUp(self):
        self.directory=tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root=Path(self.directory.name)
        store_report(self.root,BASE,report(NOW-4*86400))

    def test_latest_complete_report_only_in_selected_scope(self):
        store_report(self.root,refresh_id(BASE,NOW-86400),report(NOW-86400))
        store_report(self.root,refresh_id(BASE,NOW),report(NOW,"provider_paused"))
        store_report(self.root,refresh_id("other-audit",NOW),report(NOW))
        selected=select_report(self.root,BASE,NOW)
        self.assertEqual(selected["roster_revalidated_at"],NOW-86400)
        self.assertEqual(select_report(self.root,"other-audit",NOW)["roster_revalidated_at"],NOW)

    def test_no_complete_refresh_keeps_baseline(self):
        store_report(self.root,refresh_id(BASE,NOW),report(NOW,"provider_unavailable"))
        self.assertEqual(select_report(self.root,BASE,NOW)["roster_revalidated_at"],NOW-4*86400)

    def test_one_claim_per_scope_day_even_after_restart(self):
        self.assertTrue(claim_refresh(self.root,BASE,NOW))
        self.assertFalse(claim_refresh(self.root,BASE,NOW))
        self.assertTrue(claim_refresh(self.root,BASE,NOW+86400))

    def test_due_refresh_and_no_duplicate_on_same_day(self):
        with patch("cp_migration_audit.run",new=AsyncMock()) as run, patch("time.time",return_value=NOW):
            self.assertTrue(asyncio.run(refresh_once(None,self.root,None,None,BASE,NOW)))
            run.assert_awaited_once_with(None,self.root,None,None,refresh_id(BASE,NOW))
            self.assertFalse(asyncio.run(refresh_once(None,self.root,None,None,BASE,NOW)))
            self.assertEqual(run.await_count,1)

    def test_fresh_selection_and_expired_window_do_not_request_provider(self):
        store_report(self.root,refresh_id(BASE,NOW),report(NOW))
        with patch("cp_migration_audit.run",new=AsyncMock()) as run:
            self.assertFalse(asyncio.run(refresh_once(None,self.root,None,None,BASE,NOW)))
            self.assertFalse(asyncio.run(refresh_once(None,self.root,None,None,BASE,NOW+REFRESH_WINDOW_SECONDS)))
            run.assert_not_awaited()

if __name__ == "__main__":
    unittest.main()
