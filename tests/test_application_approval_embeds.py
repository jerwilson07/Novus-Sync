import unittest
from types import SimpleNamespace

from cogs.application_cog import (
    approval_welcome_embed, approval_welcome_matches, approval_welcome_body,
    compact_trial_grant_notice, is_trial_grant_notice,
    full_member_welcome, graduation_welcome, TRIAL_OFFER_PATHWAYS,
)


class RecordedWelcomeLayoutTests(unittest.IsolatedAsyncioTestCase):
    async def test_existing_cards_edit_in_place_without_mentions_or_approval(self):
        from unittest.mock import AsyncMock
        from cogs.application_cog import ApplicationCog
        from novus_channels import COX_GUIDE_CHANNEL, WELCOME_CHANNELS
        import discord

        guides = [f"<#{COX_GUIDE_CHANNEL}>"] + [
            f"<#{WELCOME_CHANNELS[name]}>" for name in ("tob-guide", "toa-guide", "tfa-guide")
        ]
        cog = SimpleNamespace(bot=SimpleNamespace(user=SimpleNamespace(id=999)))
        for trial in (False, True):
            title = "## Trial Membership Granted" if trial else "## NOVUS | Membership Granted"
            original = title + "\n\n### Getting Started\n**Raid Guides:** " + " • ".join(guides)
            original += "\n\n-# PvM is split by default. FFA requires unanimous agreement before starting; the requester must retain proof."
            card = discord.Embed(description=original, color=0xD2AA7A)
            msg = SimpleNamespace(id=456, author=SimpleNamespace(id=999), reference=None,
                                  content="<@123>", embeds=[card])
            async def edit(**kwargs):
                msg.embeds = [kwargs["embed"]]
            msg.edit = AsyncMock(side_effect=edit)
            ch = SimpleNamespace(id=321, fetch_message=AsyncMock(return_value=msg))
            self.assertTrue(await ApplicationCog.refresh_recorded_welcome_layout(
                cog, ch, 789, 123, 456, trial=trial))
            self.assertIn("**Raid Guides**\n" + "\n".join(guides), msg.embeds[0].description)
            self.assertNotIn("FFA", msg.embeds[0].description)
            self.assertEqual(msg.embeds[0].color.value, 0xD2AA7A)
            msg.edit.assert_awaited_once()
            self.assertNotIn("content", msg.edit.await_args.kwargs)
            self.assertFalse(await ApplicationCog.refresh_recorded_welcome_layout(
                cog, ch, 789, 123, 456, trial=trial))
            msg.author.id = 111
            msg.embeds = [card]
            self.assertFalse(await ApplicationCog.refresh_recorded_welcome_layout(
                cog, ch, 789, 123, 456, trial=trial))
            msg.edit.assert_awaited_once()


