"""Description-only editor for the known Novus Novus Points cards.

Sync initiates an authenticated outbound exchange. No inbound Discord mutation
endpoint, no arbitrary message IDs, and no CP/member/role writes.
"""
import asyncio
import hashlib
import json
import logging
import os
import re
import sqlite3
import time
from pathlib import Path
from contextlib import closing
from urllib.parse import urlsplit

import aiohttp

LOG=logging.getLogger(__name__)
PANEL_CHANNEL_ID=1586419536272429127
COUNCIL_HOST="novus-council.up.railway.app"
KEY_RE=re.compile(r"[a-f0-9]{64}")
JOB_RE=re.compile(r"[a-f0-9]{32}")
MAX_BODY=4096
POLL_SECONDS=8

def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=False).encode()).hexdigest()

def valid_body(body):
    try:return isinstance(body,str) and bool(body.strip()) and len(body.encode("utf-16-le"))//2<=MAX_BODY and "\x00" not in body
    except UnicodeError:return False

def policy_stamp():
    from ranking_guide import guide_policy
    policy,preview=guide_policy()
    return digest([policy,preview])

def config(env=None):
    env=os.environ if env is None else env
    key=env.get("NOVUS_PANEL_BRIDGE_KEY","")
    if not key:return None
    if not KEY_RE.fullmatch(key):raise ValueError("Invalid dedicated panel bridge key")
    url=env.get("NOVUS_PANEL_BRIDGE_URL","")
    parsed=urlsplit(url)
    if (parsed.scheme!="https" or parsed.netloc!=COUNCIL_HOST or parsed.path!="/panel-bridge"
            or parsed.query or parsed.fragment):raise ValueError("Unexpected panel bridge destination")
    return url,key

