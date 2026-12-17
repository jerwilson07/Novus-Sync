"""Auto-Link pagination retains every actionable result."""
import unittest
from types import SimpleNamespace
from cogs.config_cog import ConfigCog
from cogs.tasks_cog import manual_audit_embeds

class AutoLinkCoverageTests(unittest.TestCase):
    def test_all_result_rows_survive_pagination(self):
        members = [SimpleNamespace(id=100000+i, mention=f"<@{100000+i}>",
                                   display_name=f"Member {i:02}") for i in range(40)]
        guild = SimpleNamespace(get_member=lambda did: next((m for m in members if m.id==did), None))
        result = {
            "linked_members": [(m, f"new-{i:02}") for i,m in enumerate(members)],
            "repaired_members": [(m,f"old-{i:02}",f"repair-{i:02}") for i,m in enumerate(members)],
            "alt_links_added": [(m,f"alt-{i:02}") for i,m in enumerate(members)],
            "history_links": [(m,f"historic-{i:02}",f"current-{i:02}","Member") for i,m in enumerate(members)],
            "unmatched_members": members,
            "unmatched_wom_accounts": [f"unmatched-{i:02}" for i in range(len(members))],
        }
        # Formatting alone: no linking, DB access or Discord action.
        raw = ConfigCog.format_autolink_result(None, result)
        cards = manual_audit_embeds(raw, guild, "NOVUS | Auto-Link Complete")
        visible = "\n".join(field.value for card in cards for field in card.fields)
        self.assertGreater(len(cards), 1)
        for i,m in enumerate(members):
            for prefix in ("new", "repair", "alt", "historic", "current", "unmatched"):
                self.assertEqual(visible.count(f"{prefix}-{i:02}"), 1)
            self.assertEqual(visible.count(f"https://discord.com/users/{m.id})"), 5)
        for card in cards:
            self.assertLessEqual(len(card),6000)
            self.assertTrue(all(len(f.value)<=1024 for f in card.fields))

if __name__ == "__main__":
    unittest.main()
