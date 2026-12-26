import datetime as dt
import os
import tempfile
import unittest
from unittest.mock import patch, AsyncMock, Mock
from types import SimpleNamespace
from cogs import weekly_prize_claims as w

def participant(pid, gain, metric="total"):
    return {"playerId": pid, "player":{"id":pid,"username":f"player{pid}"},
            "deltas":[{"metric":metric,"values":{"gained":gain}}]}

class WinnerClaimsTests(unittest.TestCase):
    def test_official_wom_end_notice(self):
        end = w.parse_time("2026-12-11T20:00:00Z")
        now = end + dt.timedelta(minutes=1)
        message = SimpleNamespace(guild=SimpleNamespace(id=w.GUILD),
            channel=SimpleNamespace(id=w.WOM_CHANNEL_ID),
            author=SimpleNamespace(id=w.WOM_BOT_ID,bot=True),webhook_id=None,
            created_at=end,embeds=[SimpleNamespace(title="Nex BOTW has ended!",
                url="https://wiseoldman.net/competitions/123")])
        self.assertEqual(w.ended_notice_ids(message,now),{123:end})
        for overrides in ({"author":SimpleNamespace(id=77,bot=True)},
                          {"channel":SimpleNamespace(id=77)},
                          {"webhook_id":123},
                          {"embeds":[SimpleNamespace(title="Nex BOTW has ended!",url="https://example.com/competitions/123")]},
                          {"embeds":[SimpleNamespace(title="Nex BOTW has started!",url="https://wiseoldman.net/competitions/123")]}):
            self.assertEqual(w.ended_notice_ids(SimpleNamespace(**(vars(message)|overrides)),now),{})

    def test_reward_claim_opening_card_and_topic_compatibility(self):
        from weekly_claim_identity import claim_topic_matches, reward_claim_topic, legacy_claim_topic
        for category in ("BOTW", "ROTW"):
            row = dict(kind=category,title=f"TFA~ {category}",gain=57,competition_id=123,rsn="g1msalmon",discord_id=55)
            card = w.reward_claim_card(row)
            self.assertEqual(card.title, f"<:pb1:1572259759548272752> {category} | Reward Claim")
            self.assertEqual(card.description, "**TFA**\n**Winner:** g1msalmon\n1st place · **57 KC gained**\n\n[View WOM Standings](https://wiseoldman.net/competitions/123)")
            self.assertEqual(card.color.value, w.CHAMPAGNE)
            self.assertNotIn("<@", card.description)
            topic = reward_claim_topic(category, 123)
            self.assertTrue(claim_topic_matches(topic, 123, 55))
            self.assertFalse(claim_topic_matches(topic, 456, 55))
            self.assertTrue(claim_topic_matches(legacy_claim_topic(123, 55), 123, 55))
            self.assertFalse(claim_topic_matches(legacy_claim_topic(123, 56), 123, 55))
            button = SimpleNamespace(custom_id="novus:weeklypayout:123", label="Confirm Reward Delivery",
                                     style=w.discord.ButtonStyle.success, disabled=False)
            message = SimpleNamespace(author=SimpleNamespace(id=77), webhook_id=None, attachments=[],
                                      embeds=[w.legacy_reward_claim_card(row,"<@55>")],
                                      content=" ".join(f"<@&{rid}>" for rid in w.REWARD_PING_STAFF),
                                      components=[SimpleNamespace(children=[button])])
            self.assertTrue(w.reward_opening_matches(message,row,77))
            self.assertFalse(w.reward_opening_matches(message,row,78))
            message.content = "Staff conversation"
            self.assertFalse(w.reward_opening_matches(message,row,77))
            message.content = ""
            message.embeds = [card]
            button.label = "Confirm Delivery"
            self.assertTrue(w.reward_opening_matches(message,row,77))
            button.custom_id = "novus:weeklypayout:456"
            self.assertFalse(w.reward_opening_matches(message,row,77))

    def test_weekly_announcement_branding(self):
        start = w.parse_time("2026-12-14T15:00:00Z")
        end = w.parse_time("2026-12-18T19:00:00Z")
        cg = Mock(name="cg")
        cg.name = "corrupted_hunllef"
        cg.available = True
        cg.__str__ = Mock(return_value="<:corrupted_hunllef:1569906266984153088>")
        tob = Mock(name="tob")
        tob.name = "tob"
        tob.available = True
        tob.__str__ = Mock(return_value="<:tob:456>")
        guild = SimpleNamespace(id=w.GUILD, emojis=[cg, tob])
        metrics = {"BOTW": "corrupted_gauntlet", "ROTW": "theatre_of_blood"}
        urls = (w.BASE + "123", w.BASE + "456")
        card = w.weekly_announcement_card(guild, 999, start, end, metrics, urls)
        self.assertEqual(card.title, "NOVUS | BOTW & ROTW")
        self.assertNotIn("[View Event]", card.description)
        self.assertIn(f"<t:{int(start.timestamp())}:f>", card.description)
        self.assertIn(f"<t:{int(end.timestamp())}:f>", card.description)
        self.assertNotIn("<:cg:123>", card.fields[0].value)
        self.assertIn("<:tob:456>", card.fields[1].value)
        self.assertIn(urls[0], card.fields[0].value)
        self.assertIn(urls[1], card.fields[1].value)
        self.assertIsNone(card.thumbnail.url)
        self.assertEqual(w.weekly_activity_icon(SimpleNamespace(emojis=[]), "nex"), "")

    def test_botw_definite_article_uses_boss_icon(self):
        boss = Mock(name="boss")
        boss.name, boss.available = "leviathan", True
        boss.__str__ = Mock(return_value="<:leviathan:123>")
        self.assertEqual(w.weekly_activity_icon(SimpleNamespace(emojis=[boss]), "the_leviathan"), "<:leviathan:123> ")

    def test_toa_expert_never_uses_normal_icon(self):
        normal = Mock()
        normal.name, normal.available = "toa", True
        normal.__str__ = Mock(return_value="<:toa:1571026885293383803>")
        expert = Mock()
        expert.name, expert.available = "toa_em", True
        expert.__str__ = Mock(return_value="<:toa_em:1571026849654382682>")
        guild = SimpleNamespace(id=w.GUILD, emojis=[normal, expert])
        self.assertEqual(w.weekly_activity_icon(guild, "tombs_of_amascut"), str(normal)+" ")
        self.assertEqual(w.weekly_activity_icon(guild, "tombs_of_amascut_expert"), str(expert)+" ")
        self.assertTrue(w.weekly_activity_text(guild, "tombs_of_amascut_expert", w.BASE+"456").startswith(str(expert)))
        expert.available = False
        self.assertEqual(w.weekly_activity_icon(guild, "tombs_of_amascut_expert"), "")

    def test_planning_card_matches_weekly_events_style(self):
        cg = Mock()
        cg.name, cg.available = "corrupted_hunllef", True
        cg.__str__ = Mock(return_value="<:corrupted_hunllef:1569906266984153088>")
        tob = Mock()
        tob.name, tob.available = "tob", True
        tob.__str__ = Mock(return_value="<:tob:1571026918277652510>")
        guild = SimpleNamespace(id=w.GUILD, emojis=[cg, tob])
        rows = [dict(kind="BOTW", end_at="2026-12-11T20:00:00Z", discord_id=55),
                dict(kind="ROTW", end_at="2026-12-11T20:00:00Z", discord_id=66)]
        selections = [dict(metric="the_corrupted_gauntlet", post_state="recorded"),
                      dict(metric="theatre_of_blood", post_state="recorded")]
        initial = w.combined_selection_card(rows,selections,guild)
        self.assertEqual(initial.title,w.WEEKLY_PLANNING_TITLE)
        self.assertIn("Open Novus on WOM",initial.description)
        self.assertTrue(initial.fields[0].value.startswith("<:corrupted_hunllef:1569906266984153088> **The Corrupted Gauntlet**"))
        self.assertIn("Selected by <@55>",initial.fields[0].value)
        self.assertIsNone(initial.thumbnail.url)
        self.assertTrue(initial.fields[0].value.endswith("\n\u200b"))
        created = {"BOTW":123,"ROTW":456}
        final = w.combined_selection_card(rows,selections,guild,created,999)
        start,finish = w.next_competition_window(w.parse_time(rows[0]["end_at"]))
        public = w.weekly_announcement_card(guild,999,start,finish,
            {"BOTW":selections[0]["metric"],"ROTW":selections[1]["metric"]},
            (w.BASE+"123",w.BASE+"456"))
        self.assertEqual(final.description,public.description + f"\n[View Event](https://discord.com/events/{guild.id}/999)")
        self.assertEqual(final.colour,public.colour)
        self.assertEqual(public.colour.value,w.CHAMPAGNE)
        for private_field,public_field in zip(final.fields,public.fields):
            self.assertEqual(private_field.name,public_field.name)
            self.assertEqual(private_field.value.splitlines()[0],public_field.value.splitlines()[0])
        self.assertIn("Selected by <@66>",final.fields[1].value)
        self.assertIn("Staff may choose",w.combined_selection_card(rows,[None,selections[1]],guild).fields[0].value)

    def test_classification(self):
        row = {"groupId":w.GROUP,"type":"classic","title":"Maggot King - BOTW"}
        self.assertEqual(w.kind(row),"BOTW")
        self.assertEqual(w.kind(dict(row,title="ROTW: TFA/Cox Norms")),"ROTW")
        self.assertIsNone(w.kind(dict(row,groupId=42)))
        self.assertIsNone(w.kind(dict(row,title="Bingo")))
    def test_multi_metric(self):
        row = {"metrics":[{"metric":"chambers_of_xeric"},{"metric":"the_fractured_archive"}],
               "participantCount":2,"participations":[participant(1,12),participant(2,30)]}
        self.assertEqual(w.winning_player(row),(30,2,"player2"))
        row["participations"][0]=participant(1,30)
        self.assertIsNone(w.winning_player(row))
    def test_single_metric_and_incomplete(self):
        row={"metrics":[{"metric":"nex"}],"participantCount":1,
             "participations":[participant(7,10,"nex")]}
        self.assertEqual(w.winning_player(row),(10,7,"player7"))
        row["participantCount"]=2
        with self.assertRaises(ValueError):
            w.winning_player(row)
    def test_state_persists_and_duplicate_guard(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(w,"DB",os.path.join(directory,"test.db")):
            w.initialize()
            now=dt.datetime.now(w.UTC)
            self.assertFalse(w.save_observation(123,"BOTW","BOTW: Nex",now,(10,7,"player7"),55,now))
            self.assertTrue(w.save_observation(123,"BOTW","BOTW: Nex",now,(10,7,"player7"),55,now))
            self.assertTrue(w.update_state(123,"dm_state","pending","sending"))
            self.assertFalse(w.update_state(123,"dm_state","pending","sending"))
            self.assertTrue(w.update_state(123,"ticket_state","none","creating"))
            w.initialize()
            self.assertEqual(w.claim_row(123)["ticket_state"],"creating")
            self.assertFalse(w.update_state(123,"ticket_state","none","creating"))

    def test_selection_catalog_uses_live_boss_keys_and_separates_raids(self):
        metrics = ["phantom_muspah", "chambers_of_xeric", "chambers_of_xeric_challenge_mode",
                   "the_fractured_archive", "tombs_of_amascut_expert", "theatre_of_blood_hard_mode",
                   "future_boss"]
        player = {"latestSnapshot":{"data":{"bosses":{m:{"metric":m,"kills":-1} for m in metrics}}}}
        boss = w.eligible_metrics(player,"BOTW")
        raid = w.eligible_metrics(player,"ROTW")
        self.assertEqual(set(boss),{"phantom_muspah","future_boss"})
        self.assertEqual(set(raid),set(metrics)-set(boss))
        self.assertEqual(w.resolve_metric("CoX CM",raid),"chambers_of_xeric_challenge_mode")
        self.assertEqual(w.resolve_metric("TFA",raid),"the_fractured_archive")
        self.assertEqual(w.resolve_metric("Phantom Muspah",boss),"phantom_muspah")
        self.assertIsNone(w.resolve_metric("TFA",boss))
        self.assertIsNone(w.resolve_metric("Phantom Muspah",raid))
        self.assertIsNone(w.resolve_metric("unknown",boss))
        with self.assertRaises(ValueError):
            w.eligible_metrics({},"BOTW")

    def test_selection_deadline_and_duplicate_guard(self):
        end = w.parse_time("2026-12-11T20:00:00Z")
        self.assertEqual(w.selection_deadline(end).isoformat(),"2026-12-13T09:00:00-05:00")
        summer = w.parse_time("2027-07-09T19:00:00Z")
        self.assertEqual(w.selection_deadline(summer).isoformat(),"2027-07-11T09:00:00-04:00")
        with tempfile.TemporaryDirectory() as directory, patch.object(w,"DB",os.path.join(directory,"test.db")):
            w.initialize()
            self.assertTrue(w.reserve_selection(123,55,"nex",end))
            self.assertFalse(w.reserve_selection(123,55,"zulrah",end))
            w.initialize()
            self.assertEqual(w.selection_row(123)["metric"],"nex")
            w.selection_posted(123,42)
            self.assertEqual(w.selection_row(123)["post_state"],"sent")
            self.assertEqual(w.selection_row(123)["message_id"],42)

    def test_public_winner_pair_requires_same_completed_window(self):
        boss = dict(id=123, title="Phantom Muspah BOTW~", groupId=w.GROUP, type="classic",
                    startsAt="2026-12-07T20:00:00Z", endsAt="2026-12-11T20:00:00Z")
        raid = dict(boss, id=456, title="TFA~ ROTW")
        end = w.parse_time(boss["endsAt"])
        self.assertEqual(w.completed_pairs([boss,raid],end),[(end,{"BOTW":123,"ROTW":456})])
        self.assertEqual(w.completed_pairs([boss,raid],end-dt.timedelta(seconds=1)),[])
        self.assertEqual(w.completed_pairs([boss,raid,dict(raid,id=789)],end),[])
        self.assertEqual(w.completed_pairs([boss,dict(raid,startsAt="2026-12-08T20:00:00Z")],end),[])

    def test_public_announcement_persists_and_does_not_expose_claim_data(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(w,"DB",os.path.join(directory,"test.db")):
            w.initialize()
            self.assertTrue(w.reserve_announcement(123,456))
            w.announcement_posted(123,456,999)
            w.initialize()
            self.assertEqual(w.announcement_row(123,456)['number'],1)
            self.assertEqual(w.announcement_row(123,456)['message_id'],999)
            self.assertTrue(w.reserve_announcement(321,654))
            self.assertEqual(w.announcement_row(321,654)['number'],2)
            self.assertFalse(w.reserve_announcement(123,456))
            self.assertFalse(w.reserve_announcement(123,789))
            self.assertFalse(w.reserve_announcement(321,456))
        boss = dict(competition_id=123,title="Phantom Muspah BOTW~",discord_id=55,gain=327,ticket_id=999)
        raid = dict(competition_id=456,title="TFA~ ROTW",discord_id=66,gain=42,ticket_id=888)
        card = w.public_winners_card(boss,raid)
        self.assertEqual(card.title,"Weekly Winners")
        self.assertEqual(len(card.fields),2)
        self.assertIn("**Phantom Muspah**",card.fields[0].value)
        self.assertIn("<@55> · **327 KC**",card.fields[0].value)
        self.assertIn("competitions/456",card.fields[1].value)
        self.assertNotIn("999",str(card.to_dict()))
        self.assertNotIn("888",str(card.to_dict()))

    def test_top_three_podium(self):
        detail = {"metrics":[{"metric":"nex"}],"participantCount":4,
                  "participations":[participant(1,10,"nex"),participant(2,30,"nex"),
                                    participant(3,20,"nex"),participant(4,5,"nex")]}
        ranked = w.ranked_players(detail)
        self.assertEqual([p[0] for p in ranked],[30,20,10,5])
        boss = dict(competition_id=123,title="Nex BOTW",discord_id=55,gain=30)
        raid = dict(boss,competition_id=456,title="TFA ROTW")
        card = w.public_winners_card(boss,raid,{123:ranked,456:ranked})
        for field in card.fields:
            self.assertIn("<:pb1:1572259759548272752> <@55> · **30 KC**",field.value)
            self.assertIn("<:pb2:1572259827885940928> player3 · **20 KC**",field.value)
            self.assertIn("<:pb3:1572260053191491634> player1 · **10 KC**",field.value)
            self.assertNotIn("player4",field.value)

    def test_weekend_followups_and_deadline(self):
        end = w.parse_time("2026-12-11T20:00:00Z")
        saturday = w.parse_time("2026-12-12T14:00:00Z")
        sunday = w.parse_time("2026-12-13T14:00:00Z")
        self.assertIsNone(w.due_followup(end,saturday-dt.timedelta(seconds=1),False,"sent"))
        self.assertEqual(w.due_followup(end,saturday,False,"sent"),"reminder")
        self.assertIsNone(w.due_followup(end,saturday,True,"sent"))
        self.assertIsNone(w.due_followup(end,saturday,False,"review"))
        self.assertEqual(w.due_followup(end,sunday,False,"sent"),"fallback")
        self.assertEqual(w.due_followup(end,sunday,False,"review"),"fallback")
        self.assertIsNone(w.due_followup(end,sunday,True,"sent"))
        self.assertIsNone(w.due_followup(end,sunday+dt.timedelta(days=1),False,"sent"))

    def test_followup_deduplication_survives_restart(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(w,"DB",os.path.join(directory,"test.db")):
            w.initialize()
            self.assertTrue(w.reserve_followup(123,"reminder"))
            self.assertFalse(w.reserve_followup(123,"reminder"))
            w.followup_done(123,"reminder")
            w.initialize()
            self.assertFalse(w.reserve_followup(123,"reminder"))
            self.assertTrue(w.reserve_followup(123,"fallback"))
            self.assertFalse(w.reserve_followup(123,"fallback"))
            with self.assertRaises(ValueError):
                w.reserve_followup(123,"invalid")


class WinnerWorkflowIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_combined_selection_waits_and_posts_once(self):
        end = w.parse_time("2026-12-11T20:00:00Z")
        now = end+dt.timedelta(hours=1)
        recipient = SimpleNamespace(id=w.HOKAGE_ID)
        channel = SimpleNamespace(send=AsyncMock(return_value=SimpleNamespace(id=999)),
            permissions_for=lambda member:SimpleNamespace(view_channel=True))
        guild = SimpleNamespace(fetch_member=AsyncMock(return_value=recipient))
        with tempfile.TemporaryDirectory() as directory, patch.object(w,"DB",os.path.join(directory,"test.db")):
            w.initialize()
            for cid,kind,pid,uid in ((123,"BOTW",7,55),(456,"ROTW",8,66)):
                w.save_observation(cid,kind,kind,end,(30,pid,"player"),uid,now)
            w.reserve_announcement(123,456)
            w.announcement_posted(123,456,777)
            cog=w.WeeklyPrizeClaims(Mock())
            cog.planning_channel=AsyncMock(return_value=channel)
            w.reserve_selection(456,66,"theatre_of_blood",now,recorded=True)
            await cog.combined_selection_handoffs(guild,now)
            channel.send.assert_not_awaited()
            self.assertTrue(w.selection_confirmed(w.selection_row(456)))
            w.reserve_selection(123,55,"nex",now,recorded=True)
            await cog.combined_selection_handoffs(guild,now)
            channel.send.assert_not_awaited()
            saturday = w.weekly_creation_at(end)
            self.assertEqual(saturday, w.parse_time("2026-12-12T14:00:00Z"))
            cog.ensure_next_wom = AsyncMock(return_value={"BOTW":1001,"ROTW":1002})
            cog.publish_next_week = AsyncMock(return_value=1003)
            await cog.combined_selection_handoffs(guild,saturday-dt.timedelta(seconds=1))
            channel.send.assert_not_awaited()
            cog.ensure_next_wom.assert_not_awaited()
            guild.id = w.GUILD
            await cog.combined_selection_handoffs(guild,saturday)
            channel.send.assert_awaited_once()
            cog.ensure_next_wom.assert_awaited_once()
            cog.publish_next_week.assert_awaited_once()
            self.assertEqual(channel.send.await_args.kwargs["content"],"Upcoming WOM competitions verified.")
            self.assertEqual(channel.send.await_args.kwargs["allowed_mentions"].users,False)
            card=channel.send.await_args.kwargs["embed"]
            self.assertIn("Nex",card.fields[0].value)
            self.assertIn("Theatre of Blood",card.fields[1].value)
            self.assertEqual(w.selection_row(123)["message_id"],999)
            self.assertEqual(w.selection_row(456)["message_id"],999)
            w.initialize()
            cog.bot.user.id = 77
            channel.fetch_message = AsyncMock(return_value=SimpleNamespace(id=999,author=SimpleNamespace(id=77),
                embeds=[card],content="Upcoming WOM competitions verified.",edit=AsyncMock()))
            await cog.combined_selection_handoffs(guild,saturday)
            self.assertEqual(channel.send.await_count,1)
            channel.fetch_message.return_value.edit.assert_not_awaited()
            cog.ensure_next_wom.reset_mock()
            cog.planning_channel.side_effect=RuntimeError("planning channel unavailable")
            await cog.combined_selection_handoffs(guild,saturday+dt.timedelta(minutes=15))
            cog.ensure_next_wom.assert_awaited_once()

    async def test_failed_automatic_creation_posts_silent_review_once(self):
        end = w.parse_time("2026-12-11T20:00:00Z")
        now = w.weekly_creation_at(end)
        recipient = SimpleNamespace(id=w.HOKAGE_ID)
        channel = SimpleNamespace(send=AsyncMock(return_value=SimpleNamespace(id=999)),
            permissions_for=lambda member:SimpleNamespace(view_channel=True))
        guild = SimpleNamespace(id=w.GUILD,fetch_member=AsyncMock(return_value=recipient))
        with tempfile.TemporaryDirectory() as directory, patch.object(w,"DB",os.path.join(directory,"test.db")):
            w.initialize()
            for cid,kind,pid,uid,metric in ((123,"BOTW",7,55,"nex"),(456,"ROTW",8,66,"theatre_of_blood")):
                w.save_observation(cid,kind,kind,end,(30,pid,"player"),uid,end)
                w.reserve_selection(cid,uid,metric,end,recorded=True)
            w.reserve_announcement(123,456)
            w.announcement_posted(123,456,777)
            cog = w.WeeklyPrizeClaims(SimpleNamespace(user=SimpleNamespace(id=77)))
            cog.planning_channel = AsyncMock(return_value=channel)
            cog.ensure_next_wom = AsyncMock(side_effect=RuntimeError("test upstream failure"))
            cog.publish_next_week = AsyncMock()
            await cog.combined_selection_handoffs(guild,now-dt.timedelta(seconds=1))
            channel.send.assert_not_awaited()
            await cog.combined_selection_handoffs(guild,now)
            channel.send.assert_awaited_once()
            sent = channel.send.await_args.kwargs
            self.assertNotIn(f"<@{w.HOKAGE_ID}>",sent["content"])
            self.assertFalse(sent["allowed_mentions"].users)
            guild.fetch_member.assert_not_awaited()
            self.assertIn("Check existing WOM competitions",sent["content"])
            cog.publish_next_week.assert_not_awaited()
            channel.fetch_message = AsyncMock(return_value=SimpleNamespace(id=999,
                author=SimpleNamespace(id=77),embeds=[sent["embed"]],content=sent["content"],edit=AsyncMock()))
            await cog.combined_selection_handoffs(guild,now+dt.timedelta(minutes=15))
            self.assertEqual(channel.send.await_count,1)
            channel.fetch_message.return_value.edit.assert_not_awaited()

    async def test_saturday_creation_only_with_both_selections_and_existing_reconciliation(self):
        end=w.parse_time("2026-12-18T20:00:00Z")
        due=w.weekly_creation_at(end)
        start,finish=w.next_competition_window(end)
        rows=[dict(competition_id=123,kind="BOTW",end_at=end.isoformat(),discord_id=55),
              dict(competition_id=456,kind="ROTW",end_at=end.isoformat(),discord_id=66)]
        selections=[dict(discord_id=55,metric="nex",post_state="recorded"),
                    dict(discord_id=66,metric="theatre_of_blood",post_state="recorded")]
        candidates=[dict(id=1001,title="BOTW | Nex",groupId=w.GROUP,type="classic",startsAt=start.isoformat(),
                         endsAt=finish.isoformat(),metrics=[{"metric":"nex"}]),
                    dict(id=1002,title="ROTW | Theatre of Blood",groupId=w.GROUP,type="classic",
                         startsAt=start.isoformat(),endsAt=finish.isoformat(),metrics=[{"metric":"theatre_of_blood"}])]
        bot=SimpleNamespace(http_session=SimpleNamespace(post=Mock()))
        cog=w.WeeklyPrizeClaims(bot)
        cog.get=AsyncMock(side_effect=lambda path,*args: candidates if "/groups/" in path else
                          next(c for c in candidates if path.endswith(str(c["id"]))))
        with tempfile.TemporaryDirectory() as directory, patch.object(w,"DB",os.path.join(directory,"test.db")), patch.dict(os.environ,{"WOM_AUTO_CREATE_ENABLED":"true","WOM_WINNER_PREFLIGHT_ONLY":"false","WOM_GROUP_VERIFICATION_CODE":"test-only"}):
            w.initialize()
            self.assertEqual(await cog.ensure_next_wom(rows,selections,due-dt.timedelta(seconds=1)),{})
            self.assertEqual(await cog.ensure_next_wom(rows,[selections[0],None],due),{})
            self.assertEqual(await cog.ensure_next_wom([],[],due),{})
            cog.get.assert_not_awaited()
            self.assertEqual(await cog.ensure_next_wom(rows,selections,due),{"BOTW":1001,"ROTW":1002})
            self.assertEqual(await cog.ensure_next_wom(rows,selections,due+dt.timedelta(hours=1)),{"BOTW":1001,"ROTW":1002})
            bot.http_session.post.assert_not_called()
            with w.sqlite3.connect(w.DB) as c:
                self.assertEqual(c.execute("SELECT COUNT(*) FROM weekly_wom_creation WHERE state='verified'").fetchone()[0],2)

    async def test_combined_selection_deadline_and_legacy_edit(self):
        end = w.parse_time("2026-12-11T20:00:00Z")
        now = w.selection_deadline(end)
        recipient = SimpleNamespace(id=w.HOKAGE_ID)
        old = SimpleNamespace(id=888,author=SimpleNamespace(id=77),edit=AsyncMock(),
            content=f"<@{w.HOKAGE_ID}> Please create the upcoming WOM competition.",
            embeds=[w.discord.Embed(title="Next ROTW | Theatre Of Blood",url=f"{w.BASE}456")])
        channel=SimpleNamespace(send=AsyncMock(),fetch_message=AsyncMock(return_value=old),
            permissions_for=lambda member:SimpleNamespace(view_channel=True))
        guild=SimpleNamespace(fetch_member=AsyncMock(return_value=recipient))
        with tempfile.TemporaryDirectory() as directory, patch.object(w,"DB",os.path.join(directory,"test.db")):
            w.initialize()
            for cid,kind,pid,uid in ((123,"BOTW",7,55),(456,"ROTW",8,66)):
                w.save_observation(cid,kind,kind,end,(30,pid,"player"),uid,end)
            w.reserve_announcement(123,456)
            w.announcement_posted(123,456,777)
            w.reserve_selection(456,66,"theatre_of_blood",end)
            w.selection_posted(456,888)
            cog=w.WeeklyPrizeClaims(SimpleNamespace(user=SimpleNamespace(id=77)))
            cog.planning_channel=AsyncMock(return_value=channel)
            await cog.combined_selection_handoffs(guild,now-dt.timedelta(seconds=1))
            old.edit.assert_not_awaited()
            await cog.combined_selection_handoffs(guild,now)
            old.edit.assert_awaited_once()
            self.assertIn("Staff may choose",old.edit.await_args.kwargs["embed"].fields[0].value)
            channel.send.assert_not_awaited()
            await cog.combined_selection_handoffs(guild,now)
            self.assertEqual(old.edit.await_count,1)

    async def test_official_notice_bypasses_delay_but_requires_api_and_link(self):
        end = w.parse_time("2026-12-11T20:00:00Z")
        row = dict(id=123,title="Nex BOTW",groupId=w.GROUP,type="classic",
                    startsAt="2026-12-07T20:00:00Z",endsAt=end.isoformat(),
                    metrics=[{"metric":"nex"}],participantCount=1,
                    participations=[participant(7,30,"nex")])
        guild = SimpleNamespace(fetch_member=AsyncMock(return_value=SimpleNamespace(bot=False)))
        with tempfile.TemporaryDirectory() as directory, patch.object(w,"DB",os.path.join(directory,"test.db")), patch.dict(os.environ,{"WOM_WINNER_CLAIMS_WRITE":"true"}), patch.object(w,"linked_discord_id",return_value=55), patch.object(w,"has_novus_member_role",return_value=True):
            w.initialize()
            cog = w.WeeklyPrizeClaims(Mock())
            cog.get = AsyncMock(return_value=row)
            now = end+dt.timedelta(minutes=1)
            await cog.review_competition(guild,row,now,ended_notice=end-dt.timedelta(seconds=1))
            self.assertIsNone(w.claim_row(123))
            await cog.review_competition(guild,row,now,ended_notice=end)
            cog.get.assert_awaited_once_with("/competitions/123")
            self.assertEqual(w.claim_row(123)["dm_state"],"ready")

    async def test_two_observations_events_posts_only_once_no_dm(self):
        end = w.parse_time("2026-12-11T20:00:00Z")
        boss = dict(id=123,title="Nex BOTW",groupId=w.GROUP,type="classic",
                    startsAt="2026-12-07T20:00:00Z",endsAt=end.isoformat(),
                    metrics=[{"metric":"nex"}],participantCount=1,
                    participations=[participant(7,30,"nex")])
        raid = dict(boss,id=456,title="TFA ROTW",metrics=[{"metric":"the_fractured_archive"}],
                    participations=[participant(8,40,"the_fractured_archive")])
        members = {55:SimpleNamespace(id=55,mention='<@55>',bot=False,send=AsyncMock()),
                   66:SimpleNamespace(id=66,mention='<@66>',bot=False,send=AsyncMock())}
        role = SimpleNamespace(id=w.EVENTS_ROLE_ID, mention=f"<@&{w.EVENTS_ROLE_ID}>", mentionable=True)
        class FakeTextChannel:
            id = w.EVENTS_CHANNEL_ID
            guild = SimpleNamespace(id=w.GUILD)
            send = AsyncMock(return_value=SimpleNamespace(id=999))
            fetch_message = AsyncMock(return_value=SimpleNamespace(id=999,author=SimpleNamespace(id=77),edit=AsyncMock(),components=[],content="",embeds=[]))
            def permissions_for(self, member):
                return SimpleNamespace(view_channel=True,send_messages=True,embed_links=True)
        general = FakeTextChannel()
        guild = SimpleNamespace(id=w.GUILD,me=object(),get_role=lambda rid:role if rid==w.EVENTS_ROLE_ID else None,
            fetch_member=AsyncMock(side_effect=lambda uid:members[uid]),
            fetch_channel=AsyncMock(return_value=general))
        with tempfile.TemporaryDirectory() as directory, patch.object(w,"DB",os.path.join(directory,"test.db")), patch.dict(os.environ,{"WOM_WINNER_CLAIMS_WRITE":"true","WOM_WINNER_SELECTION_ENABLED":"true","WOM_WINNER_ANNOUNCEMENTS_ENABLED":"true"}), patch.object(w,"linked_discord_id",side_effect=lambda pid:{7:55,8:66}[pid]), patch.object(w,"has_novus_member_role",return_value=True), patch.object(w.discord,"TextChannel",FakeTextChannel):
            w.initialize()
            cog = w.WeeklyPrizeClaims(Mock())
            cog.get = AsyncMock(side_effect=lambda path:{"/competitions/123":boss,"/competitions/456":raid}[path])
            for row in (boss,raid):
                await cog.review_competition(guild,row,end+dt.timedelta(minutes=29))
                await cog.review_competition(guild,row,end+dt.timedelta(minutes=30))
            for member in members.values():
                member.send.assert_not_awaited()
            general.send.assert_not_awaited()
            for row in (boss,raid):
                await cog.review_competition(guild,row,end+dt.timedelta(minutes=45))
            general.send.assert_not_awaited()
            await cog.announce_winners(guild,[boss,raid],end+dt.timedelta(minutes=29))
            general.send.assert_not_awaited()
            await cog.announce_winners(guild,[boss,raid],end+dt.timedelta(minutes=45))
            self.assertEqual(general.send.await_count,1)
            view=general.send.await_args.kwargs["view"]
            self.assertEqual(view.children[0].content,role.mention)
            self.assertEqual(general.send.await_args.kwargs['allowed_mentions'].to_dict(),{'roles':[w.EVENTS_ROLE_ID],'parse':[]})
            self.assertEqual([item.item.label for item in view.walk_children() if isinstance(item,w.discord.ui.DynamicItem)],
                             ["Select Next Boss","Claim Reward","Select Next Raid","Claim Reward"])
            for member in members.values():
                member.send.assert_not_awaited()
            self.assertEqual(w.claim_row(123)["dm_state"],"sent")
            self.assertEqual(w.claim_row(456)["dm_state"],"sent")
            w.initialize()
            restarted=w.WeeklyPrizeClaims(SimpleNamespace(user=SimpleNamespace(id=77)))
            restarted.get = cog.get
            w.update_state(123,'ticket_state','none','created')
            w.reserve_selection(456,66,'the_fractured_archive',end)
            w.selection_posted(456,1234)
            for row in (boss,raid):
                await restarted.review_competition(guild,row,end+dt.timedelta(hours=1))
            for member in members.values():
                member.send.assert_not_awaited()
            await restarted.announce_winners(guild,[boss,raid],end+dt.timedelta(hours=1))
            self.assertEqual(general.send.await_count,1)

            general.fetch_message.assert_awaited_once_with(999)
            edited = general.fetch_message.return_value.edit
            edited.assert_awaited_once()
            layout = edited.await_args.kwargs["view"]
            self.assertIsInstance(layout,w.discord.ui.LayoutView)
            self.assertEqual(layout.children[0].content,role.mention)
            self.assertEqual(edited.await_args.kwargs['allowed_mentions'].to_dict(),{'parse':[]})
            self.assertEqual(layout.children[1].children[0].content,"## Weekly Winners #1")
            deadline=w.selection_deadline(end)
            self.assertEqual(layout.children[1].children[1].content,
                             f"First-place winners: claim your reward and select next week's activity below.\n-# Selection deadline: <t:{int(deadline.timestamp())}:f>")
            buttons = [item.item for item in layout.walk_children() if isinstance(item,w.discord.ui.DynamicItem)]
            self.assertEqual([b.disabled for b in buttons],[False,True,True,False])

            # Round trip through real Discord component models. Returned numeric
            # component IDs/defaults must not trigger another edit.
            message=general.fetch_message.return_value
            from discord.components import _component_factory
            payload=layout.to_components()
            def assign_ids(component):
                component["id"]=123
                for child in component.get("components", []):
                    assign_ids(child)
            for component in payload:
                assign_ids(component)
            message.components=[_component_factory(c) for c in payload]
            self.assertTrue(w.winner_message_matches(message,layout))
            edited.reset_mock()
            await restarted.announce_winners(guild,[boss,raid],end+dt.timedelta(hours=1,minutes=15))
            edited.assert_not_awaited()

            # Exact deadline: only the unselected activity button expires.
            await restarted.announce_winners(guild,[boss,raid],deadline)
            edited.assert_awaited_once()
            expired=edited.await_args.kwargs["view"]
            buttons=[item.item for item in expired.walk_children() if isinstance(item,w.discord.ui.DynamicItem)]
            self.assertEqual([b.label for b in buttons],
                             ["Selection Closed","Reward Claimed","Selection Confirmed","Claim Reward"])
            self.assertEqual([b.disabled for b in buttons],[True,True,True,False])
            self.assertEqual(general.send.await_count,1)


class ActivityPaginationTests(unittest.IsolatedAsyncioTestCase):
    async def test_all_metrics_reachable_and_labels(self):
        metrics=[f"boss_{n:02}" for n in range(62)]
        cog=SimpleNamespace(authorized_selection=Mock(return_value={"kind":"BOTW"}),confirm_selection=AsyncMock())
        seen=[]
        for page in range(3):
            view=w.ActivityPicker(cog,123,metrics,page)
            picker,previous,next_page=view.children
            seen.extend(option.value for option in picker.options)
            self.assertEqual(picker.placeholder,f"Select activity (Page {page+1} of 3)")
            self.assertEqual(previous.label,"Previous Page")
            self.assertEqual(next_page.label,"Next Page")
            self.assertEqual(previous.disabled,page==0)
            self.assertEqual(next_page.disabled,page==2)
            if page<2:
                interaction=SimpleNamespace(response=SimpleNamespace(edit_message=AsyncMock()))
                await next_page.callback(interaction)
                self.assertEqual(interaction.response.edit_message.await_args.kwargs["view"].page,page+1)
        self.assertEqual(seen,metrics)

    async def test_single_page_and_expired_interaction(self):
        cog=SimpleNamespace(authorized_selection=Mock(return_value=None),confirm_selection=AsyncMock())
        view=w.ActivityPicker(cog,123,["nex"])
        self.assertEqual(len(view.children),1)
        self.assertEqual(view.children[0].placeholder,"Select activity (Page 1 of 1)")
        interaction=SimpleNamespace(response=SimpleNamespace(send_message=AsyncMock()))
        await view.children[0].callback(interaction)
        interaction.response.send_message.assert_awaited_once()
        cog.confirm_selection.assert_not_awaited()
        with self.assertRaises(ValueError):
            w.ActivityPicker(cog,123,[])


class PayoutArchiveRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_layout_migrates_unpaid_claim_once_without_payment(self):
        class FakeChannel:
            id = 42
            category_id = w.CATEGORY
            topic = w.legacy_claim_topic(123, 55)

            async def history(self, **kwargs):
                yield message

            async def edit(self, **kwargs):
                self.topic = kwargs["topic"]

        channel = FakeChannel()
        guild = SimpleNamespace(id=w.GUILD, fetch_channel=AsyncMock(return_value=channel),
                                fetch_member=AsyncMock(return_value=SimpleNamespace(id=55)))
        channel.guild = guild
        channel.fetch_message = AsyncMock()
        bot = SimpleNamespace(user=SimpleNamespace(id=77))
        cog = w.WeeklyPrizeClaims(bot)
        with tempfile.TemporaryDirectory() as directory, patch.object(
                w, "DB", os.path.join(directory, "test.db")), patch.object(
                w.discord, "TextChannel", FakeChannel), patch.object(w,"private_ticket",return_value=True):
            w.initialize()
            now = dt.datetime.now(w.UTC)
            w.save_observation(123, "BOTW", "Nex BOTW", now, (10, 7, "player7"), 55, now)
            with w.sqlite3.connect(w.DB) as db:
                db.execute("UPDATE weekly_prize_claims SET ticket_state='created',ticket_id=42 WHERE competition_id=123")
            row = w.claim_row(123)
            button = SimpleNamespace(custom_id="novus:weeklypayout:123",label="Confirm Reward Delivery",
                                     style=w.discord.ButtonStyle.success,disabled=False)
            message = SimpleNamespace(id=99,author=bot.user,webhook_id=None,attachments=[],
                                      embeds=[w.legacy_reward_claim_card(row,"<@55>")],
                                      content=" ".join(f"<@&{rid}>" for rid in w.REWARD_PING_STAFF),
                                      components=[SimpleNamespace(children=[button])])
            async def edit_message(**kwargs):
                message.content = kwargs["content"] or ""
                message.embeds = [kwargs["embed"]]
                button.label = kwargs["view"].children[0].item.label
            message.edit = AsyncMock(side_effect=edit_message)
            channel.fetch_message.return_value = message

            await cog.refresh_open_reward_claims(guild)
            self.assertEqual(channel.topic,w.reward_claim_topic("BOTW",123))
            self.assertEqual(message.content,"")
            self.assertEqual(button.label,"Confirm Delivery")
            self.assertIsNone(w.payout_row(123))
            self.assertEqual(w.claim_row(123)["ticket_id"],42)
            self.assertEqual(w.claim_row(123)["ticket_state"],"created")
            await cog.refresh_open_reward_claims(guild)
            message.edit.assert_awaited_once()
            # Paid-but-not-archived tickets stay untouched even with legacy topics.
            channel.topic = w.legacy_claim_topic(123,55)
            with w.sqlite3.connect(w.DB) as db:
                db.execute("INSERT INTO weekly_payouts VALUES (?,?,?)",(123,56,now.isoformat()))
            await cog.refresh_open_reward_claims(guild)
            message.edit.assert_awaited_once()

    async def test_payout_authorization_receipt_and_archive_retry(self):
        # Simulate the archive adapter failing before a verified closure.
        # Recording payment must remain idempotent and the receipt must be reused.
        class FakeMember:
            def __init__(self, uid, roles):
                self.id = uid
                self.roles = [SimpleNamespace(id=rid) for rid in roles]

        class FakeChannel:
            def __init__(self):
                self.messages = []
                self.send = AsyncMock(side_effect=self.create_message)
                self.fetch_message = AsyncMock(side_effect=self.fetch)

            async def create_message(self, content, **kwargs):
                message = SimpleNamespace(id=99, author=SimpleNamespace(id=77), content=content)
                self.messages.append(message)
                return message

            async def fetch(self, mid):
                return next(message for message in self.messages if message.id == mid)

            async def history(self, **kwargs):
                for message in reversed(self.messages):
                    yield message

        channel = FakeChannel()
        guild = SimpleNamespace(id=w.GUILD)
        native = SimpleNamespace(production=True, archive_reward_claim=AsyncMock(
            side_effect=[RuntimeError("archive unavailable"), None]))
        bot = SimpleNamespace(user=SimpleNamespace(id=77), get_cog=Mock(return_value=native))
        cog = w.WeeklyPrizeClaims(bot)
        cog.refresh_announcement = AsyncMock()
        staff_role = next(iter(w.PAYOUT_STAFF))

        def interaction(uid, roles, channel_id=42, guild_id=w.GUILD):
            return SimpleNamespace(user=FakeMember(uid, roles), guild_id=guild_id,
                guild=guild, channel_id=channel_id, channel=channel,
                response=SimpleNamespace(defer=AsyncMock()),
                followup=SimpleNamespace(send=AsyncMock()))

        with tempfile.TemporaryDirectory() as directory, patch.object(
                w, "DB", os.path.join(directory, "test.db")), patch.object(
                w.discord, "Member", FakeMember), patch.dict(os.environ, {
                    "WOM_WINNER_PREFLIGHT_ONLY": "false",
                    "WOM_WINNER_CLAIMS_ENABLED": "true",
                    "WOM_WINNER_CLAIMS_WRITE": "true",
                    "NATIVE_REWARD_ARCHIVE_ENABLED": "true"}):
            w.initialize()
            now = dt.datetime.now(w.UTC)
            w.save_observation(123, "BOTW", "Nex BOTW", now, (10, 7, "player7"), 55, now)
            with w.sqlite3.connect(w.DB) as db:
                db.execute("UPDATE weekly_prize_claims SET ticket_state='created', ticket_id=42 WHERE competition_id=123")

            for denied in (interaction(56, []), interaction(55, [staff_role]),
                           interaction(56, [staff_role], channel_id=43),
                           interaction(56, [staff_role], guild_id=1)):
                await cog.confirm_payout(denied, 123)
                self.assertIsNone(w.payout_row(123))
            with patch.dict(os.environ, {"WOM_WINNER_CLAIMS_ENABLED":"false"}):
                await cog.confirm_payout(interaction(56, [staff_role]), 123)
                self.assertIsNone(w.payout_row(123))
            channel.send.assert_not_awaited()
            native.archive_reward_claim.assert_not_awaited()

            await cog.confirm_payout(interaction(56, [staff_role]), 123)
            original = w.payout_row(123)
            self.assertEqual(original[0], 56)
            self.assertEqual(w.claim_row(123)["ticket_state"], "created")
            self.assertEqual(channel.send.await_count, 1)
            native.archive_reward_claim.assert_awaited_once_with(guild, 56, 123, 55, 42)

            # A different moderator can retry closure but cannot replace the
            # original payout receipt or create another payment record.
            await cog.confirm_payout(interaction(57, [staff_role]), 123)
            self.assertEqual(w.payout_row(123), original)
            self.assertEqual(w.claim_row(123)["ticket_state"], "closed")
            self.assertEqual(channel.send.await_count, 1)
            self.assertEqual(native.archive_reward_claim.await_count, 2)

            await cog.confirm_payout(interaction(57, [staff_role]), 123)
            self.assertEqual(native.archive_reward_claim.await_count, 2)
            self.assertEqual(channel.send.await_count, 1)


class WorkflowSwitchTests(unittest.TestCase):
    def test_diagnostics_report_only_boolean_switches(self):
        with patch.dict(os.environ, {"WOM_WINNER_CLAIMS_ENABLED":"true","WOM_WINNER_CLAIMS_WRITE":"false","WOM_API_KEY":"example-secret"}, clear=True):
            flags=w.workflow_flags()
            self.assertTrue(flags["WOM_WINNER_CLAIMS_ENABLED"])
            self.assertFalse(flags["WOM_WINNER_CLAIMS_WRITE"])
            self.assertTrue(all(type(value) is bool for value in flags.values()))
            self.assertNotIn("WOM_API_KEY",flags)


class RetiredWinnerHarnessTests(unittest.TestCase):
    def test_retired_discord_winner_harness_not_shipped(self):
        from pathlib import Path
        root=Path(w.__file__).parent
        self.assertFalse((root/"winner_test_claims.py").exists())
        self.assertFalse((root/"winner_test_cog.py").exists())
