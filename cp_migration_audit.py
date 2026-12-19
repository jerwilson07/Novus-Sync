"""Opt-in, one-shot evidence-only launch diagnostic; no role/CP or provider writes."""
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

def start(bot,root,path,load,env):
    run_id=env.get("CP_MIGRATION_AUDIT_RUN_ID","")
    if not run_id:
        return
    if not re.fullmatch(r"[a-z0-9-]{8,48}",run_id):
        log.warning("CP migration audit invalid run scope")
        return
    asyncio.create_task(run(bot,root,path,load,run_id),name="cp-migration-evidence-audit")

def read_report(root,run_id,now):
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
            or type(doc["roster_revalidated_at"]) is not int or not 0<=now-doc["roster_revalidated_at"]<=86400
            or not isinstance(doc["members"],list) or not isinstance(doc["unlinked_members"],list)
            or len(doc["members"])+len(doc["unlinked_members"])>500
            or doc["summary"].get("authorized_role_changes")!=0 or doc["summary"].get("final_placements")!=0):
        raise ValueError("Stale or invalid diagnostic report")
    return doc

def attach_readback(bot,app,root,token,env):
    """Council-only readback of the selected diagnostic, disabled by default."""
    run_id=env.get("CP_MIGRATION_READBACK_RUN_ID","")
    if not run_id or env.get("CP_COUNCIL_RANK_PILOT_ENABLED")!="true":
        return
    if not re.fullmatch(r"[a-z0-9-]{8,48}",run_id):
        raise ValueError("Invalid migration readback scope")
    from aiohttp import web
    import hmac
    import time
    from cp_cohort_pilot import fresh_council_member
    from novus_roles import GUILD_ID
    lock=asyncio.Lock()
    async def serve(request):
        headers={"Cache-Control":"no-store"}
        auth=request.headers.get("Authorization","")
        nonce=request.headers.get("X-Novus-Probe-Nonce","")
        raw=request.headers.get("X-Novus-Council-User","")
        if (not hmac.compare_digest(auth.encode(),("Bearer "+token).encode())
                or request.query or not re.fullmatch(r"[0-9a-f]{32}",nonce)
                or not re.fullmatch(r"[0-9]{17,20}",raw)):
            return web.Response(status=404,headers=headers)
        guild=bot.get_guild(GUILD_ID)
        if not await fresh_council_member(guild,int(raw)):
            return web.Response(status=404,headers=headers)
        if lock.locked():
            return web.Response(status=503,headers=headers)
        try:
            async with lock:
                doc=await asyncio.to_thread(read_report,root,run_id,int(time.time()))
                if not await fresh_council_member(guild,int(raw)):
                    return web.Response(status=404,headers=headers)
                return web.json_response({"nonce":nonce,"generated_at":int(time.time()),"report":doc},headers=headers)
        except Exception:
            return web.Response(status=503,headers=headers)
    app.router.add_get("/contributions/council-migration-preview",serve,allow_head=False)
