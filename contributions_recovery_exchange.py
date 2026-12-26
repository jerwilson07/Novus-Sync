"""One pinned, opt-in reciprocal encrypted recovery rehearsal.

Sync hosts the bounded authenticated transfer on its existing HTTPS listener.
Apex initiates both directions; neither service ever serves plaintext.
"""
import asyncio
import hmac
import json
import logging
import os
import tempfile
from pathlib import Path
import aiohttp
from aiohttp import web
from contributions_recovery_bundle import (
    CHUNK, MAX_BYTES, configuration, directory, target_for, capacity, space,
    create, retain, verify, GUILD_ID,
)

log=logging.getLogger("novus.recovery")
PATH="/contributions/recovery-copy"
URL="https://novus-sync-production.up.railway.app"+PATH
HEADERS={"Cache-Control":"no-store, private","X-Content-Type-Options":"nosniff"}

SAFE_REASONS=frozenset(["Bounded recovery transfer required","Recovery transfer exceeds declared size","Incomplete recovery transfer","Expected Sync persistent data directory","Discord guild not ready","Novus guild unavailable","Discord roster changed during recovery inventory","Apex off-volume checkpoint not acknowledged","Independent Apex checkpoint receipt differs","Sync encrypted checkpoint unavailable","Pinned Sync HTTPS host required","Expected persistent Apex data directory","Pinned recovery scope required","Dedicated recovery encryption and transport credentials required","Independent persistent recovery volume required","Unsafe recovery directory","Unsafe recovery direction","Unsafe recovery file","Recovery retention capacity reached; explicit review required","Required recovery file unavailable","Invalid recovery file size","Unsafe source WAL","Recovered SQLite integrity failed","Recovered database schema mismatch","Recovered WOM guild scope mismatch","Role snapshot missing","Role inventory digest or guild mismatch","Nine pinned rank roles required","Incomplete Discord role inventory","Invalid encrypted recovery format","Invalid encrypted recovery magic","Truncated encrypted recovery","Unexpected recovery archive inventory","Recovery manifest mismatch","Invalid checkpoint time","Invalid recovery manifest file","Recovered file digest mismatch","Oversize role inventory","Exact recovery databases required","Recovery database scope exceeds transfer bound","Recovery archive exceeds size bound","Conflicting immutable recovery scope"])

def safe_reason(exc):
    detail=str(exc)
    if type(exc) is ValueError and detail in SAFE_REASONS:
        return detail
    for name in ("review.sqlite3","manual_achievements.sqlite3","wom_multi.db"):
        prefix=name+": "
        if type(exc) is ValueError and detail.startswith(prefix) and detail[len(prefix):] in SAFE_REASONS:
            return detail
    return type(exc).__name__

def announce(kind,receipt):
    # Only content digests, configured scope, aggregate verification and size.
    log.info("NOVUS recovery %s %s",kind,json.dumps(receipt,sort_keys=True,separators=(",",":")))

async def stream_to_file(stream,path,length):
    if type(length) is not int or not 0<length<=MAX_BYTES:
        raise ValueError("Bounded recovery transfer required")
    count=0
    with path.open("xb") as handle:
        os.fchmod(handle.fileno(),0o600)
        async for block in stream.iter_chunked(CHUNK):
            count+=len(block)
            if count>length or count>MAX_BYTES:
                raise ValueError("Recovery transfer exceeds declared size")
            handle.write(block)
        if count!=length:
            raise ValueError("Incomplete recovery transfer")
        handle.flush()
        os.fsync(handle.fileno())

def attach_routes(app,config,root,sync_sources,role_loader,*,require_mount=True):
    """Independent role loader supplied by Sync; no member data in response logs."""
    scope,token,key=config
    incoming=directory(root,"incoming",require_mount=require_mount)
    outgoing=directory(root,"outgoing",require_mount=require_mount)
    lock=asyncio.Lock()
    def authorized(request):
        return (not request.query and not request.headers.get("Range")
            and request.headers.get("X-Novus-Recovery-Scope")==scope
            and hmac.compare_digest(request.headers.get("Authorization","").encode(),
                                    ("Bearer "+token).encode()))
    async def serve(request):
        if not authorized(request):
            return web.Response(status=404,headers=HEADERS)
        if lock.locked():
            return web.Response(status=503,headers=HEADERS)
        try:
            async with lock:
                if request.method=="GET":
                    if request.content_length not in (None,0):
                        return web.Response(status=400,headers=HEADERS)
                    target=target_for(outgoing,"sync",scope)
                    role=None if target.exists() else await asyncio.wait_for(role_loader(),timeout=45)
                    path,receipt=await asyncio.to_thread(create,outgoing,sync_sources,key,"sync",scope,role_snapshot=role)
                    announce("sync_checkpoint_verified",receipt)
                    return web.FileResponse(path,headers={**HEADERS,"Content-Type":"application/octet-stream"})
                length=request.content_length
                if (request.content_type!="application/octet-stream" or type(length) is not int
                        or not 0<length<=MAX_BYTES):
                    return web.Response(status=400,headers=HEADERS)
                target=target_for(incoming,"apex",scope)
                capacity(incoming,target)
                space(incoming,3*length)
                with tempfile.TemporaryDirectory(prefix=".incoming-",dir=incoming) as temp:
                    staged=Path(temp)/"received.nrb"
                    await asyncio.wait_for(stream_to_file(request.content,staged,length),timeout=120)
                    result=await asyncio.to_thread(retain,staged,incoming,key,"apex",scope)
                announce("apex_off_volume_restore_verified_on_sync",result)
                return web.json_response(result,headers=HEADERS)
        except Exception as exc:
            log.warning("NOVUS recovery exchange withheld reason=%s",safe_reason(exc))
            return web.Response(status=503,headers=HEADERS)
    app.router.add_get(PATH,serve,allow_head=False)
    app.router.add_post(PATH,serve)

