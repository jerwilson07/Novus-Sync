"""Staff may archive tickets of departed owners, without bypassing privacy."""
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock,AsyncMock,patch
import discord
from cogs import native_ticket_cog as native

class DepartedOwnerArchiveTests(unittest.IsolatedAsyncioTestCase):
    def fixture(self,kind="support",code=10007):
        record=NS(number=7,kind=kind,owner_id=101,channel_id=201,state="open")
        actor=NS(id=102,bot=False)
        channel=Mock(spec=discord.TextChannel)
        channel.category_id=native.TYPES[kind].category
        channel.topic="verified"
        channel.permissions_for.return_value=NS(view_channel=True)
        guild=NS(id=native.GUILD_ID,fetch_channel=AsyncMock(return_value=channel),
            fetch_member=AsyncMock(side_effect=[actor,discord.NotFound(NS(status=404,reason="Not Found"),
                {"code":code,"message":"Missing"})]))
        cog=NS(store=NS(by_channel=Mock(return_value=record),participants=Mock(return_value={})),
            record_in_scope=AsyncMock(return_value=True))
        interaction=NS(guild=guild,channel_id=201,user=actor)
        return cog,interaction,record,actor,channel

    async def context(self,f,*,staff=True,privacy=True,archive_only=True,participant_access=False):
        cog,interaction,record,actor,channel=f
        with patch.object(native,"is_staff",return_value=staff),patch.object(native,"parse_topic",return_value=(record.kind,record.owner_id)),patch.object(native,"privacy_ok",return_value=privacy) as check:
            result=await native.NativeTicketCog.verified_staff_context(cog,interaction,archive_only=archive_only,participant_access=participant_access)
            check.assert_called_once_with(channel,None,record.kind,{},departed_owner_id=record.owner_id)
            return result

    async def test_staff_can_archive_confirmed_departed_owner(self):
        f=self.fixture()
        result=await self.context(f)
        self.assertEqual(result,(f[2],f[3],f[4],None,{}))

    async def test_no_bypass_for_nonstaff_privacy_other_errors_or_winnings(self):
        for f,kwargs,error in [
            (self.fixture(),{"staff":False},ValueError),
            (self.fixture(),{"privacy":False},ValueError),
            (self.fixture(),{"archive_only":False},discord.NotFound),
            (self.fixture(code=10003),{},discord.NotFound),
            (self.fixture(kind="winnings"),{},discord.NotFound),
            (self.fixture(),{"participant_access":True},ValueError)]:
            with self.assertRaises(error):
                await self.context(f,**kwargs)

    def test_departed_owner_privacy_still_checks_every_grant(self):
        default=discord.Object(id=10)
        bot=discord.Object(id=11)
        owner=discord.Object(id=101)
        stranger=discord.Object(id=102)
        role=discord.Object(id=12)
        guild=NS(me=bot,chunked=True,owner_id=99,default_role=default,members=[],get_role=lambda rid:role if rid==12 else None)
        channel=NS(guild=guild,category_id=native.TYPES["support"].category,
            overwrites_for=lambda _:NS(view_channel=False),
            permissions_for=lambda target:NS(view_channel=target.id!=default.id,send_messages=True),
            overwrites={default:NS(view_channel=False),bot:NS(view_channel=True),owner:NS(view_channel=True),role:NS(view_channel=True)})
        with patch.object(native,"reviewer_roles",return_value={12}):
            self.assertFalse(native.privacy_ok(channel,None,"support"))
            self.assertTrue(native.privacy_ok(channel,None,"support",departed_owner_id=101))
            channel.overwrites[stranger]=NS(view_channel=True)
            self.assertFalse(native.privacy_ok(channel,None,"support",departed_owner_id=101))
            del channel.overwrites[stranger]
            del channel.overwrites[owner]
            self.assertTrue(native.privacy_ok(channel,None,"support",departed_owner_id=101))
