import asyncio
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
import discord
from cogs.native_ticket_cog import (StandardInfoView, STANDARD_OPTIONS, STANDARD_SELECT_ID,
    STANDARD_LEGACY_CONTROLS, STANDARD_INTRO, CYAN, NativeTicketCog, GUILD_ID)


class StandardNavigationTests(unittest.IsolatedAsyncioTestCase):
    async def test_persistent_single_select_dispatches_existing_info(self):
        view=StandardInfoView(NS())
        self.assertTrue(view.is_persistent())
        self.assertEqual(len(view.children),1)
        menu=view.children[0]
        self.assertEqual(menu.custom_id,STANDARD_SELECT_ID)
        self.assertEqual(menu.placeholder,"Explore Novus")
        self.assertEqual([(x.value,x.label) for x in menu.options],list(STANDARD_OPTIONS))
        view.show_info=AsyncMock()
        for value,_ in STANDARD_OPTIONS:
            interaction=NS(data={"values":[value]},response=NS(send_message=AsyncMock()))
            await menu.callback(interaction)
            view.show_info.assert_awaited_with(interaction,value)
        for values in ([],["unknown"],["ranks","diary"]):
            interaction=NS(data={"values":values},response=NS(send_message=AsyncMock()))
            await menu.callback(interaction)
            interaction.response.send_message.assert_awaited_once()
        self.assertEqual(view.show_info.await_count,len(STANDARD_OPTIONS))
        self.assertEqual(STANDARD_OPTIONS[:2], (("rules","Rules"),("requirements","Membership Requirements")))

    async def test_migration_edits_once_and_retains_message(self):
        embed=discord.Embed(title="✦ NOVUS | The Standard",description="Original text")
        def rows(ids):
            return [NS(children=[NS(custom_id=x) for x in ids])]
        message=NS(id=200,author=NS(id=77),webhook_id=None,embeds=[embed],
                   components=rows(STANDARD_LEGACY_CONTROLS))
        async def edit(**kwargs):
            self.assertEqual(kwargs["allowed_mentions"].to_dict(),{"parse":[]})
            menu=kwargs["view"].children[0]
            message.components=[NS(children=[NS(custom_id=menu.custom_id,options=menu.options)])]
            message.embeds=[kwargs["embed"]] if "embed" in kwargs else message.embeds
        message.edit=AsyncMock(side_effect=edit)
        async def history(**kwargs):
            yield message
        channel=NS(id=111,history=history,fetch_message=AsyncMock(return_value=message),send=AsyncMock())
        guild=NS(id=GUILD_ID,me=NS(id=77),fetch_channel=AsyncMock(return_value=channel))
        cog=NS(production=True,public_enabled=True,panel_lock=asyncio.Lock(),standard_message_id=None,
               public_panels={"application":(111,300)})
        for roster_id in (None,100):
            result=await NativeTicketCog.publish_native_standard(cog,guild,roster_id)
            self.assertEqual(result,200)
        message.edit.assert_awaited_once()
        channel.send.assert_not_awaited()
        self.assertEqual(cog.standard_message_id,200)
        self.assertEqual(message.embeds[0].description,STANDARD_INTRO)
        self.assertIn("**Home World:** 346",STANDARD_INTRO)
        self.assertIn("PvM-first, social-second",STANDARD_INTRO)
        self.assertEqual(message.embeds[0].colour.value,0xD2AA7A)

    async def test_missing_roster_does_not_create_replacement(self):
        async def history(**kwargs):
            for message in ():
                yield message
        channel=NS(id=111,history=history,fetch_message=AsyncMock(),send=AsyncMock())
        guild=NS(id=GUILD_ID,me=NS(id=77),fetch_channel=AsyncMock(return_value=channel))
        cog=NS(production=True,public_enabled=True,panel_lock=asyncio.Lock(),
               standard_message_id=None,public_panels={"application":(111,300)})
        self.assertIsNone(await NativeTicketCog.publish_native_standard(cog,guild,None))
        channel.send.assert_not_awaited()
        channel.fetch_message.assert_not_awaited()

    async def test_selection_resets_menu_and_keeps_information_private(self):
        from unittest.mock import patch
        from cogs.native_ticket_cog import panel_channel
        bot=NS(user=NS(id=42))
        cog=NS(public_enabled=True,standard_message_id=123,bot=bot)
        view=StandardInfoView(cog)
        interaction=NS(
            guild_id=GUILD_ID,channel_id=panel_channel("application"),
            guild=NS(emojis=[]),message=NS(id=123,author=bot.user),
            response=NS(edit_message=AsyncMock(),send_message=AsyncMock()),
            followup=NS(send=AsyncMock()))
        with patch("cogs.native_ticket_cog.discord.File",return_value=object()):
            await view.show_info(interaction,"requirements")
        interaction.response.edit_message.assert_awaited_once()
        new_view=interaction.response.edit_message.call_args.kwargs["view"]
        self.assertEqual(new_view.children[0].placeholder,"Explore Novus")
        self.assertTrue(all(not o.default for o in new_view.children[0].options))
        self.assertEqual(new_view.children[0].custom_id,view.children[0].custom_id)
        interaction.followup.send.assert_awaited_once()
        self.assertTrue(interaction.followup.send.call_args.kwargs["ephemeral"])
        self.assertIn("Membership Requirements",interaction.followup.send.call_args.kwargs["embed"].title)
        from native_ticket_policy import format_membership_requirements
        from cogs.application_cog import application_membership_requirements
        description=interaction.followup.send.call_args.kwargs["embed"].description
        self.assertEqual(description, (
                "**Raid Killcount**\n"
                "Meet one of the following:\n"
                "• 200+ total raid KC\n"
                "• Infernal Cape or Dizana's Quiver + 100+ total raid KC\n"
                "\n"
                "**Main Account Equipment**\n"
                "• **(1/2):** Full Oathplate or Torva Armour\n"
                "• **(2/4):** Dragon Claws, Zaryte Crossbow, Voidwaker, Burning Claws\n"
                "• **(2/4):** Elder Maul, Tonalztics of Ralos, Dragon Warhammer + Avernic Defender, Bandos Godsword\n"
                "• **(1/4):** Twisted Bow, Scythe of Vitur, Tumeken's Shadow, Obligator\n"
                "• **(1/2):** Toxic Blowpipe or Ascension Crossbows\n"
                "• Full Elite Void with all three helmets\n"
                "• Necklace of Anguish, Amulet of Torture, Tormented Bracelet, Ultor Ring\n"
                "• Rigour, Augury, Double Death Charge\n"
                "\n"
                "**Ironman Equipment**\n"
                "• **(1/3):** Full Torva, Bandos or Blood Moon Armour\n"
                "• **(1/4):** Dragon Claws, Zaryte Crossbow, Voidwaker, Burning Claws\n"
                "• **(1/4):** Elder Maul, Tonalztics of Ralos, Dragon Warhammer, Bandos Godsword\n"
                "• **(1/4):** Trident of the Swamp, Sanguinesti Staff, Eye of Ayak, Zorya's Tome\n"
                "• **(1/2):** Toxic Blowpipe or Ascension Crossbows\n"
                "• Full Elite Void with all three helmets, Imbued Mage Arena II Cape\n"
                "• Necklace of Anguish, Amulet of Torture, Tormented Bracelet, Lightbearer\n"
                "\n"
                "**Trial Membership Pathways**\n"
                "• **KC Requirements:** 1 month to meet membership requirements.\n"
                "• **Raid Prep Program:** 1 month to complete the mentorship program.\n"
                "• **Raid Trial:** 2 weeks to obtain 3 unique member vouches.\n"
                "\n"
                "Use `!trial` for additional information."
        ))
        self.assertLessEqual(len(description),4096)
        self.assertIn("file",interaction.followup.send.call_args.kwargs)
        self.assertEqual(interaction.followup.send.call_args.kwargs["embed"].image.url,"attachment://reqs.png")
        self.assertEqual(application_membership_requirements(interaction.guild).removesuffix("\n\u200b").split(),format_membership_requirements(interaction.guild).replace("200+ total raid KC","200+ KC").replace("100+ total raid KC","100+ KC").split())
        self.assertIn("Infernal Cape or Dizana's Quiver",description)
        self.assertIn("Use `!trial`",description)
        interaction.response.send_message.assert_not_awaited()

    async def test_all_standard_artwork_is_validated_and_invalid_art_is_withheld(self):
        from unittest.mock import patch
        from cogs.native_ticket_cog import panel_channel
        bot=NS(user=NS(id=42))
        cog=NS(public_enabled=True,standard_message_id=123,bot=bot,public_panels={})
        for kind,key,filename in (("requirements","application","reqs.png"),("trials","trials","rpp.png"),("diary","pvm-diary","pvm-diary.png")):
            for valid in (True,False):
                interaction=NS(guild_id=GUILD_ID,channel_id=panel_channel("application"),guild=NS(emojis=[]),message=NS(id=123,author=bot.user),response=NS(edit_message=AsyncMock()),followup=NS(send=AsyncMock()))
                with patch("cogs.native_ticket_cog.panel_artwork",return_value=b"image",side_effect=None if valid else ValueError("mismatch")) as load, patch("cogs.native_ticket_cog.discord.File",return_value=object()) as upload:
                    await StandardInfoView(cog).show_info(interaction,kind)
                load.assert_called_once_with(key)
                interaction.response.edit_message.assert_awaited_once()
                interaction.followup.send.assert_awaited_once()
                kwargs=interaction.followup.send.call_args.kwargs
                self.assertTrue(kwargs["ephemeral"])
                if valid:
                    self.assertIn("file",kwargs)
                    self.assertEqual(kwargs["embed"].image.url,"attachment://"+filename)
                    self.assertEqual(upload.call_args.kwargs["filename"],filename)
                else:
                    self.assertNotIn("file",kwargs)
                    upload.assert_not_called()

    async def test_requirement_icons_and_spacing(self):
        from native_ticket_policy import format_membership_requirements, RAID_ICONS
        class Emoji:
            available=True
            def __init__(self,name,id):
                self.name,self.id=name,id
            def __str__(self):
                return f"<:{self.name}:{self.id}>"
        guild=NS(emojis=[Emoji("infernal",1578239952813293618),Emoji("quiver",1578239642048798720)])
        text=format_membership_requirements(guild)
        lines=text.split("\n\n")
        self.assertEqual(len(lines),3)
        self.assertIn("**one**",lines[0])
        self.assertIn("<:infernal:1578239952813293618> or <:quiver:1578239642048798720>",lines[2])
        self.assertTrue(all(line.endswith(" ".join(RAID_ICONS[k] for k in ("cox","tob","toa","tfa"))) for line in lines[1:]))


    async def test_rules_dropdown_uses_exact_shared_code_of_conduct(self):
        from cogs.native_ticket_cog import panel_channel, community_rules_embed
        bot=NS(user=NS(id=42))
        cog=NS(public_enabled=True,standard_message_id=123,bot=bot)
        interaction=NS(guild_id=GUILD_ID,channel_id=panel_channel("application"),
            guild=NS(emojis=[]),message=NS(id=123,author=bot.user),
            response=NS(edit_message=AsyncMock()),followup=NS(send=AsyncMock()))
        await StandardInfoView(cog).show_info(interaction,"rules")
        kwargs=interaction.followup.send.call_args.kwargs
        self.assertTrue(kwargs["ephemeral"])
        self.assertEqual(kwargs["embed"].to_dict(),community_rules_embed().to_dict())
        self.assertNotIn("file",kwargs)
        self.assertEqual(interaction.response.edit_message.call_args.kwargs["view"].children[0].options[0].value,"rules")


    async def test_ranking_selection_reuses_apex_guide_ephemerally(self):
        from unittest.mock import patch
        from ranking_guide import TITLES
        from cogs.native_ticket_cog import panel_channel
        bot=NS(user=NS(id=42))
        cog=NS(public_enabled=True,standard_message_id=123,bot=bot)
        interaction=NS(guild_id=GUILD_ID,channel_id=panel_channel("application"),
            guild=NS(emojis=[]),message=NS(id=123,author=bot.user),
            response=NS(edit_message=AsyncMock()),followup=NS(send=AsyncMock()))
        embeds=[discord.Embed(title=t,description="x"*1100) for t in TITLES]
        with patch("ranking_guide.guide_channel",return_value=NS(id=55)),patch(
                "ranking_guide.read_guide",new=AsyncMock(return_value=(NS(id=55),embeds))):
            await StandardInfoView(cog).show_info(interaction,"ranks")
        interaction.response.edit_message.assert_awaited_once()
        sent=[]
        for call in interaction.followup.send.await_args_list:
            self.assertTrue(call.kwargs["ephemeral"])
            self.assertLessEqual(sum(len(e) for e in call.kwargs["embeds"]),6000)
            sent.extend(e.title for e in call.kwargs["embeds"])
        self.assertEqual(sent,list(TITLES))
        self.assertIn(("ranks","Ranking System"),STANDARD_OPTIONS)
