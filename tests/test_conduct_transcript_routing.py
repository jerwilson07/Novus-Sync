import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from datetime import datetime,timezone,timedelta
from unittest.mock import AsyncMock, patch

import discord
from native_ticket_store import TicketStore
from cogs.member_reviews_cog import (ReviewStore, redundant_conduct_notes, report_transcript_card,
    matches_report_transcript, verified_legacy_transcript_ref, legacy_reference_candidates, legacy_identity_lead, historical_receipt_window, recorded_report_link_valid, find_verified_report_links, MemberReviews)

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


class NativeLinkReconciliationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.receipt_url=f"https://discord.com/channels/{OWNER}/{CHANNEL}/{RECEIPT}"
        self.url="https://transcript.example/tickets/10"
        self.card=report_transcript_card(10,self.receipt_url)
        self.link=NS(id=987,author=NS(id=1),content="",attachments=[],embeds=[self.card],
                     components=[NS(children=[NS(label="View Transcript",url=self.url)])])

    def missing(self,code=10008):
        return discord.NotFound(NS(status=404,reason="Not Found"),{"code":code,"message":"Not Found"})

    async def test_valid_marker_missing_message_and_changed_marker_are_distinct(self):
        thread=NS(fetch_message=AsyncMock(return_value=self.link))
        self.assertTrue(await recorded_report_link_valid(thread,987,1,self.card,self.url))
        thread.fetch_message.side_effect=self.missing()
        self.assertFalse(await recorded_report_link_valid(thread,987,1,self.card,self.url))
        thread.fetch_message.side_effect=self.missing(10003)
        with self.assertRaises(discord.NotFound):
            await recorded_report_link_valid(thread,987,1,self.card,self.url)
        thread.fetch_message.side_effect=None
        self.link.components=[]
        with self.assertRaises(ValueError):
            await recorded_report_link_valid(thread,987,1,self.card,self.url)

    async def test_conflicting_or_duplicate_cards_are_not_replaced(self):
        async def history(**kwargs):
            for m in messages:
                yield m
        thread=NS(history=history)
        messages=[self.link]
        self.assertEqual(await find_verified_report_links(thread,1,self.card,self.url),[self.link])
        messages=[self.link,self.link]
        with self.assertRaises(ValueError):
            await find_verified_report_links(thread,1,self.card,self.url)
        messages=[self.link]
        self.link.components=[]
        with self.assertRaises(ValueError):
            await find_verified_report_links(thread,1,self.card,self.url)

    async def test_missing_marker_restores_only_verified_native_route_and_current_marker_stays_archived(self):
        async def history(**kwargs):
            if False:
                yield None
        receipt=NS(author=NS(id=1),jump_url=self.receipt_url,components=self.link.components,id=RECEIPT)
        record=NS(kind="report",state="deleted",transcript_id=RECEIPT,owner_id=OWNER,channel_id=CHANNEL)
        archive=NS(fetch_message=AsyncMock(return_value=receipt))
        tickets=NS(production=True,viewer_origin="https://transcript.example",
                   store=NS(report_conduct_routes=lambda number:[(10,SUBJECT)],get=lambda n:record),
                   viewer_archive=AsyncMock(return_value=b"verified archive"),
                   private_archive_channel=AsyncMock(return_value=archive))
        thread=NS(id=43,name="Private conduct record",archived=True,locked=False,history=history,
                  fetch_message=AsyncMock(return_value=self.link),send=AsyncMock(return_value=self.link),
                  edit=AsyncMock())
        thread.edit.return_value=thread
        guild=NS(me=NS(id=1),fetch_channel=AsyncMock(return_value=thread))
        chat=NS(guild=guild)
        markers={"conduct_report_transcript_v1:10:"+str(SUBJECT):"987"}
        def marker(key,value=None):
            if value is not None:
                markers[key]=str(value)
            return markers.get(key)
        cog=MemberReviews.__new__(MemberReviews)
        cog.bot=NS(get_cog=lambda name:tickets)
        cog.store=NS(legacy_status=marker,member_thread=lambda uid:thread.id)
        manifest=NS(manifest={"kind":"report","owner_id":OWNER,"channel_id":CHANNEL})
        with patch("cogs.member_reviews_cog.safe_archive_rename",new=AsyncMock(return_value=True)), \
             patch("native_ticket_viewer.Transcript",return_value=manifest):
            await cog._sync_report_transcripts(chat,number=10)
            thread.edit.assert_not_awaited()
            thread.send.assert_not_awaited()
            tickets.viewer_archive.assert_not_awaited()
            self.link.id=988
            thread.fetch_message.side_effect=[self.missing(),self.link]
            await cog._sync_report_transcripts(chat,number=10)
            tickets.viewer_archive.assert_awaited_once_with(10)
            thread.edit.assert_awaited_once_with(archived=False,locked=False)
            thread.send.assert_awaited_once()
            self.assertEqual(markers["conduct_report_transcript_v1:10:"+str(SUBJECT)],"988")
