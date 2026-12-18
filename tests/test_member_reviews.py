import tempfile
import unittest
from pathlib import Path
from cogs.member_reviews_cog import ReviewStore, disciplinary, THRESHOLD

class MemberReviewTests(unittest.TestCase):
    def test_warnings_do_not_count_and_strikes_are_persistent(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"reviews.db"
            store=ReviewStore(path)
            self.assertEqual(store.record(1,10,"Warning",20,101)["strike_count"],0)
            for case in (2,3,4):
                row=store.record(case,10,"Strike",20,100+case)
                self.assertEqual(row["strike_count"],case-1)
                self.assertEqual(disciplinary("Strike",row["strike_count"]),case==4)
            store=ReviewStore(path)
            self.assertEqual(store.strikes(10),THRESHOLD)
            self.assertEqual(store.strikes(11),0)
            self.assertEqual(store.record(4,10,"Strike",20,104)["strike_count"],3)
            self.assertEqual(store.record(5,10,"Warning",20,105)["strike_count"],3)
            self.assertFalse(disciplinary("Warning",3))
            self.assertEqual(len(store.pending()),5)
            store.notified(4,999)
            self.assertEqual(len(store.pending()),4)

    def test_commands_only_accept_member(self):
        from cogs.member_reviews_cog import MemberReviews
        for command in (MemberReviews.warn, MemberReviews.strike):
            self.assertEqual([param.name for param in command.parameters], ["member"])
            self.assertTrue(command.parameters[0].required)


class ModalTests(unittest.IsolatedAsyncioTestCase):
    async def test_modal_title_order_and_upload(self):
        import discord
        from unittest.mock import patch
        from types import SimpleNamespace
        from cogs.member_reviews_cog import ReviewModal, modal_title
        member=SimpleNamespace(display_name="Discord name")
        for kind in ("Warning","Strike"):
            with patch("cogs.member_reviews_cog.primary_rsn",return_value="Vecs"):
                modal=ReviewModal(None,member,kind)
            self.assertEqual(modal.title,f"NOVUS | {kind} • Vecs")
            payload=modal.to_dict()
            self.assertEqual([c["label"] for c in payload["components"]],
                             [f"Reason for {kind.lower()}","Incident description","Other members involved","Supporting evidence","Action taken"])
            upload=payload["components"][3]["component"]
            self.assertEqual(upload["type"],19)
            self.assertEqual(upload["max_values"],5)
            self.assertFalse(upload["required"])
        self.assertLessEqual(len(modal_title("Warning","Unlinked / verify manually","😀"*40).encode("utf-16-le"))//2,45)

    async def test_attachment_conversion_and_limit(self):
        from unittest.mock import AsyncMock, Mock
        from types import SimpleNamespace
        from cogs.member_reviews_cog import evidence_files
        file=Mock()
        a=SimpleNamespace(size=10,to_file=AsyncMock(return_value=file))
        self.assertEqual(await evidence_files([a],100),[file])
        with self.assertRaises(ValueError):
            await evidence_files([a],5)
        with self.assertRaises(ValueError):
            await evidence_files([a]*6,100)
        bad=SimpleNamespace(size=10,to_file=AsyncMock(side_effect=OSError("failed")))
        with self.assertRaises(OSError):
            await evidence_files([a,bad],100)
        file.close.assert_called_once()


class ArchivePrivacyTests(unittest.TestCase):
    def test_trial_mod_and_combined_role_permissions(self):
        from types import SimpleNamespace as S
        from cogs.member_reviews_cog import archive_permissions_safe, archive_staff
        from novus_roles import ROLE_IDS
        def member(role, manage=False, view=True, admin=False):
            return S(bot=False,roles=[S(id=ROLE_IDS[role])],
                     perms=S(view_channel=view,manage_threads=manage,administrator=admin,read_message_history=True))
        chat=S(permissions_for=lambda m:m.perms)
        mod=member("moderator",True)
        trial=member("trial moderator")
        self.assertTrue(archive_staff(mod))
        self.assertFalse(archive_staff(trial))
        self.assertTrue(archive_permissions_safe(chat,[mod,trial]))
        trial.perms.manage_threads=True
        self.assertFalse(archive_permissions_safe(chat,[mod,trial]))
        trial.perms.manage_threads=False
        trial.perms.administrator=True
        self.assertFalse(archive_permissions_safe(chat,[mod,trial]))
        trial.perms.administrator=False
        mod.perms.manage_threads=False
        self.assertFalse(archive_permissions_safe(chat,[mod,trial]))


class LegacyMigrationTests(unittest.TestCase):
    def test_migration_repoints_ledger_without_adding_strikes(self):
        with tempfile.TemporaryDirectory() as d:
            store=ReviewStore(Path(d)/"reviews.db")
            store.record(1,10,"Strike",20,101)
            store.migration_start(101,501)
            store.migration_start(101,502)
            self.assertEqual(store.migration(101)["target_id"],501)
            self.assertFalse(store.migration(101)["completed"])
            store.migration_finish(101,501)
            self.assertEqual(store.get(1)["thread_id"],501)
            self.assertEqual(store.strikes(10),1)
            self.assertTrue(store.migration(101)["completed"])
            store.legacy_status("verified_complete",2)
            self.assertEqual(store.legacy_status("verified_complete"),"2")

    def test_preview_preserves_text_and_embed_fields(self):
        from cogs.member_reviews_cog import legacy_preview, legacy_marker
        data={"author":"Staff","author_id":123,"created_at":"original time","content":"Report text",
              "embeds":[{"title":"Review","description":"Incident","fields":[{"name":"Reason","value":"Original reason"}]}]}
        preview=legacy_preview(data)
        for text in ("Staff","123","original time","Report text","Review","Incident","Original reason"):
            self.assertIn(text,preview)
        self.assertNotEqual(legacy_marker(123,1),legacy_marker(123,2))


class ArchiveTitleTests(unittest.TestCase):
    def test_identifiable_private_titles_and_bounded_names(self):
        import discord
        from datetime import datetime, timezone
        from cogs.member_reviews_cog import review_thread_title, legacy_display_title
        case=discord.utils.time_snowflake(datetime(2026,12,16,tzinfo=timezone.utc))
        self.assertEqual(review_thread_title("Strike","Vecs",case),"Vecs | Strike | 2026-12-16")
        self.assertEqual(legacy_display_title("Original member report","2026-12-16"),"Original member report | 2026-12-16")
        long=review_thread_title("Warning","😀"*100,case)
        self.assertLessEqual(len(long.encode("utf-16-le"))//2,100)
        self.assertTrue(long.endswith(" | Warning | 2026-12-16"))


    def test_legacy_extracts_report_date_without_guessing(self):
        from cogs.member_reviews_cog import extract_legacy_date, parse_report_date, legacy_display_title
        record={"created_at":"2026-12-16T12:00:00+00:00",
                "content":"**Date of incident:** 2026-11-23\nReport date: 2026-12-01",
                "embeds":[]}
        self.assertEqual(extract_legacy_date(record,1),"2026-11-23")
        record["content"]="Incident date: 11/12/2026"
        self.assertEqual(extract_legacy_date(record,1),"2026-12-16")
        record["embeds"]=[{"fields":[{"name":"Date of incident","value":"November 25, 2026"}]}]
        self.assertEqual(extract_legacy_date(record,1),"2026-11-25")
        self.assertEqual(parse_report_date("25/11/2026"),"2026-11-25")
        self.assertEqual(parse_report_date("11/25/2026"),"2026-11-25")
        self.assertIsNone(parse_report_date("2026-02-30"))
        self.assertEqual(legacy_display_title("Vecs | Warning","2026-11-25"),"Vecs | Warning | 2026-11-25")


class MigrationEvidenceAuditTests(unittest.IsolatedAsyncioTestCase):
    async def test_byte_verification_ignores_filename_normalization_and_cdn_signature(self):
        import json
        from types import SimpleNamespace as S
        from unittest.mock import AsyncMock
        from cogs.member_reviews_cog import copied_part_matches
        record={"message_id":123,"content":"report","attachments":[{"url":"https://cdn.discordapp.com/attachments/1/2/a.png?ex=old"}]}
        saved={"message_id":123,"content":"report","attachments":[{"url":"https://cdn.discordapp.com/attachments/1/2/a.png?ex=new"}]}
        original=S(filename="my screenshot.png",read=AsyncMock(return_value=b"evidence"))
        copy=S(filename="my_screenshot.png",read=AsyncMock(return_value=b"evidence"))
        metadata=S(filename="original-123.json",read=AsyncMock(return_value=json.dumps(saved).encode()))
        copied=S(attachments=[metadata,copy])
        self.assertTrue(await copied_part_matches(copied,record,[original],True))
        copy.read.return_value=b"modified"
        self.assertFalse(await copied_part_matches(copied,record,[original],True))
        copy.read.return_value=b"evidence"
        saved["content"]="different report"
        metadata.read.return_value=json.dumps(saved).encode()
        self.assertFalse(await copied_part_matches(copied,record,[original],True))


class MemberArchiveConsolidationTests(unittest.TestCase):
    def test_many_cases_share_one_thread(self):
        from cogs.member_reviews_cog import member_archive_title
        with tempfile.TemporaryDirectory() as d:
            store=ReviewStore(Path(d)/"reviews.db")
            store.bind_member_thread(10,100)
            store.record(1,10,"Warning",20,100)
            store.record(2,10,"Strike",20,100)
            store.record(3,10,"Strike",20,101)
            store.consolidate(101,100,10)
            self.assertEqual(store.member_thread(10),100)
            self.assertEqual(store.get(3)["thread_id"],100)
            self.assertEqual(store.strikes(10),2)
            with self.assertRaises(ValueError):
                store.bind_member_thread(10,999)
            self.assertEqual(member_archive_title("Vecs"),"Vecs | Conduct Record")

    def test_historical_subject_matching(self):
        from cogs.member_reviews_cog import legacy_subject_id
        member=123456789012345678
        other=223456789012345678
        names={"vecs":{member},"other":{other}}
        self.assertEqual(legacy_subject_id({"content":"Subject: <@123456789012345678>","embeds":[]},"Warning",names,{member,other}),member)
        self.assertEqual(legacy_subject_id({"content":"","embeds":[]},"Vecs | Warning",names,{member,other}),member)
        self.assertIsNone(legacy_subject_id({"content":"Subject: <@123456789012345678> <@223456789012345678>","embeds":[]},"Warning",names,{member,other}))
        self.assertIsNone(legacy_subject_id({"content":"Other members involved: Vecs","embeds":[]},"Unknown",names,{member,other}))


class ConductVisualTests(unittest.TestCase):
    def test_case_layout_preserves_text_and_omits_empty_fields(self):
        from cogs.member_reviews_cog import formatted_case
        e=formatted_case("Strike","<@123>","Hokage",
            [("Reason for strike","RWT"),("Incident description","Original details"),
             ("Other members involved",""),("Action taken","Original action")],1,None,1)
        self.assertEqual(e.title,"NOVUS | Strike")
        self.assertIn("**Strike 1/3**",e.description)
        self.assertIn("**Reason**\nRWT\n\n**Incident Description**",e.description)
        self.assertIn("Original action",e.description)
        self.assertIn("1 attachment",e.description)
        self.assertNotIn("Other Members",e.description)
        self.assertEqual(e.footer.text,"Submitted by Hokage")
        self.assertIsNone(e.author.name)

    def test_legacy_form_labels(self):
        from cogs.member_reviews_cog import legacy_subject_id
        member=123456789012345678
        data={"content":"**Subject of the Report:**\n• RSN(s) involved: Vecs\n• Discord ID's and usernames: <@123456789012345678>\n\n**Reason for Report:**\nSome text","embeds":[]}
        self.assertEqual(legacy_subject_id(data,"Report",{"vecs":{member}},{member}),member)

    def test_alert_is_anonymous(self):
        from cogs.member_reviews_cog import conduct_alert
        e=conduct_alert()
        self.assertEqual(e.title,"NOVUS | Conduct Record Updated")
        self.assertIsNone(e.footer.text)
        self.assertEqual(conduct_alert(marker="Ref test").footer.text,"Ref test")
        self.assertIsNone(e.author.name)

    def test_historical_card_retains_source_text(self):
        from cogs.member_reviews_cog import historical_card
        e=historical_card({"author":"Original Staff","created_at":"2026-09-21T21:46:56+00:00","content":"**Reason:** Original text","embeds":[]},True,1)
        self.assertIn("Original text",e.description)
        self.assertIn("1 attachment",e.description)
        self.assertEqual(e.footer.text,"Submitted by Original Staff")


class FinalConductCleanupTests(unittest.TestCase):
    def test_clean_titles(self):
        from cogs.member_reviews_cog import member_archive_title
        self.assertEqual(member_archive_title("MyLife4 IRON - imthatguy0793 - Status: Warning | Conduct Record"),"MyLife4 IRON | Conduct Record")
        self.assertEqual(member_archive_title("Instruction - Status: Under Observation"),"Instruction | Conduct Record")
        self.assertEqual(member_archive_title("A TrueAutist - Status: Banned"),"A TrueAutist | Conduct Record")

    def test_historical_sections_and_status(self):
        from cogs.member_reviews_cog import historical_report_embed
        r={"author":"Staff","created_at":"2026-11-12T18:32:00+00:00","embeds":[],
           "content":"Subject of the Report:\n• RSN(s) involved: Vecs\n• Discord ID's and usernames: 123456789012345678\n\nReason for Report:\nOriginal reason.\n\nDetailed Description:\nOriginal details.\n\nAction taken:\n1 strike"}
        e=historical_report_embed(r,"Vecs - Status: 1 Strike","<@123>",1)
        self.assertEqual(e.title,"NOVUS | Strike")
        self.assertIn("**Reason**\nOriginal reason.",e.description)
        self.assertIn("**Incident Description**\nOriginal details.",e.description)
        self.assertIn("**Action Taken**\n1 strike",e.description)
        self.assertIn("1 attachment",e.description)
        self.assertNotIn("123456789012345678",e.description)

    def test_metadata_durable_and_non_overwriting(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"reviews.db"
            store=ReviewStore(path)
            store.preserve_metadata(1,"original-1.json",b'{"message_id":1}')
            self.assertEqual(bytes(ReviewStore(path).saved_metadata(1)[0]["payload"]),b'{"message_id":1}')
            with self.assertRaises(ValueError):
                store.preserve_metadata(1,"original-1.json",b'different')


class OrderedConductTests(unittest.IsolatedAsyncioTestCase):
    async def test_transcripts_reports_notes_then_verified_evidence(self):
        import discord
        from types import SimpleNamespace as S
        from unittest.mock import AsyncMock, patch
        from cogs.member_reviews_cog import build_conduct_plan, TRANSCRIPT_CHANNEL
        guild=S(id=123, me=S(id=10),get_channel_or_thread=lambda cid:None,
                get_member=lambda uid:S(id=uid))
        thread=S(id=99,guild=guild,name="Vecs | Conduct Record")
        mention=f"<#{TRANSCRIPT_CHANNEL}>"
        report=discord.Embed(title="NOVUS | Historical Report",description=
            "**Reason**\n• "+mention+"\nActual reason\n\n**Incident Description**\n"
            "Please provide a clear and explanation of the incident(s), including:\nActual details\n\n"
            "**Historical Status**\nUnder Observation")
        note=discord.Embed(title="NOVUS | Historical Note",description="See "+mention+" for original warning")
        screenshot=S(id=101,filename="screen.png",read=AsyncMock(return_value=b"image"))
        placeholder=discord.Embed(title="NOVUS | Historical Note",description="Supporting material.\n\n**Supporting Evidence**\n1 attachment")
        def msg(i,embed,attachments=()):
            return S(id=i,author=guild.me,embeds=[embed],content="",attachments=list(attachments),
                     stickers=[],components=[],reference=None,pinned=False,reactions=[])
        with tempfile.TemporaryDirectory() as d, patch("cogs.member_reviews_cog.legacy_record",side_effect=lambda m:{"message_id":m.id}):
            store=ReviewStore(Path(d)/"reviews.db")
            plan=await build_conduct_plan(store,thread,[msg(1,report,[screenshot]),msg(2,placeholder,[screenshot]),msg(3,note)])
            self.assertEqual([p["embed"]["title"] if p["embed"] else "files" for p in plan["parts"]],
                             ["NOVUS | Transcript","NOVUS | Conduct Report","files","files"])
            self.assertIn("Actual reason",plan["parts"][1]["embed"]["description"])
            self.assertIn("Actual details",plan["parts"][1]["embed"]["description"])
            self.assertIn("**Status**",plan["parts"][1]["embed"]["description"])
            self.assertNotIn("Please provide",plan["parts"][1]["embed"]["description"])
            self.assertNotIn(mention,plan["parts"][1]["embed"]["description"])
            self.assertEqual(len(store.saved_metadata(1)),1)
            self.assertEqual(plan["sources"],[1,2,3])

    async def test_transcript_resolution_rejects_unrelated_channels(self):
        from types import SimpleNamespace as S
        from cogs.member_reviews_cog import transcript_references, TRANSCRIPT_CHANNEL
        ticket=111111111111111111
        other=222222222222222222
        guild=S(id=333333333333333333,
                get_channel_or_thread=lambda cid:S(parent_id=TRANSCRIPT_CHANNEL if cid==ticket else 567))
        link=f"https://discord.com/channels/{guild.id}/{ticket}/444444444444444444"
        self.assertEqual(await transcript_references(guild,f"{link} <#{other}>"),[link])

    async def test_copy_requires_matching_attachment_bytes(self):
        from types import SimpleNamespace as S
        from unittest.mock import AsyncMock
        from cogs.member_reviews_cog import verify_layout_part,layout_attachment_digest
        part={"embed":None,"files":[{"size":3,"digest":layout_attachment_digest(b"abc")}]}
        attachment=S(size=3,read=AsyncMock(return_value=b"abc"))
        message=S(author=S(id=7),embeds=[],attachments=[attachment])
        await verify_layout_part(message,part,7)
        attachment.read.return_value=b"bad"
        with self.assertRaises(ValueError):
            await verify_layout_part(message,part,7)

    def test_evidence_retry_marker_commits_with_ledger(self):
        with tempfile.TemporaryDirectory() as d:
            store=ReviewStore(Path(d)/"reviews.db")
            store.record(1,10,"Strike",20,100,200,split_evidence=True)
            self.assertEqual(store.legacy_status("conduct_split_pending:1"),"200")
            self.assertEqual(store.strikes(10),1)


class RetiredLegacySourceAuditTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_original_forum_is_not_a_fresh_pass_or_write(self):
        import discord
        from types import SimpleNamespace as S
        from unittest.mock import AsyncMock, Mock
        from cogs.member_reviews_cog import audit_legacy_cutover, MEMBER_REVIEWS_ID
        store=Mock()
        store.legacy_status.side_effect=lambda key: {
            "verified_complete":"8","member_consolidation_v2":"7:0"
        }.get(key)
        error=discord.NotFound(S(status=404,reason="Not Found"),{"code":10003,"message":"Unknown Channel"})
        guild=S(fetch_channel=AsyncMock(side_effect=error),active_threads=AsyncMock())
        with self.assertLogs("WOMBot",level="INFO") as captured:
            await audit_legacy_cutover(store,S(guild=guild))
        self.assertIn("original forum no longer exists",captured.output[0])
        self.assertIn("not a new verification",captured.output[0])
        guild.fetch_channel.assert_awaited_once_with(MEMBER_REVIEWS_ID)
        guild.active_threads.assert_not_awaited()
        self.assertEqual([call.args for call in store.legacy_status.call_args_list],
                         [("verified_complete",),("member_consolidation_v2",)])
        store.completed_migrations.assert_not_called()

    async def test_incomplete_migration_and_unexpected_api_errors_fail_closed(self):
        import discord
        from types import SimpleNamespace as S
        from unittest.mock import AsyncMock, Mock
        from cogs.member_reviews_cog import audit_legacy_cutover
        store=Mock()
        store.legacy_status.side_effect=lambda key: None
        guild=S(fetch_channel=AsyncMock(),active_threads=AsyncMock())
        await audit_legacy_cutover(store,S(guild=guild))
        guild.fetch_channel.assert_not_awaited()
        store.legacy_status.side_effect=lambda key: "1"
        for error in (
            discord.Forbidden(S(status=403,reason="Forbidden"),{"code":50001,"message":"Missing Access"}),
            discord.NotFound(S(status=404,reason="Not Found"),{"code":10008,"message":"Unknown Message"}),
        ):
            guild.fetch_channel.side_effect=error
            with self.assertRaises(type(error)):
                await audit_legacy_cutover(store,S(guild=guild))
        guild.fetch_channel.side_effect=None
        guild.fetch_channel.return_value=S(id=1)
        with self.assertRaisesRegex(ValueError,"not a forum"):
            await audit_legacy_cutover(store,S(guild=guild))
        guild.active_threads.assert_not_awaited()
