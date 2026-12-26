"""Opt-in immutable launch diagnostics and bounded refresh; no role/CP or provider writes."""
import asyncio
import collections
import datetime as dt
import json
import logging
import os
import re
import tempfile
from pathlib import Path

log=logging.getLogger(__name__)
_current_source=None
# Positive item identities verified in the previous single-account diagnostic.
# A matching name alone, or a component such as one Purifying sigil, is not proof.
ITEMS={
    (21295,"infernal cape"):("infernal cape",100),
    (28947,"dizana's quiver"):("dizana's quiver",100),
    (27248,"cursed phalanx"):("fang ornament kit",100),
    (27372,"masori crafting kit"):("masori crafting kit",50),
    (27255,"menaphite ornament kit"):("menaphite ornament kit",50),
    (27381,"ancient remnant"):("ancient remnant",75),
    (27377,"remnant of akkha"):("remnant of akkha",75),
    (27378,"remnant of ba-ba"):("remnant of ba-ba",75),
    (27379,"remnant of kephri"):("remnant of kephri",75),
    (27380,"remnant of zebak"):("remnant of zebak",75),
}
AWAKENED={"vardorvis sleeper","duke sucellus sleeper","leviathan sleeper","whispered"}
# Pinned subset of Apex staging c966a04bc478; prestige cannot be reached by
# this catalogue. A result is diagnostic-only, not a CP ledger balance.
GATES=(("squire",0,0),("duellist",1,300),("inquisitor",3,1000),
       ("expert",6,2000),("knight",9,3500),("paladin",12,5000))
POLICY_COMMIT="c966a04bc47856e9720dbc6da13c992d3cf087ba"
KEYS=frozenset(name for name,_ in ITEMS.values())|{"blorva","radiant oathplate","master ca","grandmaster ca","jalrek-jad"}

def score(evidence,months):
    if type(months) is not int or months<0 or evidence.get("diagnostic_only") is not True:
        raise ValueError("Invalid diagnostic evidence")
    found={}
    for row in evidence["items"]:
        key=(row["id"],row["name"])
        if key in ITEMS:
            name,cp=ITEMS[key]
            found[name]=cp
    tasks=set(evidence["completed_tasks"])
    if AWAKENED<=tasks:
        found["blorva"]=200
    if "the vi jad challenge" in tasks:
        found["jalrek-jad"]=50
    tier=evidence["ca_tier"]
    if tier in ("Master","Grandmaster"):
        found["master ca"]=500
    if tier=="Grandmaster":
        found["grandmaster ca"]=1000
    points=sum(found.values())
    candidate="squire"
    for rank,required_months,required_cp in GATES[1:]:
        if months<required_months or points<required_cp:
            break
        candidate=rank
    return {"provider_candidate_cp":points,"candidate_rank":candidate,
            "positive_achievements":found,"unverified_achievements":sorted(KEYS-found.keys()),
            "profile_updated_at":evidence["updated_at"],"timestamp_kind":evidence["timestamp_kind"],
            "observed_at":evidence["observed_at"],"final_placement_ready":False}

async def gather_member(cog,rsn,months,parse):
    if type(months) is not int or months<0:
        return {"status":"rank_or_tenure_missing"}
    data=[]
    for suffix in ("","/collection-log","/combat-achievements/tasks"):
        payload,status=await cog.audit_request(rsn,suffix)
        if status==404:
            return {"status":"profile_missing" if not suffix else "incomplete_provider_evidence"}
        if status in (401,403,429):
            return {"status":"provider_paused"}
        if status!=200:
            return {"status":"provider_unavailable"}
        data.append(payload)
    try:
        evidence=parse(*data,expected_name=rsn)
        return {"status":"diagnostic_candidate",**score(evidence,months)}
    except (KeyError,TypeError,ValueError,AttributeError):
        return {"status":"incomplete_provider_evidence"}

