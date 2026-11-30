"""Private weekly Blert analytics; Discord report delivery is paused."""
import asyncio
import datetime as dt
import json
import logging
import sqlite3
import statistics
import uuid
from collections import defaultdict
from contextlib import closing
from zoneinfo import ZoneInfo

import discord
from discord.ext import commands, tasks
from common import has_novus_member_role, sanitize_rsn
from cogs.application_cog import GUILD

logger=logging.getLogger("WOMBot")
ET=ZoneInfo("America/New_York")
UTC=dt.timezone.utc
GENERAL=1532817292205883514
BASE="https://blert.io/api/v1/challenges"
MODES={(1,11):"ToB",(1,12):"ToB HM",(7,40):"TFA"}
SOLO_MODES={(4,0):"Colosseum",(5,0):"Inferno",(6,0):"Doom of Mokhaiotl"}
ALL_MODES={**MODES,**SOLO_MODES}
PREVIEW_REVISION="blert-coverage-v7"
PREVIEW_KEY="blert-council-preview-2026-11-29-v1"
# Discord report delivery is paused in both channels. Collection remains active.
LIVE_ENABLED=False
PREVIEW_ENABLED=False
FIRST_PRIVATE_WEEK=dt.date(2026,11,29)

def db():
    return sqlite3.connect("wom_multi.db",timeout=15)
def init():
    with closing(db()) as conn,conn:
        conn.execute("CREATE TABLE IF NOT EXISTS blert_reports (report_key TEXT PRIMARY KEY,message_id INTEGER NOT NULL, metrics_json TEXT NOT NULL,created_at TEXT NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS blert_report_revisions (report_key TEXT NOT NULL,revision TEXT NOT NULL,PRIMARY KEY(report_key,revision))")
        conn.execute("CREATE TABLE IF NOT EXISTS blert_weekly_metrics (week_key TEXT PRIMARY KEY,metrics_json TEXT NOT NULL,collected_at TEXT NOT NULL)")
def normalized(value):
    return sanitize_rsn(value).casefold() if isinstance(value,str) else ""
def parse_time(value):
    try:
        t=dt.datetime.fromisoformat(str(value).replace("Z","+00:00"))
        return t if t.tzinfo else None
    except (ValueError,TypeError):
        return None
def weekly_boundary(t):
    local=t.astimezone(ET)
    boundary=local.replace(hour=12,minute=0,second=0,microsecond=0)-dt.timedelta(days=(local.weekday()+1)%7)
    if boundary>local:boundary-=dt.timedelta(days=7)
    return boundary
def full_member_ids(guild):
    return {m.id for m in guild.members if not m.bot and has_novus_member_role(m)}

def roster_names(guild,eligible=None):
    if eligible is None:eligible=full_member_ids(guild)
    candidates=defaultdict(set)
    with closing(db()) as conn:
        for table in ("links","alt_links"):
            for did,rsn,wid in conn.execute(f"SELECT discord_id,rsn,wom_id FROM {table} WHERE guild_id=?",(GUILD,)):
                if did in eligible and wid and normalized(rsn):
                    candidates[normalized(rsn)].add(did)
    return {name:next(iter(ids)) for name,ids in candidates.items() if len(ids)==1}
