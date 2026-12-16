"""Narrow read-only cohort pilot: stable Discord IDs, membership and tenure only."""
import asyncio
import datetime as dt
import hmac
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from zoneinfo import ZoneInfo
from aiohttp import web
from novus_roles import GUILD_ID,ROLE_IDS,TENURE_NAMES
from dink_pilot_sync import evidence_loader,read_links
from dink_feed_registry import GROUP_ID,build_feed_snapshot
from cogs.tasks_cog import add_calendar_months

PATH="/contributions/cohort-preview"

def eligibility(guild):
    if guild.id!=GUILD_ID or not guild.chunked:
        raise ValueError("Complete guild cache required")
    result={}
    for m in guild.members:
        if m.bot:
            continue
        roles={r.id for r in m.roles}
        full=ROLE_IDS["member"] in roles
        trial=ROLE_IDS["trial member"] in roles
        if full==trial or ROLE_IDS["verified"] not in roles or ROLE_IDS["clan friend"] in roles:
            continue
        held=[name for name in TENURE_NAMES if ROLE_IDS[name] in roles]
        result[m.id]=("member" if full else "trial",held[0] if len(held)==1 and full else None)
    return result

def build_rows(guild,group,primary,alts,stamp,tasks,path):
    before=eligibility(guild)
    snapshot=build_feed_snapshot(group,primary,alts,guild,now=stamp)
    eligible_wids={row["wom_id"] for row in snapshot["accounts"]}
    current={}
    for did,_,wid in primary+alts:
        if did in before and wid in eligible_wids:
            current.setdefault(did,set()).add(wid)
    verified_primary={did for did,_,wid in primary if did in before and wid in eligible_wids}
    today=dt.datetime.fromtimestamp(stamp,dt.timezone.utc).astimezone(ZoneInfo("America/New_York")).date()
    rows=[]
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=3)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        if db.execute("SELECT group_id FROM guild_configs WHERE guild_id=?",(GUILD_ID,)).fetchone()!=(GROUP_ID,):
            raise ValueError("Unexpected clan")
        if (db.execute("SELECT discord_id,rsn,wom_id FROM links WHERE guild_id=?",(GUILD_ID,)).fetchall()!=primary
                or db.execute("SELECT discord_id,rsn,wom_id FROM alt_links WHERE guild_id=?",(GUILD_ID,)).fetchall()!=alts):
            raise ValueError("Link evidence changed")
        from cp_trial_window_evidence import trial_window_evidence
        observation=dt.datetime.fromtimestamp(stamp,dt.timezone.utc)
        primary_by_owner={did:wid for did,_,wid in primary if did in verified_primary}
        trial_windows=0
        trial_window_unknown=0
        for did in sorted(verified_primary):
            if before[did][0]=="trial":
                try:
                    window=trial_window_evidence(db.cursor(),did,primary_by_owner[did],observation)
                except sqlite3.OperationalError:
                    window={}
                trial_windows+=int(bool(window))
                trial_window_unknown+=int(not window)
            membership,rank=before[did]
            effective=None
            months=None
            if membership=="member":
                candidates=[]
                for account in tasks.get_linked_account_tenures(db.cursor(),GUILD_ID,GROUP_ID,did,group["memberships"]):
                    start=account.get("effective_joined_at")
                    if (account.get("player_id") not in current.get(did,set()) or account.get("expected_rank") not in TENURE_NAMES
                            or not isinstance(start,dt.datetime) or start.tzinfo is None or start.date()>today):
                        continue
                    count=(today.year-start.year)*12+today.month-start.month
                    count-=int(add_calendar_months(start,count).date()>today)
                    candidates.append((count,start.date()))
                if candidates:
                    months,effective=min(candidates,key=lambda x:(-x[0],x[1]))
            rows.append({"discord_id":did,"membership":membership,"rank":rank,"completed_months":months,
                         "effective_tenure_date":effective.isoformat() if effective is not None else None})
    if before!=eligibility(guild) or read_links(path,GUILD_ID)!=(primary,alts):
        raise ValueError("Cohort changed during read")
    missing={k:sum(state[0]==k and did not in verified_primary for did,state in before.items()) for k in ("member","trial")}
    log=__import__("logging").getLogger(__name__)
    log.info("CP cohort evidence audit verified_trial_windows=%d unresolved_trial_windows=%d unresolved_member_primary=%d unresolved_trial_primary=%d",
             trial_windows,trial_window_unknown,missing["member"],missing["trial"])
    return rows,missing

PROFILE_PATH="/contributions/vecs-profile-preview"