class ApplicationApprovalEmbedTests(unittest.TestCase):
    def test_all_trial_paths_preserve_details_and_legacy_detection(self):
        guild = SimpleNamespace(emojis=[])
        for pathway in ("kc", "rpp", "raidtrial"):
            with self.subTest(pathway=pathway):
                body = compact_trial_grant_notice(
                    "<@123>\n**Trial Membership Granted**\n"
                    f"**Pathway:** {TRIAL_OFFER_PATHWAYS[pathway]}\n"
                    "**Deadline:** <t:1900000000:D>", guild)
                content, card = approval_welcome_embed(body, 123)
                self.assertEqual(content, "<@123>")
                self.assertEqual(card.color.value, 0xD2AA7A)
                self.assertTrue(card.description.startswith("## Trial Membership Granted"))
                self.assertIn("### Next Steps", card.description)
                self.assertIn("### Getting Started", card.description)
                self.assertIn("<t:1900000000:D>", card.description)
                self.assertIn(TRIAL_OFFER_PATHWAYS[pathway], card.description)
                self.assertIn("`RuneProfile`", card.description)
                if pathway == "rpp":
                    self.assertIn("`/rpp`", card.description)
                if pathway == "raidtrial":
                    self.assertIn("`/vouches`", card.description)
                self.assertLessEqual(len(card.description), 4096)
                new = SimpleNamespace(content=content, embeds=[card])
                old = SimpleNamespace(content=body, embeds=[])
                self.assertTrue(is_trial_grant_notice(approval_welcome_body(old), 123))
                self.assertTrue(is_trial_grant_notice(approval_welcome_body(new), 123))
                self.assertFalse(is_trial_grant_notice(approval_welcome_body(new), 456))
                self.assertTrue(approval_welcome_matches(new, content, card))
                self.assertFalse(approval_welcome_matches(old, content, card))

    def test_full_member_keeps_current_rank_and_resources(self):
        body = full_member_welcome(SimpleNamespace(emojis=[]), 123)
        content, card = approval_welcome_embed(body, 123)
        self.assertEqual(content, "<@123>")
        self.assertTrue(card.description.startswith("## NOVUS | Membership Granted"))
        self.assertIn("**Rank:** <:Squire:1533593757369237686> Squire", card.description)
        self.assertIn("### Getting Started", card.description)
        self.assertIn("`346`", card.description)
        self.assertEqual(card.description.count("`346`"), 1)
        self.assertNotIn("See you on", card.description)
        self.assertNotIn("\n\n\n### Getting Started", card.description)
        self.assertIn("<#1532828125048733777>", card.description)
        self.assertIn("<#1533481323883401216>", card.description)
        self.assertIn("`/diary`", card.description)
        self.assertIn("<#1537471262962491464>", card.description)
        self.assertFalse(is_trial_grant_notice(
            approval_welcome_body(SimpleNamespace(content=content, embeds=[card])), 123))

    def test_welcome_raid_links_stacked_and_legacy_migration(self):
        from cogs.application_cog import tidy_welcome_resources, welcome_text
        from novus_channels import COX_GUIDE_CHANNEL, WELCOME_CHANNELS
        guides = [f"<#{COX_GUIDE_CHANNEL}>"] + [
            f"<#{WELCOME_CHANNELS[name]}>" for name in ("tob-guide", "toa-guide", "tfa-guide")
        ]
        expected = "**Raid Guides**\n" + "\n".join(guides)
        guild = SimpleNamespace(emojis=[])
        for trial in (False, True):
            description = welcome_text(guild, trial=trial)
            self.assertIn(expected, description)
            self.assertEqual(tidy_welcome_resources(description), description)
            self.assertNotIn("FFA", description)
            self.assertIn("\n\n**Raid Academy:", description)
            self.assertIn("\n\n**PvM Diary:** Track your PvM progress using `/diary`.", description)
            self.assertIn("\n\n**PB Leaderboard:", description)
            self.assertNotIn("split by default", description)
        compact = "**Looking for PvM?** Find teammates.\n**<:raidelder:123> Raid Academy:** Learn raids.\n**<:paragon:124> PvM Diary:** Track PvM rank progress with `/diary`.\n**<:pb1:125> PB Leaderboard:** View records."
        spaced = tidy_welcome_resources(compact)
        self.assertEqual(spaced.count("\n\n"), 3)
        self.assertIn("Track your PvM progress using `/diary`.", spaced)
        self.assertEqual(tidy_welcome_resources(spaced), spaced)
        for legacy in (guides, guides[1:]):
            old = "**Raid Guides:** " + " • ".join(legacy)
            self.assertEqual(tidy_welcome_resources(old), expected)
            for footer in ("PvM is split by default. FFA requires unanimous agreement before starting, with proof retained by the requester.",
                           "PvM is split by default. FFA requires unanimous agreement before starting; the requester must retain proof."):
                self.assertEqual(tidy_welcome_resources(old + "\n\n-# " + footer), expected)

    def test_graduation_and_staff_preview(self):
        content, card = approval_welcome_embed(graduation_welcome(123, "raidtrial"), 123)
        self.assertEqual(content, "<@123>")
        self.assertIn("## Congratulations!", card.description)
        self.assertIn("**Rank:** <:Squire:1533593757369237686> Squire", card.description)
        preview = full_member_welcome(SimpleNamespace(emojis=[]), 123, test=True)
        content, card = approval_welcome_embed(preview, 123, test=True)
        self.assertNotIn("<@123>", content)
        self.assertIn("no roles changed", content)


    def test_application_short_kc_copy(self):
        from cogs.application_cog import application_membership_requirements, APPLICATION_OPTIONS
        text = application_membership_requirements(SimpleNamespace(emojis=[]))
        self.assertIn("200+ KC", text)
        self.assertIn("100+ KC", text)
        self.assertNotIn("total raid", text)
        options = text.split("\n\n", 1)[1]
        self.assertNotIn("\n\n•", options)
        self.assertEqual(APPLICATION_OPTIONS["standard"], "200+ KC")

    def test_final_staff_card_uses_saved_approval_and_no_actions(self):
        import discord
        from unittest.mock import patch
        from cogs.application_cog import ApplicationCog, ApplicationView
        cog = SimpleNamespace(bot=SimpleNamespace(user=SimpleNamespace(
            display_avatar=SimpleNamespace(url="https://example.com/current.png"))))
        card = discord.Embed(title="✦ Novus Applicant Eligibility")
        card.add_field(name="Application Status", value="KC requirement met\n▫️ Staff approval pending", inline=False)
        channel = SimpleNamespace(id=123)
        with patch("cogs.application_cog.final_approval", return_value=(456,"standard")):
            final = ApplicationCog.final_staff_card(cog,card,channel,789)
            self.assertIn("**Staff approval complete**", final.fields[0].value)
            self.assertIn("<@456>",final.fields[0].value)
            self.assertNotIn("pending",final.fields[0].value)
        self.assertIn("pending",card.fields[0].value)


