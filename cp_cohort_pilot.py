"""Narrow read-only cohort pilot: stable Discord IDs, membership and tenure only."""
import asyncio
import datetime as dt
import hmac
import re
import sqlite3
import time
from contextlib import closing
from collections import Counter
from pathlib import Path
from zoneinfo import ZoneInfo
from aiohttp import web
from novus_roles import GUILD_ID,ROLE_IDS,TENURE_NAMES
from dink_pilot_sync import evidence_loader,read_links
from dink_feed_registry import GROUP_ID,build_feed_snapshot
from cogs.tasks_cog import add_calendar_months,has_verifiable_wom_roster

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
        from cp_trial_window_evidence import inspect_trial_window
        observation=dt.datetime.fromtimestamp(stamp,dt.timezone.utc)
        primary_by_owner={did:wid for did,_,wid in primary if did in verified_primary}
        trial_windows=0
        trial_window_unknown=0
        trial_reasons=Counter()
        for did in sorted(verified_primary):
            if before[did][0]=="trial":
                try:
                    window,reason=inspect_trial_window(db.cursor(),did,primary_by_owner[did],observation)
                except sqlite3.Error:
                    window,reason={},"trial_evidence_unavailable"
                trial_windows+=int(bool(window))
                trial_window_unknown+=int(not window)
                if not window:
                    trial_reasons[reason or "trial_evidence_unavailable"]+=1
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
    # Report only fixed aggregate reason codes; member identifiers remain
    # restricted to the authenticated Council Evidence Audit interaction.
    roster_ids={row["player"]["id"] for row in group["memberships"]}
    link_counts=Counter(wid for _,_,wid in primary+alts if type(wid) is int and wid>0)
    primary_reasons={"member":Counter(),"trial":Counter()}
    for did,(kind,_) in before.items():
        if did not in verified_primary:
            reason=primary_issue(did,primary,roster_ids,link_counts) or "primary_snapshot_unavailable"
            primary_reasons[kind][reason]+=1
    log.info("CP cohort evidence hold reasons trial_windows=%s member_primary=%s trial_primary=%s",
             dict(sorted(trial_reasons.items())),dict(sorted(primary_reasons["member"].items())),
             dict(sorted(primary_reasons["trial"].items())))
    return rows,missing


def primary_issue(did,primary,roster_ids,link_counts):
    """Do not substitute an alt when a primary is missing or ambiguous."""
    links=[wid for owner,_,wid in primary if owner==did]
    if not links:
        return "primary_missing"
    if len(links)!=1:
        return "primary_ambiguous"
    wid=links[0]
    if type(wid) is not int or wid<=0:
        return "primary_invalid"
    if wid not in roster_ids:
        return "primary_outside_roster"
    if link_counts.get(wid,0)!=1:
        return "primary_link_conflict"
    return None


def diagnose_evidence(guild,group,primary,alts,stamp,tasks,path):
    """Inspect individual issues even if the scoring snapshot would fail closed."""
    before=eligibility(guild)
    if not has_verifiable_wom_roster(group,GROUP_ID):
        raise ValueError("Complete Novus membership evidence required")
    roster_ids={m["player"]["id"] for m in group["memberships"]}
    link_counts=Counter(wid for _,_,wid in primary+alts if type(wid) is int and wid>0)
    observation=dt.datetime.fromtimestamp(stamp,dt.timezone.utc)
    today=observation.astimezone(ZoneInfo("America/New_York")).date()
    issues=[]
    def issue(did,kind,reason):
        issues.append({"discord_id":did,"membership":kind,"issue":reason})
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=3)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        if db.execute("SELECT group_id FROM guild_configs WHERE guild_id=?",(GUILD_ID,)).fetchone()!=(GROUP_ID,):
            raise ValueError("Unexpected clan")
        if (db.execute("SELECT discord_id,rsn,wom_id FROM links WHERE guild_id=?",(GUILD_ID,)).fetchall()!=primary
                or db.execute("SELECT discord_id,rsn,wom_id FROM alt_links WHERE guild_id=?",(GUILD_ID,)).fetchall()!=alts):
            raise ValueError("Link evidence changed")
        from cp_trial_window_evidence import inspect_trial_window
        for did,(kind,rank) in sorted(before.items()):
            if kind=="member" and rank is None:
                issue(did,kind,"rank_missing_or_ambiguous")
            reason=primary_issue(did,primary,roster_ids,link_counts)
            if reason:
                issue(did,kind,reason)
                continue
            wid=next(v for owner,_,v in primary if owner==did)
            if kind=="trial":
                try:
                    _,reason=inspect_trial_window(db.cursor(),did,wid,observation)
                except sqlite3.Error:
                    reason="trial_evidence_unavailable"
                if reason:
                    issue(did,kind,reason)
            else:
                eligible={v for owner,_,v in primary+alts if owner==did and type(v) is int
                          and v in roster_ids and link_counts[v]==1}
                try:
                    valid=False
                    for account in tasks.get_linked_account_tenures(db.cursor(),GUILD_ID,GROUP_ID,did,group["memberships"]):
                        start=account.get("effective_joined_at")
                        if (account.get("player_id") in eligible and account.get("expected_rank") in TENURE_NAMES
                                and isinstance(start,dt.datetime) and start.tzinfo is not None
                                and start.utcoffset() is not None and start.date()<=today):
                            valid=True
                            break
                    if not valid:
                        issue(did,kind,"tenure_unverified")
                except (ValueError,TypeError,sqlite3.Error):
                    issue(did,kind,"tenure_evidence_unavailable")
    if before!=eligibility(guild) or read_links(path,GUILD_ID)!=(primary,alts):
        raise ValueError("Cohort changed during audit")
    __import__("logging").getLogger(__name__).info("Council ranking evidence audit counts=%s",
        dict(sorted(Counter(row["issue"] for row in issues).items())))
    return issues


