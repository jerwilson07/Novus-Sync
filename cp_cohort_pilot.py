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
                return web.json_response({"schema_version":1,"nonce":nonce,"generated_at":stamp,
                    "rows":rows,"unresolved_primary":missing},headers=headers)
        except Exception:
            return web.Response(status=503,headers=headers)
    app.router.add_get(PATH,serve,allow_head=False)