class FinalStaffPanelTests(unittest.IsolatedAsyncioTestCase):
    async def test_approved_review_has_no_action_buttons(self):
        from cogs.application_cog import ApplicationView
        view=ApplicationView(SimpleNamespace(), "Test", verified=True, approved=True, submitted=True, private_report_id=123)
        self.assertEqual(view.children, [])


class ApplicationBrandingTests(unittest.TestCase):
    def test_native_review_cards_are_thumbnail_free_and_legacy_uses_clan_icon(self):
        import discord
        from cogs.application_cog import ApplicationCog
        from novus_artwork import ARTWORK_URLS, novus_icon_url
        cog = SimpleNamespace(uses_native_ticket_marker=ApplicationCog.uses_native_ticket_marker)
        guild = SimpleNamespace(icon=SimpleNamespace(url="https://example.com/novus.png"))
        source = discord.Embed(description="**Applicant:** <@123>")
        source.set_thumbnail(url="https://example.com/old-thumbnail.png")
        for topic in ("novus-native-ticket:application", "legacy"):
            with self.subTest(topic=topic):
                channel = SimpleNamespace(topic=topic, guild=guild)
                card = ApplicationCog.applicant_card(cog, channel, source, submitted=True)
                self.assertEqual(card.thumbnail.url, None if ApplicationCog.uses_native_ticket_marker(channel) else guild.icon.url)
                self.assertEqual(len(card.description.splitlines()), 3)
                self.assertIn("\n\n", card.description)
                self.assertIn("Ready for review", card.description)
                self.assertFalse(card.fields)
                approved = ApplicationCog.applicant_card(cog, channel, source, approved=True)
                self.assertIn("Application approved", approved.fields[0].value)
                self.assertEqual(approved.thumbnail.url, None if ApplicationCog.uses_native_ticket_marker(channel) else guild.icon.url)
        self.assertEqual(novus_icon_url(SimpleNamespace(icon=None)), ARTWORK_URLS["icon"])
        self.assertEqual(novus_icon_url(None), ARTWORK_URLS["icon"])

    def test_pending_native_card_is_thumbnail_free_and_uses_new_title(self):
        import discord
        from cogs.application_cog import ApplicationCog, public_report
        cog = SimpleNamespace(uses_native_ticket_marker=ApplicationCog.uses_native_ticket_marker)
        guild = SimpleNamespace(icon=SimpleNamespace(url="https://example.com/seasonal.png"), emojis=[])
        channel = SimpleNamespace(topic="novus-native-ticket:application", guild=guild)
        source = discord.Embed(description="**Applicant:** <@123>")
        card = ApplicationCog.applicant_card(cog, channel, source)
        self.assertEqual(card.title, "NOVUS | Membership Application")
        self.assertIsNone(card.thumbnail.url)
        self.assertTrue(card.image.url.endswith("/reqs.png"))
        self.assertEqual(card.color.value, 0xD2AA7A)
        self.assertIn("Complete Application", card.description)
        self.assertTrue(public_report(card))
        self.assertTrue(public_report(discord.Embed(title="✦ Novus Application")))

    def test_only_exact_intro_with_live_archive_button_is_redundant(self):
        import discord
        from cogs.application_cog import redundant_native_application_intro
        button = SimpleNamespace(custom_id="novus:ticket:v1:archive", disabled=False)
        card = discord.Embed(title="NOVUS | 📝 Membership Application",
                             description="Complete your application below for staff review.")
        message = SimpleNamespace(author=SimpleNamespace(id=123), webhook_id=None,
                                  attachments=[], embeds=[card], components=[SimpleNamespace(children=[button])])
        self.assertTrue(redundant_native_application_intro(message, 123))
        message.embeds = []
        self.assertTrue(redundant_native_application_intro(message, 123))
        message.embeds = [card]
        self.assertFalse(redundant_native_application_intro(message, 456))
        button.disabled = True
        self.assertFalse(redundant_native_application_intro(message, 123))
        button.disabled = False
        card.add_field(name="Evidence", value="Keep", inline=False)
        self.assertFalse(redundant_native_application_intro(message, 123))