PROFILE_PATH="/contributions/vecs-profile-preview"
COUNCIL_PATH="/contributions/council-rank-preview"
COUNCIL_AUDIT_PATH="/contributions/council-evidence-audit"

def vecs_profile_document(env,guild,group,primary,rows,stamp):
    # The user authorized Vecs only. Require the configured Dink tester to
    # be the same verified full member with the exact current WOM primary.
    actor=env.get("DINK_PILOT_USER_ID","")
    if not re.fullmatch(r"[0-9]{17,20}",actor) or env.get("DINK_PILOT_RSN","").strip().casefold()!="vecs":
        raise ValueError("Explicit Vecs test identity required")
    return personal_profile_document(guild,group,primary,rows,stamp,int(actor),expected_name="vecs")

def council_member(guild,did):
    member=guild.get_member(did)
    return member is not None and not member.bot and bool({r.id for r in member.roles}&{ROLE_IDS["founder"],ROLE_IDS["council"]})

async def fresh_council_member(guild,did):
    if guild is None or guild.id!=GUILD_ID:
        return False
    try:
        member=await asyncio.wait_for(guild.fetch_member(did),timeout=5)
        return (member.id==did and not member.bot
                and bool({r.id for r in member.roles}&{ROLE_IDS["founder"],ROLE_IDS["council"]}))
    except Exception:
        return False


def personal_profile_document(guild,group,primary,rows,stamp,did,*,expected_name=None):
    linked=[wid for owner,_,wid in primary if owner==did]
    if len(linked)!=1 or type(linked[0]) is not int or linked[0]<=0:
        raise ValueError("Unique linked primary required")
    wid=linked[0]
    profiles=[p["player"] for p in group["memberships"] if p["player"]["id"]==wid]
    if len(profiles)!=1:
        raise ValueError("Current WOM identity mismatch")
    name=profiles[0]["username"].strip().casefold()
    if expected_name is not None and name!=expected_name:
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
            "roster":[{"wom_id":wid,"rsn":name}],"external_trial_accounts":[],
            "links":[{"wom_id":wid,"discord_id":did,"primary":True}],
            "active_discord_ids":[did],"trial_discord_ids":[],"ineligible_wom_ids":[],
            "rank_evidence":[{"discord_id":did,"current_rank":row["rank"],"completed_months":row["completed_months"],
                              "effective_tenure_date":row["effective_tenure_date"],"held_skill_ranks":skills}]}

# Scope the provider response to CP-relevant positive evidence only.
ACHIEVEMENT_PATH="/contributions/vecs-achievement-preview"
CP_LOG_NAMES=frozenset((
    "infernal cape","dizana's quiver","dizana's quiver (uncharged)",
    "cursed phalanx","masori crafting kit","menaphite ornament kit",
    "ancient remnant","remnant of akkha","remnant of ba-ba","remnant of kephri","remnant of zebak",
    "ancient blood ornament kit","purifying sigil",
    "twisted ancestral colour kit","twisted ancestral kit","metamorphic dust",
    "holy ornament kit","sanguine ornament kit","sanguine dust"))
CP_TASK_NAMES=frozenset(("vardorvis sleeper","duke sucellus sleeper","leviathan sleeper",
                         "whispered","the vi jad challenge"))
