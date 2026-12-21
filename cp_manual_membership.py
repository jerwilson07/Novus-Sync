"""Dedicated, bounded, read-only membership transport for achievement capture."""
import asyncio
import hmac
import re
import time
from aiohttp import web
from novus_roles import GUILD_ID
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


ACHIEVEMENT_PATH="/contributions/member-achievements"

def achievement_primary(snapshot,did):
    if did not in set(snapshot["active_discord_ids"])|set(snapshot["trial_discord_ids"]):
        raise ValueError("Verified member required")
    links=[r for r in snapshot["links"] if r["discord_id"]==did and r["primary"]]
    if len(links)!=1:
        raise ValueError("Unique primary required")
    wid=links[0]["wom_id"]
    roster=[r for r in snapshot["roster"] if r["wom_id"]==wid]
    if len(roster)!=1:
        raise ValueError("Current primary required")
    return wid,roster[0]["rsn"]

async def fresh_achievement_member(guild,did,snapshot):
    from novus_roles import ROLE_IDS
    member=await asyncio.wait_for(guild.fetch_member(did),timeout=5)
    if member.id!=did or member.bot:
        return False
    roles={r.id for r in member.roles}
    full=ROLE_IDS["member"] in roles
    trial=ROLE_IDS["trial member"] in roles
    return (full!=trial and ROLE_IDS["verified"] in roles and ROLE_IDS["clan friend"] not in roles
            and ((full and did in snapshot["active_discord_ids"]) or (trial and did in snapshot["trial_discord_ids"])))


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

    # Separate bounded self-service lookup: never expose Council or roster data.
    achievement_lock=asyncio.Lock()
    achievement_attempts=[]
    async def achievements(request):
        headers={"Cache-Control":"no-store"}
        if not hmac.compare_digest(request.headers.get("Authorization","").encode(),("Bearer "+token).encode()):
            return web.Response(status=404,headers=headers)
        nonce=request.headers.get("X-Novus-Probe-Nonce","")
        raw=request.headers.get("X-Novus-Member-User","")
        if request.query or not re.fullmatch(r"[0-9a-f]{32}",nonce) or not re.fullmatch(r"[0-9]{17,20}",raw):
            return web.Response(status=400,headers=headers)
        did=int(raw)
        now=time.monotonic()
        achievement_attempts[:]=[t for t in achievement_attempts if now-t<60]
        if not bot.is_ready() or achievement_lock.locked() or len(achievement_attempts)>=8:
            return web.Response(status=503,headers=headers)
        achievement_attempts.append(now)
        try:
            async with achievement_lock:
                guild=bot.get_guild(GUILD_ID)
                group,primary,alts,stamp=await asyncio.wait_for(load(guild),timeout=8)
                snapshot=verified_snapshot(guild,group,primary,alts,stamp)
                wid,rsn=achievement_primary(snapshot,did)
                if not await fresh_achievement_member(guild,did,snapshot):
                    return web.Response(status=404,headers=headers)
                from cp_cohort_pilot import vecs_achievement_document
                evidence=await asyncio.wait_for(vecs_achievement_document(bot,rsn),timeout=15)
                if (await asyncio.to_thread(read_links,path,GUILD_ID)!=(primary,alts)
                        or not 0<=int(time.time())-stamp<=30
                        or snapshot!=verified_snapshot(guild,group,primary,alts,stamp)
                        or not await fresh_achievement_member(guild,did,snapshot)):
                    raise ValueError("Primary changed during lookup")
                return web.json_response({"nonce":nonce,"discord_id":did,"wom_id":wid,
                    "evidence":evidence},headers=headers)
        except Exception:
            return web.Response(status=503,headers=headers)
    app.router.add_get(ACHIEVEMENT_PATH,achievements,allow_head=False)
    app.router.add_get(PATH,serve,allow_head=False)
    return True
