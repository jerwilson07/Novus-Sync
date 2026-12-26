from unittest import TestCase
from ranking_guide import guide_policy,render,label
from ranking_guide_sprites import WIKI_SPRITES,EXISTING

class RankingSpritesTests(TestCase):
    def test_configured_rewards_and_floors_have_sprite_candidates(self):
        policy,_=guide_policy({})
        keys=set(policy["fixed_points"])
        for items in policy["minimum_gp_millions"].values():keys.update(items)
        self.assertFalse(keys-set(WIKI_SPRITES)-set(EXISTING))
        names=[name for name,_ in WIKI_SPRITES.values()]
        self.assertEqual(len(names),len(set(names)))
        self.assertTrue(all(2<=len(name)<=32 for name in names))

    def test_render_keeps_names_and_values_with_icons(self):
        policy,_=guide_policy({})
        cards=dict(render(policy,preview=True,icons={"dragon claws":"<:claws:123>","fang ornament kit":"<:fang:456>"}))
        self.assertIn("<:claws:123> Dragon Claws · **100M GP**",cards["Chambers of Xeric"])
        self.assertIn("<:fang:456> Fang Ornament Kit · **100 CP**",cards["Achievements & Cosmetics"])
        self.assertIn("Twisted Buckler · **50M GP**",cards["Chambers of Xeric"])
        self.assertEqual(label("dinh's bulwark"),"Dinh's Bulwark")
        self.assertEqual(label("master ca"),"Master CA")

    def test_npc_models_cover_every_source(self):
        from ranking_guide import SOURCES
        from ranking_guide_sprites import NPC_MODELS
        self.assertEqual(set(SOURCES),set(NPC_MODELS))
        self.assertTrue(all(key in WIKI_SPRITES for key,_ in NPC_MODELS.values()))

    def test_large_npc_png_resized_and_inventory_sprite_preserved(self):
        from PIL import Image
        import io
        from ranking_guide_sprites import prepare_sprite
        for dim in (32,600):
            out=io.BytesIO()
            Image.new("RGBA",(dim,dim),(10,30,70,128)).save(out,format="PNG")
            result=prepare_sprite(out.getvalue())
            with Image.open(io.BytesIO(result)) as img:
                self.assertEqual(img.size,(min(dim,128),min(dim,128)))
                self.assertEqual(img.mode,"RGBA")
            if dim==32:self.assertEqual(result,out.getvalue())

    def test_wiki_redirect_is_restricted(self):
        from ranking_guide_sprites import allowed_image_url
        self.assertTrue(allowed_image_url("https://oldschool.runescape.wiki/images/Nex.png"))
        self.assertFalse(allowed_image_url("https://example.com/images/Nex.png"))
        self.assertFalse(allowed_image_url("https://oldschool.runescape.wiki/api.php"))

    def test_compact_groups_preserve_all_reward_rows_and_rank_gates(self):
        policy,_=guide_policy({})
        cards=dict(render(policy,preview=True))
        rewards=cards["Achievements & Cosmetics"]
        retro,new=rewards.split("**New completions only**")
        for key,value in policy["fixed_points"].items():
            body=retro if key in policy["transition"]["retroactive_achievement_keys"] else new
            self.assertIn(f"{label(key)} · **{value:,} CP**",body)
        ranks=cards["Rank Progression"]
        for gate in policy["rank_gates"]+policy["skill_gates"]:
            self.assertIn(f"{gate['months']} mo · **{gate['points']:,} CP**",ranks)
        self.assertIn("**Membership ranks**",ranks)
        self.assertIn("**Prestige ranks**",ranks)
        self.assertIn("**Separate achievement ranks**",ranks)
        self.assertIn("within 48 hours",cards["NOVUS | Ranking System"])
        for src,items in policy["minimum_gp_millions"].items():
            from ranking_guide import SOURCE_LABELS
            for key,value in items.items():
                self.assertIn(f"{label(key)} · **{value}M GP**",cards[SOURCE_LABELS[src]])

    def test_missing_sprite_exact_proper_name_fixes(self):
        self.assertEqual(WIKI_SPRITES["scythe of vitur"][1],"Scythe_of_Vitur.png")
        self.assertEqual(WIKI_SPRITES["eye of ayak"][1],"Eye_of_Ayak.png")
        self.assertEqual(WIKI_SPRITES["tonalztics of ralos"][1],"Tonalztics_of_Ralos.png")
        self.assertEqual(WIKI_SPRITES["pvm pet"][1],"Vorki.png")
