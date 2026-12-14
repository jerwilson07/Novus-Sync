"""Council-approved, one-time server permission and category cleanup."""
import asyncio
import logging
import sqlite3
from contextlib import closing

import discord
from discord.ext import commands

log=logging.getLogger("WOMBot")
GUILD=1532817291048124466
SYNC=1544463223535833148
VERSION="server-permissions-20261214-v1"
REASON="Council-approved permission and category cleanup (December 14, 2026)"
CATEGORIES={
    1532957347507601419:("General-tickets","GENERAL TICKETS",False),
    1560642906518331402:("Learn-A-Raid tickets","RAID ACADEMY TICKETS",True),
    1560643746188632205:("Application-tickets","APPLICATION TICKETS",True),
    1560643971623944203:("PVM-Diary-tickets","PVM DIARY TICKETS",True),
    1560644228420341770:("Raid-Elder-tickets","RAID ELDER TICKETS",True),
    1580675658504212611:("Novus Testing","NOVUS TESTING",False),
}
READ_ONLY={
    1532824813016580266:"landing-pad",
    1533538493714792539:"welcome-and-verify",
    1569146922843897955:"active-groups",
}
EVENT_ROLES={
    1534651761246212238:("Member",1826261000638017),
    1533946244018344016:("Trial Member",1826261000638017),
    1534581044274270388:("Clan Friend",1720707884371521),
    1533530993393401989:("Verified",1720707884371521),
}
STAFF={1532830960062693396:"Moderator",1533587986204069908:"Trial Moderator"}

async def cleanup_inventory(guild):
    """Read fresh channels without failing on unrelated newer Discord types."""
    from discord.channel import _guild_channel_factory
    raw=await guild._state.http.get_all_guild_channels(guild.id)
    channels={}
    seen=set()
    for item in raw:
        ident=int(item["id"])
        if ident in seen:
            raise ValueError("Duplicate channel in cleanup inventory")
        seen.add(ident)
        factory,_=_guild_channel_factory(item["type"])
        if factory is None:
            parent=int(item.get("parent_id") or 0)
            if ident in CATEGORIES or ident in READ_ONLY or parent in CATEGORIES:
                raise ValueError("Unsupported channel type in targeted cleanup scope")
            log.info("Council cleanup skipping unrelated unsupported channel type=%s",item["type"])
            continue
        channels[ident]=factory(guild=guild,state=guild._state,data=item)
    return channels

def overwrite_snapshot(channel):
    return {target.id:tuple(p.value for p in overwrite.pair())
            for target,overwrite in channel.overwrites.items()}

def private_category_overwrites(guild,staff):
    return {guild.default_role:discord.PermissionOverwrite(view_channel=False,read_message_history=False,send_messages=False),
            **{role:discord.PermissionOverwrite(view_channel=True,read_message_history=True,send_messages=True,add_reactions=True)
               for role in staff}}

def readonly_overwrites(channel,guild):
    overwrites=dict(channel.overwrites)
    default=overwrites.get(guild.default_role,discord.PermissionOverwrite())
    for role,ow in overwrites.items():
        if role.id!=guild.id and ow.send_messages is True:
            raise ValueError("Unexpected explicit send permission; review before locking channel")
    default.send_messages=False
    default.create_public_threads=False
    default.create_private_threads=False
    overwrites[guild.default_role]=default
    return overwrites

def done():
    with closing(sqlite3.connect("wom_multi.db",timeout=30)) as conn,conn:
        conn.execute("CREATE TABLE IF NOT EXISTS council_server_cleanup (version TEXT PRIMARY KEY)")
        return conn.execute("SELECT 1 FROM council_server_cleanup WHERE version=?",(VERSION,)).fetchone() is not None

def finish():
    with closing(sqlite3.connect("wom_multi.db",timeout=30)) as conn,conn:
        conn.execute("INSERT OR IGNORE INTO council_server_cleanup VALUES (?)",(VERSION,))

