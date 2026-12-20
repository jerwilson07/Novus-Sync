import tempfile
import unittest
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

from native_ticket_policy import (
    GENERAL_OPTIONS, TYPES, RAIDS, PANEL_TEXT, STAFF_FIELDS, GUILD_ID,
    APPLICATION_CATEGORY_ID, DIARY_CATEGORY, STAFF_IDS, RAID_ELDER,
    parse_topic, ticket_topic, channel_name, reviewer_roles, validate_answers,
    panel_options, panel_channel, intro_color, CYAN, RED, SUPPORT_CHANNEL, ACADEMY_CHANNEL,
    primary_ticket_name, public_panel_authorized, opening_ping_roles, ROLE_IDS, PING_STAFF, JOIN_CHANNEL,
)
from native_ticket_store import TicketStore

OWNER = 123456789012345678
CHANNEL = 223456789012345678
TRANSCRIPT = 323456789012345678

class PolicyTests(unittest.TestCase):
    def test_ticket_invitation_authorization(self):
        from cogs.native_ticket_cog import participant_actor_allowed, ticket_access_note
        for kind in ("support","suggestions","feedback",*RAIDS):
            self.assertTrue(participant_actor_allowed(kind,staff=False,owner=True,public=True,add=True))
            self.assertFalse(participant_actor_allowed(kind,staff=False,owner=True,public=True,add=False))
            self.assertFalse(participant_actor_allowed(kind,staff=False,owner=False,public=True,add=True))
            self.assertFalse(participant_actor_allowed(kind,staff=False,owner=True,public=False,add=True))
            self.assertTrue(participant_actor_allowed(kind,staff=True,owner=False,public=True,add=False))
            self.assertNotIn("Only staff can remove",ticket_access_note(kind))
            self.assertIn("previous messages",ticket_access_note(kind))
        for kind in ("report","application","staff","raid-elder","pvm-diary","winnings"):
            self.assertFalse(participant_actor_allowed(kind,staff=False,owner=True,public=True,add=True))
        self.assertTrue(participant_actor_allowed("report",staff=True,owner=False,public=True,add=True))
        self.assertFalse(participant_actor_allowed("application",staff=True,owner=False,public=True,add=True))
        self.assertNotIn("Only staff can remove",PANEL_TEXT["general"][1])

    def test_concise_ticket_intros_preserve_type_specific_content(self):
        from cogs.native_ticket_cog import intro_embed
        for kind,spec in TYPES.items():
            with self.subTest(kind=kind):
                answers=tuple("Example answer" for _ in spec.fields)
                embed=intro_embed(kind,answers)
                self.assertTrue(embed.title.startswith("NOVUS | "))
                self.assertNotIn("What happens next",embed.description)
                self.assertIn(spec.intro,embed.description)
                self.assertFalse(embed.description.endswith("\n"))
                self.assertEqual(embed.colour.value,intro_color(kind))
                self.assertEqual("**Add Member**" in embed.description,
                                 kind in ("support","suggestions","feedback",*RAIDS))
                for label,_ in spec.fields:
                    self.assertIn(label,[f.name for f in embed.fields])
        report=intro_embed("report")
        self.assertIn("screenshots, clips or evidence",report.description)
        self.assertIn("Staff may invite relevant participants",report.description)
        self.assertNotIn("**Add Member**",report.description)
        self.assertIn("trial teaching runs",intro_embed("raid-elder").description)

    def test_existing_report_refresh_is_exact_and_preserves_fields(self):
        from types import SimpleNamespace as NS
        from cogs.native_ticket_cog import intro_embed, updated_ticket_intro
        embed=intro_embed("report")
        embed.description=("Please describe the issue, including any members involved and relevant evidence.\n\n"
            "**What happens next**\nProvide relevant details, screenshots or clips here. "
            "Keep discussion constructive and allow reviewers time to respond.\n\n"
            "Staff can invite relevant participants if needed. Ask staff before involving others.")
        embed.add_field(name="Existing field",value="Preserve")
        controls=[NS(custom_id="novus:ticket:v1:"+key) for key in ("add","remove","archive")]
        msg=NS(author=NS(id=42),webhook_id=None,embeds=[embed],components=[NS(children=controls)])
        revised=updated_ticket_intro(msg,"report",42,public=True)
        self.assertEqual(revised.description,intro_embed("report").description)
        self.assertEqual(revised.to_dict().get("fields"),embed.to_dict().get("fields"))
        self.assertEqual(revised.colour,embed.colour)
        self.assertIsNone(updated_ticket_intro(msg,"report",99,public=True))
        msg.embeds=[revised]
        self.assertIsNone(updated_ticket_intro(msg,"report",42,public=True))
        msg.embeds=[embed]
        msg.components=[]
        self.assertIsNone(updated_ticket_intro(msg,"report",42,public=True))

    def test_options_and_branding(self):
        self.assertEqual(GENERAL_OPTIONS, ("report","support","suggestions","feedback","staff"))
        self.assertNotIn("donation", TYPES)
        self.assertEqual(TYPES["staff"].emoji, "⚕️")
        self.assertEqual(TYPES["winnings"].emoji, "<:pb1:1572259759548272752>")
        self.assertEqual(len(RAIDS), 6)
        self.assertEqual(len(PANEL_TEXT), 5)
        self.assertEqual(TYPES["pvm-diary"].bot, "Novus Apex")

    def test_dropdown_routes_and_colors(self):
        self.assertEqual(panel_options("general"),GENERAL_OPTIONS)
        self.assertEqual(panel_options("academy"),tuple(RAIDS))
        self.assertEqual(panel_options("academy"),("tfa","cox","cmcox","tob","hmt","toa"))
        self.assertEqual(panel_channel("general"),SUPPORT_CHANNEL)
        self.assertEqual(panel_channel("academy"),ACADEMY_CHANNEL)
        self.assertEqual(RED,0xFF626A)
        self.assertEqual(CYAN,0x00A8E1)
        self.assertEqual(intro_color("report"),RED)
        self.assertEqual(intro_color("raid-elder"),RED)
        self.assertEqual(intro_color("support"),CYAN)
        self.assertEqual(intro_color("application"),0xD2AA7A)
        self.assertNotIn("volunteers",PANEL_TEXT["academy"][1])

    def test_readable_ticket_topics_preserve_identity_and_legacy_compatibility(self):
        from native_ticket_policy import native_ticket_marker, native_topic_identity, TOPIC_LABELS
        self.assertEqual(set(TOPIC_LABELS),set(TYPES))
        self.assertEqual(len(set(TOPIC_LABELS.values())),len(TYPES))
        for kind,spec in TYPES.items():
            with self.subTest(kind=kind):
                topic=ticket_topic(kind,OWNER)
                old=ticket_topic(kind,OWNER,readable=False)
                self.assertEqual(parse_topic(topic,GUILD_ID,spec.category),(kind,OWNER))
                self.assertEqual(parse_topic(old,GUILD_ID,spec.category),(kind,OWNER))
                self.assertTrue(native_ticket_marker(topic))
                self.assertIsNone(native_topic_identity(topic+" extra"))
                self.assertIsNone(parse_topic(topic,0,spec.category))
        self.assertEqual(ticket_topic("report",OWNER),f"Novus Ticket | Report an Issue | Owner: <@{OWNER}>")
        self.assertTrue(native_ticket_marker("Novus Ticket | malformed"))
        self.assertIsNone(native_topic_identity("Novus Ticket | malformed"))
        self.assertEqual(ticket_topic("pvm-diary",OWNER),f"Novus Ticket | PvM Diary Application | Owner: <@{OWNER}>")

    def test_identity_requires_category_and_guild(self):
        topic = ticket_topic("application", OWNER)
        self.assertEqual(parse_topic(topic,GUILD_ID,APPLICATION_CATEGORY_ID),("application",OWNER))
        self.assertIsNone(parse_topic(topic,GUILD_ID,DIARY_CATEGORY))
        self.assertIsNone(parse_topic(topic,1,APPLICATION_CATEGORY_ID))
        self.assertIsNone(parse_topic("Ticket #1 - Type: application",GUILD_ID,APPLICATION_CATEGORY_ID))
        with self.assertRaises(ValueError):
            ticket_topic("donation",OWNER)

    def test_reviewer_roles(self):
        self.assertEqual(reviewer_roles("report"),STAFF_IDS)
        self.assertEqual(reviewer_roles("tob"),STAFF_IDS | {RAID_ELDER})
        self.assertEqual(reviewer_roles("raid-elder"),STAFF_IDS | {RAID_ELDER})
        self.assertIn(RAID_ELDER,TYPES["raid-elder"].ping_roles)
        self.assertNotIn(RAID_ELDER,reviewer_roles("application"))
        self.assertNotIn(RAID_ELDER,reviewer_roles("pvm-diary"))
        self.assertFalse(reviewer_roles("unknown"))

    def test_public_authorization_exact_binding_and_role_policy(self):
        bindings={"application":(JOIN_CHANNEL,TRANSCRIPT),"pvm-diary":(SUPPORT_CHANNEL,TRANSCRIPT+1)}
        def allowed(kind="application",guild=GUILD_ID,channel=JOIN_CHANNEL,message=TRANSCRIPT,**options):
            flags={"enabled":True,"bot":False,"can_view":True,"role_ids":set()}
            flags.update(options)
            return public_panel_authorized(kind,guild,channel,message,bindings,**flags)
        self.assertTrue(allowed())
        self.assertFalse(allowed(enabled=False))
        self.assertFalse(allowed(bot=True))
        self.assertFalse(allowed(can_view=False))
        self.assertFalse(allowed(guild=1))
        self.assertFalse(allowed(channel=CHANNEL))
        self.assertFalse(allowed(message=TRANSCRIPT+1))
        self.assertFalse(allowed("pvm-diary",channel=SUPPORT_CHANNEL,message=TRANSCRIPT+1))
        self.assertTrue(allowed("pvm-diary",channel=SUPPORT_CHANNEL,message=TRANSCRIPT+1,role_ids={ROLE_IDS["member"]}))
        self.assertFalse(allowed("pvm-diary",channel=SUPPORT_CHANNEL,message=TRANSCRIPT+1,role_ids={ROLE_IDS["member"],ROLE_IDS["clan friend"]}))

    def test_consolidated_support_panels_and_member_only_actions(self):
        from native_ticket_policy import SUPPORT_PANEL_ORDER, LEGACY_ACADEMY_CHANNEL
        self.assertEqual(SUPPORT_PANEL_ORDER,("general","academy","raid-elder","pvm-diary"))
        self.assertTrue(all(panel_channel(p)==SUPPORT_CHANNEL for p in SUPPORT_PANEL_ORDER))
        bindings={p:(SUPPORT_CHANNEL,TRANSCRIPT+i) for i,p in enumerate(SUPPORT_PANEL_ORDER)}
        for kind in (*RAIDS,"raid-elder","pvm-diary"):
            panel="academy" if kind in RAIDS else kind
            channel,message=bindings[panel]
            def allowed(roles,channel_id=channel):
                return public_panel_authorized(kind,GUILD_ID,channel_id,message,bindings,enabled=True,bot=False,can_view=True,role_ids=roles)
            for roles in (set(),{ROLE_IDS["verified"]},{ROLE_IDS["trial member"]},{ROLE_IDS["clan friend"]},{ROLE_IDS["member"],ROLE_IDS["clan friend"]}):
                self.assertFalse(allowed(roles))
            self.assertTrue(allowed({ROLE_IDS["member"]}))
            self.assertFalse(allowed({ROLE_IDS["member"]},LEGACY_ACADEMY_CHANNEL))
        self.assertTrue(public_panel_authorized("support",GUILD_ID,SUPPORT_CHANNEL,bindings["general"][1],bindings,enabled=True,bot=False,can_view=True,role_ids=set()))

    def test_opening_ping_roles(self):
        self.assertFalse(opening_ping_roles("report",public=False))
        self.assertFalse(opening_ping_roles("application",public=True))
        self.assertFalse(opening_ping_roles("pvm-diary",public=True))
        self.assertEqual(opening_ping_roles("tfa",public=True),{RAID_ELDER})
        self.assertEqual(opening_ping_roles("raid-elder",public=True),PING_STAFF|{RAID_ELDER})
        self.assertEqual(opening_ping_roles("support",public=True),PING_STAFF)

    def test_form_validation(self):
        self.assertEqual(len(STAFF_FIELDS),5)
        self.assertEqual(validate_answers("staff",[" a ","b","c","d",""]),("a","b","c","d",""))
        with self.assertRaises(ValueError):
            validate_answers("staff",["","b","c","d",""])
        with self.assertRaises(ValueError):
            validate_answers("staff",["a","b","c","d","x"*4001])

    def test_primary_ticket_name(self):
        self.assertEqual(primary_ticket_name("Vecs","Alt | Other","discorduser"),"Vecs")
        self.assertEqual(primary_ticket_name(None,"Vecs | Other","discorduser"),"Vecs")
        self.assertEqual(primary_ticket_name(None,"Vecs (alias) / Other","discorduser"),"Vecs")
        self.assertEqual(primary_ticket_name(None,None,"discorduser"),"discorduser")
        self.assertEqual(channel_name(3,primary_ticket_name("Vecs","Vecs | Other","discorduser"),"support"),"3-vecs-support")

    def test_channel_name(self):
        name=channel_name(5,"A Name!"*100,"support")
        self.assertLessEqual(len(name),100)
        self.assertTrue(name.startswith("5-a-name"))
        self.assertTrue(name.endswith("-support"))