class NativeApplicationArchiveLayoutTests(unittest.IsolatedAsyncioTestCase):
    async def test_archive_is_last_and_kept_for_all_native_public_states(self):
        from unittest.mock import AsyncMock
        from cogs.application_cog import ApplicationView
        adapter = SimpleNamespace(open_archive_confirmation=AsyncMock())
        cog = SimpleNamespace(bot=SimpleNamespace(get_cog=lambda name: adapter))
        for flags in ({}, {"submitted":True}, {"approved":True}, {"graduation":True}, {"separate_prompt":True}):
            with self.subTest(flags=flags):
                view = ApplicationView(cog, native_archive=True, **flags)
                archive = view.children[-1]
                self.assertEqual(archive.label, "Transcript & Delete")
                self.assertEqual(archive.custom_id, "novus:ticket:v1:archive")
                self.assertEqual(archive.row, 4)
                self.assertEqual(sum(item.custom_id == archive.custom_id for item in view.children), 1)
                view.enable_native_archive()
                self.assertEqual(sum(item.custom_id == archive.custom_id for item in view.children), 1)
                if flags.get("submitted"):
                    rows=view.to_components()
                    self.assertEqual([b["label"] for b in rows[0]["components"]], ["Staff Review","Revise Application"])
                if not flags:
                    self.assertEqual([item.label for item in view.children], ["Complete Application", "Transcript & Delete"])
                interaction = SimpleNamespace()
                await archive.callback(interaction)
                adapter.open_archive_confirmation.assert_awaited_with(interaction)
        self.assertNotIn("novus:ticket:v1:archive", [item.custom_id for item in ApplicationView(cog).children])
        self.assertFalse(ApplicationView(cog, approved=True, native_archive=True, private_report_id=123).children)

    async def test_migration_builds_archive_view_without_replacing_existing_actions(self):
        from cogs.application_cog import ApplicationCog, ApplicationView, application_button_layout
        cog = SimpleNamespace()
        for flags in ({}, {"submitted":True}, {"approved":True}, {"separate_prompt":True}):
            before = ApplicationView(cog, **flags).to_components()
            report = SimpleNamespace(components=[SimpleNamespace(to_dict=lambda row=row: row) for row in before])
            updated = ApplicationCog.native_archive_view_for_report(cog, report, "Test")
            self.assertIsNotNone(updated)
            after = updated.to_components()
            self.assertEqual(application_button_layout(before), application_button_layout(after[:-1]))
            self.assertEqual(after[-1]["components"][0]["custom_id"], "novus:ticket:v1:archive")
        foreign = SimpleNamespace(components=[SimpleNamespace(to_dict=lambda: {"components":[{"custom_id":"foreign"}]})])
        self.assertIsNone(ApplicationCog.native_archive_view_for_report(cog,foreign,"Test"))

    async def test_old_control_is_removed_only_after_archive_readback(self):
        import discord
        from unittest.mock import AsyncMock, patch
        from cogs.application_cog import ApplicationCog, ApplicationView
        cog = object.__new__(ApplicationCog)
        cog.bot = SimpleNamespace(user=SimpleNamespace(id=42))
        cog.native_application_owner = AsyncMock(return_value=SimpleNamespace(id=123))
        row = (123,"Test",456)
        def components(view):
            return [SimpleNamespace(to_dict=lambda r=r: r,
                       children=[SimpleNamespace(custom_id=b["custom_id"],disabled=b.get("disabled",False))
                                 for b in r["components"]]) for r in view.to_components()]
        report = SimpleNamespace(id=456,author=cog.bot.user,webhook_id=None,
                                 embeds=[discord.Embed(title="NOVUS | Membership Application")],
                                 components=components(ApplicationView(cog)))
        intro = SimpleNamespace(id=789,author=cog.bot.user,webhook_id=None,attachments=[],
                                embeds=[],content="",pinned=False,
                                components=[SimpleNamespace(children=[SimpleNamespace(custom_id="novus:ticket:v1:archive",disabled=False)])])
        channel = SimpleNamespace(id=1,topic="novus-native-ticket:application")
        removed = False
        async def history(**kwargs):
            yield intro
            yield report
        async def fetch(mid):
            if mid==456:
                return report
            if not removed:
                return intro
            raise discord.NotFound(SimpleNamespace(status=404,reason="Not Found"),"Unknown Message")
        async def move(**kwargs):
            report.components = components(kwargs["view"])
        async def delete():
            nonlocal removed
            self.assertTrue(any(b.custom_id=="novus:ticket:v1:archive" for r in report.components for b in r.children))
            removed = True
        channel.history = history
        channel.fetch_message = fetch
        intro.delete = AsyncMock(side_effect=delete)
        # Without confirmed replacement, preserve the original button.
        report.edit = AsyncMock()
        with patch("cogs.application_cog.get_report",return_value=row):
            with self.assertRaisesRegex(RuntimeError,"archive move readback"):
                await cog.consolidate_native_application_intro(channel,456,123)
            intro.delete.assert_not_awaited()
            report.edit = AsyncMock(side_effect=move)
            await cog.consolidate_native_application_intro(channel,456,123)
            intro.delete.assert_awaited_once()

class ApplicationRefinementTests(unittest.TestCase):
    def test_referral_normalization_preserves_free_form(self):
        from cogs.application_cog import normalize_referral
        for original, expected in (("reddit","Reddit"),("DISCORD","Discord"),("youtube","YouTube"),("my friend xETC","my friend xETC")):
            self.assertEqual(normalize_referral(original),expected)

    def test_standalone_welcome_recovery_and_report_scope(self):
        from cogs.application_cog import is_full_welcome_delivery
        body=full_member_welcome(SimpleNamespace(emojis=[]),123)
        content,card=approval_welcome_embed(body,123)
        message=SimpleNamespace(content=content,embeds=[card],reference=None)
        self.assertTrue(is_full_welcome_delivery(message,123,456))
        self.assertFalse(is_full_welcome_delivery(message,789,456))
        message.reference=SimpleNamespace(message_id=999)
        self.assertFalse(is_full_welcome_delivery(message,123,456))
        message.reference=SimpleNamespace(message_id=456)
        self.assertTrue(is_full_welcome_delivery(message,123,456))
