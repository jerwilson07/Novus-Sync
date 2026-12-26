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

def verified_rank_snapshot(guild,group,primary,alts,stamp,tasks,path):
    """Migration-only current rank/tenure evidence. Never infer CA or raid KC
    from Discord skill roles or a linked alt; unknown prestige stays unknown."""
    from cp_cohort_pilot import build_rows
    from novus_roles import ROLE_IDS
    snapshot=verified_snapshot(guild,group,primary,alts,stamp)
    eligible=set(snapshot["active_discord_ids"])|set(snapshot["trial_discord_ids"])
    rows,_=build_rows(guild,group,primary,alts,stamp,tasks,path)
    if len(rows)!=len(eligible) or {r["discord_id"] for r in rows}!=eligible:
        raise ValueError("Rank evidence scope differs from membership")
    ranks=[]
    for row in rows:
        did=row["discord_id"]
        member=guild.get_member(did)
        if member is None or member.bot:
            raise ValueError("Current member unavailable")
        roles={r.id for r in member.roles}
        held=[n for n in ("challenger","vanguard","paragon","master","grandmaster") if ROLE_IDS[n] in roles]
        result={"discord_id":did,"current_rank":row["rank"],"completed_months":row["completed_months"],
                "held_skill_ranks":held}
        if row["effective_tenure_date"] is not None:
            result["effective_tenure_date"]=row["effective_tenure_date"]
        ranks.append(result)
    if verified_snapshot(guild,group,primary,alts,stamp)!=snapshot:
        raise ValueError("Membership changed during rank evidence read")
    snapshot["rank_evidence"]=sorted(ranks,key=lambda r:r["discord_id"])
    return snapshot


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
    if env.get("CP_APEX_EVIDENCE_HTTPS_ENABLED")=="true":
        rank_token=env.get("CP_APEX_EVIDENCE_HTTPS_TOKEN","")
        if (not re.fullmatch(r"[0-9a-f]{64}",rank_token)
                or any(rank_token==v for k,v in env.items() if k!="CP_APEX_EVIDENCE_HTTPS_TOKEN")):
            raise ValueError("Independent rank evidence credential required")
        rank_lock=asyncio.Lock()
        rank_attempts=[]
        async def rank_evidence(request):
            headers={"Cache-Control":"no-store"}
            if not hmac.compare_digest(request.headers.get("Authorization","").encode(),("Bearer "+rank_token).encode()):
                return web.Response(status=404,headers=headers)
            if request.query:
                return web.Response(status=400,headers=headers)
            clock=time.monotonic()
            rank_attempts[:]=[t for t in rank_attempts if clock-t<60]
            if not bot.is_ready() or rank_lock.locked() or len(rank_attempts)>=10:
                return web.Response(status=503,headers=headers)
            rank_attempts.append(clock)
            try:
                async with rank_lock:
                    guild=bot.get_guild(GUILD_ID)
                    tasks=bot.get_cog("TasksCog")
                    if guild is None or tasks is None:
                        raise ValueError("Current rank evidence unavailable")
                    group,primary,alts,stamp=await asyncio.wait_for(load(guild),timeout=8)
                    doc=verified_rank_snapshot(guild,group,primary,alts,stamp,tasks,path)
                    if not 0<=int(time.time())-stamp<=30 or await asyncio.to_thread(read_links,path,GUILD_ID)!=(primary,alts):
                        raise ValueError("Rank evidence changed")
                    from cp_cohort_pilot import eligibility
                    observed=eligibility(guild)
                    if (any(observed.get(r["discord_id"],(None,None))[1]!=r["current_rank"] for r in doc["rank_evidence"])
                            or verified_snapshot(guild,group,primary,alts,stamp)!={k:v for k,v in doc.items() if k!="rank_evidence"}):
                        raise ValueError("Rank evidence changed")
                    return web.json_response(doc,headers=headers)
            except Exception:
                return web.Response(status=503,headers=headers)
        app.router.add_get("/contributions/rank-evidence",rank_evidence,allow_head=False)
    app.router.add_get("/contributions/rank-authority",authority,allow_head=False)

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

