from unittest import TestCase
from types import SimpleNamespace
from cogs.native_ticket_cog import STANDARD_OPTIONS
from ranking_guide import embed_batches,TITLES,guide_policy,render

class RankingDropdownTests(TestCase):
    def test_persistent_key_and_new_label(self):
        self.assertEqual(dict(STANDARD_OPTIONS)["ranks"],"Ranking System")
        self.assertEqual(len(TITLES),15)

    def test_batches_respect_discord_limits(self):
        class Fake:
            def __len__(self): return 1000
        embeds=[Fake() for _ in range(15)]
        batches=list(embed_batches(embeds))
        self.assertEqual(sum(map(len,batches)),15)
        self.assertTrue(all(len(b)<=10 and sum(map(len,b))<=5900 for b in batches))

    def test_guide_independent_from_drops_pin(self):
        policy,preview=guide_policy({})
        self.assertTrue(preview)
        self.assertEqual(tuple(t.removeprefix("NOVUS | ") for t,_ in render(policy,preview=True)),TITLES)

    def test_points_branding_all_guide_cards(self):
        policy,preview=guide_policy({})
        cards=render(policy,preview=preview)
        body="\n".join(v for _,v in cards)
        self.assertIn("Novus Points (NP)",body)
        self.assertIn("1M GP = 1 NP",body)
        self.assertNotRegex(body,r"\bCP\b")
        self.assertNotIn("Clan Points",body)
