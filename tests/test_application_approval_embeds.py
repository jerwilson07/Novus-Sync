import unittest
from types import SimpleNamespace

from cogs.application_cog import (
    approval_welcome_embed, approval_welcome_matches, approval_welcome_body,
    compact_trial_grant_notice, is_trial_grant_notice,
    full_member_welcome, graduation_welcome, TRIAL_OFFER_PATHWAYS,
)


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
        self.assertTrue(card.description.startswith("## Full Membership Granted"))
        self.assertIn("**Rank:** <:Squire:1533593757369237686> Squire", card.description)
        self.assertIn("### Getting Started", card.description)
        self.assertIn("`346`", card.description)
        self.assertIn("<#1532828125048733777>", card.description)
        self.assertIn("<#1533481323883401216>", card.description)
        self.assertIn("`/diary`", card.description)
        self.assertFalse(is_trial_grant_notice(
            approval_welcome_body(SimpleNamespace(content=content, embeds=[card])), 123))

    def test_graduation_and_staff_preview(self):
        content, card = approval_welcome_embed(graduation_welcome(123, "raidtrial"), 123)
        self.assertEqual(content, "<@123>")
        self.assertIn("## Congratulations!", card.description)
        self.assertIn("**Rank:** <:Squire:1533593757369237686> Squire", card.description)
        preview = full_member_welcome(SimpleNamespace(emojis=[]), 123, test=True)
        content, card = approval_welcome_embed(preview, 123, test=True)
        self.assertNotIn("<@123>", content)
        self.assertIn("no roles changed", content)
