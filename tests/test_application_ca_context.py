import unittest
from cogs.application_cog import applicant_ca_context, application_research_baseline, report_embed, report_has_no_raid_data, details_status, restore_gear_image_references, combined_application_embeds, discord_gear_url, RAIDS, EXTRAS
from rpp_progress import RPP_CA, RPP_KC

class ApplicantCAContextTests(unittest.TestCase):
    def test_cape_experience_categories_and_independence(self):
        from cogs.application_cog import cape_experience_tier, cape_experience
        for kc,expected in [(None,"unverified"),(-1,"unverified"),(True,"unverified"),(0,"no_recorded_clears"),(1,"beginner"),(2,"intermediate"),(4,"intermediate"),(5,"advanced"),(9,"advanced"),(10,"proficient"),(100,"proficient")]:
            self.assertEqual(cape_experience_tier(kc),expected)
        self.assertEqual(cape_experience({"tzkal_zuk":4,"sol_heredit":10}),
                         {"tzkal_zuk":{"kc":4,"tier":"intermediate"},"sol_heredit":{"kc":10,"tier":"proficient"}})
        row=application_research_baseline({"values":{"tzkal_zuk":5}})
        self.assertEqual(row["metrics"]["cape_experience"]["tzkal_zuk"]["tier"],"advanced")
        self.assertEqual(row["metrics"]["cape_experience"]["sol_heredit"]["tier"],"unverified")

    def test_unavailable_not_treated_as_incomplete(self):
        ca,guide=applicant_ca_context({},{"status":"not_found"})
        self.assertIn("Profile not found",ca)
        self.assertIn("RPP CAs:** Unverified",ca)
        self.assertIn("Insufficient data",guide)
    def test_near_kc_target_preferred_even_with_high_ca(self):
        values={k:0 for _,k in RAIDS+EXTRAS}
        values["tombs_of_amascut_expert"]=185
        evidence={"status":"verified","tier":"Master","points":1200,"completed_tasks":300,"tasks":{"data":[]}}
        ca,guide=applicant_ca_context(values,evidence)
        self.assertIn("15 raid KC remaining",guide)
        self.assertIn("**Suggested:** KC pathway",guide)
    def test_high_ca_is_advisory(self):
        values={k:0 for _,k in RAIDS+EXTRAS}
        values["theatre_of_blood"]=30
        evidence={"status":"verified","tier":"Master","points":1200,"completed_tasks":300,"tasks":{"data":[]}}
        ca,guide=applicant_ca_context(values,evidence)
        self.assertIn("Master Tier CA",ca)
        self.assertIn("**Consider:** Raid Trial",guide)
        embed=report_embed("test",{"values":values,"runeprofile":evidence})
        fields={f.name:f.value for f in embed.fields}
        self.assertIn("KC thresholds not met",fields["Application Status"])
        self.assertIn("**Consider:** Raid Trial",fields["Pathway Assessment"])
        self.assertIn("Staff approval pending",fields["Application Status"])
    def test_verified_zero_raid_kc_suggests_rpp(self):
        values={k:0 for _,k in RAIDS+EXTRAS}
        _,guide=applicant_ca_context(values,{})
        self.assertIn("**Recommended:** Raid Prep Program (no recorded raid KC)",guide)
    def test_partial_raid_stats_still_support_near_kc_path(self):
        _,guide=applicant_ca_context({"theatre_of_blood":185},{})
        self.assertIn("≤ 15 raid KC",guide)
        self.assertIn("KC pathway (verify missing KC)",guide)
    def test_partial_stats_with_raid_and_boss_experience(self):
        values={"theatre_of_blood":40,"doom_of_mokhaiotl":100}
        _,guide=applicant_ca_context(values,{})
        self.assertIn("**Consider:** Raid Trial",guide)
        self.assertIn("Doom of Mokhaiotl",guide)
    def test_ca_alone_does_not_recommend_raid_trial(self):
        evidence={"status":"verified","tier":"Master","points":1200,"completed_tasks":300,"tasks":{"data":[]}}
        _,guide=applicant_ca_context({},evidence)
        self.assertNotIn("Raid Trial",guide)
        self.assertIn("Staff review",guide)
    def test_rpp_complete_requires_staff(self):
        values={k:0 for _,k in RAIDS+EXTRAS}
        values.update({k:hi for _,k,lo,hi in RPP_KC})
        tasks=[{"index":i,"name":n,"monster":m,"completed":True,"exempt":False} for i,n,m in RPP_CA]
        evidence={"status":"verified","tier":"Hard","points":500,"completed_tasks":150,"tasks":{"data":tasks}}
        ca,guide=applicant_ca_context(values,evidence)
        self.assertIn("11/11 complete",ca)
        self.assertIn("**Suggested:** RPP",guide)
        self.assertIn("Staff approval pending",next(f.value for f in report_embed("test",{"values":values,"runeprofile":evidence}).fields if f.name=="Application Status"))
    def test_recommended_commands_are_role_appropriate(self):
        from trial_policy import applicant_guidance
        self.assertIn("!trial",applicant_guidance("RPP"))
        self.assertNotIn("/rpp",applicant_guidance("RPP"))
        self.assertIn("/rpp",applicant_guidance("RPP",active_pathway="rpp"))
        self.assertIn("!reqs",applicant_guidance("Raid Trial",active_pathway="raidtrial"))
        self.assertIn("/vouch",applicant_guidance("Raid Trial",active_pathway="raidtrial"))
        self.assertNotIn("/vouches",applicant_guidance("Raid Trial",active_pathway="raidtrial"))

    def test_legacy_gear_url_is_restricted_to_discord_attachments(self):
        import discord
        url="https://cdn.discordapp.com/attachments/12/34/gear-123-1.png?ex=abc"
        self.assertEqual(discord_gear_url(discord.Embed().set_image(url=url)),(url,"gear-123-1.png"))
        self.assertEqual(discord_gear_url(discord.Embed().set_image(url="https://example.com/attachments/12/34/gear-123-1.png")),(None,None))

    def test_combined_card_has_one_checklist_and_retains_images(self):
        import discord
        from novus_logging import check
        eligibility=report_embed("test",None,reviewer_id=123)
        details=discord.Embed(title="✦ Novus Application Details")
        details.add_field(name="Account Type",value="Main")
        details.add_field(name="Application Status",value=f"{check()} **Application resubmitted**")
        details.set_image(url="attachment://gear-1.png")
        extra=discord.Embed(title="Gear Screenshot 2 of 2").set_image(url="attachment://gear-2.png")
        cards=combined_application_embeds(eligibility,[details,extra])
        self.assertEqual(len(cards),3)
        fields={f.name:f.value for f in cards[0].fields}
        self.assertIn("Application resubmitted",fields["Application Status"])
        self.assertIn("Gear requirement met",fields["Application Status"])
        self.assertNotIn("Application Status",[f.name for f in cards[1].fields])
        self.assertEqual(cards[1].image.url,"attachment://gear-1.png")
        self.assertEqual(cards[2].image.url,"attachment://gear-2.png")
        again=combined_application_embeds(cards[0],cards[1:])
        self.assertEqual(next(f.value for f in again[0].fields if f.name=="Application Status").count("Application resubmitted"),1)

    def test_gear_images_use_attachment_references_after_status_edit(self):
        import discord
        from types import SimpleNamespace
        attachments=[
            SimpleNamespace(filename="gear-123-1.png",url="https://cdn.discordapp.com/attachments/12/34/gear-123-1.png?ex=abc"),
            SimpleNamespace(filename="gear-123-2.png",url="https://cdn.discordapp.com/attachments/12/35/gear-123-2.png?ex=xyz"),
        ]
        embeds=[
            discord.Embed().set_image(url="https://media.discordapp.net/attachments/12/34/gear-123-1.png?width=300"),
            discord.Embed().set_image(url=attachments[1].url),
            discord.Embed().set_image(url="https://example.com/external.png"),
        ]
        self.assertEqual(restore_gear_image_references(embeds,attachments),2)
        self.assertEqual(embeds[0].image.url,"attachment://gear-123-1.png")
        self.assertEqual(embeds[1].image.url,"attachment://gear-123-2.png")
        self.assertEqual(embeds[2].image.url,"https://example.com/external.png")
        self.assertEqual(restore_gear_image_references(embeds,attachments),2)
        self.assertEqual(len(attachments),2)

    def test_details_status_tracks_gear_and_approval(self):
        from novus_logging import check
        first=f"{check()} **Application submitted**"
        pending=details_status(first,None)
        self.assertIn("Gear verification pending",pending)
        verified=details_status(first,123)
        self.assertEqual(verified.count(check()),2)
        self.assertIn("Gear requirement met",verified)
        self.assertIn("<@123>",verified)
        self.assertIn("Staff approval pending",verified)
        approved=details_status(first,123,(456,"standard"))
        self.assertEqual(approved.count(check()),3)
        self.assertIn("Staff approval",approved)
        self.assertNotIn("pending",approved)
        self.assertEqual(details_status(first,None),pending)
        self.assertTrue(details_status("Application resubmitted",123).startswith("Application resubmitted"))

    def test_missing_wom_report_is_compact_and_unverified(self):
        from types import SimpleNamespace
        embed=report_embed("Sana347",None,note="WOM snapshot unavailable.")
        fields={f.name:f.value for f in embed.fields}
        self.assertIn("N/A / 200 KC",embed.description)
        self.assertNotIn("≥ 0",embed.description)
        self.assertIn("Raid stats unavailable",fields["Application Status"])
        self.assertNotIn("Combat Achievements & RPP",fields)
        self.assertNotIn("Pathway Assessment",fields)
        self.assertIn("WOM snapshot unavailable.",fields["Data Status"])
        self.assertNotIn("Alternative Pathways",fields)
        self.assertTrue(report_has_no_raid_data(SimpleNamespace(embeds=[embed])))
        observed=report_embed("test",{"values":{"chambers_of_xeric":7}})
        self.assertFalse(report_has_no_raid_data(SimpleNamespace(embeds=[observed])))

    def test_research_baseline_preserves_unknowns(self):
        row=application_research_baseline(None)
        self.assertIsNone(row["ca_points"])
        self.assertIsNone(row["metrics"]["raid_total_observed"])
        self.assertIsNone(row["metrics"]["rpp_ca_completed"])
        self.assertFalse(row["metrics"]["raid_total_complete"])
        row=application_research_baseline({"values":{"chambers_of_xeric":7},"runeprofile":{"status":"not_found"}})
        self.assertEqual(row["metrics"]["raid_total_observed"],7)
        self.assertIsNone(row["metrics"]["raid_kc"]["theatre_of_blood"])
        self.assertEqual(row["ca_status"],"not_found")

    def test_full_kc_report_unchanged(self):
        values={k:0 for _,k in RAIDS+EXTRAS}
        values["tombs_of_amascut_expert"]=200
        embed=report_embed("test",{"values":values})
        fields={f.name:f.value for f in embed.fields}
        self.assertNotIn("Pathway Assessment",fields)
        self.assertIn("KC requirement met",fields["Application Status"])

if __name__=="__main__":
    unittest.main()
