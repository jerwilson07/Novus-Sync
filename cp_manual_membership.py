"""Dedicated, bounded, read-only membership transport for achievement capture."""
import asyncio
import hmac
import re
import time
from aiohttp import web
from novus_roles import GUILD_ID
from cp_role_authority import role_owner,legacy_tenure_writes
from dink_pilot_sync import read_links
from ranking_registry import build_contributions_snapshot

PATH="/contributions/membership"

def verified_snapshot(guild, group, primary, alts, stamp):
    from cp_cohort_pilot import eligibility
    eligible=eligibility(guild)
    result=build_contributions_snapshot(group,primary,alts,guild,now=stamp)
    active=set(result["active_discord_ids"]) & {did for did,(kind,_) in eligible.items() if kind=="member"}
    trials=set(result["trial_discord_ids"]) & {did for did,(kind,_) in eligible.items() if kind=="trial"}
    result["active_discord_ids"]=sorted(active)
    result["trial_discord_ids"]=sorted(trials)
    # This feed is for permanent primary-bound achievements only; alt links
    # are not exported. Original roster/ineligible evidence remains intact.
    result["links"]=[row for row in result["links"] if row["primary"] and row["discord_id"] in active|trials]
    if len(result["roster"])>500 or len(result["links"])>500:
        raise ValueError("Membership scope too large")
    return result

def attach_manual_membership(bot,app,env,path,load):
    if env.get("CP_MANUAL_MEMBERSHIP_ENABLED")!="true":
        return False
    token=env.get("CP_MANUAL_MEMBERSHIP_TOKEN","")
    if (not re.fullmatch(r"[0-9a-f]{64}",token)
            or any(token==v for k,v in env.items() if k!="CP_MANUAL_MEMBERSHIP_TOKEN")):
        raise ValueError("Dedicated manual membership credential required")
    lock=asyncio.Lock()
    attempts=[]
    async def serve(request):
        headers={"Cache-Control":"no-store"}
        if not hmac.compare_digest(request.headers.get("Authorization","").encode(),("Bearer "+token).encode()):
            return web.Response(status=404,headers=headers)
        if request.query:
            return web.Response(status=400,headers=headers)
        now=time.monotonic()
        attempts[:]=[t for t in attempts if now-t<60]
        if not bot.is_ready() or lock.locked() or len(attempts)>=5:
            return web.Response(status=503,headers=headers)
        attempts.append(now)
        try:
            async with lock:
                guild=bot.get_guild(GUILD_ID)
                group,primary,alts,stamp=await asyncio.wait_for(load(guild),timeout=8)
                snapshot=verified_snapshot(guild,group,primary,alts,stamp)
                current=await asyncio.to_thread(read_links,path,GUILD_ID)
                if current!=(primary,alts) or not 0<=int(time.time())-stamp<=30:
                    raise ValueError("Membership changed during read")
                # Recheck Discord roles after the DB read.
                if snapshot!=verified_snapshot(guild,group,primary,alts,stamp):
                    raise ValueError("Membership changed during read")
                return web.json_response(snapshot,headers=headers)
        except Exception:
            return web.Response(status=503,headers=headers)
    async def authority(request):
        headers={"Cache-Control":"no-store"}
        if not hmac.compare_digest(request.headers.get("Authorization","").encode(),("Bearer "+token).encode()):
            return web.Response(status=404,headers=headers)
        nonce=request.headers.get("X-Novus-Probe-Nonce","")
        if request.query or not re.fullmatch(r"[0-9a-f]{32}",nonce):
            return web.Response(status=400,headers=headers)
        if not bot.is_ready() or bot.get_guild(GUILD_ID) is None or bot.get_cog("TasksCog") is None:
            return web.Response(status=503,headers=headers)
        return web.json_response({"schema_version":1,"guild_id":GUILD_ID,"nonce":nonce,
            "generated_at":int(time.time()),"owner":role_owner(),
            "legacy_tenure_writes":legacy_tenure_writes(GUILD_ID)},headers=headers)
    app.router.add_get("/contributions/rank-authority",authority,allow_head=False)
    app.router.add_get(PATH,serve,allow_head=False)
    return True