def report_summary(rows,missing,trials):
    statuses=collections.Counter(r["status"] for r in rows)
    ranks=collections.Counter(r["candidate_rank"] for r in rows if r["status"]=="diagnostic_candidate")
    return {"linked_full_members":len(rows),"unresolved_primary_members":missing,
            "trials_excluded":trials,"statuses":dict(sorted(statuses.items())),
            "diagnostic_rank_distribution":{rank:ranks[rank] for rank,_,_ in GATES},
            "final_placements":0,"ledger_reconciled":False,"authorized_role_changes":0}

def store_report(root,run_id,document):
    # One private file per explicitly authorized run. No overwrite or symlinks.
    folder=root/"cp_migration_audit"
    folder.mkdir(mode=0o700,exist_ok=True)
    if folder.is_symlink() or folder.stat().st_mode&0o077:
        raise ValueError("Private audit directory required")
    target=folder/(run_id+".json")
    fd,temp=tempfile.mkstemp(dir=folder,prefix=".audit-",suffix=".tmp")
    try:
        with os.fdopen(fd,"w",encoding="utf-8") as f:
            json.dump(document,f,sort_keys=True,separators=(",",":"))
            f.flush()
            os.fsync(f.fileno())
        os.link(temp,target)
    finally:
        os.unlink(temp)

async def run(bot,root,path,load,run_id):
    from cp_cohort_pilot import build_rows,eligibility,cp_evidence
    from novus_roles import GUILD_ID
    try:
        await asyncio.wait_for(bot.wait_until_ready(),timeout=180)
        if (root/"cp_migration_audit"/(run_id+".json")).exists():
            log.info("CP migration evidence audit already completed")
            return
        guild=bot.get_guild(GUILD_ID)
        if guild is None:
            raise ValueError("Guild unavailable")
        if not guild.chunked:
            await asyncio.wait_for(guild.chunk(cache=True),timeout=30)
        tasks=bot.get_cog("TasksCog")
        cog=bot.get_cog("RuneProfileCog")
        if tasks is None or cog is None:
            raise ValueError("Evidence services unavailable")
        group,primary,alts,stamp=await load(guild)
        before=eligibility(guild)
        rows,missing=build_rows(guild,group,primary,alts,stamp,tasks,path)
        if len(rows)>500:
            raise ValueError("Cohort exceeds bound")
        owners={did:wid for did,_,wid in primary}
        names={p["player"]["id"]:p["player"]["username"] for p in group["memberships"]}
        full=[row for row in rows if row["membership"]=="member"]
        trials=len(rows)-len(full)+missing["trial"]
        results=[]
        paused=False
        log.info("CP migration evidence audit started linked_full=%d missing_primary=%d trials_excluded=%d",
                 len(full),missing["member"],trials)
        for row in full:
            did=row["discord_id"]
            wid=owners[did]
            name=names[wid]
            if not re.fullmatch(r"[A-Za-z0-9 _-]{1,12}",name):
                result={"status":"primary_name_invalid"}
            elif row["rank"] is None:
                result={"status":"rank_or_tenure_missing"}
            elif paused:
                result={"status":"provider_paused"}
            else:
                try:
                    result=await asyncio.wait_for(gather_member(cog,name,row["completed_months"],cp_evidence),timeout=65)
                except Exception:
                    result={"status":"provider_unavailable"}
                paused=result["status"]=="provider_paused"
            results.append({**row,"wom_id":wid,"rsn":name,**result})
            if len(results)%25==0:
                log.info("CP migration evidence audit progress processed=%d total=%d",len(results),len(full))
        # A long paced scan is not a fresh roster snapshot. Revalidate every
        # identity, rank, tenure, and roster name before publishing a diagnostic.
        current,primary2,alts2,stamp2=await load(guild)
        rows2,missing2=build_rows(guild,current,primary2,alts2,stamp2,tasks,path)
        if (before!=eligibility(guild) or sorted(primary)!=sorted(primary2)
                or sorted(alts)!=sorted(alts2) or missing!=missing2
                or sorted(rows,key=lambda r:r["discord_id"])!=sorted(rows2,key=lambda r:r["discord_id"])):
            raise ValueError("Cohort changed during scan")
        names2={p["player"]["id"]:p["player"]["username"] for p in current["memberships"]}
        if any(names2.get(r["wom_id"])!=r["rsn"] for r in results):
            raise ValueError("Account identity changed during scan")
        summary=report_summary(results,missing["member"],trials)
        unlinked=[{"discord_id":did,"status":"primary_unresolved","actual_rank":kind[1]}
                  for did,kind in sorted(before.items()) if kind[0]=="member" and did not in {r["discord_id"] for r in full}]
        document={"policy_commit":POLICY_COMMIT,"diagnostic_only":True,"started_at":stamp,
                  "roster_revalidated_at":stamp2,"summary":summary,"members":results,"unlinked_members":unlinked}
        await asyncio.to_thread(store_report,root,run_id,document)
        log.info("CP migration evidence audit complete summary=%s",json.dumps(summary,sort_keys=True))
    except Exception as exc:
        log.warning("CP migration evidence audit withheld reason=%s",type(exc).__name__)

