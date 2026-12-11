import tempfile
import unittest
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

from native_ticket_policy import (
    GENERAL_OPTIONS, TYPES, RAIDS, PANEL_TEXT, STAFF_FIELDS, GUILD_ID,
    APPLICATION_CATEGORY_ID, DIARY_CATEGORY, STAFF_IDS, RAID_ELDER,
    parse_topic, ticket_topic, channel_name, reviewer_roles, validate_answers,
    panel_options, panel_channel, intro_color, CYAN, RED, SUPPORT_CHANNEL, ACADEMY_CHANNEL,
    primary_ticket_name,
)
from native_ticket_store import TicketStore

OWNER = 123456789012345678
CHANNEL = 223456789012345678
TRANSCRIPT = 323456789012345678

class PolicyTests(unittest.TestCase):
    def test_options_and_branding(self):
        self.assertEqual(GENERAL_OPTIONS, ("report","support","suggestions","feedback","staff"))
        self.assertNotIn("donation", TYPES)
        self.assertEqual(TYPES["staff"].emoji, "⚕️")
        self.assertEqual(len(RAIDS), 6)
        self.assertEqual(len(PANEL_TEXT), 5)
        self.assertEqual(TYPES["pvm-diary"].bot, "Novus Apex")

    def test_dropdown_routes_and_colors(self):
        self.assertEqual(panel_options("general"),GENERAL_OPTIONS)
        self.assertEqual(panel_options("academy"),tuple(RAIDS))
        self.assertEqual(panel_options("academy"),("tfa","cox","cmcox","tob","hmt","toa"))
        self.assertEqual(panel_channel("general"),SUPPORT_CHANNEL)
        self.assertEqual(panel_channel("academy"),ACADEMY_CHANNEL)
        self.assertEqual(intro_color("report"),RED)
        self.assertEqual(intro_color("raid-elder"),RED)
        self.assertEqual(intro_color("support"),CYAN)
        self.assertNotIn("volunteers",PANEL_TEXT["academy"][1])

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

    def test_pilot_panel_bindings_are_channel_scoped_and_persistent(self):
        self.store.save_pilot_panel(CHANNEL,"application",TRANSCRIPT)
        self.store.save_pilot_panel(CHANNEL,"pvm-diary",TRANSCRIPT+1)
        reopened=TicketStore(self.path)
        self.assertEqual(reopened.pilot_panels(CHANNEL),{"application":TRANSCRIPT,"pvm-diary":TRANSCRIPT+1})
        self.assertEqual(reopened.pilot_panels(CHANNEL+1),{})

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
        self.assertFalse(self.store.confirm_archive(n,CHANNEL+1,TRANSCRIPT))
        self.assertTrue(self.store.confirm_archive(n,CHANNEL,TRANSCRIPT))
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
        self.store.confirm_archive(original.number,CHANNEL,TRANSCRIPT)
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
        self.store.confirm_archive(original.number,CHANNEL,TRANSCRIPT)
        self.store.confirm_deleted(original.number,CHANNEL)
        self.store.reserve("support",OWNER)
        with self.assertRaises(ValueError):
            self.store.reserve_reopen(original.number,TRANSCRIPT)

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