class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/"test.db"
        self.store=TicketStore(self.path)

    def test_retained_archive_is_verified_immutable_and_persistent(self):
        import hashlib
        data=b"original archive bytes"
        record,_=self.store.reserve_winnings(123,OWNER)
        self.assertTrue(self.store.opened(record.number,CHANNEL))
        self.assertTrue(self.store.begin_archive(record.number,CHANNEL))
        self.assertTrue(self.store.confirm_archive(record.number,CHANNEL,TRANSCRIPT,hashlib.sha256(data).hexdigest()))
        with self.assertRaises(ValueError):
            self.store.retain_archive(record.number,TRANSCRIPT,data)
        self.assertTrue(self.store.confirm_deleted(record.number,CHANNEL))
        with self.assertRaises(ValueError):
            self.store.retain_archive(record.number,TRANSCRIPT+1,data)
        with self.assertRaises(ValueError):
            self.store.retain_archive(record.number,TRANSCRIPT,b"wrong")
        self.store.retain_archive(record.number,TRANSCRIPT,data)
        self.store.retain_archive(record.number,TRANSCRIPT,data)
        self.assertEqual(TicketStore(self.path).retained_archive(record.number),data)
        with self.store.transaction() as db:
            db.execute("UPDATE native_ticket_archive_blob_v1 SET archive=? WHERE number=?",(b"tampered",record.number))
        self.assertIsNone(self.store.retained_archive(record.number))
    
    def test_pilot_panel_bindings_are_channel_scoped_and_persistent(self):
        self.store.save_pilot_panel(CHANNEL,"application",TRANSCRIPT)
        self.store.save_pilot_panel(CHANNEL,"pvm-diary",TRANSCRIPT+1)
        reopened=TicketStore(self.path)
        self.assertEqual(reopened.pilot_panels(CHANNEL),{"application":TRANSCRIPT,"pvm-diary":TRANSCRIPT+1})
        self.assertEqual(reopened.pilot_panels(CHANNEL+1),{})

    def test_public_bindings_are_separate_and_canonical(self):
        self.store.save_pilot_panel(CHANNEL,"application",TRANSCRIPT)
        self.store.save_public_panel("application",JOIN_CHANNEL,TRANSCRIPT+1)
        with self.assertRaises(ValueError):
            self.store.save_public_panel("general",JOIN_CHANNEL,TRANSCRIPT+2)
        recovered=TicketStore(self.path)
        self.assertEqual(recovered.public_panels(),{"application":(JOIN_CHANNEL,TRANSCRIPT+1)})
        self.assertEqual(recovered.pilot_panels(CHANNEL),{"application":TRANSCRIPT})

    def test_public_provenance_is_immutable_and_preserved_on_reopen(self):
        pilot,_=self.store.reserve("support",OWNER)
        again,created=self.store.reserve("support",OWNER,public=True)
        self.assertFalse(created)
        self.assertEqual(again,pilot)
        self.assertFalse(self.store.is_public_ticket(pilot.number))
        live,_=self.store.reserve("report",OWNER,public=True)
        self.store.opened(live.number,CHANNEL)
        self.store.begin_archive(live.number,CHANNEL)
        self.store.confirm_archive(live.number,CHANNEL,TRANSCRIPT,"a"*64)
        self.store.confirm_deleted(live.number,CHANNEL)
        recovered=TicketStore(self.path)
        self.assertTrue(recovered.is_public_ticket(live.number))
        reopened,created=recovered.reserve_reopen(live.number,TRANSCRIPT)
        self.assertTrue(created)
        self.assertTrue(recovered.is_public_ticket(reopened.number))
        self.assertFalse(recovered.is_public_ticket(pilot.number))

    def test_duplicate_reservation_across_restart(self):
        row,created=self.store.reserve("support",OWNER)
        self.assertTrue(created)
        other,created=TicketStore(self.path).reserve("support",OWNER)
        self.assertFalse(created)
        self.assertEqual(row,other)
        self.assertTrue(self.store.reserve("report",OWNER)[1])

    def test_channel_lookup_after_restart(self):
        row,_=self.store.reserve("support",OWNER)
        self.assertIsNone(self.store.by_channel(CHANNEL))
        self.assertTrue(self.store.opened(row.number,CHANNEL))
        self.assertEqual(TicketStore(self.path).by_channel(CHANNEL),self.store.get(row.number))

    def test_concurrent_reservations(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            results=list(pool.map(lambda _:self.store.reserve("report",OWNER),range(8)))
        self.assertEqual(sum(created for _,created in results),1)
        self.assertEqual(len({row.number for row,_ in results}),1)

    def test_transcript_required_before_deletion(self):
        row,_=self.store.reserve("support",OWNER)
        n=row.number
        self.assertFalse(self.store.deletion_allowed(n,CHANNEL))
        self.assertTrue(self.store.opened(n,CHANNEL))
        self.assertFalse(self.store.confirm_deleted(n,CHANNEL))
        self.assertTrue(self.store.begin_archive(n,CHANNEL))
        self.assertFalse(self.store.deletion_allowed(n,CHANNEL))
        self.assertFalse(self.store.confirm_archive(n,CHANNEL+1,TRANSCRIPT,"a"*64))
        self.assertTrue(self.store.confirm_archive(n,CHANNEL,TRANSCRIPT,"a"*64))
        other=TicketStore(self.path)
        self.assertTrue(other.deletion_allowed(n,CHANNEL))
        self.assertFalse(other.deletion_allowed(n,CHANNEL+1))
        self.assertTrue(other.confirm_deleted(n,CHANNEL))
        self.assertTrue(other.reserve("support",OWNER)[1])

    def test_participant_permissions_lifecycle(self):
        row,_=self.store.reserve("support",OWNER)
        self.store.opened(row.number,CHANNEL)
        other=OWNER+1
        self.assertFalse(self.store.begin_participant(row.number,CHANNEL,OWNER,True))
        self.assertFalse(self.store.begin_participant(row.number,CHANNEL+1,other,True))
        self.assertTrue(self.store.begin_participant(row.number,CHANNEL,other,True))
        reopened=TicketStore(self.path)
        self.assertEqual(reopened.participants(row.number),{other:"adding"})
        self.assertFalse(reopened.begin_archive(row.number,CHANNEL))
        self.assertFalse(reopened.begin_participant(row.number,CHANNEL,other+1,True))
        self.assertTrue(reopened.confirm_participant(row.number,CHANNEL,other,True))
        self.assertEqual(reopened.participants(row.number),{other:"active"})
        self.assertTrue(reopened.begin_participant(row.number,CHANNEL,other,False))
        self.assertFalse(reopened.begin_archive(row.number,CHANNEL))
        self.assertTrue(reopened.confirm_participant(row.number,CHANNEL,other,False))
        self.assertEqual(reopened.participants(row.number),{})
        self.assertTrue(reopened.begin_archive(row.number,CHANNEL))
        self.assertFalse(reopened.begin_participant(row.number,CHANNEL,other,True))

    def test_native_form_persists_across_restart(self):
        row,_=self.store.reserve("raid-elder",OWNER)
        answers=("CoX and ToB","Experience","Teaching","Approach","Weekends")
        self.store.save_form(row.number,answers)
        self.assertEqual(TicketStore(self.path).form_answers(row.number),answers)
        self.assertTrue(self.store.opened(row.number,CHANNEL))
        with self.assertRaises(ValueError):
            self.store.save_form(row.number,answers)
        self.assertIsNone(self.store.form_answers(row.number+1))

    def test_reopen_requires_confirmed_deletion_and_preserves_archive(self):
        original,_=self.store.reserve("support",OWNER)
        self.store.opened(original.number,CHANNEL)
        self.store.begin_archive(original.number,CHANNEL)
        self.store.confirm_archive(original.number,CHANNEL,TRANSCRIPT,"a"*64)
        with self.assertRaises(ValueError):
            self.store.reserve_reopen(original.number,TRANSCRIPT)
        self.store.confirm_deleted(original.number,CHANNEL)
        with self.assertRaises(ValueError):
            self.store.reserve_reopen(original.number,TRANSCRIPT+1)
        successor,created=self.store.reserve_reopen(original.number,TRANSCRIPT)
        self.assertTrue(created)
        self.assertNotEqual(successor.number,original.number)
        self.assertEqual(successor.owner_id,OWNER)
        self.assertEqual(successor.kind,"support")
        self.assertEqual(self.store.by_transcript(TRANSCRIPT).state,"deleted")
        self.assertEqual(self.store.participants(successor.number),{})
        self.assertFalse(TicketStore(self.path).reserve_reopen(original.number,TRANSCRIPT)[1])

    def test_reopen_blocks_when_another_active_ticket_exists(self):
        original,_=self.store.reserve("support",OWNER)
        self.store.opened(original.number,CHANNEL)
        self.store.begin_archive(original.number,CHANNEL)
        self.store.confirm_archive(original.number,CHANNEL,TRANSCRIPT,"a"*64)
        self.store.confirm_deleted(original.number,CHANNEL)
        self.store.reserve("support",OWNER)
        with self.assertRaises(ValueError):
            self.store.reserve_reopen(original.number,TRANSCRIPT)

    def test_missing_hash_never_authorizes_deletion(self):
        row,_=self.store.reserve("support",OWNER)
        self.assertTrue(self.store.opened(row.number,CHANNEL))
        self.assertTrue(self.store.begin_archive(row.number,CHANNEL))
        self.assertTrue(self.store.confirm_archive(row.number,CHANNEL,TRANSCRIPT))
        self.assertFalse(self.store.deletion_allowed(row.number,CHANNEL))
        self.assertFalse(self.store.confirm_deleted(row.number,CHANNEL))
        summary=self.store.lifecycle_inventory()
        self.assertEqual(summary["missing_hash"],[row.number])
        self.assertEqual(summary["pending"],[(row.number,"support","archived")])
        self.assertEqual(self.store.get(row.number).state,"archived")

    def test_inventory_reports_pending_participant_without_member_identity(self):
        row,_=self.store.reserve("report",OWNER)
        self.store.opened(row.number,CHANNEL)
        self.store.begin_participant(row.number,CHANNEL,OWNER+1,True)
        self.assertEqual(self.store.lifecycle_inventory(),{
            "counts":[("report","open",1)],"pending":[],
            "participants":[(row.number,"adding",1)],"missing_hash":[]})
        self.assertEqual(self.store.participants(row.number),{OWNER+1:"adding"})

    def test_ambiguous_archive_blocks_duplicate(self):
        row,_=self.store.reserve("support",OWNER)
        self.store.opened(row.number,CHANNEL)
        self.store.begin_archive(row.number,CHANNEL)
        other=TicketStore(self.path)
        self.assertFalse(other.deletion_allowed(row.number,CHANNEL))
        self.assertFalse(other.reserve("support",OWNER)[1])
        self.assertFalse(other.begin_archive(row.number,CHANNEL))

if __name__=="__main__":
    unittest.main()

class ReleaseAuthorizationTests(unittest.TestCase):
    def test_production_release_does_not_depend_on_pilot_channel(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from cogs import native_ticket_cog as cog
        from novus_roles import MOD_CHAT_ID
        with tempfile.TemporaryDirectory() as directory:
            store=TicketStore(Path(directory)/"native.db")
            prod=cog.NativeTicketCog(None,0,{},store,0)
            pilot=cog.NativeTicketCog(None,OWNER,{},store,CHANNEL)
            interaction=SimpleNamespace(guild_id=GUILD_ID,channel_id=MOD_CHAT_ID,user=object())
            with patch.object(cog,"is_staff",return_value=True):
                self.assertTrue(prod.release_request_allowed(interaction,True))
                self.assertTrue(pilot.release_request_allowed(interaction,False))
                self.assertFalse(pilot.release_request_allowed(interaction,True))
                interaction.channel_id=CHANNEL
                self.assertFalse(prod.release_request_allowed(interaction,True))
                interaction.channel_id=MOD_CHAT_ID
                interaction.guild_id=1
                self.assertFalse(prod.release_request_allowed(interaction,True))
            interaction.guild_id=GUILD_ID
            with patch.object(cog,"is_staff",return_value=False):
                self.assertFalse(prod.release_request_allowed(interaction,False))

class RewardArchiveGateTests(unittest.IsolatedAsyncioTestCase):
    async def test_pilot_or_disabled_reward_archive_never_fetches_channel(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock,patch
        from cogs import native_ticket_cog as cog
        with tempfile.TemporaryDirectory() as directory:
            store=TicketStore(Path(directory)/"native.db")
            guild=SimpleNamespace(fetch_channel=AsyncMock())
            pilot=cog.NativeTicketCog(None,OWNER,{},store,CHANNEL)
            prod=cog.NativeTicketCog(None,0,{},store,0)
            with patch.dict("os.environ",{"NATIVE_REWARD_ARCHIVE_ENABLED":"true"}):
                with self.assertRaises(ValueError):
                    await pilot.archive_reward_claim(guild,1,123,OWNER,CHANNEL)
            with patch.dict("os.environ",{"NATIVE_REWARD_ARCHIVE_ENABLED":"false"}):
                with self.assertRaises(ValueError):
                    await prod.archive_reward_claim(guild,1,123,OWNER,CHANNEL)
            guild.fetch_channel.assert_not_awaited()

class PublicArtworkTests(unittest.TestCase):
    def test_support_panels_have_no_redundant_clan_thumbnail(self):
        from types import SimpleNamespace as NS
        from cogs.native_ticket_cog import public_panel_embed, SUPPORT_PANEL_ORDER
        guild=NS(icon=NS(url="https://example.com/clan.png"))
        for key in SUPPORT_PANEL_ORDER:
            artwork="attachment://pvm-diary.png" if key=="pvm-diary" else None
            embed=public_panel_embed(key,guild,artwork)
            self.assertFalse(embed.thumbnail.url)
            if key=="pvm-diary":
                self.assertEqual(embed.image.url,artwork)
        self.assertEqual(public_panel_embed("application",guild).thumbnail.url,guild.icon.url)

    def test_confirmed_diary_and_no_academy_art(self):
        from types import SimpleNamespace
        from cogs.native_ticket_cog import public_panel_embed,artwork_source_url,CONFIRMED_ARTWORK_MESSAGES,PUBLIC_ARTWORK_ENV
        self.assertEqual(CONFIRMED_ARTWORK_MESSAGES["pvm-diary"],1565518684263293022)
        self.assertNotIn("academy",PUBLIC_ARTWORK_ENV)
        guild=SimpleNamespace(icon=None)
        self.assertFalse(public_panel_embed("academy",guild).image.url)
        url="https://cdn.discordapp.com/attachments/1/2/diary.png"
        msg=SimpleNamespace(author=SimpleNamespace(bot=True),webhook_id=None,embeds=[SimpleNamespace(image=SimpleNamespace(url=url))],attachments=[])
        self.assertEqual(artwork_source_url(msg),url)
        self.assertEqual(public_panel_embed("pvm-diary",guild,url).image.url,url)
        msg.embeds.append(SimpleNamespace(image=SimpleNamespace(url="https://example.com/other.png")))
        with self.assertRaises(ValueError):
            artwork_source_url(msg)

class LivePanelTests(unittest.IsolatedAsyncioTestCase):
    def test_config_changes_colors_only_for_supported_panels(self):
        from types import SimpleNamespace
        from cogs.native_ticket_cog import public_panel_embed
        config=SimpleNamespace(values={"branding.general_color":"#123456",
                                       "branding.diary_color":"#654321"})
        guild=SimpleNamespace(icon=None)
        for name in ("general","academy","application","pvm-diary","raid-elder"):
            artwork="https://cdn.discordapp.com/attachments/1/2/art.png"
            default=public_panel_embed(name,guild,artwork)
            custom=public_panel_embed(name,guild,artwork,config)
            expected=0x654321 if name in ("raid-elder","pvm-diary") else 0x123456
            self.assertEqual(default.colour.value,RED if name in ("raid-elder","pvm-diary") else 0xD2AA7A)
            self.assertEqual(custom.colour.value,expected)
            self.assertEqual(custom.title,default.title)
            self.assertEqual(custom.description,default.description)
            self.assertEqual(custom.image.url,default.image.url)

    async def test_targeted_refresh_updates_only_bound_panel(self):
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from cogs.native_ticket_cog import NativeTicketCog,public_panel_embed
        config=SimpleNamespace(revision=2,values={"branding.general_color":"#123456",
                                                  "branding.diary_color":"#654321"})
        cog=NativeTicketCog.__new__(NativeTicketCog)
        cog.production=cog.public_enabled=True
        cog.panel_lock=asyncio.Lock()
        cog.live_branding=AsyncMock(return_value=config)
        cog.public_panels={"general":(panel_channel("general"),123),"academy":(panel_channel("academy"),456)}
        guild=SimpleNamespace(id=GUILD_ID,me=SimpleNamespace(id=42),icon=None)
        msg=SimpleNamespace(author=SimpleNamespace(id=42),webhook_id=None,
                            embeds=[public_panel_embed("general",guild)],
                            components=[SimpleNamespace(children=[SimpleNamespace(custom_id="novus:ticket:v1:general")])],
                            edit=AsyncMock())
        channel=SimpleNamespace(fetch_message=AsyncMock(return_value=msg),send=AsyncMock())
        guild.fetch_channel=AsyncMock(return_value=channel)
        result=await cog.refresh_bound_public_panels(guild,only="general")
        self.assertEqual(result,{"general":"verified"})
        guild.fetch_channel.assert_awaited_once_with(panel_channel("general"))
        msg.edit.assert_awaited_once()
        channel.send.assert_not_awaited()
        self.assertEqual(msg.embeds[0].colour.value,0x123456)
        result=await cog.refresh_bound_public_panels(guild,only="general")
        self.assertEqual(result,{"general":"unchanged"})
        msg.edit.assert_awaited_once()

    async def test_diary_artwork_only_update_preserves_bound_message(self):
        import asyncio
        from types import SimpleNamespace as NS
        from unittest.mock import AsyncMock, patch
        from cogs import native_ticket_cog as c
        cog=c.NativeTicketCog.__new__(c.NativeTicketCog)
        cog.production=cog.public_enabled=True
        cog.panel_lock=asyncio.Lock()
        config=NS(revision=2,values={"branding.general_color":"#00A8E1","branding.diary_color":"#FF626A"})
        cog.live_branding=AsyncMock(return_value=config)
        cog.public_panels={"pvm-diary":(panel_channel("pvm-diary"),123)}
        guild=NS(id=GUILD_ID,me=NS(id=42),icon=None)
        embed=c.public_panel_embed("pvm-diary",guild,"attachment://pvm-diary.png",config)
        msg=NS(author=NS(id=42),webhook_id=None,embeds=[embed],
               components=[NS(children=[NS(custom_id="novus:ticket:v1:pvm-diary",label="Apply for PvM Diary",style=c.discord.ButtonStyle.success)])],
               edit=AsyncMock())
        channel=NS(fetch_message=AsyncMock(return_value=msg),send=AsyncMock())
        guild.fetch_channel=AsyncMock(return_value=channel)
        with patch.object(c,"panel_artwork",return_value=b"new-art"), patch.object(c,"verify_public_artwork",new=AsyncMock(side_effect=[c.ConfirmedArtworkMismatch("old pixels"),msg,msg,ValueError("CDN unavailable")])) as verify:
            self.assertEqual(await cog.refresh_bound_public_panels(guild,only="pvm-diary"),{"pvm-diary":"verified"})
            self.assertEqual(await cog.refresh_bound_public_panels(guild,only="pvm-diary"),{"pvm-diary":"unchanged"})
            self.assertEqual(await cog.refresh_bound_public_panels(guild,only="pvm-diary"),{"pvm-diary":"artwork verification pending"})
        self.assertEqual(verify.await_count,4)
        msg.edit.assert_awaited_once()
        self.assertNotIn("view",msg.edit.await_args.kwargs)
        self.assertEqual(msg.edit.await_args.kwargs["attachments"][0].filename,"pvm-diary.png")
        channel.send.assert_not_awaited()

    async def test_prestige_apply_buttons_update_in_place(self):
        import asyncio
        from types import SimpleNamespace as NS
        from unittest.mock import AsyncMock, Mock
        from cogs import native_ticket_cog as c
        config=NS(revision=2,values={"branding.general_color":"#00A8E1","branding.diary_color":"#FF626A"})
        cog=c.NativeTicketCog.__new__(c.NativeTicketCog)
        cog.production=cog.public_enabled=True
        cog.panel_lock=asyncio.Lock()
        cog.live_branding=AsyncMock(return_value=config)
        cog.public_panels={"raid-elder":(panel_channel("raid-elder"),123)}
        cog.bot=Mock()
        cog.views=[]
        guild=NS(id=GUILD_ID,me=NS(id=42),icon=None)
        embed=c.public_panel_embed("raid-elder",guild,config=config)
        control=NS(custom_id="novus:ticket:v1:raid-elder",label="Apply for Raid Elder",style=c.discord.ButtonStyle.danger)
        msg=NS(author=NS(id=42),webhook_id=None,embeds=[embed],components=[NS(children=[control])])
        async def edit(**kwargs):
            button=kwargs["view"].children[0]
            self.assertEqual(button.custom_id,control.custom_id)
            control.style=button.style
            control.label=button.label
        msg.edit=AsyncMock(side_effect=edit)
        channel=NS(fetch_message=AsyncMock(return_value=msg),send=AsyncMock())
        guild.fetch_channel=AsyncMock(return_value=channel)
        self.assertEqual(await cog.refresh_bound_public_panels(guild),{"raid-elder":"verified"})
        self.assertEqual(control.style,c.discord.ButtonStyle.success)
        self.assertEqual(await cog.refresh_bound_public_panels(guild),{"raid-elder":"unchanged"})
        msg.edit.assert_awaited_once()
        channel.send.assert_not_awaited()
        diary=c.PanelView(cog,"pvm-diary").children[0]
        self.assertEqual(diary.label,"Apply for PvM Diary")
        self.assertEqual(diary.style,c.discord.ButtonStyle.success)
        self.assertIn("\n\n",c.PANEL_TEXT["pvm-diary"][1])

    async def test_application_removes_only_large_art_and_preserves_button(self):
        import asyncio
        from types import SimpleNamespace as NS
        from unittest.mock import AsyncMock
        from cogs.native_ticket_cog import NativeTicketCog,public_panel_embed
        cog=NativeTicketCog.__new__(NativeTicketCog)
        cog.production=cog.public_enabled=True
        cog.panel_lock=asyncio.Lock()
        config=NS(revision=2,values={"branding.general_color":"#00A8E1",
                                     "branding.diary_color":"#FF626A"})
        cog.live_branding=AsyncMock(return_value=config)
        cog.public_panels={"application":(panel_channel("application"),123)}
        guild=NS(id=GUILD_ID,me=NS(id=42),icon=NS(url="https://example.com/logo.png"))
        embed=public_panel_embed("application",guild,config=config)
        embed.set_image(url="attachment://reqs.png")
        controls=[NS(children=[NS(custom_id="novus:ticket:v1:application")])]
        message=NS(author=NS(id=42),webhook_id=None,embeds=[embed],components=controls,attachments=[NS(filename="reqs.png")])
        async def edit(**kwargs):
            self.assertEqual(kwargs["attachments"],[])
            self.assertNotIn("view",kwargs)
            message.attachments=[]
        message.edit=AsyncMock(side_effect=edit)
        channel=NS(fetch_message=AsyncMock(return_value=message),send=AsyncMock())
        guild.fetch_channel=AsyncMock(return_value=channel)
        self.assertEqual(await cog.refresh_bound_public_panels(guild,only="application"),{"application":"verified"})
        self.assertIsNone(embed.image.url)
        self.assertEqual(embed.thumbnail.url,"https://example.com/logo.png")
        self.assertEqual(message.components,controls)
        self.assertEqual(await cog.refresh_bound_public_panels(guild,only="application"),{"application":"unchanged"})
        message.edit.assert_awaited_once()
        channel.send.assert_not_awaited()

    async def test_refresh_refuses_untrusted_message(self):
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from cogs.native_ticket_cog import NativeTicketCog
        cog=NativeTicketCog.__new__(NativeTicketCog)
        cog.production=cog.public_enabled=True
        cog.panel_lock=asyncio.Lock()
        cog.live_branding=AsyncMock(return_value=SimpleNamespace(revision=0,values={}))
        cog.public_panels={"general":(panel_channel("general"),123)}
        msg=SimpleNamespace(author=SimpleNamespace(id=99),edit=AsyncMock())
        channel=SimpleNamespace(fetch_message=AsyncMock(return_value=msg),send=AsyncMock())
        guild=SimpleNamespace(id=GUILD_ID,me=SimpleNamespace(id=42),fetch_channel=AsyncMock(return_value=channel))
        self.assertEqual(await cog.refresh_bound_public_panels(guild,only="general"),{"general":"not verified"})
        msg.edit.assert_not_awaited()
        channel.send.assert_not_awaited()


class RepositoryArtworkTests(unittest.TestCase):
    def test_exact_repository_artwork_and_attachment_embed(self):
        import hashlib
        from types import SimpleNamespace
        from unittest.mock import patch
        from cogs import native_ticket_cog as cog
        data=b"\x89PNG\r\n\x1a\nexample"
        blob=hashlib.sha1(f"blob {len(data)}\0".encode()+data).hexdigest()
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            fixtures={"application":("reqs.png",len(data),blob),
                      "pvm-diary":("pvm-diary.png",len(data),blob)}
            with patch.object(cog,"ARTWORK_ROOT",root),patch.object(cog,"PANEL_ARTWORK",fixtures):
                for panel,(filename,_,_) in fixtures.items():
                    path=root/filename
                    with self.assertRaises(ValueError):
                        cog.panel_artwork(panel)
                    path.write_bytes(data)
                    self.assertEqual(cog.panel_artwork(panel),data)
                    path.write_bytes(data[:-1]+b"x")
                    with self.assertRaises(ValueError):
                        cog.panel_artwork(panel)
        guild=SimpleNamespace(icon=None)
        for panel,(filename,_,_) in cog.PANEL_ARTWORK.items():
            url="attachment://"+filename
            if panel=="application":
                self.assertIsNone(cog.public_panel_embed(panel,guild,url).image.url)
                self.assertIsNone(cog.public_panel_embed(panel,guild,"attachment://other.png").image.url)
            else:
                self.assertEqual(cog.public_panel_embed(panel,guild,url).image.url,url)
                with self.assertRaises(ValueError):
                    cog.public_panel_embed(panel,guild,"attachment://other.png")

    def test_uploaded_original_files(self):
        from cogs import native_ticket_cog as cog
        for panel,(filename,size,_) in cog.PANEL_ARTWORK.items():
            data=cog.panel_artwork(panel)
            self.assertEqual(len(data),size)
            attachment=cog.panel_artwork_file(panel,data)
            try:
                self.assertEqual(attachment.filename,filename)
                self.assertEqual(attachment.fp.read(),data)
            finally:
                attachment.close()


class DiscordArtworkReadbackTests(unittest.IsolatedAsyncioTestCase):
    def png(self,color,compression=6):
        import io
        from PIL import Image
        out=io.BytesIO()
        Image.new("RGBA",(24,24),color).save(out,format="PNG",compress_level=compression)
        return out.getvalue()

    def test_lossless_reencoding_only(self):
        from cogs.native_ticket_cog import same_artwork
        original=self.png((1,2,3,255),0)
        alternate=self.png((1,2,3,255),9)
        self.assertNotEqual(original,alternate)
        self.assertTrue(same_artwork(original,alternate))
        self.assertFalse(same_artwork(original,self.png((2,2,3,255))))
        self.assertFalse(same_artwork(original,b"not png"))

    async def test_delayed_embed_readback_retries_same_message(self):
        from types import SimpleNamespace as Obj
        from unittest.mock import AsyncMock,patch
        from cogs import native_ticket_cog as cog
        data=self.png((1,2,3,255))
        url="https://cdn.discordapp.com/attachments/123/456/reqs.png?ex=1"
        attachment=Obj(filename="reqs.png",size=len(data),url=url,read=AsyncMock(return_value=data))
        first=Obj(attachments=[attachment],embeds=[])
        second=Obj(attachments=[attachment],embeds=[Obj(image=Obj(url=url))])
        channel=Obj(fetch_message=AsyncMock(side_effect=[first,second]))
        with patch.object(cog.asyncio,"sleep",new=AsyncMock()):
            self.assertIs(await cog.verify_public_artwork(channel,123,"application",data,lambda m:True),second)
        self.assertEqual(channel.fetch_message.await_count,2)

    async def test_wrong_embed_reference_rejected(self):
        from types import SimpleNamespace as Obj
        from unittest.mock import AsyncMock,patch
        from cogs import native_ticket_cog as cog
        data=self.png((1,2,3,255))
        attachment=Obj(filename="reqs.png",size=len(data),url="https://cdn.discordapp.com/attachments/123/456/reqs.png",read=AsyncMock(return_value=data))
        message=Obj(attachments=[attachment],embeds=[Obj(image=Obj(url="https://cdn.discordapp.com/attachments/123/789/reqs.png"))])
        channel=Obj(fetch_message=AsyncMock(return_value=message))
        with patch.object(cog.asyncio,"sleep",new=AsyncMock()):
            with self.assertRaisesRegex(ValueError,"embed image reference"):
                await cog.verify_public_artwork(channel,123,"application",data,lambda m:True)


    async def test_inline_attachment_hidden_from_message(self):
        from types import SimpleNamespace as Obj
        from unittest.mock import AsyncMock,patch
        from cogs import native_ticket_cog as cog
        data=self.png((1,2,3,255))
        url="https://cdn.discordapp.com/attachments/123/456/reqs.png?ex=1"
        message=Obj(attachments=[],embeds=[Obj(image=Obj(url=url,proxy_url=None))])
        channel=Obj(id=123,fetch_message=AsyncMock(return_value=message))
        with patch.object(cog,"fetch_embedded_artwork",new=AsyncMock(return_value=data)) as fetch:
            self.assertIs(await cog.verify_public_artwork(channel,789,"application",data,lambda m:True),message)
            fetch.assert_awaited_once_with(url,8000000)

    def test_hidden_attachment_cdn_origin_and_channel_required(self):
        from types import SimpleNamespace as Obj
        from cogs.native_ticket_cog import embedded_artwork_cdn_url
        def message(url,proxy=None):
            return Obj(embeds=[Obj(image=Obj(url=url,proxy_url=proxy))])
        for url in (
            "https://example.com/attachments/123/456/reqs.png",
            "https://cdn.discordapp.com/attachments/999/456/reqs.png",
            "https://cdn.discordapp.com/attachments/123/456/wrong.png",
            "http://cdn.discordapp.com/attachments/123/456/reqs.png",
            "https://cdn.discordapp.com@evil.com/attachments/123/456/reqs.png",
        ):
            self.assertIsNone(embedded_artwork_cdn_url(message(url),123,"reqs.png"))
        url="https://media.discordapp.net/attachments/123/456/reqs.png"
        self.assertEqual(embedded_artwork_cdn_url(message("attachment://reqs.png",url),123,"reqs.png"),url)


class ArchiveLifecycleIntegrationTests(unittest.IsolatedAsyncioTestCase):
    """Exercise the Discord adapter with a real durable store and fake network."""
    def fixture(self):
        from types import SimpleNamespace as NS
        from unittest.mock import AsyncMock
        from datetime import datetime, timezone
        import discord

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        store = TicketStore(Path(temp.name)/"tickets.sqlite")
        record, created = store.reserve("support", OWNER, public=True)
        self.assertTrue(created)
        self.assertTrue(store.opened(record.number, CHANNEL))
        record = store.get(record.number)
        bot = NS(id=999)
        guild = NS(id=GUILD_ID, me=bot, owner_id=998, members=[], icon=None,
                   filesize_limit=24*1024*1024)
        channel = NS(id=CHANNEL, guild=guild, name=f"{record.number}-support",
                     category_id=TYPES["support"].category,
                     topic=ticket_topic("support", OWNER), overwrites={},
                     created_at=datetime.now(timezone.utc),
                     edit=AsyncMock(), delete=AsyncMock())
        gone = discord.NotFound(NS(status=404, reason="Not Found"), "Unknown Channel")
        guild.fetch_channel = AsyncMock(side_effect=[channel, gone])
        payload = b"verified archive bytes"
        attachment = NS(filename=f"novus-ticket-{record.number}.zip",
                        read=AsyncMock(return_value=payload))
        receipt = NS(id=TRANSCRIPT, author=bot, attachments=[attachment])
        dest = NS(send=AsyncMock(return_value=receipt), fetch_message=AsyncMock(return_value=receipt))
        cog = NS(store=store, production=True, viewer_origin=None,
                 private_archive_channel=AsyncMock(return_value=dest),
                 require_no_threads=AsyncMock(), compact_archive_receipt=AsyncMock())
        return NS(store=store, record=record, actor=NS(id=997), channel=channel,
                  guild=guild, cog=cog, dest=dest, receipt=receipt, payload=payload)

    async def archive(self, f, snapshots):
        from unittest.mock import patch, AsyncMock
        from cogs.native_ticket_cog import NativeTicketCog
        with patch("cogs.native_ticket_cog.history_snapshot", new=AsyncMock(side_effect=[([], s) for s in snapshots])), \
             patch("cogs.native_ticket_cog.archive_bytes", new=AsyncMock(return_value=f.payload)), \
             patch("cogs.native_ticket_cog.ArchiveView", return_value=None):
            await NativeTicketCog.archive_verified_ticket(f.cog, f.record, f.actor, f.channel)

    async def test_verified_receipt_precedes_deletion_and_survives_restart(self):
        from native_ticket_archive import digest
        f = self.fixture()
        async def delete(**kwargs):
            saved = f.store.get(f.record.number)
            self.assertEqual(saved.state, "archived")
            self.assertEqual(saved.transcript_id, TRANSCRIPT)
            self.assertEqual(f.store.archive_hash(saved.number), digest(f.payload))
        f.channel.delete.side_effect = delete
        await self.archive(f, ["same"]*4)
        f.channel.delete.assert_awaited_once()
        f.dest.send.assert_awaited_once()
        self.assertEqual(TicketStore(f.store.path).get(f.record.number).state, "deleted")

    async def test_corrupt_attachment_never_authorizes_deletion(self):
        f = self.fixture()
        f.receipt.attachments[0].read.return_value = b"wrong bytes"
        with self.assertRaisesRegex(ValueError, "Archive delivery not verified"):
            await self.archive(f, ["same"]*4)
        f.channel.delete.assert_not_awaited()
        self.assertEqual(f.store.get(f.record.number).state, "archiving")
        self.assertFalse(f.store.deletion_allowed(f.record.number, CHANNEL))

    async def test_history_change_after_receipt_never_deletes(self):
        f = self.fixture()
        with self.assertRaisesRegex(ValueError, "changed before deletion"):
            await self.archive(f, ["same", "same", "same", "changed"])
        f.channel.delete.assert_not_awaited()
        self.assertEqual(f.store.get(f.record.number).state, "archived")

    async def test_unconfirmed_discord_deletion_keeps_archive_for_reconciliation(self):
        f = self.fixture()
        f.guild.fetch_channel.side_effect = [f.channel, f.channel]
        with self.assertRaisesRegex(ValueError, "Channel deletion not confirmed"):
            await self.archive(f, ["same"]*4)
        f.channel.delete.assert_awaited_once()
        self.assertEqual(f.store.get(f.record.number).state, "archived")
        f.cog.compact_archive_receipt.assert_not_awaited()


class NativeStartupListenerTests(unittest.TestCase):
    def test_startup_listener_registered_and_inventory_helper_not_listener(self):
        from cogs.native_ticket_cog import NativeTicketCog
        self.assertIn(("on_ready","on_ready"),NativeTicketCog.__cog_listeners__)
        self.assertNotIn(("audit_open_ticket_privacy","audit_open_ticket_privacy"),NativeTicketCog.__cog_listeners__)