class PanelStore:
    """Separate persistent SQLite journal; never touches existing clan databases."""
    def __init__(self,path):
        self.path=Path(path)
        with closing(self.connect()) as db,db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS panel_overrides(
                    panel INTEGER PRIMARY KEY, source TEXT NOT NULL, body TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS panel_operations(
                    id TEXT PRIMARY KEY, panel INTEGER NOT NULL, source TEXT NOT NULL,
                    message_id TEXT NOT NULL, previous TEXT NOT NULL, desired TEXT NOT NULL,
                    action TEXT NOT NULL, status TEXT NOT NULL);
                CREATE UNIQUE INDEX IF NOT EXISTS panel_one_pending
                    ON panel_operations(panel) WHERE status='pending';
            """)

    def connect(self):
        db=sqlite3.connect(self.path,timeout=3)
        db.row_factory=sqlite3.Row
        return db

    def override(self,panel):
        with closing(self.connect()) as db:
            row=db.execute("SELECT source,body FROM panel_overrides WHERE panel=?",(panel,)).fetchone()
            return dict(row) if row else None

    def operation(self,job):
        with closing(self.connect()) as db:
            row=db.execute("SELECT * FROM panel_operations WHERE id=?",(job,)).fetchone()
            return dict(row) if row else None

    def pending(self,panel):
        with closing(self.connect()) as db:
            row=db.execute("SELECT * FROM panel_operations WHERE panel=? AND status='pending'",(panel,)).fetchone()
            return dict(row) if row else None

    def stage(self,job,panel,source,message_id,previous,desired,action):
        with closing(self.connect()) as db,db:
            db.execute("INSERT INTO panel_operations VALUES (?,?,?,?,?,?,?,'pending')",
                       (job,panel,source,str(message_id),previous,desired,action))

    def finish(self,job,status):
        if status not in ("applied","rejected","superseded"):raise ValueError("Bad journal state")
        with closing(self.connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("SELECT * FROM panel_operations WHERE id=? AND status='pending'",(job,)).fetchone()
            if row is None:raise ValueError("Pending operation unavailable")
            if status=="applied":
                if row["action"]=="reset":
                    db.execute("DELETE FROM panel_overrides WHERE panel=?",(row["panel"],))
                else:
                    db.execute("INSERT INTO panel_overrides VALUES (?,?,?) ON CONFLICT(panel) DO UPDATE SET source=excluded.source,body=excluded.body",
                               (row["panel"],row["source"],row["desired"]))
            db.execute("UPDATE panel_operations SET status=? WHERE id=?",(status,job))

def owned(message,channel,bot_id,title,*,art=None):
    if (message.author.id!=bot_id or message.channel.id!=channel.id or message.webhook_id
            or message.content or message.attachments or message.components
            or len(message.embeds)!=1 or message.embeds[0].title!=title):
        return False
    if art is None:return True
    actual=message.embeds[0]
    return actual.thumbnail.url==art.thumbnail.url and actual.colour==art.colour

class PanelEditor:
    def __init__(self,bot,channel,defaults,store,stamp):
        if channel.id!=PANEL_CHANNEL_ID or len(defaults)!=15:raise ValueError("Unsupported panel catalogue")
        self.bot=bot
        self.channel=channel
        self.defaults=defaults
        self.store=store
        self.stamp=stamp
        self.sources=[digest([stamp,embed.to_dict()]) for embed in defaults]
        self.rows={}

    def recover(self,panel,message):
        """Reconcile interrupted HTTP edits by exact live readback, not replay."""
        op=self.store.pending(panel)
        if op is None:return
        if op["source"]!=self.sources[panel]:
            self.store.finish(op["id"],"superseded")
            return
        if message is None or str(message.id)!=op["message_id"]:
            raise ValueError("Pending edit message binding unavailable")
        actual=message.embeds[0].description
        if actual==op["desired"]:
            self.store.finish(op["id"],"applied")
        elif actual==op["previous"]:
            self.store.finish(op["id"],"rejected")
        else:
            raise ValueError("Panel edit readback ambiguous; preserved")

    def desired(self,panel):
        embed=self.defaults[panel].copy()
        row=self.store.override(panel)
        if row and row["source"]==self.sources[panel]:
            if not valid_body(row["body"]):raise ValueError("Invalid saved panel description")
            embed.description=row["body"]
        return embed

    def snapshot_row(self,panel,message):
        default=self.defaults[panel]
        if not owned(message,self.channel,self.bot.user.id,default.title,art=default):
            raise ValueError("Panel identity/artwork mismatch")
        current=message.embeds[0].description
        if not valid_body(current):raise ValueError("Invalid current panel")
        override=self.store.override(panel)
        status="default" if override is None else ("manual" if override["source"]==self.sources[panel] else "stale")
        revision=digest([panel,str(message.id),self.sources[panel],current])
        self.rows[panel]={"panel":panel,"title":default.title,"message_id":str(message.id),
                          "source":self.sources[panel],"revision":revision,"current":current,
                          "generated":default.description,"status":status,
                          "thumbnail":default.thumbnail.url or ""}
        return self.rows[panel]

    def snapshot(self):
        if set(self.rows)!=set(range(len(self.defaults))):raise ValueError("Incomplete verified panel inventory")
        return [self.rows[i] for i in range(len(self.defaults))]

    async def handle(self,command):
        """Execute only one exact revision-bound description edit, with journal."""
        import discord
        from ranking_guide_publication import channel_owned
        if not isinstance(command,dict):return None
        job=command.get("id")
        if not isinstance(job,str) or not JOB_RE.fullmatch(job):return None
        def receipt(status):
            return {"id":job,"status":status}
        panel=command.get("panel")
        if type(panel) is not int or panel not in self.rows:return receipt("rejected")
        row=self.rows[panel]
        default=self.defaults[panel]
        action=command.get("action")
        if action not in ("publish","reset"):return receipt("rejected")
        desired=default.description if action=="reset" else command.get("body")
        if not valid_body(desired):return receipt("rejected")
        if policy_stamp()!=self.stamp:return receipt("stale")
        try:
            channel=await self.bot.fetch_channel(PANEL_CHANNEL_ID)
            if not channel_owned(channel):return receipt("rejected")
            message=await channel.fetch_message(int(row["message_id"]))
            if not owned(message,channel,self.bot.user.id,default.title,art=default):
                return receipt("conflict")
            # Any interrupted operation is reconciled before accepting another.
            prior=self.store.operation(job)
            if self.store.pending(panel):
                self.recover(panel,message)
            fresh=self.snapshot_row(panel,message)
            if prior:
                prior=self.store.operation(job)
                if prior["panel"]!=panel or prior["source"]!=row["source"] or prior["desired"]!=desired or prior["action"]!=action:
                    return receipt("rejected")
                return receipt("applied" if prior["status"]=="applied" else "conflict")
            if (command.get("revision")!=fresh["revision"] or command.get("source")!=fresh["source"]
                    or fresh["revision"]!=row["revision"]):
                return receipt("conflict")
            expiry=command.get("expires_at")
            if type(expiry) is not int or not time.time()<expiry<=time.time()+125:
                return receipt("rejected")
            self.store.stage(job,panel,fresh["source"],fresh["message_id"],fresh["current"],desired,action)
            edited=default.copy()
            edited.description=desired
            try:
                if desired!=fresh["current"]:
                    await message.edit(embed=edited,allowed_mentions=discord.AllowedMentions.none())
            except Exception:
                # A timed-out edit can have succeeded; the readback is authoritative.
                pass
            checked=await channel.fetch_message(message.id)
            if not owned(checked,channel,self.bot.user.id,default.title,art=default):
                return receipt("held")
            self.recover(panel,checked)
            result=self.store.operation(job)
            self.snapshot_row(panel,checked)
            if result["status"]=="applied":
                LOG.info("Static panel edit verified panel=%s message=%s",panel,message.id)
                return receipt("applied")
            return receipt("rejected")
        except Exception as exc:
            LOG.warning("Static panel edit withheld panel=%s reason=%s",panel,type(exc).__name__)
            return receipt("held")

    async def exchange(self,url,key):
        """One tiny outbound heartbeat; full inventory only on change/reconnect."""
        result=None
        sent=None
        healthy=False
        reported_failure=False
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12)) as session:
            while not self.bot.is_closed():
                try:
                    if self.bot.is_ready():
                        if policy_stamp()!=self.stamp:
                            LOG.warning("Panel editor paused: generated policy changed")
                            return
                        rows=self.snapshot()
                        stamp=digest(rows)
                        packet={"schema":1,"snapshot_id":stamp,"snapshot":rows if sent!=stamp else None,"result":result}
                        async with session.post(url,json=packet,headers={"Authorization":"Bearer "+key},allow_redirects=False) as response:
                            if response.status!=200:raise ValueError("Bridge rejected")
                            raw=bytearray()
                            async for chunk in response.content.iter_chunked(8192):
                                raw.extend(chunk)
                                if len(raw)>32768:raise ValueError("Bridge response too large")
                            reply=json.loads(raw)
                        if reply.get("schema")!=1:raise ValueError("Invalid bridge response")
                        sent=None if reply.get("need_snapshot") else stamp
                        if not reply.get("need_snapshot") and not healthy:
                            LOG.info("Panel editor Council bridge connected cards=%s",len(rows))
                            healthy=True
                        reported_failure=False
                        if result and reply.get("ack")==result["id"]:result=None
                        command=reply.get("command")
                        if result is None and command:
                            result=await self.handle(command)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    if not reported_failure:
                        LOG.warning("Panel editor bridge unavailable: %s",type(exc).__name__)
                        reported_failure=True
                    healthy=False
                    sent=None
                await asyncio.sleep(POLL_SECONDS)

def create_editor(bot,channel,defaults):
    path=Path(os.environ.get("NOVUS_DATA_DIR") or ".")/"panel_editor.sqlite3"
    try:bridge=config()
    except ValueError:
        LOG.warning("Panel editor bridge configuration invalid; disabled")
        bridge=None
    if not bridge and not path.exists():return None,None
    return PanelEditor(bot,channel,defaults,PanelStore(path),policy_stamp()),bridge