def vecs_profile_document(env,guild,group,primary,rows,stamp):
    # The user authorized Vecs only. Require the configured Dink tester to
    # be the same verified full member with the exact current WOM primary.
    actor=env.get("DINK_PILOT_USER_ID","")
    if not re.fullmatch(r"[0-9]{17,20}",actor) or env.get("DINK_PILOT_RSN","").strip().casefold()!="vecs":
        raise ValueError("Explicit Vecs test identity required")
    did=int(actor)
    linked=[wid for owner,_,wid in primary if owner==did]
    if len(linked)!=1 or type(linked[0]) is not int or linked[0]<=0:
        raise ValueError("Unique linked primary required")
    wid=linked[0]
    profiles=[p["player"] for p in group["memberships"] if p["player"]["id"]==wid]
    if len(profiles)!=1 or profiles[0]["username"].strip().casefold()!="vecs":
        raise ValueError("Current WOM identity mismatch")
    matches=[r for r in rows if r["discord_id"]==did]
    if len(matches)!=1 or matches[0]["membership"]!="member":
        raise ValueError("Verified full member required")
    row=matches[0]
    if row["rank"] is None or row["completed_months"] is None or row["effective_tenure_date"] is None:
        raise ValueError("Rank and tenure evidence required")
    member=guild.get_member(did)
    if member is None or member.bot:
        raise ValueError("Current Discord member required")
    roles={r.id for r in member.roles}
    if ROLE_IDS["verified"] not in roles or ROLE_IDS["member"] not in roles or roles & {ROLE_IDS["trial member"],ROLE_IDS["clan friend"]}:
        raise ValueError("Verified exclusive membership required")
    skills=[n for n in ("challenger","vanguard","paragon","master","grandmaster") if ROLE_IDS[n] in roles]
    return {"schema_version":2,"guild_id":GUILD_ID,"group_id":GROUP_ID,"generated_at":stamp,"complete":True,
            "roster":[{"wom_id":wid,"rsn":"vecs"}],"external_trial_accounts":[],
            "links":[{"wom_id":wid,"discord_id":did,"primary":True}],
            "active_discord_ids":[did],"trial_discord_ids":[],"ineligible_wom_ids":[],
            "rank_evidence":[{"discord_id":did,"current_rank":row["rank"],"completed_months":row["completed_months"],
                              "effective_tenure_date":row["effective_tenure_date"],"held_skill_ranks":skills}]}

def attach_cohort(bot,app,env):
    if env.get("CP_COHORT_PILOT_ENABLED")!="true":
        return
    token=env.get("CP_COHORT_PILOT_TOKEN","")
    if not re.fullmatch(r"[0-9a-f]{64}",token) or token in (
        env.get("CP_CONNECTIVITY_PILOT_TOKEN"),env.get("DINK_REGISTRY_KEY"),env.get("DINK_ENROLLMENT_KEY"),
        env.get("CP_APEX_EVIDENCE_HTTPS_TOKEN"),env.get("CP_TRIAL_PROJECTION_TOKEN"),env.get("RANKING_REGISTRY_TOKEN"),env.get("CP_MEMBERSHIP_HTTPS_TOKEN")):
        raise ValueError("Independent cohort credential required")
    root=Path(env.get("NOVUS_DATA_DIR",""))
    path=root/"wom_multi.db"
    if not root.is_absolute() or not path.is_file() or path.is_symlink():
        raise ValueError("Existing member database required")
    load=evidence_loader(bot,path)
    lock=asyncio.Lock()
    attempts=[]
    async def serve(request):
        headers={"Cache-Control":"no-store"}
        if not hmac.compare_digest(request.headers.get("Authorization","").encode(),("Bearer "+token).encode()):
            return web.Response(status=404,headers=headers)
        nonce=request.headers.get("X-Novus-Probe-Nonce","")
        if request.query or not re.fullmatch(r"[0-9a-f]{32}",nonce):
            return web.Response(status=400,headers=headers)
        now=time.monotonic()
        attempts[:]=[t for t in attempts if now-t<60]
        if not bot.is_ready() or lock.locked() or len(attempts)>=4:
            return web.Response(status=503,headers=headers)
        attempts.append(now)
        try:
            async with lock:
                guild=bot.get_guild(GUILD_ID)
                group,primary,alts,stamp=await asyncio.wait_for(load(guild),timeout=8)
                tasks=bot.get_cog("TasksCog")
                if tasks is None:
                    raise ValueError("Tenure service unavailable")
                rows,missing=build_rows(guild,group,primary,alts,stamp,tasks,path)
                if len(rows)>1000 or not 0<=int(time.time())-stamp<=30:
                    raise ValueError("Cohort out of bounds")
                if request.path==PROFILE_PATH:
                    document=vecs_profile_document(env,guild,group,primary,rows,stamp)
                    return web.json_response({"nonce":nonce,"snapshot":document},headers=headers)
                return web.json_response({"schema_version":1,"nonce":nonce,"generated_at":stamp,
                    "rows":rows,"unresolved_primary":missing},headers=headers)
        except Exception:
            return web.Response(status=503,headers=headers)
    app.router.add_get(PATH,serve,allow_head=False)
    if env.get("CP_VECS_PROFILE_PILOT_ENABLED")=="true":
        app.router.add_get(PROFILE_PATH,serve,allow_head=False)
