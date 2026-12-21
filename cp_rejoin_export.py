"""Authenticated, opt-in, read-only Sync rejoin evidence transport."""
import asyncio
import datetime as dt
import hmac
import json
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from aiohttp import web
from cp_rejoin_evidence import GROUP_ID, GUILD_ID, parse_timestamp

PATH="/contributions/rejoin-evidence"
MAX_ROWS=1000
MAX_CAPTURE_AGE=7200

def read_document(path,nonce,now,*,version=2):
    if type(version) is not int or version not in (2,3):
        raise ValueError("Unsupported evidence schema")
    observed=dt.datetime.fromtimestamp(now,dt.timezone.utc)
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True,timeout=3)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        if db.execute("SELECT group_id FROM guild_configs WHERE guild_id=?",(GUILD_ID,)).fetchone()!=(GROUP_ID,):
            raise ValueError("Unexpected Novus clan configuration")
        state=db.execute("SELECT captured_at FROM cp_rejoin_capture_state WHERE id=1").fetchone()
        captured=parse_timestamp(state[0]) if state else None
        if captured is None or not 0<=(observed-captured).total_seconds()<=MAX_CAPTURE_AGE:
            raise ValueError("Rejoin capture unavailable or stale")
        rows=db.execute("""SELECT e.discord_id,e.wom_id,e.departed_at,e.rejoined_at,e.evidence_ref
            FROM cp_member_rejoin_evidence e WHERE NOT EXISTS (
                SELECT 1 FROM cp_rejoin_evidence_holds h WHERE h.discord_id=e.discord_id)
            ORDER BY e.discord_id,e.departed_at LIMIT ?""",(MAX_ROWS+1,)).fetchall()
        if len(rows)>MAX_ROWS:
            raise ValueError("Rejoin evidence exceeds bounded response; staff reconciliation required")
        hold_reasons={reason:count for reason,count in db.execute(
            "SELECT reason,COUNT(*) FROM cp_rejoin_evidence_holds GROUP BY reason")}
        holds=sum(hold_reasons.values())
        bindings=db.execute("SELECT COUNT(*) FROM cp_rejoin_owner_binding").fetchone()[0]
        if version==3:
            departures=db.execute("""SELECT d.discord_id,d.wom_id,d.departed_at,COALESCE(g.verified_at,d.verified_at),
                d.account_set,d.account_events,d.evidence_ref FROM cp_verified_member_departures d
                LEFT JOIN cp_departure_grace_verifications g ON g.discord_id=d.discord_id AND g.departed_at=d.departed_at
                WHERE NOT EXISTS (SELECT 1 FROM cp_rejoin_evidence_holds h WHERE h.discord_id=d.discord_id)
                ORDER BY d.discord_id,d.departed_at LIMIT ?""",(MAX_ROWS+1,)).fetchall()
            if len(departures)>MAX_ROWS:
                raise ValueError("Departure evidence exceeds bounded response; staff reconciliation required")
    fields=("discord_id","wom_id","departed_at","rejoined_at","evidence_ref")
    document={"schema_version":version,"guild_id":GUILD_ID,"group_id":GROUP_ID,"nonce":nonce,
            "generated_at":now,"captured_at":captured.isoformat(timespec="microseconds"),
            "complete":True,"held_members":holds,"hold_reasons":hold_reasons,
            "recorded_bindings":bindings,"episodes":[dict(zip(fields,row)) for row in rows]}
    if version==3:
        # These are immutable historical confirmations, not claims that the
        # member is still absent. Never infer open status from this list alone.
        document["departures"]=[{"discord_id":did,"wom_id":wid,"departed_at":left,
            "verified_at":verified,"account_ids":json.loads(ids),"account_events":json.loads(events),
            "evidence_ref":proof} for did,wid,left,verified,ids,events,proof in departures]
    return document

def attach_rejoin_export(bot,app,env):
    if env.get("CP_REJOIN_EXPORT_ENABLED")!="true":
        return False
    token=env.get("CP_REJOIN_EXPORT_TOKEN","")
    if not re.fullmatch(r"[0-9a-f]{64}",token) or token in tuple(env.get(k) for k in (
        "DINK_REGISTRY_KEY","DINK_ENROLLMENT_KEY","DINK_TOKEN_KEY","DINK_HASH_KEY",
        "DINK_OBSERVATION_EXPORT_KEY","CP_CONNECTIVITY_PILOT_TOKEN","CP_COHORT_PILOT_TOKEN",
        "CP_MEMBERSHIP_HTTPS_TOKEN","CP_APEX_EVIDENCE_HTTPS_TOKEN","CP_TRIAL_PROJECTION_TOKEN",
        "RANKING_REGISTRY_TOKEN","NATIVE_TRANSCRIPT_CLIENT_SECRET")):
        raise ValueError("Dedicated rejoin export credential required")
    root=Path(env.get("NOVUS_DATA_DIR",""))
    path=root/"wom_multi.db"
    if not root.is_absolute() or not path.is_file() or path.is_symlink():
        raise ValueError("Persistent Sync database required")
    lock=asyncio.Lock()
    recent=[]
    async def serve(request):
        headers={"Cache-Control":"no-store"}
        if not hmac.compare_digest(request.headers.get("Authorization","").encode(),("Bearer "+token).encode()):
            return web.Response(status=404,headers=headers)
        nonce=request.headers.get("X-Novus-Rejoin-Nonce","")
        requested=request.headers.get("X-Novus-Rejoin-Version","2")
        if request.query or requested not in ("2","3") or not re.fullmatch(r"[0-9a-f]{32}",nonce):
            return web.Response(status=400,headers=headers)
        now=time.monotonic()
        recent[:]=[t for t in recent if now-t<60]
        if not bot.is_ready() or lock.locked() or len(recent)>=4:
            return web.Response(status=503,headers=headers)
        recent.append(now)
        try:
            async with lock:
                doc=await asyncio.to_thread(read_document,path,nonce,int(time.time()),version=int(requested))
                return web.json_response(doc,headers=headers)
        except Exception:
            return web.Response(status=503,headers=headers)
    app.router.add_get(PATH,serve,allow_head=False)
    __import__("logging").getLogger(__name__).info("CP authenticated rejoin export registered")
    return True