class CouncilServerCleanup(commands.Cog):
    def __init__(self,bot):
        self.bot=bot
        self.lock=asyncio.Lock()

    @commands.Cog.listener()
    async def on_ready(self):
        async with self.lock:
            if not self.bot.user or self.bot.user.id!=SYNC or await asyncio.to_thread(done):
                return
            guild=self.bot.get_guild(GUILD)
            if not guild or not guild.me or not guild.me.guild_permissions.administrator:
                return
            try:
                await self.apply(guild)
            except Exception:
                log.exception("Council server cleanup withheld or incomplete; no completion receipt")

    async def apply(self,guild):
        channels=await cleanup_inventory(guild)
        roles={r.id:r for r in await guild.fetch_roles()}
        staff=[]
        for rid,name in STAFF.items():
            role=roles.get(rid)
            if not role or role.name!=name:
                raise ValueError("Staff role identity mismatch")
            staff.append(role)
        desired_private=private_category_overwrites(guild,staff)
        desired_snapshot={target.id:tuple(p.value for p in ow.pair()) for target,ow in desired_private.items()}
        category_jobs=[]
        for cid,(old,new,make_private) in CATEGORIES.items():
            ch=channels.get(cid)
            if not isinstance(ch,discord.CategoryChannel) or ch.guild.id!=GUILD or ch.name not in (old,new):
                raise ValueError(f"Category identity mismatch: {cid}")
            children=[c for c in channels.values() if getattr(c,"category_id",None)==cid]
            snapshots={c.id:overwrite_snapshot(c) for c in children}
            before=overwrite_snapshot(ch)
            if make_private:
                if before not in ({},desired_snapshot):
                    raise ValueError(f"Ticket category permissions changed since export: {cid}")
                if before!=desired_snapshot and any(v==before for v in snapshots.values()):
                    raise ValueError(f"Ticket category has synchronized children; preserve existing access: {cid}")
            category_jobs.append((ch,new,make_private,before,snapshots))
        read_jobs=[]
        for cid,suffix in READ_ONLY.items():
            ch=channels.get(cid)
            if not isinstance(ch,discord.TextChannel) or ch.guild.id!=GUILD or not ch.name.endswith(suffix):
                raise ValueError(f"Read-only channel identity mismatch: {cid}")
            read_jobs.append((ch,readonly_overwrites(ch,guild)))
        role_jobs=[]
        for rid,(name,old_bits) in EVENT_ROLES.items():
            role=roles.get(rid)
            desired=discord.Permissions(old_bits)
            desired.create_events=False
            if (not role or role.name!=name or role.managed or role>=guild.me.top_role
                    or role.permissions.value not in (old_bits,desired.value)):
                raise ValueError(f"Event role identity or permission mismatch: {rid}")
            role_jobs.append((role,desired))
        # All identities and existing ticket permissions are checked before mutations.
        for ch,new,make_private,before,snapshots in category_jobs:
            kwargs={}
            if ch.name!=new:
                kwargs["name"]=new
            if make_private and before!=desired_snapshot:
                kwargs["overwrites"]=desired_private
            if kwargs:
                await ch.edit(reason=REASON,**kwargs)
            fresh=await guild.fetch_channel(ch.id)
            if fresh.name!=new or overwrite_snapshot(fresh)!=(desired_snapshot if make_private else before):
                raise ValueError("Category readback mismatch")
            for cid,snapshot in snapshots.items():
                child=await guild.fetch_channel(cid)
                if child.category_id!=ch.id or overwrite_snapshot(child)!=snapshot:
                    raise ValueError("Existing ticket or testing child changed")
            log.info("Council category cleanup verified channel=%s name=%s",ch.id,new)
        for ch,overwrites in read_jobs:
            expected={target.id:tuple(p.value for p in ow.pair()) for target,ow in overwrites.items()}
            if overwrite_snapshot(ch)!=expected:
                await ch.edit(overwrites=overwrites,reason=REASON)
            fresh=await guild.fetch_channel(ch.id)
            if overwrite_snapshot(fresh)!=expected:
                raise ValueError("Read-only channel readback mismatch")
            log.info("Council read-only channel verified channel=%s",ch.id)
        for role,desired in role_jobs:
            if role.permissions.value!=desired.value:
                await role.edit(permissions=desired,reason=REASON)
        live={r.id:r for r in await guild.fetch_roles()}
        for role,desired in role_jobs:
            if live[role.id].permissions.value!=desired.value:
                raise ValueError("Event permission readback mismatch")
        for rid in (*STAFF,1555579727031435436):
            if not live[rid].permissions.create_events or not live[rid].permissions.manage_events:
                raise ValueError("Authorized staff event permissions unavailable")
        await asyncio.to_thread(finish)
        log.info("Council server cleanup verified categories=%s readonly=%s event_roles=%s existing_ticket_access_preserved=True",len(category_jobs),len(read_jobs),len(role_jobs))

async def setup(bot):
    await bot.add_cog(CouncilServerCleanup(bot))