def summarize(rows,names,start,end):
    groups=defaultdict(lambda:{"attempts":0,"completed":0,"wipes":0,"resets":0,"deathless":0,"death_known":0,"deaths":0,"death_attempts":0,"times":defaultdict(list)})
    participants=set();solo_participants=set();seen=set();member_deaths=0;member_death_samples=0;all_clan=0;mixed=0
    for row in rows:
        if not isinstance(row,dict):continue
        try:ident=str(uuid.UUID(row.get("uuid","")))
        except (ValueError,AttributeError,TypeError):continue
        kind=(row.get("type"),row.get("mode"))
        mode=ALL_MODES.get(kind)
        solo=kind in SOLO_MODES
        status=row.get("status")
        when=parse_time(row.get("startTime"))
        finished=parse_time(row.get("finishTime"))
        party=row.get("party")
        if ident in seen or not mode or status not in (1,2,3) or not when or not start<=when<end or (finished and finished>end) or not isinstance(party,list) or not party:
            continue
        matched=[]
        for player in party:
            if not isinstance(player,dict):continue
            # Current verified RSN only; do not match historical names that may be reused.
            name=normalized(player.get("currentUsername"))
            if name in names:matched.append((names[name],player))
        if not matched or (solo and (len(party)!=1 or len(matched)!=1)):continue
        seen.add(ident)
        if solo:
            solo_participants.update(did for did,_ in matched)
        else:
            participants.update(did for did,_ in matched)
            if len(matched)==len(party):all_clan+=1
            else:mixed+=1
        g=groups[mode];g["attempts"]+=1
        deaths=row.get("totalDeaths")
        if type(deaths) is int and deaths>=0:
            g["deaths"]+=deaths;g["death_attempts"]+=1
        for _,player in matched:
            if not solo and isinstance(player.get("deaths"),list):
                member_deaths+=len(player["deaths"]);member_death_samples+=1
        if status==1:
            g["completed"]+=1
            if type(deaths) is int and deaths>=0:
                g["death_known"]+=1
                g["deathless"]+=deaths==0
            ticks=row.get("overallTicks");scale=row.get("scale")
            if type(ticks) is int and ticks>0 and type(scale) is int and scale>0:g["times"][scale].append(ticks)
        elif status==2:g["resets"]+=1
        else:g["wipes"]+=1
    totals={k:sum(groups[mode][k] for mode in MODES.values() if mode in groups) for k in ("attempts","completed","wipes","resets","deathless","death_known","deaths","death_attempts")}
    for g in groups.values():
        g["times"]={str(scale):statistics.median(ticks) for scale,ticks in g["times"].items()}
    return {"groups":dict(groups),"totals":totals,"participants":len(participants),"solo_participants":len(solo_participants),"recorded_members":len(participants|solo_participants),"all_clan":all_clan,"mixed":mixed,"member_deaths":member_deaths,"member_death_samples":member_death_samples}

def percent(n,d):
    return f"{100*n/d:.1f}%" if d else "N/A"
def report_matches(message,bot,key):
    if message.author.id!=bot.user.id:return False
    marker="Preview" if key==PREVIEW_KEY else "Week "+key.removeprefix("week-")
    return any((e.footer.text or "").endswith(" • "+key) or (e.title=="✦ NOVUS | Weekly PvM Report" and (e.footer.text or "").endswith(" · "+marker)) for e in message.embeds)