# Prelaunch refreshes are scoped to the explicitly configured website audit.
# Each report remains immutable. A bounded window prevents indefinite scans
# after the migration review; a partial/paused scan never replaces evidence.
REFRESH_AGE_SECONDS=48*3600
REFRESH_WINDOW_SECONDS=14*86400
REFRESH_CHECK_SECONDS=1800
REFRESH_TRANSIENT=frozenset(("provider_paused","provider_unavailable"))


def refresh_id(run_id, now):
    import hashlib
    scope=hashlib.sha256(run_id.encode()).hexdigest()[:16]
    day=dt.datetime.fromtimestamp(now,dt.timezone.utc).strftime("%Y%m%d")
    return f"refresh-{scope}-{day}"


def select_report(root,run_id,now,*,max_age=7*86400):
    """Return the newest complete, immutable report in the pinned scope."""
    candidates=[]
    try:
        candidates.append(read_report(root,run_id,now,max_age=max_age))
    except (OSError,ValueError,TypeError,KeyError,AttributeError):
        pass
    # Look only at deterministic scoped filenames, not unsolicited reports.
    for day in range(8):
        try:
            doc=read_report(root,refresh_id(run_id,now-day*86400),now,max_age=max_age)
            if not any(row.get("status") in REFRESH_TRANSIENT for row in doc["members"]):
                candidates.append(doc)
        except (OSError,ValueError,TypeError,KeyError,AttributeError):
            continue
    if not candidates:
        raise ValueError("No fresh scoped report")
    return max(candidates,key=lambda doc:doc["roster_revalidated_at"])


def claim_refresh(root,run_id,now):
    """At most one refresh attempt per scoped UTC day, including restarts."""
    folder=root/"cp_migration_audit"
    if folder.is_symlink() or not folder.is_dir() or folder.stat().st_mode&0o077:
        raise ValueError("Private audit directory unavailable")
    marker=folder/(refresh_id(run_id,now)+".attempt")
    try:
        fd=os.open(marker,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600)
    except FileExistsError:
        return False
    os.close(fd)
    return True


async def refresh_once(bot,root,path,load,run_id,now):
    """Refresh an aged selected audit only during the configured launch window."""
    try:
        # Require the explicitly authorized original baseline. Never select
        # unrelated audits or extend the window based on a refreshed snapshot.
        read_report(root,run_id,now,max_age=REFRESH_WINDOW_SECONDS)
    except (OSError,ValueError,TypeError,KeyError,AttributeError):
        return False
    try:
        selected=select_report(root,run_id,now)
        if now-selected["roster_revalidated_at"]<REFRESH_AGE_SECONDS:
            return False
    except ValueError:
        pass
    if not claim_refresh(root,run_id,now):
        return False
    log.info("CP migration scoped provider refresh started; previous report retained until validated")
    await run(bot,root,path,load,refresh_id(run_id,now))
    try:
        selected=select_report(root,run_id,int(__import__("time").time()))
        log.info("CP migration scoped provider refresh selected audit_epoch=%s",selected["roster_revalidated_at"])
    except ValueError:
        log.warning("CP migration scoped provider refresh unavailable; no actions authorized")
    return True


