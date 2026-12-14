"""Disabled-by-default private read-only registry endpoint for Ranking System."""
import asyncio
import hmac
import logging
import os
import sqlite3
import time
from pathlib import Path

from aiohttp import web
from discord.ext import commands
from novus_roles import GUILD_ID
from ranking_registry import GROUP_ID,build_registry,build_contributions_snapshot

logger=logging.getLogger("WOMBot")

def read_links():
    path=Path("wom_multi.db").resolve().as_uri()+"?mode=ro"
    with sqlite3.connect(path,uri=True,timeout=5) as db:
        db.execute("BEGIN")
        group=db.execute("SELECT group_id FROM guild_configs WHERE guild_id=?",(GUILD_ID,)).fetchone()
        if group!=(GROUP_ID,):
            raise ValueError("Wrong configured WOM group")
        primary=db.execute("SELECT discord_id,rsn,wom_id FROM links WHERE guild_id=?",(GUILD_ID,)).fetchall()
        alts=db.execute("SELECT discord_id,rsn,wom_id FROM alt_links WHERE guild_id=?",(GUILD_ID,)).fetchall()
        return primary,alts

class RankingRegistryCog(commands.Cog):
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
        if not hmac.compare_digest(supplied.encode(),("Bearer "+self.token).encode()):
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


    async def contributions_membership(self,request):
        supplied=request.headers.get("Authorization","")
        if not self.contributions_enabled or not hmac.compare_digest(supplied.encode(),("Bearer "+self.token).encode()):
            raise web.HTTPNotFound()
        if not self.bot.is_ready():
            raise web.HTTPServiceUnavailable()
        async with self.lock:
            cached=self.contributions_cached
            if cached and 0<=int(time.time())-cached["generated_at"]<60:
                return web.json_response(cached,headers={"Cache-Control":"no-store"})
            try:
                guild=self.bot.get_guild(GUILD_ID)
                tasks=self.bot.get_cog("TasksCog")
                if guild is None or tasks is None or not guild.chunked:
                    raise ValueError("Membership cache unavailable")
                group,status=await tasks.get_wom_group(GROUP_ID)
                if status!=200:
                    raise ValueError("WOM unavailable")
                if os.environ.get("CP_RANK_EVIDENCE_ENABLED")=="true" and not isinstance(self,MembershipHTTPSCog):
                    # Opt-in private listener only. Do not disclose ranks/tenure
                    # through the membership-only HTTPS or Dink endpoint.
                    from contextlib import closing
                    from ranking_rank_evidence import build_rank_evidence
                    path=Path("wom_multi.db").resolve().as_uri()+"?mode=ro"
                    with closing(sqlite3.connect(path,uri=True,timeout=5)) as db:
                        db.execute("BEGIN")
                        primary=db.execute("SELECT discord_id,rsn,wom_id FROM links WHERE guild_id=?",(GUILD_ID,)).fetchall()
                        alts=db.execute("SELECT discord_id,rsn,wom_id FROM alt_links WHERE guild_id=?",(GUILD_ID,)).fetchall()
                        if db.execute("SELECT group_id FROM guild_configs WHERE guild_id=?",(GUILD_ID,)).fetchone()!=(GROUP_ID,):
                            raise ValueError("Wrong configured WOM group")
                        snapshot=build_contributions_snapshot(group,primary,alts,guild)
                        snapshot["rank_evidence"]=build_rank_evidence(snapshot,guild,group,tasks,db.cursor())
                        self.contributions_cached=snapshot
                else:
                    primary,alts=await asyncio.to_thread(read_links)
                    self.contributions_cached=build_contributions_snapshot(group,primary,alts,guild)
            except Exception:
                logger.warning("Contributions membership unavailable; withholding snapshot")
                raise web.HTTPServiceUnavailable() from None
            return web.json_response(self.contributions_cached,headers={"Cache-Control":"no-store"})

class MembershipHTTPSCog(RankingRegistryCog):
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


async def setup(bot):
    if os.environ.get("RANKING_REGISTRY_ENABLED")=="true":
        token=os.environ.get("RANKING_REGISTRY_TOKEN","")
        if len(token)<43 or not token.isascii():
            raise ValueError("Configure a private registry bearer token")
        await bot.add_cog(RankingRegistryCog(bot,token,int(os.environ.get("RANKING_REGISTRY_PORT","8091")),
            contributions_enabled=os.environ.get("CONTRIBUTIONS_MEMBERSHIP_ENABLED")=="true"))
    if os.environ.get("CP_MEMBERSHIP_HTTPS_ENABLED")=="true":
        import re
        token=os.environ.get("CP_MEMBERSHIP_HTTPS_TOKEN","")
        if not re.fullmatch(r"[0-9a-f]{64}",token) or token==os.environ.get("RANKING_REGISTRY_TOKEN"):
            raise ValueError("Configure a separate membership-only credential")
        port=int(os.environ.get("CP_MEMBERSHIP_HTTPS_PORT","8094"))
        if not 1024<=port<=65535 or port in (8091,8093) or port==int(os.environ.get("RANKING_REGISTRY_PORT","8091")):
            raise ValueError("Dedicated membership listener port required")
        await bot.add_cog(MembershipHTTPSCog(bot,token,port,contributions_enabled=True))