def report_embed(guild,bot,metrics,start,end,preview,key):
    t=metrics["totals"]
    period=f"{start.astimezone(ET):%b %d} to {end.astimezone(ET):%b %d}"
    title="✦ NOVUS | Weekly PvM Report"
    embed=discord.Embed(title=title,description=f"**{period}**"+(" • Council preview" if preview else " • Weekly recap"),color=0x4ad6a1)
    embed.set_thumbnail(url=(guild.icon or bot.user.display_avatar).url)
    embed.add_field(name="Raid clears",value=f'**{t["completed"]:,}** / {t["attempts"]:,}',inline=True)
    embed.add_field(name="Completion rate",value=f'**{percent(t["completed"],t["attempts"])}**',inline=True)
    embed.add_field(name="Deathless clears",value=f'**{t["deathless"]:,}** · {percent(t["deathless"],t["death_known"])}',inline=True)
    def encounter_line(mode,raid=False):
        g=metrics["groups"].get(mode)
        if not g or not g["attempts"]:
            return f"**{mode}**  ·  "+("No observed runs (partial coverage)" if metrics["failed"] else "0 clears / 0 recorded attempts")
        line=f'**{mode}**  ·  {g["completed"]}/{g["attempts"]} clears  ·  {percent(g["completed"],g["attempts"])}'
        if raid:
            line+=f'  ·  {g["deathless"]} deathless' if g["death_known"] else "  ·  Deathless N/A"
        return line
    lines=[encounter_line(mode,True) for mode in MODES.values()]
    embed.add_field(name="◈  RAIDS",value="\n".join(lines),inline=False)
    solo_lines=[encounter_line(mode) for mode in ("Colosseum","Inferno")]
    doom=metrics["groups"].get("Doom of Mokhaiotl")
    if doom and doom["attempts"]:
        solo_lines.append(f'**Doom of Mokhaiotl**  ·  {doom["attempts"]} recorded runs')
    else:
        solo_lines.append("**Doom of Mokhaiotl**  ·  "+("No observed runs (partial coverage)" if metrics["failed"] else "0 recorded attempts"))
    embed.add_field(name="◈  SOLO PvM",value="\n".join(solo_lines)+f'\n-# {metrics["solo_participants"]} unique Novus solo players',inline=False)
    activity=f'**{metrics["participants"]}** raiders  ·  **{metrics["all_clan"]}** clan-only  ·  **{metrics["mixed"]}** mixed'
    outcomes=f'{t["wipes"]} wipes  ·  {t["resets"]} resets'
    if metrics["member_death_samples"]:
        outcomes+=f'  ·  {metrics["member_deaths"]/metrics["member_death_samples"]:.2f} deaths / Novus player-run'
    embed.add_field(name="◈  CLAN ACTIVITY",value=activity+"\n-# "+outcomes,inline=False)
    if "recorded_members" in metrics and "full_members" in metrics:
        n,d=metrics["recorded_members"],metrics["full_members"]
        qualifier="At least " if metrics["failed"] else ""
        embed.add_field(name="◈  BLERT COVERAGE",value=f'{qualifier}**{n}/{d}** Novus members · **{percent(n,d)}**\n-# Unique members with recorded encounters this week.',inline=False)
    coverage=f'Blert full recordings · {metrics["scanned"]}/{metrics["accounts"]} RSNs checked'
    if metrics["failed"]:coverage+=" · Partial coverage"
    marker="Preview" if preview else "Week "+end.astimezone(ET).date().isoformat()
    embed.set_footer(text=coverage+" · "+marker)
    return embed