def provider_update_time(raw):
    """RuneProfile stores PostgreSQL timestamps without a timezone.
    Do not assume a timezone for historical, diagnostic-only evidence.
    """
    if not isinstance(raw,str) or not re.fullmatch(
            r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})?",raw):
        raise ValueError("Invalid provider update time")
    try:
        updated=dt.datetime.fromisoformat(raw.replace("Z","+00:00"))
    except ValueError:
        raise ValueError("Invalid provider update time") from None
    now=dt.datetime.now(dt.timezone.utc)
    if updated.tzinfo is None:
        if updated>now.replace(tzinfo=None)+dt.timedelta(hours=14,minutes=2):
            raise ValueError("Invalid provider update time")
        return updated,"timezone_unspecified"
    if updated>now+dt.timedelta(minutes=2):
        raise ValueError("Invalid provider update time")
    return updated,"offset_verified"

def cp_evidence(summary,collection,tasks,*,expected_name="Vecs"):
    from cogs.runeprofile_cog import parse_tasks
    if not isinstance(summary,dict) or str(summary.get("username","")).strip().casefold()!=expected_name.casefold():
        raise ValueError("RuneProfile identity mismatch")
    updated,timestamp_kind=provider_update_time(summary.get("updatedAt"))
    if not isinstance(collection,dict) or not isinstance(collection.get("tabs"),list) or not collection["tabs"]:
        raise ValueError("Missing collection log")
    found={}
    all_ids=set()
    for tab in collection["tabs"]:
        for page in tab["pages"]:
            for item in page["items"]:
                ident,name,qty=item["id"],item["name"],item["quantity"]
                if type(ident) is not int or ident<=0 or not isinstance(name,str) or type(qty) is not int or qty<0:
                    raise ValueError("Invalid collection item")
                if qty:
                    all_ids.add(ident)
                    name=name.casefold().replace("’","'")
                    if name in CP_LOG_NAMES:
                        if ident in found and found[ident]!=name:
                            raise ValueError("Conflicting item identity")
                        found[ident]=name
    expected=collection.get("obtained")
    if type(expected) is not int or expected<=0 or expected!=len(all_ids) or expected!=summary.get("collectionLog",{}).get("obtained"):
        __import__("logging").getLogger(__name__).warning("Vecs RuneProfile coverage mismatch reported=%s unique_positive=%d summary=%s",
            expected if type(expected) is int else "invalid",len(all_ids),
            summary.get("collectionLog",{}).get("obtained") if type(summary.get("collectionLog",{}).get("obtained")) is int else "invalid")
        raise ValueError("Unverified collection coverage")
    result=parse_tasks(tasks)
    if result is None:
        raise ValueError("Unverified CA evidence")
    tier,points=result
    completed=sorted({t["name"].casefold() for t in tasks["data"] if isinstance(t,dict)
        and t.get("completed") is True and t.get("exempt") is False and isinstance(t.get("name"),str)
        and t["name"].casefold() in CP_TASK_NAMES})
    return {"username":expected_name,"updated_at":updated.isoformat(),"timestamp_kind":timestamp_kind,
            "observed_at":dt.datetime.now(dt.timezone.utc).isoformat(),"diagnostic_only":True,"collection_obtained":expected,
            "items":[{"id":i,"name":n} for i,n in sorted(found.items())],
            "ca_tier":tier,"ca_points":points,"completed_tasks":completed}

