import unittest
from cogs.notification_roles_cog import GROUPS, delta, panel, CYAN, CHANNEL
class NotificationRoleTests(unittest.TestCase):
    def test_allowlist(self):
        ids=[r[1] for _,_,rows in GROUPS.values() for r in rows]
        self.assertEqual(len(ids),17)
        self.assertEqual(len(set(ids)),17)
        self.assertEqual(GROUPS["raids"][2][0][3],1581514640800620696)
        self.assertEqual(CHANNEL,1532828125048733777)
    def test_delta_preserves_unrelated_roles(self):
        self.assertEqual(delta({1,2,99},{2,3},{1,2,3}),({3},{1}))
        self.assertEqual(delta({1,99},set(),{1,2}),(set(),{1}))
        with self.assertRaises(ValueError):
            delta({1},{99},{1,2})
    def test_panels_cyan(self):
        for key in GROUPS:
            self.assertEqual(panel(key).colour.value,CYAN)

class UnifiedPanelTests(unittest.IsolatedAsyncioTestCase):
    async def test_layout_budget_and_ids(self):
        import discord
        from types import SimpleNamespace
        from cogs.notification_roles_cog import NotificationPanel, ALL_IDS, PREFIX, PREFS, nested_ids
        guild=SimpleNamespace(get_emoji=lambda eid:None,emojis=[])
        public=NotificationPanel(None,guild)
        self.assertLessEqual(public.total_children_count,40)
        self.assertTrue(public.is_persistent())
        ids=set(nested_ids(public.children))
        self.assertEqual(ids,{PREFIX+str(r) for r in ALL_IDS}|{PREFS})
        member=SimpleNamespace(id=123,roles=[SimpleNamespace(id=next(iter(ALL_IDS)))])
        private=NotificationPanel(None,guild,member=member)
        self.assertLessEqual(private.total_children_count,40)
        self.assertEqual(sum(isinstance(x,discord.ui.Button) and x.style==discord.ButtonStyle.success for x in private.walk_children()),1)

    async def test_unified_panel_accents(self):
        from types import SimpleNamespace
        from cogs.notification_roles_cog import NotificationPanel, panel_accent, CHAMPAGNE
        guild=SimpleNamespace(get_emoji=lambda eid:None,emojis=[])
        public=NotificationPanel(None,guild)
        private=NotificationPanel(None,guild,member=SimpleNamespace(id=123,roles=[]))
        self.assertEqual(panel_accent(public.children),CHAMPAGNE)
        self.assertEqual(panel_accent(private.children),CYAN)
        self.assertEqual(panel_accent([SimpleNamespace(accent_colour=CYAN)]),CYAN)
        self.assertIsNone(panel_accent([]))

    async def test_readback_identity(self):
        from types import SimpleNamespace
        from cogs.notification_roles_cog import NotificationPanel, is_unified_panel
        guild=SimpleNamespace(get_emoji=lambda eid:None,emojis=[])
        view=NotificationPanel(None,guild)
        message=SimpleNamespace(author=SimpleNamespace(id=123),webhook_id=None,embeds=[],components=view.children)
        self.assertTrue(is_unified_panel(message,123))
        self.assertFalse(is_unified_panel(message,456))
        message.webhook_id=42
        self.assertFalse(is_unified_panel(message,123))

    async def test_refined_layout(self):
        import discord
        from types import SimpleNamespace
        from cogs.notification_roles_cog import NotificationPanel, button_layout, GROUPS, PREFIX, PREFS
        guild=SimpleNamespace(get_emoji=lambda eid:None,emojis=[])
        view=NotificationPanel(None,guild)
        rows=button_layout(view.children)
        raid_ids=[PREFIX+str(r[1]) for r in GROUPS["raids"][2]]
        self.assertEqual([[cid for cid,_ in row] for row in rows[:4]],
                         [raid_ids[:2],raid_ids[2:4],raid_ids[4:6],raid_ids[6:]])
        pvm_ids=[PREFIX+str(r[1]) for r in sorted(GROUPS["pvm"][2],key=lambda r:r[0].casefold())]
        self.assertEqual([cid for row in rows[4:7] for cid,_ in row],pvm_ids)
        self.assertEqual(rows[-1],((PREFS,discord.ButtonStyle.primary.value),))
        private=NotificationPanel(None,guild,member=SimpleNamespace(id=123,roles=[]))
        self.assertLessEqual(private.total_children_count,40)
        self.assertTrue(any(b.label=="Disable all" and b.style==discord.ButtonStyle.danger
                            for b in private.walk_children() if isinstance(b,discord.ui.Button)))
        text=[b.content for b in private.walk_children() if isinstance(b,discord.ui.TextDisplay)]
        self.assertIn("0 of 17 enabled",text[0])
        self.assertFalse(any("Select an activity" in line for line in text))