class BlertWeeklyCog(commands.Cog):
    def __init__(self,bot):
        self.bot=bot
        self.loop.start()
    def cog_unload(self):self.loop.cancel()
    async def request(self,name,start,end):
        # One account per query: Blert's multi-name party filter means AND.
        params={"party":name,"type":"1,4,5,6,7","mode":"0,11,12,40","status":"1,2,3",
                "options":"fullRecordings","startTime":f"{int(start.timestamp()*1000)}..{int(end.timestamp()*1000)-1}","limit":"100"}
        for attempt in range(2):
            await asyncio.sleep(.85)
            async with self.bot.http_session.get(BASE,params=params,headers={"User-Agent":"NovusAnalytics/1.0"},timeout=25) as response:
                if response.status==429:
                    try:delay=min(60,max(2,int(response.headers.get("Retry-After","60"))))
                    except ValueError:delay=60
                    if attempt==0:await asyncio.sleep(delay);continue
                    raise RuntimeError("Blert rate limit")
                if response.status==404:return []
                if response.status!=200:raise RuntimeError(f"Blert HTTP {response.status}")
                rows=await response.json()
                if not isinstance(rows,list):raise RuntimeError("Blert response schema mismatch")
                return rows
        raise RuntimeError("Blert unavailable")
    async def account_runs(self,name,start,end,depth=0):
        rows=await self.request(name,start,end)
        if len(rows)<100:return rows
        if depth>=12 or (end-start).total_seconds()<2:raise RuntimeError("Blert query saturated")
        mid=dt.datetime.fromtimestamp((int(start.timestamp()*1000)+int(end.timestamp()*1000))//2/1000,UTC)
        return await self.account_runs(name,start,mid,depth+1)+await self.account_runs(name,mid,end,depth+1)
    async def collect_metrics(self,guild,start,end):
        eligible=full_member_ids(guild)
        names=roster_names(guild,eligible)
        if not names:raise RuntimeError("No verified Novus account links")
        rows=[];scanned=0;failed=0
        for name in sorted(names):
            try:
                rows.extend(await self.account_runs(name,start,end))
                scanned+=1
            except Exception as exc:
                failed+=1
                logger.warning("Blert query failed: %s",str(exc))
                if failed>=3 and not scanned:raise RuntimeError("Blert API unavailable")
                if "rate limit" in str(exc) or "HTTP 403" in str(exc) or "HTTP 401" in str(exc):break
            if scanned and scanned%30==0:logger.info("Blert scan progress %s/%s",scanned,len(names))
        if not scanned or len(names)-scanned>max(3,len(names)//10):
            raise RuntimeError("Insufficient Blert query coverage")
        metrics=summarize(rows,names,start,end)
        metrics.update({"scanned":scanned,"accounts":len(names),"failed":len(names)-scanned,"full_members":len(eligible),"linked_members":len(set(names.values())),
                        "recording_coverage_pct":100*metrics["recorded_members"]/len(eligible) if eligible else None,
                        "period_start":start.isoformat(),"period_end":end.isoformat()})
        return metrics

    async def collect_private_week(self,guild,boundary):
        key=boundary.date().isoformat()
        with closing(db()) as conn:
            if conn.execute("SELECT 1 FROM blert_weekly_metrics WHERE week_key=?",(key,)).fetchone():
                return
        metrics=await self.collect_metrics(guild,boundary-dt.timedelta(days=7),boundary)
        # Preserve a complete weekly result when possible; failed scans can retry.
        if metrics["failed"]:
            logger.warning("Blert private week incomplete key=%s scanned=%s/%s",key,metrics["scanned"],metrics["accounts"])
            return
        with closing(db()) as conn,conn:
            conn.execute("INSERT OR IGNORE INTO blert_weekly_metrics VALUES (?,?,?)",(key,json.dumps(metrics),dt.datetime.now(UTC).isoformat()))
        logger.info("Blert private weekly metrics saved key=%s recorded_members=%s/%s raid_attempts=%s",key,metrics["recorded_members"],metrics["full_members"],metrics["totals"]["attempts"])

    async def deliver(self,guild,channel,start,end,key,preview):
        if (preview and not PREVIEW_ENABLED) or (not preview and not LIVE_ENABLED):
            return
        existing=None
        with closing(db()) as conn:
            saved=conn.execute("SELECT message_id,created_at,metrics_json FROM blert_reports WHERE report_key=?",(key,)).fetchone()
            revised=conn.execute("SELECT 1 FROM blert_report_revisions WHERE report_key=? AND revision=?",(key,PREVIEW_REVISION)).fetchone()
        if saved:
            prior=json.loads(saved[2])
            if (not preview or revised) and prior.get("failed")==0:return
            existing=await channel.fetch_message(saved[0])
            if not report_matches(existing,self.bot,key):raise RuntimeError("Blert preview identity mismatch")
            prior=json.loads(saved[2])
            end=parse_time(prior.get("period_end")) or parse_time(saved[1]) or end
            start=parse_time(prior.get("period_start")) or weekly_boundary(end)
        else:
            async for message in channel.history(limit=100):
                if report_matches(message,self.bot,key):
                    with closing(db()) as conn,conn:conn.execute("INSERT OR IGNORE INTO blert_reports VALUES (?,?,?,?)",(key,message.id,"{}",message.created_at.isoformat()))
                    return
        if existing:
            with closing(db()) as conn:
                previous_ready=conn.execute("SELECT 1 FROM blert_report_revisions WHERE report_key=? AND revision IN ('all-encounters-v5','supported-only-v6')",(key,)).fetchone()
            if preview and previous_ready and prior.get("failed")==0 and all(k in prior for k in ("period_start","period_end","recorded_members","full_members","groups","totals","failed")):
                council=self.bot.get_cog("CouncilAnalyticsCog")
                if not council or council.council_channel(guild)!=channel:raise RuntimeError("Council privacy changed")
                await existing.edit(embed=report_embed(guild,self.bot,prior,start,end,preview,key),allowed_mentions=discord.AllowedMentions.none())
                confirmed=await channel.fetch_message(existing.id)
                if not report_matches(confirmed,self.bot,key) or not confirmed.embeds or any("Not supported by Blert" in f.value for f in confirmed.embeds[0].fields):
                    raise RuntimeError("Blert preview revision readback mismatch")
                with closing(db()) as conn,conn:
                    conn.execute("INSERT OR IGNORE INTO blert_report_revisions VALUES (?,?)",(key,PREVIEW_REVISION))
                logger.info("Blert coverage preview revised in place message=%s",existing.id)
                return
        metrics=await self.collect_metrics(guild,start,end)
        scanned=metrics["scanned"]
        accounts=metrics["accounts"]
        if metrics["failed"] or scanned!=accounts:
            logger.warning("Blert report withheld: incomplete scan key=%s scanned=%s/%s",key,scanned,accounts)
            return
        council=self.bot.get_cog("CouncilAnalyticsCog")
        if preview:
            if not council or council.council_channel(guild)!=channel:raise RuntimeError("Council privacy changed")
        elif channel.id!=GENERAL or channel.name not in ("general","general-chat") or channel.guild.id!=GUILD:
            raise RuntimeError("General channel identity mismatch")
        embed=report_embed(guild,self.bot,metrics,start,end,preview,key)
        if existing:
            message=await existing.edit(embed=embed,allowed_mentions=discord.AllowedMentions.none())
        else:
            message=await channel.send(embed=embed,allowed_mentions=discord.AllowedMentions.none())
        with closing(db()) as conn,conn:
            conn.execute("INSERT OR IGNORE INTO blert_reports VALUES (?,?,?,?)",(key,message.id,json.dumps(metrics),dt.datetime.now(UTC).isoformat()))
            if existing:conn.execute("UPDATE blert_reports SET metrics_json=? WHERE report_key=?",(json.dumps(metrics),key))
            if preview:conn.execute("INSERT OR IGNORE INTO blert_report_revisions VALUES (?,?)",(key,PREVIEW_REVISION))
        logger.info("Blert weekly report %s channel=%s message=%s key=%s raid_totals=%s solo=%s participants=%s recorded_members=%s/%s scanned=%s/%s","revised" if existing else "posted",channel.id,message.id,key,metrics["totals"],{m:{k:g[k] for k in ("completed","attempts")} for m,g in metrics["groups"].items() if m in SOLO_MODES.values()},metrics["participants"],metrics["recorded_members"],metrics["full_members"],scanned,accounts)
    @tasks.loop(minutes=15)
    async def loop(self):
        try:
            guild=self.bot.get_guild(GUILD)
            if not guild:return
            if not guild.chunked:await guild.chunk(cache=True)
            if not guild.chunked:return
            now=dt.datetime.now(UTC);local=now.astimezone(ET)
            council=self.bot.get_cog("CouncilAnalyticsCog")
            boundary=weekly_boundary(now)
            if boundary.date()>=FIRST_PRIVATE_WEEK:
                await self.collect_private_week(guild,boundary)
            if PREVIEW_ENABLED and council and local.date() in (dt.date(2026,11,28),dt.date(2026,11,29)):
                channel=council.council_channel(guild)
                if channel:
                    start=weekly_boundary(now)
                    if now-start<dt.timedelta(hours=1):start-=dt.timedelta(days=7)
                    await self.deliver(guild,channel,start,now,PREVIEW_KEY,True)
            if LIVE_ENABLED:
                boundary=weekly_boundary(now)
                if boundary.date()>=dt.date(2026,11,29) and now-boundary<dt.timedelta(days=1):
                    channel=guild.get_channel(GENERAL)
                    if isinstance(channel,discord.TextChannel):
                        await self.deliver(guild,channel,boundary-dt.timedelta(days=7),boundary,"week-"+boundary.date().isoformat(),False)
        except Exception:logger.exception("Blert weekly report cycle failed")
    @loop.before_loop
    async def before_loop(self):
        await self.bot.wait_until_ready()
        await asyncio.sleep(5)
async def setup(bot):
    init()
    await bot.add_cog(BlertWeeklyCog(bot))