async def vecs_achievement_document(bot,rsn="Vecs"):
    cog=bot.get_cog("RuneProfileCog")
    if cog is None:
        raise ValueError("RuneProfile unavailable")
    results=[]
    for suffix in ("","/collection-log","/combat-achievements/tasks"):
        data,status=await cog.audit_request(rsn,suffix)
        if status!=200:
            __import__("logging").getLogger(__name__).warning("Vecs RuneProfile endpoint unavailable endpoint=%s status=%s",suffix or "summary",status)
            raise ValueError("RuneProfile evidence unavailable")
        results.append(data)
    return cp_evidence(*results,expected_name=rsn)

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
        council_did=None
        if request.path==COUNCIL_PATH:
            raw=request.headers.get("X-Novus-Council-User","")
            guild=bot.get_guild(GUILD_ID)
            if (not re.fullmatch(r"[0-9]{17,20}",raw) or guild is None
                    or not council_member(guild,int(raw))):
                return web.Response(status=404,headers=headers)
            council_did=int(raw)
        now=time.monotonic()
        attempts[:]=[t for t in attempts if now-t<60]
        if not bot.is_ready() or lock.locked() or len(attempts)>=4:
            return web.Response(status=503,headers=headers)
        attempts.append(now)
        try:
            async with lock:
                guild=bot.get_guild(GUILD_ID)
                audit_request=request.path==COUNCIL_AUDIT_PATH
                if audit_request:
                    raw=request.headers.get("X-Novus-Council-User","")
                    if not re.fullmatch(r"[0-9]{17,20}",raw) or not await fresh_council_member(guild,int(raw)):
                        return web.Response(status=404,headers=headers)
                group,primary,alts,stamp=await asyncio.wait_for(load(guild),timeout=8)
                tasks=bot.get_cog("TasksCog")
                if tasks is None:
                    raise ValueError("Tenure service unavailable")
                if audit_request:
                    issues=diagnose_evidence(guild,group,primary,alts,stamp,tasks,path)
                    if not await fresh_council_member(guild,int(raw)):
                        return web.Response(status=404,headers=headers)
                    if len(issues)>2000 or not 0<=int(time.time())-stamp<=30 or read_links(path,GUILD_ID)!=(primary,alts):
                        raise ValueError("Evidence audit changed or expired")
                    return web.json_response({"schema_version":1,"nonce":nonce,"generated_at":stamp,"issues":issues},headers=headers)
                rows,missing=build_rows(guild,group,primary,alts,stamp,tasks,path)
                if len(rows)>1000 or not 0<=int(time.time())-stamp<=30:
                    raise ValueError("Cohort out of bounds")
                if request.path==COUNCIL_PATH:
                    did=council_did
                    if not council_member(guild,did):
                        return web.Response(status=404,headers=headers)
                    document=personal_profile_document(guild,group,primary,rows,stamp,did)
                    name=document["roster"][0]["rsn"]
                    evidence=None
                    try:
                        evidence=await asyncio.wait_for(vecs_achievement_document(bot,name),timeout=15)
                    except Exception:
                        pass
                    current_rank=document["rank_evidence"][0]["current_rank"]
                    if (not council_member(guild,did)
                            or eligibility(guild).get(did)!=("member",current_rank)
                            or read_links(path,GUILD_ID)!=(primary,alts)):
                        return web.Response(status=404,headers=headers)
                    if (not 0<=int(time.time())-stamp<=30
                            or personal_profile_document(guild,group,primary,rows,stamp,did)!=document):
                        return web.Response(status=503,headers=headers)
                    return web.json_response({"nonce":nonce,"snapshot":document,"evidence":evidence},headers=headers)
                if request.path in (PROFILE_PATH,ACHIEVEMENT_PATH):
                    document=vecs_profile_document(env,guild,group,primary,rows,stamp)
                    if request.path==ACHIEVEMENT_PATH:
                        evidence=await asyncio.wait_for(vecs_achievement_document(bot),timeout=45)
                        return web.json_response({"nonce":nonce,"discord_id":document["active_discord_ids"][0],"evidence":evidence},headers=headers)
                    return web.json_response({"nonce":nonce,"snapshot":document},headers=headers)
                return web.json_response({"schema_version":1,"nonce":nonce,"generated_at":stamp,
                    "rows":rows,"unresolved_primary":missing},headers=headers)
        except Exception as exc:
            if request.path==ACHIEVEMENT_PATH:
                allowed={"RuneProfile identity mismatch","Invalid provider update time","Missing collection log",
                         "Invalid collection item","Conflicting item identity","Unverified collection coverage",
                         "Unverified CA evidence","RuneProfile unavailable","RuneProfile evidence unavailable"}
                reason=str(exc) if isinstance(exc,ValueError) and str(exc) in allowed else type(exc).__name__
                __import__("logging").getLogger(__name__).warning("Vecs RuneProfile evidence withheld reason=%s",reason)
            return web.Response(status=503,headers=headers)
    app.router.add_get(PATH,serve,allow_head=False)
    if env.get("CP_VECS_PROFILE_PILOT_ENABLED")=="true":
        app.router.add_get(PROFILE_PATH,serve,allow_head=False)
        app.router.add_get(ACHIEVEMENT_PATH,serve,allow_head=False)

    if env.get("CP_COUNCIL_RANK_PILOT_ENABLED")=="true":
        app.router.add_get(COUNCIL_PATH,serve,allow_head=False)
        app.router.add_get(COUNCIL_AUDIT_PATH,serve,allow_head=False)
        __import__("logging").getLogger(__name__).info("Council-only ranking evidence audit route registered")

    # Explicit one-shot diagnostic only; no new public endpoint or role writer.
    from cp_migration_audit import start as start_migration_audit, attach_website_readback
    start_migration_audit(bot,root,path,load,env)
    attach_website_readback(app,root,env)
