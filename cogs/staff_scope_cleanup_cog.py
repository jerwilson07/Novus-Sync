"""Council-approved restriction of broad staff administration privileges."""
import asyncio
import logging
import discord
from discord.ext import commands
from cogs.council_server_cleanup_cog import GUILD,SYNC,STAFF,done,finish
from cogs.redundant_grant_cleanup_cog import inventory,snapshot

log=logging.getLogger("WOMBot")
VERSION="staff-administration-scope-20261214-v1"
ORIGINAL=1721816418086871
REMOVE=("manage_roles","manage_channels")
REASON="Council-approved staff permission scope; preserve channel-specific access"

def restricted_permissions():
    p=discord.Permissions(ORIGINAL)
    for name in REMOVE:
        setattr(p,name,False)
    return p

def validate_staff_roles(roles,bot_top_role):
    expected=restricted_permissions()
    result=[]
    for rid,name in STAFF.items():
        r=roles.get(rid)
        if (r is None or r.name!=name or r.managed or r>=bot_top_role or
                r.permissions.value not in (ORIGINAL,expected.value)):
            raise ValueError(f"Staff identity or permissions changed: {rid}")
        result.append(r)
    return result

class StaffScopeCleanup(commands.Cog):
    def __init__(self,bot):
        self.bot=bot
        self.lock=asyncio.Lock()

    @commands.Cog.listener()
    async def on_ready(self):
        async with self.lock:
            if not self.bot.user or self.bot.user.id!=SYNC or await asyncio.to_thread(done,VERSION):
                return
            if not await asyncio.to_thread(done,"neutral-role-overwrites-20261214-v1"):
                return
            guild=self.bot.get_guild(GUILD)
            if not guild or not guild.me or not guild.me.guild_permissions.administrator:
                return
            try:
                await self.apply(guild)
            except Exception:
                log.exception("Staff scope cleanup stopped; no completion receipt")

    async def apply(self,guild):
        roles={r.id:r for r in await guild.fetch_roles()}
        staff=validate_staff_roles(roles,guild.me.top_role)
        original={rid:r.permissions.value for rid,r in roles.items()}
        channels=await inventory(guild)
        before={cid:snapshot(c) for cid,c in channels.items()}
        expected=restricted_permissions()
        changed=[]
        try:
            for r in staff:
                live={x.id:x for x in await guild.fetch_roles()}
                current=live.get(r.id)
                if current is None or current.permissions.value!=original[r.id]:
                    raise ValueError("Concurrent role permission change")
                if current.permissions.value!=expected.value:
                    await current.edit(permissions=expected,reason=REASON)
                    changed.append(r.id)
            live={r.id:r.permissions.value for r in await guild.fetch_roles()}
            if live!={rid:(expected.value if rid in STAFF else bits) for rid,bits in original.items()}:
                raise ValueError("Role permission readback mismatch")
            after=await inventory(guild)
            # New or closed tickets may appear concurrently; compare existing channels.
            if any(snapshot(after[cid])!=bits for cid,bits in before.items() if cid in after):
                raise ValueError("Existing channel overwrite changed during staff cleanup")
        except Exception:
            # Restore only changes made by this migration and only when the
            # current role still matches our exact intended value.
            live={r.id:r for r in await guild.fetch_roles()}
            for rid in reversed(changed):
                r=live.get(rid)
                if r and r.permissions.value==expected.value:
                    try:
                        await r.edit(permissions=discord.Permissions(original[rid]),reason="Restore interrupted staff permission cleanup")
                    except discord.HTTPException:
                        log.exception("Staff scope rollback failed role=%s",rid)
            raise
        await asyncio.to_thread(finish,VERSION)
        log.info("Staff scope cleanup verified roles=2 removed=manage_roles,manage_channels channel_overwrites_preserved=True other_role_bits_preserved=True")

async def setup(bot):
    await bot.add_cog(StaffScopeCleanup(bot))
