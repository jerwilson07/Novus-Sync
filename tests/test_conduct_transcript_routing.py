import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from datetime import datetime,timezone,timedelta
from unittest.mock import AsyncMock

import discord
from native_ticket_store import TicketStore
from cogs.member_reviews_cog import (ReviewStore, redundant_conduct_notes, report_transcript_card,
    matches_report_transcript, verified_legacy_transcript_ref, legacy_reference_candidates, legacy_identity_lead, historical_receipt_window)

OWNER=123456789012345678
SUBJECT=223456789012345678
OTHER=323456789012345678
CHANNEL=423456789012345678
RECEIPT=523456789012345678
HASH="a"*64


class ReportRouteTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store=TicketStore(Path(self.tmp.name)/"tickets.db")

    def start(self,kind="report",staff_report=True):
        record,_=self.store.reserve(kind,OWNER,public=True,staff_report=staff_report)
        self.assertTrue(self.store.opened(record.number,CHANNEL))
        return record.number

    def invite(self,n,uid):
        self.assertTrue(self.store.begin_participant(n,CHANNEL,uid,True))
        self.assertTrue(self.store.confirm_participant(n,CHANNEL,uid,True))

    def close(self,n):
        self.assertTrue(self.store.begin_archive(n,CHANNEL))
        self.assertTrue(self.store.confirm_archive(n,CHANNEL,RECEIPT,HASH))
        self.assertEqual(self.store.report_conduct_routes(),[])
        self.assertTrue(self.store.confirm_deleted(n,CHANNEL))

    def test_staff_report_only_links_verified_added_subjects_after_archive(self):
        n=self.start()
        self.invite(n,SUBJECT)
        self.invite(n,OTHER)
        self.assertEqual(self.store.report_conduct_routes(),[])
        self.close(n)
        self.assertEqual(self.store.report_conduct_routes(n),[(n,SUBJECT),(n,OTHER)])
        self.assertNotIn((n,OWNER),self.store.report_conduct_routes())
        self.assertEqual(TicketStore(self.store.path).report_conduct_routes(),[(n,SUBJECT),(n,OTHER)])

    def test_ordinary_report_not_automatically_assigned_and_backfill_requires_invite(self):
        n=self.start(staff_report=False)
        self.invite(n,SUBJECT)
        self.close(n)
        self.assertEqual(self.store.report_conduct_routes(),[])
        with self.assertRaises(ValueError):
            self.store.backfill_report_subject(n,OTHER)
        self.store.backfill_report_subject(n,SUBJECT)
        self.store.backfill_report_subject(n,SUBJECT)
        self.assertEqual(self.store.report_conduct_routes(),[(n,SUBJECT)])

    def test_removing_access_does_not_erase_report_history(self):
        n=self.start()
        self.invite(n,SUBJECT)
        self.assertTrue(self.store.begin_participant(n,CHANNEL,SUBJECT,False))
        self.assertTrue(self.store.confirm_participant(n,CHANNEL,SUBJECT,False))
        self.close(n)
        self.assertEqual(self.store.report_conduct_routes(),[(n,SUBJECT)])

    def test_support_tickets_cannot_be_treated_as_staff_reports(self):
        with self.assertRaises(ValueError):
            self.start(kind="support")
        n=self.start(kind="support",staff_report=False)
        self.invite(n,SUBJECT)
        self.close(n)
        self.assertEqual(self.store.report_conduct_routes(),[])


def note(mid,title,body,**kwargs):
    embed=discord.Embed(title=title,description=body,timestamp=datetime(2026,10,19,tzinfo=timezone.utc))
    attrs=dict(id=mid,author=NS(id=1),embeds=[embed],content="",attachments=[],components=[],stickers=[],pinned=False,reactions=[],reference=None)
    attrs.update(kwargs)
    return NS(**attrs)


class ConductCleanupTests(unittest.TestCase):
    def test_removes_only_status_duplicate_and_does_not_remove_outcome_or_evidence(self):
        warning=note(1,"NOVUS | Warning","**Status**\nWarning")
        duplicate=note(2,"NOVUS | Note","Eyeron E - Status: Warning")
        outcome=note(3,"NOVUS | Note","Chose to leave clan ^")
        evidence=note(4,"NOVUS | Note","Eyeron E - Status: Warning",attachments=[object()])
        transcript=note(5,"NOVUS | Transcript","[Original transcript](https://discord.com/channels/1/2/3)")
        pinned=note(6,"NOVUS | Note","Eyeron E - Status: Warning",pinned=True)
        self.assertEqual(redundant_conduct_notes([warning,duplicate,outcome,evidence,transcript,pinned],"Eyeron E",1),[duplicate])
        self.assertEqual(redundant_conduct_notes([duplicate],"Eyeron E",1),[])

    def test_receipt_card_checks_original_link_and_button(self):
        receipt="https://discord.com/channels/1/2/3"
        url="https://transcript.example/tickets/10"
        card=report_transcript_card(10,receipt)
        msg=NS(author=NS(id=1),content="",attachments=[],embeds=[card],components=[NS(children=[NS(label="View Transcript",url=url)])])
        self.assertTrue(matches_report_transcript(msg,1,card,url))
        self.assertFalse(matches_report_transcript(msg,1,card,"https://wrong.example/tickets/10"))
        self.assertTrue(legacy_reference_candidates({"content":"Eyeron E was involved"},"Eyeron E",SUBJECT))
        self.assertFalse(legacy_reference_candidates({"content":"Not the same name Eyeron Example"},"Eyeron E",SUBJECT))


class HistoricalRefTests(unittest.IsolatedAsyncioTestCase):
    async def test_generic_channel_link_not_verified_as_specific_receipt(self):
        guild=NS(id=OWNER,fetch_channel=AsyncMock())
        archive=NS(id=CHANNEL,fetch_message=AsyncMock(return_value=NS(jump_url=f"https://discord.com/channels/{OWNER}/{CHANNEL}/{RECEIPT}")))
        self.assertIsNone(await verified_legacy_transcript_ref(guild,archive,f"<#{CHANNEL}>"))
        self.assertEqual(await verified_legacy_transcript_ref(guild,archive,f"https://discord.com/channels/{OWNER}/{CHANNEL}/{RECEIPT}"),f"https://discord.com/channels/{OWNER}/{CHANNEL}/{RECEIPT}")

class HistoricalDiscoveryTests(unittest.TestCase):
    def test_legacy_slug_and_html_text_are_leads_not_exact_substring(self):
        self.assertTrue(legacy_identity_lead("report-eyeron-e.html","Eyeron E",SUBJECT))
        self.assertTrue(legacy_identity_lead("<span>Eyeron</span>&nbsp;<b>E</b>","Eyeron E",SUBJECT,html_text=True))
        self.assertTrue(legacy_identity_lead(f'data-user-id="{SUBJECT}"',"Eyeron E",SUBJECT,html_text=True))
        self.assertFalse(legacy_identity_lead("report-eyeron-example.html","Eyeron E",SUBJECT))
        self.assertFalse(legacy_identity_lead(f"123{SUBJECT}456","Eyeron E",SUBJECT))

    def test_report_can_close_or_be_imported_later(self):
        report=datetime(2026,10,19,tzinfo=timezone.utc)
        self.assertTrue(historical_receipt_window(report+timedelta(days=60),[report]))
        self.assertTrue(historical_receipt_window(report-timedelta(days=20),[report]))
        self.assertFalse(historical_receipt_window(report+timedelta(days=121),[report]))
        self.assertTrue(historical_receipt_window(report,[]))
