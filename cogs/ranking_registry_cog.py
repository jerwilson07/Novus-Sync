"""Disabled-by-default private read-only registry endpoint for Ranking System."""
import asyncio
import datetime as dt
import hmac
import logging
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from aiohttp import web
from discord.ext import commands
from novus_roles import GUILD_ID
from ranking_registry import GROUP_ID,build_registry,build_contributions_snapshot

logger=logging.getLogger("WOMBot")

def read_links():
    path=Path("wom_multi.db").resolve().as_uri()+"?mode=ro"
    with closing(sqlite3.connect(path,uri=True,timeout=5)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        group=db.execute("SELECT group_id FROM guild_configs WHERE guild_id=?",(GUILD_ID,)).fetchone()
        if group!=(GROUP_ID,):
            raise ValueError("Wrong configured WOM group")
        primary=db.execute("SELECT discord_id,rsn,wom_id FROM links WHERE guild_id=? ORDER BY discord_id,wom_id,rsn",(GUILD_ID,)).fetchall()
        alts=db.execute("SELECT discord_id,rsn,wom_id FROM alt_links WHERE guild_id=? ORDER BY discord_id,wom_id,rsn",(GUILD_ID,)).fetchall()
        return primary,alts



async def verified_external_trial_profiles(bot,guild,group,primary):
    """Bounded read-only WOM lookup; never use an unverified client report as identity."""
    from common import sanitize_rsn,WOM_API_KEY
    from urllib.parse import quote
    from novus_roles import ROLE_IDS
    import re
    roster={entry["player"]["id"] for entry in group["memberships"]}
    candidates=[]
    for did,rsn,wid in primary:
        member=guild.get_member(did)
        if member is None or member.bot or type(wid) is not int or wid<=0 or wid in roster:
            continue
        roles={r.id for r in member.roles}
        if (not {ROLE_IDS["trial member"],ROLE_IDS["verified"]}<=roles
                or roles & {ROLE_IDS["member"],ROLE_IDS["clan friend"]}):
            continue
        if isinstance(rsn,str) and re.fullmatch(r"[A-Za-z0-9 _-]{1,12}",rsn) and sanitize_rsn(rsn):
            candidates.append((did,rsn,wid))
    if len(candidates)>32:
        raise ValueError("External trial profile coverage exceeds safe bound")
    headers={"User-Agent":"NovusRoleSync/1.0"}
    if WOM_API_KEY:
        headers["x-api-key"]=WOM_API_KEY
    sem=asyncio.Semaphore(3)
    async def verify(did,rsn,wid):
        async with sem:
            async with bot.http_session.get("https://api.wiseoldman.net/v2/players/"+quote(sanitize_rsn(rsn),safe=""),
                    headers=headers,timeout=8,allow_redirects=False) as response:
                if response.status==404:
                    return None
                if response.status!=200:
                    raise ValueError("External trial WOM unavailable")
                data=await response.json()
                name=data.get("username")
                if (data.get("id")!=wid or not isinstance(name,str)
                        or sanitize_rsn(name).casefold()!=sanitize_rsn(rsn).casefold()):
                    return None
                return {"discord_id":did,"wom_id":wid,"rsn":name}
    rows=await asyncio.wait_for(asyncio.gather(*(verify(*row) for row in candidates)),timeout=20)
    return [row for row in rows if row is not None]

class RankingRegistryCog(commands.Cog):
    rank_evidence_allowed=False
    def __init__(self,bot,token,port,*,contributions_enabled=False):
        self.bot=bot
        self.token=token
        self.port=port
        self.runner=None
        self.lock=asyncio.Lock()
        self.cached=None
        self.contributions_enabled=contributions_enabled
        self.contributions_cached=None

    async def cog_load(self):
        app=web.Application(client_max_size=4096)
        app.router.add_get("/ranking/registry",self.registry)
        if self.contributions_enabled:
            app.router.add_get("/contributions/membership",self.contributions_membership)
        if self.contributions_enabled and os.environ.get("CP_COMPETITION_EXPORT_ENABLED")=="true":
            app.router.add_get("/contributions/competitions",self.competitions,allow_head=False)
        self.runner=web.AppRunner(app,access_log=None)
        await self.runner.setup()
        try:
            # Railway private networking uses IPv6. Do not attach a public domain.
            await web.TCPSite(self.runner,"::",self.port).start()
        except Exception:
            await self.runner.cleanup()
            raise
        logger.info("Ranking registry read-only private endpoint enabled")

    async def cog_unload(self):
        if self.runner:
            await self.runner.cleanup()

    async def registry(self,request):
        supplied=request.headers.get("Authorization","")
        if getattr(request,"query_string","") or not hmac.compare_digest(supplied.encode(),("Bearer "+self.token).encode()):
            raise web.HTTPNotFound()
        if not self.bot.is_ready():
            raise web.HTTPServiceUnavailable()
        async with self.lock:
            # A fresh cache is short-lived; never refresh its timestamp on failure.
            if self.cached and 0<=int(time.time())-self.cached["generated_at"]<60:
                return web.json_response(self.cached,headers={"Cache-Control":"no-store"})
            try:
                guild=self.bot.get_guild(GUILD_ID)
                tasks=self.bot.get_cog("TasksCog")
                if guild is None or tasks is None or not guild.chunked:
                    raise ValueError("Membership cache unavailable")
                primary,alts=await asyncio.to_thread(read_links)
                group,status=await tasks.get_wom_group(GROUP_ID)
                if status!=200:
                    raise ValueError("WOM unavailable")
                from rsn_spelling import resolve
                path=Path("wom_multi.db").resolve().as_uri()+"?mode=ro"
                with sqlite3.connect(path,uri=True,timeout=5) as db:
                    db.execute("BEGIN")
                    self.cached=build_registry(group,primary,alts,guild,
                        spelling_resolver=lambda did,player:resolve(
                            db.cursor(),GUILD_ID,did,player,read_only=True))
            except Exception:
                logger.warning("Ranking registry unavailable; withholding snapshot")
                raise web.HTTPServiceUnavailable() from None
            return web.json_response(self.cached,headers={"Cache-Control":"no-store"})


    async def competitions(self,request):
        supplied=request.headers.get("Authorization","")
        if (not self.contributions_enabled or os.environ.get("CP_COMPETITION_EXPORT_ENABLED")!="true"
                or not hmac.compare_digest(supplied.encode(),("Bearer "+self.token).encode())):
            raise web.HTTPNotFound()
        if not self.bot.is_ready():
            raise web.HTTPServiceUnavailable()
        async with self.lock:
            cached=getattr(self,"competition_cached",None)
            if cached and 0<=int(time.time())-cached["generated_at"]<60:
                return web.json_response(cached,headers={"Cache-Control":"no-store"})
            try:
                import datetime as dt
                from ranking_competition_source import fetch_published_results
                from cogs.weekly_prize_claims import parse_time
                launch=parse_time(os.environ["CP_LAUNCH_AT"])
                cog=self.bot.get_cog("WeeklyPrizeClaims")
                if cog is None:
                    raise ValueError("Weekly competition source unavailable")
                now=dt.datetime.now(dt.timezone.utc)
                if launch>now:
                    raise ValueError("Launch window is not open")
                self.competition_cached=await asyncio.wait_for(fetch_published_results(cog,now=now,launch_at=launch),timeout=30)
            except Exception:
                logger.warning("CP competition source unavailable; withholding snapshot")
                raise web.HTTPServiceUnavailable() from None
            return web.json_response(self.competition_cached,headers={"Cache-Control":"no-store"})

    async def contributions_membership(self,request):
        # The Apex client has a 35-second HTTP timeout. Bound the entire
        # server operation, including lock wait and upstream retries.
        try:
            return await asyncio.wait_for(self._contributions_membership(request),timeout=28)
        except asyncio.TimeoutError:
            logger.warning("CP membership response exceeded transport budget")
            raise web.HTTPServiceUnavailable() from None

    def _membership_role_signature(self,snapshot,guild):
        from novus_roles import ROLE_IDS
        signature=[]
        for did in snapshot["active_discord_ids"]+snapshot["trial_discord_ids"]:
            member=guild.get_member(did)
            roles=frozenset(r.id for r in member.roles) if member is not None and not member.bot else frozenset()
            if ROLE_IDS["verified"] not in roles:
                raise ValueError("Eligible identity is missing current verification")
            signature.append((did,roles))
        return tuple(sorted(signature))

    def _cached_membership_current(self,snapshot,guild,primary,alts):
        # Rebuild the identity view from the cached WOM roster and current
        # Discord roles/links. Never advance the original WOM observation time.
        group={"id":GROUP_ID,"memberCount":len(snapshot["roster"]),
               "memberships":[{"player":{"id":r["wom_id"],"username":r["rsn"]}} for r in snapshot["roster"]]}
        owners={r["wom_id"]:r["discord_id"] for r in snapshot["links"] if r["primary"]}
        external=[dict(r,discord_id=owners[r["wom_id"]]) for r in snapshot.get("external_trial_accounts",[])]
        current=build_contributions_snapshot(group,primary,alts,guild,
            now=snapshot["generated_at"],external_trial_profiles=external)
        return all(current[k]==snapshot[k] for k in current)

    def _trial_windows_current(self,snapshot):
        """Recheck episode/deadline changes even if Discord roles stay the same."""
        if "rank_evidence" not in snapshot or not snapshot["trial_discord_ids"]:
            return True
        from contextlib import closing
        from ranking_rank_evidence import trial_window_evidence,TRIAL_WINDOW_FIELDS
        now=dt.datetime.now(dt.timezone.utc)
        primary={r["discord_id"]:r["wom_id"] for r in snapshot["links"] if r["primary"]}
        trials=set(snapshot["trial_discord_ids"])
        path=Path("wom_multi.db").resolve().as_uri()+"?mode=ro"
        with closing(sqlite3.connect(path,uri=True,timeout=5)) as db:
            db.execute("BEGIN")
            for row in snapshot["rank_evidence"]:
                did=row["discord_id"]
                if did not in trials:
                    continue
                expected={key:row[key] for key in TRIAL_WINDOW_FIELDS if key in row}
                try:
                    current=trial_window_evidence(db.cursor(),did,primary[did],now)
                except sqlite3.OperationalError:
                    current={}
                if expected!=current:
                    return False
        return True

    async def _contributions_membership(self,request):
        supplied=request.headers.get("Authorization","")
        if (not self.contributions_enabled or getattr(request,"query_string","")
                or not hmac.compare_digest(supplied.encode(),("Bearer "+self.token).encode())):
            raise web.HTTPNotFound()
        if not self.bot.is_ready():
            raise web.HTTPServiceUnavailable()
        async with self.lock:
            cached=self.contributions_cached
            rank_requested=self.rank_evidence_allowed and os.environ.get("CP_RANK_EVIDENCE_ENABLED")=="true"
            if cached and 0<=int(time.time())-cached["generated_at"]<60:
                try:
                    if rank_requested!=("rank_evidence" in cached):
                        raise ValueError("Cached evidence scope changed")
                    guild=self.bot.get_guild(GUILD_ID)
                    primary,alts=await asyncio.to_thread(read_links)
                    if (guild is None or not guild.chunked or not self._cached_membership_current(cached,guild,primary,alts)
                            or self._membership_role_signature(cached,guild)!=getattr(self,"contributions_role_signature",None)
                            or not await asyncio.to_thread(self._trial_windows_current,cached)):
                        raise ValueError("Cached eligibility changed")
                    return web.json_response(cached,headers={"Cache-Control":"no-store"})
                except Exception:
                    self.contributions_cached=None
            try:
                guild=self.bot.get_guild(GUILD_ID)
                tasks=self.bot.get_cog("TasksCog")
                if guild is None or tasks is None or not guild.chunked:
                    raise ValueError("Membership cache unavailable")
                deadline=time.monotonic()+24
                group,status=await asyncio.wait_for(tasks.get_wom_group(GROUP_ID),timeout=16)
                if status!=200 or not isinstance(group,dict):
                    raise ValueError("WOM unavailable")
                external=[]
                if os.environ.get("CP_EXTERNAL_TRIALS_ENABLED")=="true":
                    primary,alts=await asyncio.to_thread(read_links)
                    external=await asyncio.wait_for(verified_external_trial_profiles(self.bot,guild,group,primary),timeout=max(0.1,deadline-time.monotonic()))
                if rank_requested:
                    # Opt-in private listener only. Do not disclose ranks/tenure
                    # through the membership-only HTTPS or Dink endpoint.
                    from contextlib import closing
                    from ranking_rank_evidence import build_rank_evidence
                    path=Path("wom_multi.db").resolve().as_uri()+"?mode=ro"
                    with closing(sqlite3.connect(path,uri=True,timeout=5)) as db:
                        db.execute("BEGIN")
                        primary=db.execute("SELECT discord_id,rsn,wom_id FROM links WHERE guild_id=? ORDER BY discord_id,wom_id,rsn",(GUILD_ID,)).fetchall()
                        alts=db.execute("SELECT discord_id,rsn,wom_id FROM alt_links WHERE guild_id=? ORDER BY discord_id,wom_id,rsn",(GUILD_ID,)).fetchall()
                        if db.execute("SELECT group_id FROM guild_configs WHERE guild_id=?",(GUILD_ID,)).fetchone()!=(GROUP_ID,):
                            raise ValueError("Wrong configured WOM group")
                        snapshot=build_contributions_snapshot(group,primary,alts,guild,external_trial_profiles=external)
                        snapshot["rank_evidence"]=build_rank_evidence(snapshot,guild,group,tasks,db.cursor())
                        role_signature=self._membership_role_signature(snapshot,guild)
                    if os.environ.get("CP_PRESTIGE_KC_ENABLED")=="true":
                        from ranking_prestige_loader import PrestigeEvidenceLoader
                        if not hasattr(self,"prestige_loader"):
                            self.prestige_loader=PrestigeEvidenceLoader(self.bot.http_session)
                        try:
                            await asyncio.wait_for(self.prestige_loader.enrich(snapshot),timeout=min(8,max(0.1,deadline-time.monotonic()-2)))
                        except asyncio.TimeoutError:
                            pass
                    if os.environ.get("CP_TRIAL_COMPLETION_ENABLED")=="true":
                        app=self.bot.get_cog("ApplicationCog")
                        if app is not None:
                            # Reuse current graduation verification. Export positive
                            # evidence only, never turn absent/expired data into failure.
                            trial_rows=[r for r in snapshot["rank_evidence"]
                                        if r["discord_id"] in snapshot["trial_discord_ids"]
                                        and r.get("trial_pathway") is not None
                                        and r.get("trial_episode_id") is not None]
                            if len(trial_rows)>32:
                                raise ValueError("Trial evidence coverage exceeds safe bound")
                            async def verify_completion(row):
                                member=guild.get_member(row["discord_id"])
                                if member is None:
                                    return
                                try:
                                    from cogs.trial_kc_eligibility_cog import episode
                                    before=episode(member.id)
                                    if before is None or before["episode_id"]!=row["trial_episode_id"]:
                                        return
                                    result=await asyncio.wait_for(app.graduation_evidence(guild,member,fresh=True),timeout=min(5,max(0.1,deadline-time.monotonic()-2)))
                                    after=episode(member.id)
                                except Exception:
                                    return
                                from ranking_rank_evidence import PATHWAYS
                                if (result and result.get("graduation") is True
                                        and PATHWAYS.get(result.get("pathway"))==row["trial_pathway"]
                                        and after is not None
                                        and isinstance(result.get("deadline"),dt.datetime)
                                        and result["deadline"].tzinfo is not None
                                        and result["deadline"]==dt.datetime.fromisoformat(row["trial_deadline"])
                                        and result.get("episode_id")==before["episode_id"]==after["episode_id"]==row["trial_episode_id"]):
                                    row["trial_pathway_completed"]=True
                            for row in trial_rows:
                                if time.monotonic()>=deadline-2:
                                    break
                                await verify_completion(row)
                    if not 0<=int(time.time())-snapshot["generated_at"]<120:
                        raise ValueError("Rank evidence expired during verification")
                    if (isinstance(self,ApexEvidenceHTTPSCog)
                            and os.environ.get("CP_MEMBERSHIP_OBSERVATION_ENABLED")=="true"):
                        from novus_roles import ROLE_IDS
                        from ranking_membership_observations import record_observation
                        root=Path("/data").resolve()
                        if not os.path.ismount(root):
                            raise ValueError("Persistent membership observation volume required")
                        # Verify the observed Discord role state again after
                        # enrichment; no historical membership is inferred.
                        for did in snapshot["active_discord_ids"]+snapshot["trial_discord_ids"]:
                            member=guild.get_member(did)
                            roles={r.id for r in member.roles} if member and not member.bot else set()
                            expected=ROLE_IDS["member"] if did in snapshot["active_discord_ids"] else ROLE_IDS["trial member"]
                            other=ROLE_IDS["trial member"] if expected==ROLE_IDS["member"] else ROLE_IDS["member"]
                            if not {expected,ROLE_IDS["verified"]}<=roles or roles & {other,ROLE_IDS["clan friend"]}:
                                raise ValueError("Discord eligibility changed during observation")
                        if await asyncio.to_thread(read_links)!=(primary,alts):
                            raise ValueError("Linked identities changed during observation")
                        await asyncio.to_thread(record_observation,root/"cp_membership_observations.sqlite3",
                                                snapshot,now=int(time.time()))
                    current_primary,current_alts=await asyncio.to_thread(read_links)
                    if (not self._cached_membership_current(snapshot,guild,current_primary,current_alts)
                            or self._membership_role_signature(snapshot,guild)!=role_signature
                            or not await asyncio.to_thread(self._trial_windows_current,snapshot)):
                        raise ValueError("Eligibility or trial episode changed during rank evidence refresh")
                    self.contributions_role_signature=role_signature
                    self.contributions_cached=snapshot
                else:
                    primary,alts=await asyncio.to_thread(read_links)
                    snapshot=build_contributions_snapshot(group,primary,alts,guild,external_trial_profiles=external)
                    self.contributions_role_signature=self._membership_role_signature(snapshot,guild)
                    self.contributions_cached=snapshot
            except Exception:
                logger.warning("Contributions membership unavailable; withholding snapshot")
                raise web.HTTPServiceUnavailable() from None
            return web.json_response(self.contributions_cached,headers={"Cache-Control":"no-store"})

class MembershipHTTPSCog(RankingRegistryCog):
    rank_evidence_allowed=False
    """Dedicated membership-only listener for an explicitly approved TLS edge.

    Never serves the legacy registry route. Railway terminates HTTPS at its edge.
    No domain or listener is enabled by default.
    """
    async def cog_load(self):
        app=web.Application(client_max_size=4096)
        app.router.add_get("/contributions/membership",self.contributions_membership,allow_head=False)
        self.runner=web.AppRunner(app,access_log=None)
        await self.runner.setup()
        try:
            await web.TCPSite(self.runner,"0.0.0.0",self.port).start()
        except Exception:
            await self.runner.cleanup()
            raise
        logger.info("Dedicated membership-only listener enabled")


class ApexEvidenceHTTPSCog(RankingRegistryCog):
    """Separate Apex-only TLS edge; never shares the Dink membership credential."""
    rank_evidence_allowed=True
    async def cog_load(self):
        self.request_window=[]
        app=web.Application(client_max_size=4096)
        app.router.add_get("/contributions/rank-evidence",self.rank_evidence,allow_head=False)
        if os.environ.get("CP_COMPETITION_EXPORT_ENABLED")=="true":
            app.router.add_get("/contributions/competitions",self.weekly_evidence,allow_head=False)
        self.runner=web.AppRunner(app,access_log=None)
        await self.runner.setup()
        try:
            await web.TCPSite(self.runner,"0.0.0.0",self.port).start()
        except Exception:
            await self.runner.cleanup()
            raise
        logger.info("Dedicated Apex evidence listener enabled")

    def authorize(self,request):
        supplied=request.headers.get("Authorization","")
        if not hmac.compare_digest(supplied.encode(),("Bearer "+self.token).encode()):
            raise web.HTTPNotFound()
        if request.query_string:
            raise web.HTTPNotFound()
        now=time.monotonic()
        self.request_window=[at for at in self.request_window if now-at<60]
        if len(self.request_window)>=12:
            raise web.HTTPTooManyRequests(headers={"Retry-After":"60"})
        self.request_window.append(now)

    async def rank_evidence(self,request):
        self.authorize(request)
        if os.environ.get("CP_RANK_EVIDENCE_ENABLED")!="true":
            raise web.HTTPNotFound()
        return await self.contributions_membership(request)

    async def weekly_evidence(self,request):
        self.authorize(request)
        return await self.competitions(request)


async def setup(bot):
    """Validate all requested scopes before binding any listener."""
    import re
    env=os.environ
    listeners=[]
    legacy=env.get("RANKING_REGISTRY_TOKEN","")
    membership=env.get("CP_MEMBERSHIP_HTTPS_TOKEN","")
    apex=env.get("CP_APEX_EVIDENCE_HTTPS_TOKEN","")
    projection=env.get("CP_TRIAL_PROJECTION_TOKEN","")
    reserved={8080,8093,8096}
    if env.get("RANKING_REGISTRY_ENABLED")=="true":
        if len(legacy)<43 or not legacy.isascii() or legacy in (membership,apex,projection):
            raise ValueError("Configure a separate private registry bearer token")
        port=int(env.get("RANKING_REGISTRY_PORT","8091"))
        listeners.append((RankingRegistryCog,legacy,port,env.get("CONTRIBUTIONS_MEMBERSHIP_ENABLED")=="true"))
    if env.get("CP_MEMBERSHIP_HTTPS_ENABLED")=="true":
        if not re.fullmatch(r"[0-9a-f]{64}",membership) or membership in (legacy,apex,projection):
            raise ValueError("Configure a separate membership-only credential")
        port=int(env.get("CP_MEMBERSHIP_HTTPS_PORT","8094"))
        listeners.append((MembershipHTTPSCog,membership,port,True))
    if env.get("CP_APEX_EVIDENCE_HTTPS_ENABLED")=="true":
        if not re.fullmatch(r"[0-9a-f]{64}",apex) or apex in (legacy,membership,projection):
            raise ValueError("Separate Apex-only evidence credential required")
        port=int(env.get("CP_APEX_EVIDENCE_HTTPS_PORT","8095"))
        listeners.append((ApexEvidenceHTTPSCog,apex,port,True))
    ports=[row[2] for row in listeners]
    if (len(ports)!=len(set(ports)) or any(not 1024<=port<=65535 or port in reserved for port in ports)
            or any((cls is not RankingRegistryCog and port==8091)
                   or (cls is not MembershipHTTPSCog and port==8094)
                   or (cls is not ApexEvidenceHTTPSCog and port==8095)
                   for cls,_,port,_ in listeners)):
        raise ValueError("Dedicated evidence listener ports required")
    added=[]
    try:
        for cls,token,port,enabled in listeners:
            cog=cls(bot,token,port,contributions_enabled=enabled)
            await bot.add_cog(cog)
            added.append(cog.qualified_name)
    except Exception:
        for name in reversed(added):
            await bot.remove_cog(name)
        raise