async def run_and_refresh(bot,root,path,load,run_id,web_run_id):
    import time
    await run(bot,root,path,load,run_id)
    if run_id!=web_run_id:
        return
    while not bot.is_closed():
        try:
            await refresh_once(bot,root,path,load,run_id,int(time.time()))
        except Exception as exc:
            log.warning("CP migration scoped provider refresh deferred reason=%s",type(exc).__name__)
        await asyncio.sleep(REFRESH_CHECK_SECONDS)


def start(bot,root,path,load,env):
    global _current_source
    _current_source=(bot,path,load)
    run_id=env.get("CP_MIGRATION_AUDIT_RUN_ID","")
    if not run_id:
        return
    if not re.fullmatch(r"[a-z0-9-]{8,48}",run_id):
        log.warning("CP migration audit invalid run scope")
        return
    asyncio.create_task(run_and_refresh(bot,root,path,load,run_id,env.get("CP_MIGRATION_WEB_RUN_ID","")),name="cp-migration-evidence-audit")

def read_report(root,run_id,now,*,max_age=86400):
    """Read one explicitly selected, fresh private diagnostic; never follow links."""
    if not re.fullmatch(r"[a-z0-9-]{8,48}",run_id):
        raise ValueError("Invalid audit run")
    folder=root/"cp_migration_audit"
    if folder.is_symlink() or not folder.is_dir() or folder.stat().st_mode&0o077:
        raise ValueError("Private audit directory unavailable")
    target=folder/(run_id+".json")
    fd=os.open(target,os.O_RDONLY|os.O_NOFOLLOW)
    with os.fdopen(fd,"rb") as f:
        import stat
        info=os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode&0o077 or info.st_size>512*1024:
            raise ValueError("Unsafe report")
        doc=json.loads(f.read(512*1024+1))
    if (not isinstance(doc,dict) or set(doc)!={"policy_commit","diagnostic_only","started_at","roster_revalidated_at","summary","members","unlinked_members"}
            or doc["diagnostic_only"] is not True or doc["policy_commit"]!=POLICY_COMMIT
            or type(doc["roster_revalidated_at"]) is not int or not 0<=now-doc["roster_revalidated_at"]<=max_age
            or not isinstance(doc["members"],list) or not isinstance(doc["unlinked_members"],list)
            or len(doc["members"])+len(doc["unlinked_members"])>500
            or doc["summary"].get("authorized_role_changes")!=0 or doc["summary"].get("final_placements")!=0):
        raise ValueError("Stale or invalid diagnostic report")
    return doc

async def current_rank_snapshot(source):
    """Fresh read-only cohort; no provider requests or mutations."""
    import time
    from cp_cohort_pilot import build_rows,eligibility
    from novus_roles import GUILD_ID
    bot,path,load=source
    if not bot.is_ready():
        raise ValueError("Guild unavailable")
    guild=bot.get_guild(GUILD_ID)
    tasks=bot.get_cog("TasksCog")
    if guild is None or not guild.chunked or tasks is None:
        raise ValueError("Current membership unavailable")
    group,primary,alts,stamp=await load(guild)
    rows,missing=build_rows(guild,group,primary,alts,stamp,tasks,path)
    owners={did:wid for did,_,wid in primary}
    names={p["player"]["id"]:p["player"]["username"] for p in group["memberships"]}
    full=[{**r,"wom_id":owners[r["discord_id"]],"rsn":names[owners[r["discord_id"]]]}
          for r in rows if r["membership"]=="member"]
    linked={r["discord_id"] for r in full}
    unresolved=[{"discord_id":did,"rank":rank} for did,(kind,rank) in sorted(eligibility(guild).items())
                if kind=="member" and did not in linked]
    if len(unresolved)!=missing["member"] or len(full)+len(unresolved)>500 or not 0<=int(time.time())-stamp<=30:
        raise ValueError("Cohort changed or expired")
    result={"generated_at":stamp,"members":full,"unlinked_members":unresolved,"trials_excluded":len(rows)-len(full)+missing["trial"]}
    return result