def attach_sync(bot,app,env):
    cfg=configuration(env)
    if cfg is None:
        return
    root=Path("/data")
    if Path(env.get("NOVUS_DATA_DIR",""))!=root:
        raise ValueError("Expected Sync persistent data directory")
    async def roles():
        from rank_recovery_snapshot import build_snapshot,verify_snapshot
        if not bot.is_ready():
            raise ValueError("Discord guild not ready")
        guild=bot.get_guild(GUILD_ID)
        if guild is None:
            raise ValueError("Novus guild unavailable")
        count=guild.member_count
        members=[m async for m in guild.fetch_members(limit=None)]
        catalogue=await guild.fetch_roles()
        if count!=guild.member_count or count!=len(members):
            raise ValueError("Discord roster changed during recovery inventory")
        snap=build_snapshot(guild.id,count,members,catalogue)
        verify_snapshot(snap)
        return snap
    attach_routes(app,cfg,root,{"wom_multi.db":root/"wom_multi.db"},roles)

async def exchange(config,root,sources,*,url=URL,require_mount=True):
    """Apex sends its encrypted checkpoint and independently restores Sync's."""
    scope,token,key=config
    incoming=directory(root,"incoming",require_mount=require_mount)
    outgoing=directory(root,"outgoing",require_mount=require_mount)
    path,source_receipt=await asyncio.to_thread(create,outgoing,sources,key,"apex",scope)
    announce("apex_local_checkpoint_verified",source_receipt)
    headers={"Authorization":"Bearer "+token,"X-Novus-Recovery-Scope":scope}
    timeout=aiohttp.ClientTimeout(total=180,connect=10,sock_read=120)
    async with aiohttp.ClientSession(timeout=timeout,trust_env=False,auto_decompress=False) as session:
        with path.open("rb") as handle:
            async with session.post(url,data=handle,allow_redirects=False,
                       headers={**headers,"Content-Type":"application/octet-stream"}) as response:
                if (response.status!=200 or response.content_type!="application/json"
                        or response.content_length is None or response.content_length>8192):
                    log.warning("NOVUS recovery POST not acknowledged status=%d",response.status)
                    raise ValueError("Apex off-volume checkpoint not acknowledged")
                receipt=await response.json()
                if receipt!=source_receipt:
                    raise ValueError("Independent Apex checkpoint receipt differs")
        target=target_for(incoming,"sync",scope)
        capacity(incoming,target)
        async with session.get(url,allow_redirects=False,headers=headers) as response:
            length=response.content_length
            if (response.status!=200 or response.content_type!="application/octet-stream"
                    or type(length) is not int or not 0<length<=MAX_BYTES):
                log.warning("NOVUS recovery GET not acknowledged status=%d",response.status)
                raise ValueError("Sync encrypted checkpoint unavailable")
            space(incoming,3*length)
            with tempfile.TemporaryDirectory(prefix=".incoming-",dir=incoming) as temp:
                staged=Path(temp)/"received.nrb"
                await stream_to_file(response.content,staged,length)
                sync_receipt=await asyncio.to_thread(retain,staged,incoming,key,"sync",scope)
    announce("apex_off_volume_restore_confirmed",receipt)
    announce("sync_off_volume_restore_verified_on_apex",sync_receipt)
    return {"apex":receipt,"sync":sync_receipt}

async def run_apex(bot,env):
    try:
        cfg=configuration(env)
        if cfg is None:
            return
        if env.get("NOVUS_RECOVERY_SYNC_URL")!=URL:
            raise ValueError("Pinned Sync HTTPS host required")
        root=Path("/data")
        cp=root/"clan_points"
        if cp.is_symlink() or not cp.is_dir() or not os.path.ismount(root):
            raise ValueError("Expected persistent Apex data directory")
        sources={name:cp/name for name in ("review.sqlite3","manual_achievements.sqlite3")}
    except Exception as exc:
        log.warning("NOVUS recovery setup withheld reason=%s",safe_reason(exc))
        return
    await bot.wait_until_ready()
    for attempt in range(1,7):
        try:
            await exchange(cfg,root,sources)
            return
        except Exception as exc:
            log.warning("NOVUS reciprocal recovery deferred attempt=%d reason=%s",attempt,safe_reason(exc))
            if attempt<6:
                await asyncio.sleep(300)
