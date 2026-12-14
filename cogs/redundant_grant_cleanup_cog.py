"""One-time cleanup of provably redundant communication grants in public/member categories."""
import asyncio
import logging
from collections import defaultdict

import discord
from discord.ext import commands

from cogs.council_server_cleanup_cog import GUILD,SYNC,done,finish,REASON

log=logging.getLogger("WOMBot")
VERSION="redundant-communication-grants-20261214-v1"
CATEGORIES={
    1532824486578229409:"ACTIVITY HUB",
    1532824279391928563:"COMMUNITY",
    1532828305924030646:"EVERYTHING PVM",
    1532824223091785901:"INFORMATION",
    1556673315924615319:"START HERE",
    1532817292205883513:"CLAN VOICE",
}
# Preserve visibility, connect, moderation, and elevated permissions explicitly.
SAFE_NAMES=("add_reactions","attach_files","embed_links","external_emojis",
            "external_stickers","read_message_history","send_messages",
            "send_messages_in_threads","send_polls","send_voice_messages",
            "send_tts_messages","create_public_threads","create_private_threads")
SAFE_MASK=discord.Permissions(**{name:True for name in SAFE_NAMES}).value

def snapshot(item):
    result={}
    for row in item.get("permission_overwrites",[]):
        key=(int(row["type"]),int(row["id"]))
        if key in result:
            raise ValueError("Duplicate permission target")
        allow,deny=int(row["allow"]),int(row["deny"])
        if allow&deny:
            raise ValueError("Ambiguous overlapping grant and deny")
        result[key]=(allow,deny)
    return result

def simplify(overwrites,roles,everyone_id,eligible):
    """Only remove an allow bit that already survives for EVERY role combination.

    @everyone and the target role's base grants are ORed before channel
    overwrites. Any role-level deny for that bit makes the optimization unsafe:
    another assigned role could then depend on this allow to win the conflict.
    Member overrides are applied last and remain untouched.
    """
    result=dict(overwrites)
    ev_allow,ev_deny=overwrites.get((0,everyone_id),(0,0))
    any_role_deny=0
    for (kind,rid),(_,deny) in overwrites.items():
        if kind==0 and rid!=everyone_id:
            any_role_deny|=deny
    removed=0
    for (kind,rid),(allow,deny) in overwrites.items():
        if kind!=0 or rid not in eligible or rid==everyone_id:
            continue
        guaranteed=((roles[everyone_id]|roles[rid])&~ev_deny)|ev_allow
        redundant=allow&guaranteed&~any_role_deny&SAFE_MASK
        if not redundant:
            continue
        removed+=redundant.bit_count()
        remaining=(allow&~redundant,deny)
        # Keep empty target entries to preserve existing category-sync semantics.
        result[(kind,rid)]=remaining
    return result,removed

def plan_group(group,roles,everyone_id,eligible):
    """Preserve the distinction between synchronized and customized children."""
    parent,*children=group
    before={int(c["id"]):snapshot(c) for c in group}
    after={}
    total=0
    for cid,old in before.items():
        after[cid],removed=simplify(old,roles,everyone_id,eligible)
        total+=removed
    pid=int(parent["id"])
    for child in children:
        cid=int(child["id"])
        if (before[cid]==before[pid])!=(after[cid]==after[pid]):
            # Don't silently change which channels inherit future category edits.
            return before,before,0
    return before,after,total

def serialize(overwrites):
    return [{"type":kind,"id":str(rid),"allow":str(allow),"deny":str(deny)}
            for (kind,rid),(allow,deny) in sorted(overwrites.items())]

async def inventory(guild):
    raw=await guild._state.http.get_all_guild_channels(guild.id)
    by_id={}
    for item in raw:
        cid=int(item["id"])
        if cid in by_id:
            raise ValueError("Duplicate live channel")
        by_id[cid]=item
    return by_id

async def role_snapshot(guild):
    roles=await guild.fetch_roles()
    bits={r.id:r.permissions.value for r in roles}
    eligible={r.id for r in roles if not r.managed and not r.permissions.administrator and r.id!=guild.id}
    return bits,eligible

class RedundantGrantCleanup(commands.Cog):
    def __init__(self,bot):
        self.bot=bot
        self.lock=asyncio.Lock()

    @commands.Cog.listener()
    async def on_ready(self):
        async with self.lock:
            if not self.bot.user or self.bot.user.id!=SYNC or await asyncio.to_thread(done,VERSION):
                return
            guild=self.bot.get_guild(GUILD)
            if not guild or not guild.me or not guild.me.guild_permissions.administrator:
                return
            try:
                # Prior migrations must be complete before editing their channels.
                if not await asyncio.to_thread(done,"activity-neutral-overwrites-20261214-v1"):
                    return
                await self.apply(guild)
            except Exception:
                log.exception("Redundant communication grant cleanup stopped; no completion receipt")

    async def apply(self,guild):
        from discord.channel import _guild_channel_factory
        roles,eligible=await role_snapshot(guild)
        live=await inventory(guild)
        jobs=[]
        for cid,name in CATEGORIES.items():
            parent=live.get(cid)
            if not parent or parent["type"]!=4 or parent["name"]!=name:
                raise ValueError(f"Category identity mismatch: {cid}")
            children=[item for item in live.values() if int(item.get("parent_id") or 0)==cid]
            if any(_guild_channel_factory(item["type"])[0] is None for item in children):
                log.info("Redundant grant cleanup skipping category with unsupported child: %s",name)
                continue
            group=[parent,*children]
            before,after,count=plan_group(group,roles,guild.id,eligible)
            jobs.append((cid,group,before,after,count))
        changed=removed=checked=0
        for pid,group,before,after,count in jobs:
            if await role_snapshot(guild)!=(roles,eligible):
                raise ValueError("Server role permissions changed during cleanup")
            fresh=await inventory(guild)
            if {int(c["id"]) for c in group[1:]}!={int(c["id"]) for c in fresh.values() if int(c.get("parent_id") or 0)==pid}:
                raise ValueError("Category membership changed during cleanup")
            if any(cid not in fresh or snapshot(fresh[cid])!=old for cid,old in before.items()):
                raise ValueError("Channel permissions changed during cleanup")
            if count:
                for item in group:
                    cid=int(item["id"])
                    current=snapshot((await inventory(guild))[cid])
                    if current==after[cid]:
                        continue
                    if current!=before[cid]:
                        raise ValueError("Unexpected concurrent permission update")
                    await guild._state.http.edit_channel(cid,reason=REASON,permission_overwrites=serialize(after[cid]))
                verified=await inventory(guild)
                if any(cid not in verified or snapshot(verified[cid])!=wanted for cid,wanted in after.items()):
                    raise ValueError("Permission readback mismatch")
                removed+=count
                changed+=sum(before[cid]!=after[cid] for cid in before)
            checked+=len(group)
            log.info("Redundant grant category verified category=%s removed=%s checked=%s",pid,count,len(group))
        if await role_snapshot(guild)!=(roles,eligible):
            raise ValueError("Role permission readback changed")
        await asyncio.to_thread(finish,VERSION)
        log.info("Redundant communication grant cleanup verified channels_checked=%s channels_changed=%s duplicate_allow_bits_removed=%s private_categories_untouched=True",checked,changed,removed)

async def setup(bot):
    await bot.add_cog(RedundantGrantCleanup(bot))
