"""Aggregate-only ranking connectivity preflight. No rank data, writes or Discord sends."""
import asyncio
import hmac
import re
import time
from pathlib import Path
from aiohttp import web
from novus_roles import GUILD_ID,ROLE_IDS
from dink_pilot_sync import evidence_loader
from dink_feed_registry import build_feed_snapshot

PATH="/contributions/connectivity"

def attach_probe(bot,app,env):
    if env.get("CP_CONNECTIVITY_PILOT_ENABLED")!="true":
        return
    token=env.get("CP_CONNECTIVITY_PILOT_TOKEN","")
    if not re.fullmatch(r"[0-9a-f]{64}",token) or token in (
        env.get("DINK_REGISTRY_KEY"),env.get("DINK_ENROLLMENT_KEY"),
        env.get("CP_APEX_EVIDENCE_HTTPS_TOKEN"),env.get("CP_TRIAL_PROJECTION_TOKEN"),
        env.get("RANKING_REGISTRY_TOKEN"),env.get("CP_MEMBERSHIP_HTTPS_TOKEN")):
        raise ValueError("Independent connectivity pilot credential required")
    root=Path(env.get("NOVUS_DATA_DIR",""))
    path=root/"wom_multi.db"
    if not root.is_absolute() or not path.is_file():
        raise ValueError("Existing persistent membership database required")
    load=evidence_loader(bot,path)
    lock=asyncio.Lock()
    async def serve(request):
        headers={"Cache-Control":"no-store"}
        supplied=request.headers.get("Authorization","")
        if not hmac.compare_digest(supplied.encode(),("Bearer "+token).encode()):
            return web.Response(status=404,headers=headers)
        nonce=request.headers.get("X-Novus-Probe-Nonce","")
        if request.query or not re.fullmatch(r"[0-9a-f]{32}",nonce):
            return web.Response(status=400,headers=headers)
        if not bot.is_ready() or lock.locked():
            return web.Response(status=503,headers=headers)
        try:
            async with lock:
                guild=bot.get_guild(GUILD_ID)
                group,primary,alts,stamp=await asyncio.wait_for(load(guild),timeout=8)
                data=build_feed_snapshot(group,primary,alts,guild,now=stamp)
                eligible_accounts={row["wom_id"] for row in data["accounts"]}
                members,trials,accounts=set(),set(),set()
                for owner,_,wid in primary+alts:
                    if wid not in eligible_accounts:
                        continue
                    member=guild.get_member(owner)
                    roles={r.id for r in member.roles} if member and not member.bot else set()
                    if ROLE_IDS["verified"] not in roles or ROLE_IDS["clan friend"] in roles:
                        continue
                    full=ROLE_IDS["member"] in roles
                    trial=ROLE_IDS["trial member"] in roles
                    if full==trial:
                        continue
                    (members if full else trials).add(owner)
                    accounts.add(wid)
                if not 0<=int(time.time())-stamp<=30:
                    raise ValueError("Stale connectivity evidence")
                return web.json_response({"schema_version":1,"nonce":nonce,"generated_at":stamp,
                    "members":len(members),"trials":len(trials),"linked_accounts":len(accounts)},
                    headers=headers)
        except Exception:
            return web.Response(status=503,headers=headers)
    app.router.add_get(PATH,serve,allow_head=False)
