"""One-time cosmetic removal of empty channel role entries only."""
import asyncio
import logging

import discord
from discord.ext import commands

from cogs.council_server_cleanup_cog import GUILD,SYNC,done,finish,REASON
from cogs.redundant_grant_cleanup_cog import (
    CATEGORIES,VERSION as PRIOR_VERSION,inventory,role_snapshot,snapshot,
)

log=logging.getLogger("WOMBot")
VERSION="neutral-role-overwrites-20261214-v1"

def plan_empty_entries(group,eligible):
    parent,*children=group
    pid=int(parent["id"])
    before={int(c["id"]):snapshot(c) for c in group}
    after={cid:{key:bits for key,bits in old.items()
                if not (key[0]==0 and key[1] in eligible and bits==(0,0))}
           for cid,old in before.items()}
    # Never cause a customized channel to become synchronized or vice versa.
    if any((before[int(c["id"])]==before[pid]) !=
           (after[int(c["id"])]==after[pid]) for c in children):
        return before,before,True
    return before,after,False

def verify_only_empty_removed(before,after,eligible):
    if any(key not in before or before[key]!=bits for key,bits in after.items()):
        raise ValueError("Unexpected permission change")
    for key in before.keys()-after.keys():
        if key[0]!=0 or key[1] not in eligible or before[key]!=(0,0):
            raise ValueError("Nonempty or protected permission entry removed")

class NeutralRoleCleanup(commands.Cog):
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
            if not await asyncio.to_thread(done,PRIOR_VERSION):
                return
            try:
                await self.apply(guild)
            except Exception:
                log.exception("Neutral role cleanup stopped; no completion receipt")

    async def apply(self,guild):
        from discord.channel import _guild_channel_factory
        roles,eligible=await role_snapshot(guild)
        live=await inventory(guild)
        jobs=[]
        for pid,name in CATEGORIES.items():
            parent=live.get(pid)
            if not parent or parent["type"]!=4 or parent["name"]!=name:
                raise ValueError(f"Category identity mismatch: {pid}")
            children=[c for c in live.values() if int(c.get("parent_id") or 0)==pid]
            if any(_guild_channel_factory(c["type"])[0] is None for c in children):
                log.info("Neutral role cleanup skipped unsupported category=%s",pid)
                continue
            before,after,blocked=plan_empty_entries([parent,*children],eligible)
            for cid in before:
                verify_only_empty_removed(before[cid],after[cid],eligible)
            jobs.append((pid,before,after,blocked))
        checked=changed=removed=skipped=0
        for pid,before,after,blocked in jobs:
            checked+=len(before)
            if blocked:
                skipped+=1
                log.info("Neutral role cleanup preserved category synchronization category=%s",pid)
                continue
            if await role_snapshot(guild)!=(roles,eligible):
                raise ValueError("Server role permissions changed")
            fresh=await inventory(guild)
            if {cid for cid,c in fresh.items() if int(c.get("parent_id") or 0)==pid}!=set(before)-{pid}:
                raise ValueError("Category membership changed")
            if any(cid not in fresh or snapshot(fresh[cid])!=old for cid,old in before.items()):
                raise ValueError("Channel permissions changed")
            for cid,old in before.items():
                for key in sorted(old.keys()-after[cid].keys()):
                    # Delete a single neutral role entry, never replace the full
                    # overwrite list. Read again in case category sync removed it.
                    current=snapshot((await inventory(guild))[cid])
                    verify_only_empty_removed(old,current,eligible)
                    if not after[cid].keys()<=current.keys():
                        raise ValueError("Unexpected overwrite removal")
                    if key not in current:
                        continue
                    if current[key]!=(0,0):
                        raise ValueError("Permission entry is no longer neutral")
                    await guild._state.http.delete_channel_permissions(cid,key[1],reason=REASON)
            verified=await inventory(guild)
            if any(cid not in verified or snapshot(verified[cid])!=wanted for cid,wanted in after.items()):
                raise ValueError("Permission readback mismatch")
            if await role_snapshot(guild)!=(roles,eligible):
                raise ValueError("Role permissions changed during cleanup")
            changed+=sum(before[cid]!=after[cid] for cid in before)
            removed+=sum(len(before[cid])-len(after[cid]) for cid in before)
            log.info("Neutral role category verified category=%s entries_removed=%s",pid,sum(len(before[cid])-len(after[cid]) for cid in before))
        await asyncio.to_thread(finish,VERSION)
        log.info("Neutral role cleanup verified channels_checked=%s channels_changed=%s empty_entries_removed=%s groups_skipped=%s all_nonzero_overwrites_preserved=True",checked,changed,removed,skipped)

async def setup(bot):
    await bot.add_cog(NeutralRoleCleanup(bot))
