"""One authorized, private reminder per member; no CP, role or account writes."""
import asyncio
import logging
import os
import re
import sqlite3
import time
from pathlib import Path

log=logging.getLogger(__name__)
MESSAGE=(
    "**NOVUS | Achievement Tracking**\n\n"
    "We haven't been able to verify all of your historical achievements automatically. "
    "You have two options:\n\n"
    "**Automatic tracking:** sync RuneProfile on your verified primary account.\n"
    "**Manual proof:** in Novus, use `/rank` → Submit Achievement to privately submit any of the 16 eligible achievements.\n\n"
    "RuneProfile is optional. Only your primary account's one-time achievements qualify for retroactive CP. "
    "Eligible drops from registered in-clan alts remain separate. No action is required if you have nothing to claim."
)
MISSING=frozenset(("profile_missing","incomplete_provider_evidence"))

def targets(report, current):
    """Require exact current primary identity and full membership."""
    return [(r["discord_id"],r["wom_id"],r["status"]) for r in report["members"]
            if r["status"] in MISSING and r["membership"]=="member"
            and current.get(r["discord_id"])==r["wom_id"]]

class Attempts:
    """Claim before sending: crash or ambiguous response never duplicates a DM."""
    def __init__(self,folder):
        folder=Path(folder)
        if folder.is_symlink() or not folder.is_dir() or folder.stat().st_mode&0o077:
            raise ValueError("Private migration directory required")
        self.path=folder/"reminder-attempts.sqlite3"
        if self.path.is_symlink():
            raise ValueError("Unsafe reminder store")
        fd=os.open(self.path,os.O_CREAT|os.O_RDONLY|os.O_NOFOLLOW,0o600)
        os.close(fd)
        if self.path.stat().st_mode&0o077:
            raise ValueError("Private reminder store required")
        with sqlite3.connect(self.path) as db:
            db.execute("CREATE TABLE IF NOT EXISTS attempts (discord_id INTEGER PRIMARY KEY,wom_id INTEGER NOT NULL,state TEXT NOT NULL,created_at INTEGER NOT NULL)")
    def claim(self,did,wid):
        with sqlite3.connect(self.path,timeout=5) as db:
            return db.execute("INSERT OR IGNORE INTO attempts VALUES (?,?,'reserved',?)",(did,wid,int(time.time()))).rowcount==1
    def finish(self,did,state):
        if state not in ("sent","dm_unavailable","unknown"):
            raise ValueError("Unknown completion")
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE attempts SET state=? WHERE discord_id=? AND state='reserved'",(state,did))
    def attempted(self,did):
        with sqlite3.connect(self.path) as db:
            return db.execute("SELECT 1 FROM attempts WHERE discord_id=?",(did,)).fetchone() is not None

async def run(bot,root,path,load,run_id):
    from cp_migration_audit import read_report,gather_member
    from cp_cohort_pilot import build_rows,eligibility,cp_evidence,read_links
    from novus_roles import GUILD_ID,ROLE_IDS
    import discord
    stats={"sent":0,"dm_unavailable":0,"unknown":0,"skipped":0}
    try:
        await asyncio.wait_for(bot.wait_until_ready(),timeout=180)
        report=await asyncio.to_thread(read_report,root,run_id,int(time.time()),max_age=86400)
        guild=bot.get_guild(GUILD_ID)
        if guild is None:
            raise ValueError("Guild unavailable")
        if not guild.chunked:
            await asyncio.wait_for(guild.chunk(cache=True),timeout=30)
        group,primary,alts,stamp=await load(guild)
        tasks=bot.get_cog("TasksCog")
        cog=bot.get_cog("RuneProfileCog")
        if tasks is None or cog is None:
            raise ValueError("Evidence services unavailable")
        rows,_=build_rows(guild,group,primary,alts,stamp,tasks,path)
        full={r["discord_id"]:r for r in rows if r["membership"]=="member"}
        current={did:wid for did,_,wid in primary if did in full}
        names={p["player"]["id"]:p["player"]["username"] for p in group["memberships"]}
        attempt=Attempts(root/"cp_migration_audit")
        for did,wid,_ in targets(report,current):
            if attempt.attempted(did):
                stats["skipped"]+=1
                continue
            name=names.get(wid,"")
            if not re.fullmatch(r"[A-Za-z0-9 _-]{1,12}",name):
                stats["skipped"]+=1
                continue
            # Recheck provider before contacting anyone who may have synced since the scan.
            evidence=await asyncio.wait_for(gather_member(cog,name,full[did]["completed_months"],cp_evidence),timeout=65)
            if evidence["status"]=="provider_paused":
                break
            if evidence["status"] not in MISSING:
                stats["skipped"]+=1
                continue
            member=await asyncio.wait_for(guild.fetch_member(did),timeout=10)
            roles={r.id for r in member.roles}
            if (member.bot or ROLE_IDS["member"] not in roles or ROLE_IDS["trial member"] in roles
                    or ROLE_IDS["verified"] not in roles or ROLE_IDS["clan friend"] in roles
                    or read_links(path,GUILD_ID)!=(primary,alts) or eligibility(guild).get(did,("none",))[0]!="member"):
                stats["skipped"]+=1
                continue
            if not attempt.claim(did,wid):
                stats["skipped"]+=1
                continue
            try:
                await asyncio.wait_for(member.send(MESSAGE,allowed_mentions=discord.AllowedMentions.none()),timeout=15)
            except discord.Forbidden:
                state="dm_unavailable"
            except Exception:
                state="unknown"
            else:
                state="sent"
            attempt.finish(did,state)
            stats[state]+=1
            await asyncio.sleep(1)
    except Exception as exc:
        log.warning("CP migration reminder halted reason=%s",type(exc).__name__)
    log.info("CP migration reminder summary=%s",stats)

def start(bot,root,path,load,env):
    run_id=env.get("CP_MIGRATION_NOTIFY_RUN_ID","")
    if not run_id:
        return
    if not re.fullmatch(r"[a-z0-9-]{8,48}",run_id) or run_id!=env.get("CP_MIGRATION_WEB_RUN_ID"):
        log.warning("CP migration reminder invalid scope")
        return
    asyncio.create_task(run(bot,root,path,load,run_id),name="cp-migration-private-reminders")