def attach_website_readback(app,root,env):
    """Dedicated server-to-server scope; never exposes a reusable Council API key."""
    run_id=env.get("CP_MIGRATION_WEB_RUN_ID","")
    if not run_id:
        return
    token=env.get("CP_MIGRATION_WEB_TOKEN","")
    if (not re.fullmatch(r"[a-z0-9-]{8,48}",run_id) or not re.fullmatch(r"[0-9a-f]{64}",token)
            or token in (env.get("CP_COHORT_PILOT_TOKEN"),env.get("CP_CONNECTIVITY_PILOT_TOKEN"),
                  env.get("DINK_REGISTRY_KEY"),env.get("CP_REJOIN_EXPORT_TOKEN"))):
        raise ValueError("Independent migration website credential required")
    executor_token=env.get("CP_MIGRATION_EXECUTOR_READ_TOKEN","")
    if executor_token and (not re.fullmatch(r"[0-9a-f]{64}",executor_token)
            or any(executor_token==v for k,v in env.items() if k!="CP_MIGRATION_EXECUTOR_READ_TOKEN")):
        raise ValueError("Independent migration execution read credential required")
    import hmac
    import time
    from aiohttp import web
    lock=asyncio.Lock()
    cached=None
    last_summary=None
    async def serve(request):
        nonlocal cached,last_summary
        headers={"Cache-Control":"no-store"}
        nonce=request.headers.get("X-Novus-Probe-Nonce","")
        auth=request.headers.get("Authorization","").encode()
        website_ok=hmac.compare_digest(auth,("Bearer "+token).encode())
        executor_ok=bool(executor_token) and hmac.compare_digest(auth,("Bearer "+executor_token).encode())
        if (request.query or not re.fullmatch(r"[0-9a-f]{32}",nonce) or not (website_ok or executor_ok)
                or (executor_ok and request.headers.get("X-Novus-Current-Roster")=="1")):
            return web.Response(status=404,headers=headers)
        if lock.locked():
            return web.Response(status=503,headers=headers)
        try:
            async with lock:
                doc=await asyncio.to_thread(select_report,root,run_id,int(time.time()),max_age=7*86400)
                if request.headers.get("X-Novus-Current-Roster")!="1":
                    return web.json_response({"nonce":nonce,"generated_at":int(time.time()),"report":doc},headers=headers)
                current=None
                if _current_source is not None:
                    try:
                        if cached is None or not 0<=int(time.time())-cached["generated_at"]<=60:
                            cached=await asyncio.wait_for(current_rank_snapshot(_current_source),timeout=6)
                        current=cached
                        summary={"linked":len(current["members"]),"unresolved":len(current["unlinked_members"]),
                                 "trials":current["trials_excluded"],"rank_tenure_complete":sum(r["rank"] is not None and r["effective_tenure_date"] is not None for r in current["members"])}
                        if summary!=last_summary:
                            log.info("Council current migration cohort summary=%s",summary)
                            last_summary=summary
                    except Exception:
                        log.warning("Council current migration cohort unavailable")
                return web.json_response({"nonce":nonce,"generated_at":int(time.time()),"report":doc,"current":current},headers=headers)
        except Exception:
            return web.Response(status=503,headers=headers)
    app.router.add_get("/contributions/council-migration-website",serve,allow_head=False)

