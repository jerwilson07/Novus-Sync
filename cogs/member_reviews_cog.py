"""Staff-only warning and strike intake; never executes disciplinary sanctions."""
import asyncio
from contextlib import closing
import logging
import io
import hashlib
from collections import Counter
import json
import re
from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3

import discord
from discord import app_commands
from discord.ext import commands, tasks

from novus_artwork import novus_icon_url
from novus_brand_palette import CHAMPAGNE, DIARY_RED
from novus_channels import GUILD_ID, MOD_CHAT_ID, MEMBER_REVIEWS_ID
from novus_roles import STAFF_IDS, ROLE_IDS

log = logging.getLogger("WOMBot")
NONE = discord.AllowedMentions.none()
THRESHOLD = 3
ARCHIVE_STAFF_IDS = frozenset(ROLE_IDS[name] for name in ('moderator','council','founder'))
RECOMMENDATION = (
    "Disciplinary review recommended: consider temporary suspension, clan removal "
    "or a server ban based on the severity, circumstances and prior history of the "
    "offences. Final action is at staff discretion; no sanction is automatic."
)
DATA_DIR = Path(os.getenv("NOVUS_DATA_DIR") or Path(__file__).resolve().parents[1])


class ReviewStore:
    def __init__(self, path):
        self.path = path
        with closing(self.connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS member_reviews (
                case_id INTEGER PRIMARY KEY, member_id INTEGER NOT NULL,
                kind TEXT NOT NULL CHECK(kind IN ('Warning','Strike')),
                staff_id INTEGER NOT NULL, thread_id INTEGER NOT NULL UNIQUE,
                strike_count INTEGER NOT NULL, alert_id INTEGER,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
            schema=db.execute("SELECT sql FROM sqlite_master WHERE name='member_reviews'").fetchone()[0]
            if "THREAD_ID INTEGER NOT NULL UNIQUE" in schema.upper():
                db.execute("ALTER TABLE member_reviews RENAME TO member_reviews_v1")
                db.execute("""CREATE TABLE member_reviews (
                    case_id INTEGER PRIMARY KEY, member_id INTEGER NOT NULL,
                    kind TEXT NOT NULL CHECK(kind IN ('Warning','Strike')),
                    staff_id INTEGER NOT NULL, thread_id INTEGER NOT NULL,
                    strike_count INTEGER NOT NULL, alert_id INTEGER,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
                db.execute("INSERT INTO member_reviews SELECT * FROM member_reviews_v1")
                db.execute("DROP TABLE member_reviews_v1")
            db.execute("CREATE INDEX IF NOT EXISTS member_reviews_member_idx ON member_reviews(member_id)")
            db.execute("""CREATE TABLE IF NOT EXISTS conduct_original_metadata (
                message_id INTEGER NOT NULL, filename TEXT NOT NULL, payload BLOB NOT NULL,
                digest TEXT NOT NULL, PRIMARY KEY(message_id,filename))""")
            db.execute("""CREATE TABLE IF NOT EXISTS member_review_messages (
                case_id INTEGER PRIMARY KEY, message_id INTEGER NOT NULL UNIQUE)""")
            db.execute("""CREATE TABLE IF NOT EXISTS member_review_threads (
                member_id INTEGER PRIMARY KEY, thread_id INTEGER NOT NULL UNIQUE)""")
            db.execute("""CREATE TABLE IF NOT EXISTS member_review_consolidated (
                source_id INTEGER PRIMARY KEY, target_id INTEGER NOT NULL, member_id INTEGER NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS legacy_review_migration (
                source_id INTEGER PRIMARY KEY, target_id INTEGER NOT NULL UNIQUE,
                completed INTEGER NOT NULL DEFAULT 0)""")
            db.execute("""CREATE TABLE IF NOT EXISTS legacy_review_status (
                key TEXT PRIMARY KEY, value TEXT NOT NULL)""")

    def connect(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        return db

    def get(self, case_id):
        with closing(self.connect()) as db:
            return db.execute("SELECT * FROM member_reviews WHERE case_id=?", (case_id,)).fetchone()

    def strikes(self, member_id):
        with closing(self.connect()) as db:
            return db.execute("SELECT COUNT(*) FROM member_reviews WHERE member_id=? AND kind='Strike'", (member_id,)).fetchone()[0]

    def record(self, case_id, member_id, kind, staff_id, thread_id, message_id=None):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("SELECT * FROM member_reviews WHERE case_id=?", (case_id,)).fetchone()
            if prior:
                return prior
            count = db.execute("SELECT COUNT(*) FROM member_reviews WHERE member_id=? AND kind='Strike'", (member_id,)).fetchone()[0]
            count += int(kind == "Strike")
            db.execute("INSERT INTO member_reviews(case_id,member_id,kind,staff_id,thread_id,strike_count) VALUES (?,?,?,?,?,?)",
                       (case_id,member_id,kind,staff_id,thread_id,count))
            if message_id is not None:
                db.execute("INSERT INTO member_review_messages VALUES (?,?)",(case_id,message_id))
            return db.execute("SELECT * FROM member_reviews WHERE case_id=?", (case_id,)).fetchone()

    def preserve_metadata(self,message_id,filename,payload):
        digest=hashlib.sha256(payload).hexdigest()
        with closing(self.connect()) as db, db:
            db.execute("INSERT OR IGNORE INTO conduct_original_metadata VALUES (?,?,?,?)",
                       (message_id,filename,payload,digest))
            saved=db.execute("SELECT payload,digest FROM conduct_original_metadata WHERE message_id=? AND filename=?",
                             (message_id,filename)).fetchone()
            if not saved or bytes(saved["payload"])!=payload or saved["digest"]!=digest:
                raise ValueError("Original conduct metadata could not be preserved")
        # Check the committed copy through a new connection before removing an attachment.
        with closing(self.connect()) as db:
            saved=db.execute("SELECT payload,digest FROM conduct_original_metadata WHERE message_id=? AND filename=?",
                             (message_id,filename)).fetchone()
            if not saved or hashlib.sha256(bytes(saved["payload"])).hexdigest()!=digest:
                raise ValueError("Committed conduct metadata integrity check failed")

    def saved_metadata(self,message_id):
        with closing(self.connect()) as db:
            return db.execute("SELECT filename,payload FROM conduct_original_metadata WHERE message_id=? ORDER BY filename",(message_id,)).fetchall()

    def remember_message(self,case_id,message_id):
        with closing(self.connect()) as db, db:
            db.execute("INSERT OR IGNORE INTO member_review_messages VALUES (?,?)",(case_id,message_id))

    def pending(self):
        with closing(self.connect()) as db:
            return db.execute("SELECT * FROM member_reviews WHERE alert_id IS NULL ORDER BY case_id").fetchall()

    def notified(self, case_id, alert_id):
        with closing(self.connect()) as db, db:
            db.execute("UPDATE member_reviews SET alert_id=? WHERE case_id=?", (alert_id,case_id))


    def migration(self, source_id):
        with closing(self.connect()) as db:
            return db.execute("SELECT * FROM legacy_review_migration WHERE source_id=?", (source_id,)).fetchone()

    def migration_start(self, source_id, target_id):
        with closing(self.connect()) as db, db:
            db.execute("INSERT OR IGNORE INTO legacy_review_migration(source_id,target_id) VALUES (?,?)",
                       (source_id,target_id))

    def migration_finish(self, source_id, target_id):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE member_reviews SET thread_id=? WHERE thread_id=?", (target_id,source_id))
            db.execute("UPDATE legacy_review_migration SET completed=1 WHERE source_id=? AND target_id=?", (source_id,target_id))

    def member_thread(self,member_id):
        with closing(self.connect()) as db:
            row=db.execute("SELECT thread_id FROM member_review_threads WHERE member_id=?",(member_id,)).fetchone()
            return row[0] if row else None

    def canonical_threads(self):
        with closing(self.connect()) as db:
            return db.execute("SELECT member_id,thread_id FROM member_review_threads ORDER BY member_id").fetchall()

    def bind_member_thread(self,member_id,thread_id):
        with closing(self.connect()) as db, db:
            db.execute("INSERT OR IGNORE INTO member_review_threads(member_id,thread_id) VALUES (?,?)",(member_id,thread_id))
            row=db.execute("SELECT thread_id FROM member_review_threads WHERE member_id=?",(member_id,)).fetchone()
            if not row or row[0]!=thread_id:
                raise ValueError("Conflicting canonical member archive")

    def consolidated(self,source_id):
        with closing(self.connect()) as db:
            return db.execute("SELECT * FROM member_review_consolidated WHERE source_id=?",(source_id,)).fetchone()

    def consolidate(self,source_id,target_id,member_id):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT OR IGNORE INTO member_review_consolidated VALUES (?,?,?)",(source_id,target_id,member_id))
            row=db.execute("SELECT * FROM member_review_consolidated WHERE source_id=?",(source_id,)).fetchone()
            if row["target_id"]!=target_id or row["member_id"]!=member_id:
                raise ValueError("Conflicting archive consolidation")
            db.execute("UPDATE member_reviews SET thread_id=? WHERE thread_id=? AND member_id=?",(target_id,source_id,member_id))

    def archive_rows(self):
        with closing(self.connect()) as db:
            return db.execute("SELECT * FROM member_reviews ORDER BY case_id").fetchall()

    def archive_thread_ids(self):
        with closing(self.connect()) as db:
            return {r[0] for r in db.execute("SELECT thread_id FROM member_reviews UNION SELECT target_id FROM legacy_review_migration UNION SELECT thread_id FROM member_review_threads UNION SELECT source_id FROM member_review_consolidated")}

    def completed_migrations(self):
        with closing(self.connect()) as db:
            return db.execute("SELECT * FROM legacy_review_migration WHERE completed=1 ORDER BY source_id").fetchall()

    def legacy_status(self, key, value=None):
        with closing(self.connect()) as db, db:
            if value is not None:
                db.execute("INSERT INTO legacy_review_status(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(key,str(value)))
            row=db.execute("SELECT value FROM legacy_review_status WHERE key=?",(key,)).fetchone()
            return row[0] if row else None


def staff_allowed(interaction):
    return (interaction.guild_id == GUILD_ID
            and isinstance(interaction.user, discord.Member)
            and any(r.id in STAFF_IDS for r in interaction.user.roles))


def private_destination(guild, destination, expected_type):
    if not isinstance(destination, expected_type) or guild.me is None:
        return False
    if destination.permissions_for(guild.default_role).view_channel:
        return False
    for role in guild.roles:
        if role.id not in STAFF_IDS and not role.is_bot_managed() and destination.permissions_for(role).view_channel:
            return False
    for target, overwrite in destination.overwrites.items():
        if (isinstance(target, discord.Member) and overwrite.view_channel is True
                and not target.bot and not any(r.id in STAFF_IDS for r in target.roles)):
            return False
    perms = destination.permissions_for(guild.me)
    return perms.view_channel and perms.send_messages and perms.embed_links and perms.read_message_history


def archive_staff(member):
    return any(r.id in ARCHIVE_STAFF_IDS for r in member.roles)


def archive_permissions_safe(chat, members):
    for member in members:
        if member.bot:
            continue
        perms = chat.permissions_for(member)
        if archive_staff(member):
            if not (perms.view_channel and perms.manage_threads and perms.read_message_history):
                return False
        elif perms.view_channel and (perms.manage_threads or perms.administrator):
            return False
    return True


async def archive_destination(guild):
    chat = guild.get_channel(MOD_CHAT_ID)
    if not private_destination(guild, chat, discord.TextChannel):
        return None
    trial = guild.get_role(ROLE_IDS["trial moderator"])
    mod = guild.get_role(ROLE_IDS["moderator"])
    if trial is None or mod is None:
        return None
    bot_perms = chat.permissions_for(guild.me)
    if not (bot_perms.create_private_threads and bot_perms.manage_threads and
            bot_perms.send_messages_in_threads and bot_perms.manage_roles):
        return None
    # Restrict only this channel; preserve all other overwrite bits.
    # Never add individual members to archive threads: access follows current staff roles.
    for role, allowed in ((trial, False), (mod, True)):
        overwrite = chat.overwrites_for(role)
        if overwrite.manage_threads is not allowed:
            overwrite.manage_threads = allowed
            await chat.set_permissions(role,overwrite=overwrite,
                                       reason="Novus private disciplinary archives: moderator and above")
    chat=await guild.fetch_channel(MOD_CHAT_ID)
    # Check combined roles/member-specific overrides, not merely the Trial Moderator role.
    # Fetch a complete membership list when the cache is not complete; fail closed on error.
    members = guild.members if guild.chunked else [m async for m in guild.fetch_members(limit=None)]
    if not archive_permissions_safe(chat,members):
        log.warning("Member review archive withheld: effective mod-chat permissions are unsafe")
        return None
    return chat


async def legacy_source(guild):
    forum=guild.get_channel(MEMBER_REVIEWS_ID)
    if not isinstance(forum,discord.ForumChannel) or guild.me is None:
        return None
    bot=forum.permissions_for(guild.me)
    if not (bot.view_channel and bot.read_message_history and bot.manage_roles):
        return None
    # Restrict legacy originals to the same senior staff; retain channel and content.
    for name, allowed in (("trial moderator",False),("moderator",True)):
        role=guild.get_role(ROLE_IDS[name])
        if role is None:
            return None
        overwrite=forum.overwrites_for(role)
        if overwrite.view_channel is not allowed:
            overwrite.view_channel=allowed
            await forum.set_permissions(role,overwrite=overwrite,
                reason="Restrict legacy disciplinary records to Moderator and above")
    # Refresh overwrites from the API rather than relying on a delayed gateway update.
    forum=await guild.fetch_channel(MEMBER_REVIEWS_ID)
    members=guild.members if guild.chunked else [m async for m in guild.fetch_members(limit=None)]
    for member in members:
        if member.bot:
            continue
        perms=forum.permissions_for(member)
        if archive_staff(member):
            if not (perms.view_channel and perms.read_message_history):
                return None
        elif perms.view_channel:
            log.warning("Legacy member review migration withheld: source permissions unsafe")
            return None
    return forum


def bounded_thread_title(prefix, name, suffix=""):
    clean=" ".join(str(name).split()) or "Unidentified member"
    # Keep prefix and suffix intact within Discord's 100-character limit.
    budget=100-len((prefix+suffix).encode("utf-16-le"))//2
    clean=clean.encode("utf-16-le")[:max(0,budget)*2].decode("utf-16-le",errors="ignore").rstrip()
    return prefix+clean+suffix


def review_thread_title(kind, name, case_id):
    date=discord.utils.snowflake_time(case_id).strftime("%Y-%m-%d")
    return bounded_thread_title("",name,f" | {kind} | {date}")


def parse_report_date(value):
    value=str(value).strip().strip("*_\x60").strip()
    # Discord timestamp markup represents an absolute UTC time.
    match=re.match(r"^<t:(\d{1,12})(?::[tTdDfFR])?>",value)
    if match:
        try:
            return datetime.fromtimestamp(int(match[1]),timezone.utc).date().isoformat()
        except (ValueError,OverflowError,OSError):
            return None
    # Accept full dates only. Ambiguous numeric month/day pairs are not guessed.
    patterns=[
        (r"^\d{4}-\d{2}-\d{2}(?!\d)",("%Y-%m-%d",)),
        (r"^\d{4}/\d{1,2}/\d{1,2}(?!\d)",("%Y/%m/%d",)),
        (r"^\d{1,2}[/-]\d{1,2}[/-]\d{4}(?!\d)",()),
        (r"^\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}(?!\d)",("%d %B %Y","%d %b %Y")),
        (r"^[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4}(?!\d)",("%B %d %Y","%b %d %Y")),
    ]
    for pattern,formats in patterns:
        match=re.match(pattern,value)
        if not match:
            continue
        raw=match[0]
        if not formats:
            a,b,y=map(int,re.split(r"[/-]",raw))
            if a==b or b>12:
                month,day=a,b
            elif a>12:
                day,month=a,b
            else:
                return None
            try:
                return datetime(y,month,day).date().isoformat()
            except ValueError:
                return None
        raw=raw.replace(",","")
        for fmt in formats:
            try:
                return datetime.strptime(raw,fmt).date().isoformat()
            except ValueError:
                continue
    return None


def extract_legacy_date(record,source_id):
    # Prefer explicitly labelled incident/offence dates, then report/submission dates.
    # Never select dates from unrelated narrative or evidence links.
    candidates={0:set(),1:set(),2:set()}
    def add(label,value):
        normalized=" ".join(re.sub(r"[^a-z0-9 ]","",label.casefold()).split())
        if normalized in {"incident date","date of incident","offence date","offense date",
                          "date of offence","date of offense","date of violation","violation date",
                          "date of occurrence","date of event","when did it happen",
                          "incident date and time","date and time of incident"}:
            rank=0
        elif normalized in {"date of report","report date","date submitted","date reported",
                            "submission date","date of warning","date of strike","warning date","strike date",
                            "date issued","issued on","reported on"}:
            rank=1
        elif normalized in {"date","date and time","date time"}:
            rank=2
        else:
            return
        parsed=parse_report_date(value)
        if parsed:
            candidates[rank].add(parsed)
    def scan(text):
        lines=str(text or "").splitlines()
        for i,line in enumerate(lines):
            line=line.strip().lstrip("#> ").replace("**","").replace("__","")
            if ":" in line:
                label,value=line.split(":",1)
                add(label,value.strip() or (lines[i+1].strip() if i+1<len(lines) else ""))
            elif i+1<len(lines):
                add(line,lines[i+1].strip())
    scan(record.get("content"))
    for embed in record.get("embeds",[]):
        scan(embed.get("description"))
        for field in embed.get("fields",[]):
            add(str(field.get("name","")),field.get("value",""))
    for rank in (0,1,2):
        if len(candidates[rank])==1:
            return next(iter(candidates[rank]))
        if len(candidates[rank])>1:
            break
    return (parse_report_date(record.get("created_at",""))
            or discord.utils.snowflake_time(source_id).date().isoformat())


def legacy_display_title(original,date):
    original=" ".join(str(original).split())
    if original.endswith(" | "+date):
        return bounded_thread_title("",original)
    return bounded_thread_title("",original,f" | {date}")


def legacy_thread_name(source_id):
    return f"Member Review | Legacy {source_id}"


def legacy_record(message):
    return {
        "message_id":message.id, "author":str(message.author), "author_id":message.author.id,
        "created_at":message.created_at.isoformat(),
        "edited_at":message.edited_at.isoformat() if message.edited_at else None,
        "content":message.content,
        "embeds":[e.to_dict() for e in message.embeds],
        "attachments":[{"id":a.id,"filename":a.filename,"size":a.size,
                        "description":a.description,"content_type":a.content_type,
                        "url":a.url} for a in message.attachments],
        "reply_to":message.reference.message_id if message.reference else None,
        "stickers":[{"id":x.id,"name":x.name} for x in message.stickers],
    }


def legacy_preview(record):
    lines=[f"Original author: {record['author']} (ID {record['author_id']})",
           f"Original timestamp: {record['created_at']}","",record["content"]]
    for embed in record["embeds"]:
        if embed.get("title"):
            lines.append("**"+embed["title"]+"**")
        if embed.get("description"):
            lines.append(embed["description"])
        for field in embed.get("fields",[]):
            lines.append(f"**{field['name']}**: {field['value']}")
    return "\n".join(lines).strip()


def legacy_marker(message_id, part):
    return f"Original message ID: {message_id} | Part {part}"


async def find_legacy_target(chat, source_id):
    name=legacy_thread_name(source_id)
    matches={t.id:t for t in await chat.guild.active_threads() if t.parent_id==chat.id and t.name==name}
    async for t in chat.archived_threads(private=True,limit=None):
        if t.name==name:
            matches[t.id]=t
    if len(matches)>1:
        raise ValueError("Multiple possible legacy archive destinations")
    return next(iter(matches.values()),None)


async def verify_legacy_target(chat, thread):
    if not isinstance(thread,discord.Thread) or not thread.is_private() or thread.parent_id!=chat.id or thread.invitable:
        raise ValueError("Legacy archive target is not private and non-invitable")
    if thread.owner_id!=chat.guild.me.id:
        raise ValueError("Legacy archive target has an unexpected owner")
    for member in await thread.fetch_members():
        if member.id!=chat.guild.me.id:
            raise ValueError("Legacy archive has an unexpected individual invitation")
    return thread


def stable_record(value):
    # Signed CDN URLs expire and their query strings can change on every fetch.
    if isinstance(value,dict):
        return {k:stable_record(v) for k,v in value.items()}
    if isinstance(value,list):
        return [stable_record(v) for v in value]
    if isinstance(value,str):
        return re.sub(r"(https://(?:cdn|media)\.discord(?:app)?\.(?:com|net)/[^\s<>?]+)\?[^\s<>]+",r"\1",value)
    return value


def file_digest(data):
    return (len(data),hashlib.sha256(data).hexdigest())


async def copied_part_matches(copied,record,group,first):
    # Verify bytes, not filenames; Discord can normalize uploaded filenames.
    attachments=list(copied.attachments)
    if len(attachments)!=len(group)+int(first):
        return False
    if first:
        filename=f"original-{record['message_id']}.json"
        metadata=next((a for a in attachments if a.filename==filename),None)
        if metadata is None:
            return False
        try:
            saved=json.loads(await metadata.read())
        except (ValueError,UnicodeError):
            return False
        if stable_record(saved)!=stable_record(record):
            return False
        attachments.remove(metadata)
    expected=Counter()
    for a in group:
        expected[file_digest(await a.read())]+=1
    actual=Counter()
    for a in attachments:
        actual[file_digest(await a.read())]+=1
    return actual==expected


async def copy_legacy_message(target, message, size_limit, existing):
    record=legacy_record(message)
    data=json.dumps(record,ensure_ascii=False,indent=2).encode("utf-8")
    if len(data)>size_limit or any(a.size>size_limit for a in message.attachments):
        raise ValueError("Legacy message or evidence exceeds server attachment limit")
    preview=legacy_preview(record)
    groups=[message.attachments[i:i+9] for i in range(0,len(message.attachments),9)] or [[]]
    for i, group in enumerate(groups):
        marker=legacy_marker(message.id,i+1)
        if marker in existing and await copied_part_matches(existing[marker],record,group,i==0):
            continue
        files=[]
        try:
            if i==0:
                files.append(discord.File(io.BytesIO(data),filename=f"original-{message.id}.json"))
            for attachment in group:
                files.append(await attachment.to_file())
            content=marker+"\n"+(preview[:1650]+("\n[Full original in attached JSON]" if len(preview)>1650 else "") if i==0 else "Additional original evidence.")
            if marker in existing:
                # Replace only our own unverified migration copy, never a source message.
                sent=await existing[marker].edit(content=content,attachments=files,allowed_mentions=NONE,suppress=True)
            else:
                sent=await target.send(content=content,files=files,allowed_mentions=NONE,suppress_embeds=True)
            if not await copied_part_matches(sent,record,group,i==0):
                raise ValueError("Copied evidence bytes or source metadata did not match")
            existing[marker]=sent
        finally:
            for file in files:
                file.close()


async def migrate_legacy_thread(store,chat,source):
    row=store.migration(source.id)
    if row:
        target=await chat.guild.fetch_channel(row["target_id"])
    else:
        target=await find_legacy_target(chat,source.id)
        if target is None:
            target=await chat.create_thread(name=legacy_thread_name(source.id),
                type=discord.ChannelType.private_thread,invitable=False,
                auto_archive_duration=1440,reason="Copy historical Novus disciplinary record")
        await verify_legacy_target(chat,target)
        store.migration_start(source.id,target.id)
    await verify_legacy_target(chat,target)
    if target.archived or target.locked:
        target=await target.edit(archived=False,locked=False)
    existing={}
    async for message in target.history(limit=None):
        if message.author.id==chat.guild.me.id and message.content.startswith("Original message ID: "):
            marker=message.content.split("\n",1)[0]
            if marker in existing:
                raise ValueError("Duplicate historical message marker")
            existing[marker]=message
    if not any(m.content.startswith("NOVUS | Legacy Member Review") for m in [m async for m in target.history(limit=10,oldest_first=True)] if m.author.id==chat.guild.me.id):
        await target.send(content=f"NOVUS | Legacy Member Review\n**Original post:** {source.name}\n**Original thread ID:** {source.id}\n**Original author ID:** {source.owner_id}\nOriginal messages follow in chronological order. Historical records do not automatically add strikes.",allowed_mentions=NONE,suppress_embeds=True)
    messages=[m async for m in source.history(limit=None,oldest_first=True)]
    if not messages or messages[0].id!=source.id:
        raise ValueError("Original forum starter message missing; source retained")
    for message in messages:
        await copy_legacy_message(target,message,chat.guild.filesize_limit,existing)
    # Do not declare a source complete if it changed while it was being copied.
    latest=[m async for m in source.history(limit=None,oldest_first=True)]
    if [stable_record(legacy_record(m)) for m in latest]!=[stable_record(legacy_record(m)) for m in messages]:
        raise ValueError("Source changed during migration; will retry")
    # Keep the neutral recovery name until the durable mapping is recorded.
    await target.edit(archived=True,locked=True)
    store.migration_finish(source.id,target.id)


def conduct_alert(timestamp=None,marker=None):
    embed=discord.Embed(title="NOVUS | Conduct Record Updated",color=CHAMPAGNE,
                        description="A new disciplinary report has been recorded.",timestamp=timestamp)
    # Only a temporary recovery marker; successful alerts retain the timestamp alone.
    if marker:
        embed.set_footer(text=marker)
    return embed


def alert_marker(case_id):
    return "Ref "+hashlib.sha256(str(case_id).encode()).hexdigest()[:16]


async def sanitize_review_alerts(store,chat):
    # Use stored message IDs; never touch unrelated mod-chat posts.
    for row in store.archive_rows():
        if not row["alert_id"]:
            continue
        key=f"conduct_alert_v4:{row['alert_id']}"
        if store.legacy_status(key):
            continue
        try:
            msg=await chat.fetch_message(row["alert_id"])
        except discord.NotFound:
            store.legacy_status(key,"missing")
            continue
        if msg.author.id!=chat.guild.me.id or len(msg.embeds)!=1:
            continue
        e=msg.embeds[0]
        if e.title not in ("NOVUS | Confidential Member Review","NOVUS | Warning Recorded",
                           "NOVUS | Strike Recorded","NOVUS | Disciplinary Review Required",
                           "NOVUS | Conduct Record Updated"):
            continue
        await msg.edit(content=None,embed=conduct_alert(e.timestamp),allowed_mentions=NONE)
        store.legacy_status(key,"1")
    if not store.legacy_status("conduct_diagnostics_removed_v1"):
        prefixes=("NOVUS | Member Review Consolidation\n","NOVUS | Legacy Review Migration Verified\n")
        async for msg in chat.history(limit=500):
            if msg.author.id==chat.guild.me.id and msg.content.startswith(prefixes):
                await msg.delete()
        store.legacy_status("conduct_diagnostics_removed_v1","1")


async def safe_archive_rename(chat,thread_id,title):
    thread=await chat.guild.fetch_channel(thread_id)
    if (not isinstance(thread,discord.Thread) or not thread.is_private()
            or thread.parent_id!=chat.id or thread.invitable or thread.owner_id!=chat.guild.me.id):
        return False
    # Do not rename a thread with a non-senior participant.
    for participant in await thread.fetch_members():
        if participant.id==chat.guild.me.id:
            continue
        member=chat.guild.get_member(participant.id)
        if member is None or not archive_staff(member):
            return False
    if thread.name!=title:
        archived,locked=thread.archived,thread.locked
        if archived:
            thread=await thread.edit(archived=False,locked=False)
        try:
            thread=await thread.edit(name=title,reason="Make confidential member review identifiable to senior staff")
        finally:
            if archived:
                await thread.edit(archived=True,locked=locked)
    return True


def clean_conduct_name(name):
    name=str(name).strip()
    name=re.sub(r"\s*\|\s*(?:Conduct Record|Member Reviews)\s*$","",name,flags=re.I)
    name=re.sub(r"\s*[-–—|]\s*Status\s*:.*$","",name,flags=re.I)
    # Older title form: primary RSN - Discord username - Status: ...
    name=re.split(r"\s+[-–—]\s+",name,maxsplit=1)[0]
    return name.strip() or "Unidentified member"


def member_archive_title(name):
    return bounded_thread_title("",clean_conduct_name(name)," | Conduct Record")


def subject_values(record):
    subjects=[]
    labels={"subject","subject of the report","member","member reviewed","member name","member rsn","rsn","rsns",
            "rsns involved","rsn involved","subject rsn","subject rsns","discord id","discord user id",
            "discord username","discord usernames","subject discord id","discord idsusernames","discord id username",
            "discord ids and usernames","discord id and username","discord ids","primary rsn","subject rsns discord idsusernames"}
    def label_key(value):
        return " ".join(re.sub(r"[^a-z0-9 ]","",str(value).casefold()).split())
    def add(label,value):
        if label_key(label) in labels and str(value).strip():
            subjects.append(str(value).strip())
    def scan(content):
        lines=str(content or "").splitlines()
        for i,line in enumerate(lines):
            line=line.strip().lstrip("#>•*- ").replace("**","").replace("__","")
            if ":" in line:
                label,value=line.split(":",1)
                if not value.strip() and i+1<len(lines):
                    candidate=lines[i+1].strip().lstrip("•*- ").strip()
                    if ":" not in candidate:
                        value=candidate
                add(label,value)
    scan(record.get("content"))
    for embed in record.get("embeds",[]):
        scan(embed.get("description"))
        for field in embed.get("fields",[]):
            add(field.get("name",""),field.get("value",""))
            if label_key(field.get("name","")) in labels:
                scan(field.get("value",""))
    return subjects


def legacy_subject_id(record,original,linked_names,known_ids):
    # Match only explicitly identified subjects, not names in the incident narrative.
    explicit=set()
    for value in subject_values(record):
        for pair in re.findall(r"<@!?(\d{17,20})>|(?<!\d)(\d{17,20})(?!\d)",value):
            for token in pair:
                if not token:
                    continue
                ident=int(token)
                if ident in known_ids:
                    explicit.add(ident)
                else:
                    # An explicit, valid historical Discord ID can identify a departed member.
                    try:
                        if datetime(2015,1,1,tzinfo=timezone.utc)<=discord.utils.snowflake_time(ident)<=datetime.now(timezone.utc):
                            explicit.add(ident)
                    except (ValueError,OverflowError,OSError):
                        pass
        for part in re.split(r"[,;\n]",value):
            clean=part.strip("*_ \x60").lstrip("@").strip().casefold()
            explicit.update(linked_names.get(clean,set()))
    if len(explicit)>1:
        return None
    title_candidates=set()
    for part in original.split("|"):
        title_candidates.update(linked_names.get(part.strip().casefold(),set()))
    if len(explicit)==1:
        if title_candidates and not explicit.intersection(title_candidates):
            return None
        return next(iter(explicit))
    return next(iter(title_candidates)) if len(title_candidates)==1 else None


async def archive_identities(guild):
    members=guild.members if guild.chunked else [m async for m in guild.fetch_members(limit=None)]
    known={m.id for m in members if not m.bot}
    names={}
    def add(name,member_id):
        if name and member_id in known:
            names.setdefault(str(name).strip().casefold(),set()).add(member_id)
    for m in members:
        add(m.name,m.id)
        add(m.display_name,m.id)
    try:
        with closing(sqlite3.connect("wom_multi.db",timeout=5)) as db:
            for member_id,rsn in db.execute("SELECT discord_id,rsn FROM links WHERE guild_id=?",(guild.id,)):
                add(rsn,int(member_id))
    except sqlite3.Error:
        log.warning("Legacy review RSN lookup unavailable")
    return names,known


async def read_legacy_starter(chat,row,store=None):
    target=await chat.guild.fetch_channel(row["target_id"])
    if not isinstance(target,discord.Thread) or not target.is_private() or target.parent_id!=chat.id:
        raise ValueError("Unexpected legacy archive destination")
    original=store.legacy_status(f"legacy_original_title:{row['source_id']}") if store else None
    record=None
    async for msg in target.history(limit=None,oldest_first=True):
        if msg.author.id!=chat.guild.me.id:
            continue
        if msg.content.startswith("NOVUS | Legacy Member Review"):
            for line in msg.content.splitlines():
                if line.startswith("**Original post:** "):
                    original=line.removeprefix("**Original post:** ").strip()
                    break
        for attachment in msg.attachments:
            if attachment.filename==f"original-{row['source_id']}.json":
                record=json.loads(await attachment.read())
                if record.get("message_id")!=row["source_id"]:
                    raise ValueError("Unexpected original report identity")
                break
        if original and record is not None:
            if store:
                store.legacy_status(f"legacy_original_title:{row['source_id']}",original)
            return target,original,record
    raise ValueError("Original report metadata missing")


async def member_archive_thread(store,chat,member_id,name,preferred=None):
    current=store.member_thread(member_id)
    if current:
        thread=await chat.guild.fetch_channel(current)
    elif preferred is not None:
        thread=preferred
    else:
        # Use a deterministic recovery name until its durable mapping is recorded.
        recovery=f"Member Reviews | {member_id}"
        matches={t.id:t for t in await chat.guild.active_threads() if t.parent_id==chat.id and t.name==recovery}
        async for t in chat.archived_threads(private=True,limit=None):
            if t.name==recovery:
                matches[t.id]=t
        if len(matches)>1:
            raise ValueError("Multiple potential canonical member archives")
        thread=next(iter(matches.values()),None)
        if thread is None:
            thread=await chat.create_thread(name=recovery,type=discord.ChannelType.private_thread,
                invitable=False,auto_archive_duration=1440,reason="Confidential Novus member review history")
    if not await safe_archive_rename(chat,thread.id,thread.name):
        raise ValueError("Unsafe canonical member archive")
    store.bind_member_thread(member_id,thread.id)
    if thread.archived or thread.locked:
        thread=await thread.edit(archived=False,locked=False)
    title=member_archive_title(name)
    if thread.name!=title:
        thread=await thread.edit(name=title)
    return thread


async def merge_member_archive(store,chat,source,target,member_id):
    if source.id==target.id:
        return
    if store.consolidated(source.id):
        return
    if not await safe_archive_rename(chat,source.id,source.name):
        raise ValueError("Unsafe source archive")
    existing={}
    async for message in target.history(limit=None):
        if message.author.id==chat.guild.me.id and message.content.startswith("Original message ID: "):
            existing[message.content.split("\n",1)[0]]=message
    for message in [m async for m in source.history(limit=None,oldest_first=True)]:
        await copy_legacy_message(target,message,chat.guild.filesize_limit,existing)
    store.consolidate(source.id,target.id,member_id)
    # Retain the verified previous thread as a locked backup; never delete records automatically.
    backup_title=bounded_thread_title("Merged backup | ",source.name)
    if await safe_archive_rename(chat,source.id,backup_title):
        source=await chat.guild.fetch_channel(source.id)
        if not source.archived:
            await source.edit(archived=True,locked=True)


async def rename_conduct_records(store,chat):
    for row in store.canonical_threads():
        key=f"conduct_title_v2:{row['thread_id']}"
        if store.legacy_status(key):
            continue
        thread=await chat.guild.fetch_channel(row["thread_id"])
        if not isinstance(thread,discord.Thread) or not thread.is_private() or thread.parent_id!=chat.id:
            continue
        if thread.name.endswith(" | Member Reviews"):
            name=thread.name.removesuffix(" | Member Reviews")
        elif thread.name.endswith(" | Conduct Record"):
            name=thread.name.removesuffix(" | Conduct Record")
        else:
            member=chat.guild.get_member(row["member_id"])
            if member is None:
                try:
                    member=await chat.guild.fetch_member(row["member_id"])
                except discord.NotFound:
                    member=None
            rsn=primary_rsn(member) if member else "Unlinked / verify manually"
            name=rsn if rsn!="Unlinked / verify manually" else (member.display_name if member else f"Member {row['member_id']}")
        member=chat.guild.get_member(row["member_id"])
        if member:
            linked=primary_rsn(member)
            if linked!="Unlinked / verify manually":
                name=linked
        if await safe_archive_rename(chat,thread.id,member_archive_title(name)):
            store.legacy_status(key,"1")


async def archive_blank_template(store,chat,source,original,record):
    if original.strip().casefold()!="template":
        return False
    # Only the known empty original form qualifies. Preserve anything with evidence or replies.
    content=str(record.get("content","")).casefold()
    if (record.get("attachments") or record.get("embeds") or subject_values(record)
            or "please post the reason" not in content or "subject of the report" not in content):
        return False
    copies=[m async for m in source.history(limit=5)]
    if len(copies)!=2 or any(m.author.id!=chat.guild.me.id for m in copies):
        return False
    if not await safe_archive_rename(chat,source.id,"Report Template | Archived"):
        return False
    current=await chat.guild.fetch_channel(source.id)
    if not current.archived or not current.locked:
        await current.edit(archived=True,locked=True)
    store.legacy_status(f"blank_template:{source.id}","1")
    log.info("Verified blank conduct form isolated as archived template; no channel deleted")
    return True


def historical_body(record):
    parts=[]
    if record.get("content"):
        parts.append(str(record["content"]).strip())
    for embed in record.get("embeds",[]):
        if embed.get("title"):
            parts.append("**"+str(embed["title"])+"**")
        if embed.get("description"):
            parts.append(str(embed["description"]))
        for field in embed.get("fields",[]):
            parts.append(f"**{field['name']}**\n{field['value']}")
    return "\n\n".join(p for p in parts if p)


def historical_card(record,is_report,evidence_count=0):
    kind="Historical Report" if is_report else "Historical Note"
    body=historical_body(record)
    if not body:
        body="Supporting material."
    suffix=f"\n\n**Supporting Evidence**\n{evidence_label(evidence_count)}" if evidence_count else ""
    if len(body)+len(suffix)>4000:
        body=body[:3800].rstrip()+"\n\n*Full original text is preserved in the attached record.*"
    try:
        timestamp=datetime.fromisoformat(record["created_at"])
    except (KeyError,ValueError,TypeError):
        timestamp=None
    embed=discord.Embed(title=f"NOVUS | {kind}",description=body+suffix,color=CHAMPAGNE,timestamp=timestamp)
    embed.set_footer(text=("Submitted by " if is_report else "Original author: ")+str(record.get("author","Unknown"))[:180])
    return embed


async def clean_archive_messages(store,chat):
    # Only after migration and consolidation are complete; preserve all original evidence/JSON.
    if not store.legacy_status("member_consolidation_v2"):
        return
    legacy_targets={r["target_id"]:r["source_id"] for r in store.completed_migrations()}
    ledger={r["case_id"]:r for r in store.archive_rows()}
    for thread_id in sorted(store.archive_thread_ids()):
        key=f"conduct_format_v1:{thread_id}"
        if store.legacy_status(key):
            continue
        try:
            thread=await chat.guild.fetch_channel(thread_id)
        except discord.NotFound:
            continue
        if not isinstance(thread,discord.Thread) or not thread.is_private() or thread.parent_id!=chat.id:
            continue
        if store.legacy_status(f"blank_template:{thread_id}"):
            continue
        if not await safe_archive_rename(chat,thread.id,thread.name):
            continue
        messages=[m async for m in thread.history(limit=None,oldest_first=True)]
        # Editing archived messages requires reopening, then restoring their state.
        changes=[]
        for msg in messages:
            if msg.author.id!=chat.guild.me.id:
                continue
            if msg.content.startswith("NOVUS | Legacy Member Review"):
                original=next((x.removeprefix("**Original post:** ").strip() for x in msg.content.splitlines()
                               if x.startswith("**Original post:** ")),None)
                if original:
                    if thread_id in legacy_targets:
                        store.legacy_status(f"legacy_original_title:{legacy_targets[thread_id]}",original)
                    embed=discord.Embed(title="NOVUS | Historical Report",description=plain(original),color=CHAMPAGNE)
                    changes.append((msg,embed))
                continue
            if msg.content.startswith("Original message ID: "):
                # The original JSON attachment is the source of truth, not the truncated preview.
                match=re.match(r"Original message ID: (\d+) \| Part (\d+)",msg.content)
                if not match:
                    continue
                original_id,part=map(int,match.groups())
                record=None
                if part==1:
                    attachment=next((x for x in msg.attachments if x.filename==f"original-{original_id}.json"),None)
                    if attachment is None:
                        continue
                    record=json.loads(await attachment.read())
                    if record.get("message_id")!=original_id:
                        raise ValueError("Historical message identity mismatch")
                    # A merged copy can contain the earlier migration JSON; use the original author/text.
                    nested=re.match(r"Original message ID: (\d+) \| Part 1",str(record.get("content","")))
                    if nested:
                        inner=next((x for x in msg.attachments if x.filename==f"original-{nested[1]}.json"),None)
                        if inner:
                            candidate=json.loads(await inner.read())
                            if candidate.get("message_id")==int(nested[1]):
                                record=candidate
                    if str(record.get("content","")).startswith("NOVUS | Legacy Member Review"):
                        # Historical archive header; the original report is separately preserved.
                        original=next((x.removeprefix("**Original post:** ").strip() for x in record["content"].splitlines()
                                       if x.startswith("**Original post:** ")),None)
                        if original:
                            changes.append((msg,discord.Embed(title="NOVUS | Historical Report",description=plain(original),color=CHAMPAGNE)))
                        continue
                    evidence_count=sum(1 for x in msg.attachments if not re.fullmatch(r"original-\d+\.json",x.filename))
                    is_report=record["message_id"] in legacy_targets.values()
                    changes.append((msg,historical_card(record,is_report,evidence_count)))
                else:
                    changes.append((msg,discord.Embed(title="NOVUS | Supporting Evidence",
                        description=evidence_label(len(msg.attachments)),color=CHAMPAGNE)))
                continue
            for e in msg.embeds:
                footer=e.footer.text or ""
                match=re.search(r"Case (\d+)$",footer)
                if not match:
                    continue
                row=ledger.get(int(match[1]))
                if not row or e.title not in (f"NOVUS | {row['kind']}",f"NOVUS | {row['kind']} | {discord.utils.snowflake_time(row['case_id']).date().isoformat()}"):
                    continue
                fields=[(f.name,f.value) for f in e.fields]
                if e.description and e.description.startswith("**Incident description**\n"):
                    fields.append(("Incident description",e.description.split("\n",1)[1]))
                member=chat.guild.get_member(row["staff_id"])
                author=member.display_name if member else re.sub(r" \(\d+\) • Case \d+$","",footer.removeprefix("Submitted by "))
                new=formatted_case(row["kind"],f"<@{row['member_id']}>",author,fields,row["strike_count"],e.timestamp,len(msg.attachments))
                store.remember_message(row["case_id"],msg.id)
                changes.append((msg,new))
        if changes:
            archived,locked=thread.archived,thread.locked
            if archived:
                thread=await thread.edit(archived=False,locked=False)
            try:
                for msg,embed in changes:
                    await msg.edit(content=None,embed=embed,allowed_mentions=NONE)
            finally:
                if archived:
                    await thread.edit(archived=True,locked=locked)
        store.legacy_status(key,"1")
    log.info("Conduct record visual formatting pass complete")


def historical_sections(record):
    # Preserve report wording; normalize only the old template's field labels.
    labels={
        "subject of the report":"Subject","subject":"Subject","reason for report":"Reason",
        "reason for the report":"Reason","reason":"Reason","reason for strike":"Reason",
        "reason for warning":"Reason","detailed description":"Incident Description",
        "incident description":"Incident Description","description":"Incident Description",
        "evidence submission":"Supporting Evidence","supporting evidence":"Supporting Evidence",
        "evidence":"Supporting Evidence","action taken":"Action Taken","action already taken":"Action Taken",
        "other members involved":"Other Members Involved","other accounts involved":"Other Members Involved",
        "date":"Date","report date":"Date","incident date":"Date","date of incident":"Date",
    }
    sections={}
    order=[]
    current="Additional Details"
    def append(key,value):
        if key not in sections:
            order.append(key)
            sections[key]=[]
        sections[key].append(value)
    def scan(text):
        nonlocal current
        for line in str(text or "").splitlines():
            normalized=line.strip().lstrip("# ").replace("**","").replace("__","")
            label,sep,value=normalized.partition(":")
            match=labels.get(label.strip().casefold())
            if match and (sep or normalized.casefold() in labels):
                current=match
                if sep and value.strip():
                    append(current,value.strip())
                continue
            append(current,line)
    scan(record.get("content",""))
    for embed in record.get("embeds",[]):
        if embed.get("title"):
            append("Additional Details",str(embed["title"]))
        current="Additional Details"
        scan(embed.get("description",""))
        for field in embed.get("fields",[]):
            name=labels.get(str(field.get("name","")).strip(": ").casefold(),str(field.get("name","Additional Details")))
            append(name,str(field.get("value","")))
    return {key:"\n".join(sections[key]).strip() for key in order if "\n".join(sections[key]).strip()}


def historical_report_embed(record,original,subject,evidence_count):
    sections=historical_sections(record)
    action=sections.get("Action Taken","")
    status=re.search(r"(?:^|[-|]\s*)Status\s*:\s*(.+?)(?:\s*\|\s*\d{4}-\d{2}-\d{2})?$",original,re.I)
    status=status.group(1).strip() if status else ""
    # Classify only explicit report action/status. Never add these to the live ledger.
    combined=f"{action}\n{status}"
    kind="Historical Report"
    if re.search(r"\bstrike(?:s)?\b",combined,re.I):
        kind="Strike"
    elif re.search(r"\bwarn(?:ing|ed)?\b",combined,re.I):
        kind="Warning"
    blocks=[subject] if subject else []
    for name in ("Reason","Incident Description","Other Members Involved","Action Taken","Supporting Evidence"):
        value=sections.pop(name,"")
        if name=="Supporting Evidence" and evidence_count:
            value=(value+"\n" if value else "")+evidence_label(evidence_count)
        if value and not (name=="Other Members Involved" and value.casefold() in ("none","n/a","none supplied")):
            blocks.append(f"**{name}**\n{value}")
    if status and status.casefold()!=action.strip().casefold():
        blocks.append(f"**Historical Status**\n{status}")
    sections.pop("Subject",None)
    for name,value in sections.items():
        if value:
            blocks.append(f"**{name}**\n{value}")
    body="\n\n".join(blocks) or "Original report preserved."
    if len(body)>4000:
        body=body[:3800].rstrip()+"\n\n*Full original report retained in the secure archive.*"
    try:
        timestamp=datetime.fromisoformat(record["created_at"])
    except (KeyError,ValueError,TypeError):
        timestamp=None
    embed=discord.Embed(title=f"NOVUS | {kind}",description=body,color=CHAMPAGNE,timestamp=timestamp)
    embed.set_footer(text=f"Submitted by {str(record.get('author','Unknown'))[:180]} • Historical")
    return embed


def blank_form_only(original,record):
    content=str(record.get("content","")).casefold()
    return (original.strip().casefold()=="template" and not record.get("attachments")
            and not record.get("embeds") and not subject_values(record)
            and "please post the reason" in content and "subject of the report" in content
            and "please explain" in content)


async def final_conduct_cleanup(store,chat):
    if not store.legacy_status("member_consolidation_v2"):
        return
    legacy_targets={r["target_id"]:r["source_id"] for r in store.completed_migrations()}
    canonical={r["thread_id"]:r["member_id"] for r in store.canonical_threads()}
    for thread_id in sorted(store.archive_thread_ids()):
        key=f"conduct_final_visual_v2:{thread_id}"
        if store.legacy_status(key):
            continue
        try:
            thread=await chat.guild.fetch_channel(thread_id)
        except discord.NotFound:
            store.legacy_status(key,"missing")
            continue
        if not isinstance(thread,discord.Thread) or not thread.is_private() or thread.parent_id!=chat.id:
            continue
        if not await safe_archive_rename(chat,thread.id,thread.name):
            continue
        messages=[m async for m in thread.history(limit=None,oldest_first=True)]
        original_id=legacy_targets.get(thread_id)
        original=store.legacy_status(f"legacy_original_title:{original_id}") if original_id else None
        originals={}
        for msg in messages:
            if msg.author.id!=chat.guild.me.id:
                continue
            for attachment in msg.attachments:
                if not re.fullmatch(r"original-\d+\.json",attachment.filename):
                    continue
                payload=await attachment.read()
                record=json.loads(payload)
                if str(record.get("message_id"))!=attachment.filename[9:-5]:
                    raise ValueError("Unexpected conduct metadata attachment")
                store.preserve_metadata(msg.id,attachment.filename,payload)
            for saved in store.saved_metadata(msg.id):
                record=json.loads(bytes(saved["payload"]))
                originals.setdefault(msg.id,[]).append(record)
        report_record=None
        if original_id:
            report_record=next((r for records in originals.values() for r in records if r.get("message_id")==original_id),None)
        if original and report_record and blank_form_only(original,report_record):
            # Only delete the copied empty template, and only if the old source still exists,
            # contains exactly the form, and the copy contains no human replies or real evidence.
            try:
                original_thread=await chat.guild.fetch_channel(original_id)
            except discord.NotFound:
                original_thread=None
            if isinstance(original_thread,discord.Thread) and original_thread.parent_id==MEMBER_REVIEWS_ID:
                source_messages=[m async for m in original_thread.history(limit=3)]
                meaningful=[m for m in messages if m.type!=discord.MessageType.channel_name_change]
                safe_copy=(len(meaningful)==2 and all(m.author.id==chat.guild.me.id for m in meaningful)
                           and all(not [a for a in m.attachments if not re.fullmatch(r"original-\d+\.json",a.filename)] for m in meaningful))
                if (len(source_messages)==1 and source_messages[0].id==original_id
                        and blank_form_only(original,legacy_record(source_messages[0])) and safe_copy):
                    await thread.delete(reason="Remove verified empty duplicate report template; original retained")
                    store.legacy_status(key,"blank template copy removed")
                    log.info("Verified empty duplicate conduct template removed")
                    continue
            # If the strict proof is incomplete, keep the original copied form locked.
            if await safe_archive_rename(chat,thread.id,"Report Template | Archived"):
                thread=await chat.guild.fetch_channel(thread.id)
                if not thread.archived or not thread.locked:
                    await thread.edit(archived=True,locked=True)
            continue
        if original and thread_id not in canonical and not store.consolidated(thread_id):
            # Unresolved identities remain separate. Clean the title, do not bind by guess.
            if not await safe_archive_rename(chat,thread.id,member_archive_title(original)):
                continue
            thread=await chat.guild.fetch_channel(thread.id)
        archived,locked=thread.archived,thread.locked
        if archived:
            thread=await thread.edit(archived=False,locked=False)
        rendered_report=False
        redundant=[]
        try:
            for msg in messages:
                if msg.author.id!=chat.guild.me.id:
                    continue
                if msg.type==discord.MessageType.channel_name_change:
                    try:
                        await msg.delete()
                    except discord.HTTPException:
                        log.info("Discord did not permit removal of a conduct thread rename notice")
                    continue
                records=originals.get(msg.id,[])
                keep=[a for a in msg.attachments if not re.fullmatch(r"original-\d+\.json",a.filename)]
                record=next((r for r in records if r.get("message_id") in legacy_targets.values()),None)
                if record is not None:
                    source_id=record["message_id"]
                    source_title=store.legacy_status(f"legacy_original_title:{source_id}") or original or ""
                    subject=f"<@{canonical[thread_id]}>" if thread_id in canonical else clean_conduct_name(source_title)
                    embed=historical_report_embed(record,source_title,subject,len(keep))
                    await msg.edit(content=None,embed=embed,attachments=keep,allowed_mentions=NONE)
                    rendered_report=True
                    continue
                if records:
                    # Keep notes, original full metadata and every evidence file.
                    candidate=records[-1]
                    if str(candidate.get("content","")).startswith("NOVUS | Legacy Member Review"):
                        if not keep:
                            redundant.append(msg)
                            continue
                    else:
                        for r in records:
                            if not str(r.get("content","")).startswith("Original message ID: "):
                                candidate=r
                                break
                        await msg.edit(content=None,embed=historical_card(candidate,False,len(keep)),attachments=keep,allowed_mentions=NONE)
                    continue
                if (len(msg.embeds)==1 and msg.embeds[0].title=="NOVUS | Historical Report"
                        and not msg.content and not msg.attachments
                        and msg.embeds[0].description==plain(original or "")):
                    redundant.append(msg)
            if rendered_report:
                for msg in redundant:
                    # Header-only duplicate, never an actual report or evidence message.
                    await msg.delete()
        finally:
            if archived:
                await thread.edit(archived=True,locked=locked)
        store.legacy_status(key,"1")
    log.info("Conduct record final visual cleanup pass complete")


async def refresh_archive_titles(store,chat):
    await sanitize_review_alerts(store,chat)
    await rename_conduct_records(store,chat)
    if not store.legacy_status("verified_complete"):
        return
    if store.legacy_status("member_consolidation_v2"):
        return
    names,known=await archive_identities(chat.guild)
    mapped={}
    for row in store.archive_rows():
        mapped.setdefault(row["thread_id"],set()).add(row["member_id"])
    grouped={}
    unresolved=0
    historical_names={}
    for row in store.completed_migrations():
        if store.consolidated(row["target_id"]):
            continue
        source,original,record=await read_legacy_starter(chat,row,store)
        if await archive_blank_template(store,chat,source,original,record):
            continue
        members=mapped.get(source.id,set())
        member_id=next(iter(members)) if len(members)==1 else legacy_subject_id(record,original,names,known)
        if member_id is None:
            unresolved+=1
            date=extract_legacy_date(record,row["source_id"])
            await safe_archive_rename(chat,source.id,legacy_display_title(original,date))
            continue
        historical_names.setdefault(member_id,original.split("|")[0].strip())
        grouped.setdefault(member_id,{})[source.id]=source
    for row in store.archive_rows():
        if store.consolidated(row["thread_id"]):
            continue
        try:
            source=await chat.guild.fetch_channel(row["thread_id"])
        except discord.NotFound:
            continue
        if isinstance(source,discord.Thread) and source.is_private() and source.parent_id==chat.id:
            grouped.setdefault(row["member_id"],{})[source.id]=source
    for member_id,sources in grouped.items():
        member=chat.guild.get_member(member_id)
        if member is None:
            try:
                member=await chat.guild.fetch_member(member_id)
            except discord.NotFound:
                member=None
        rsn=primary_rsn(member) if member else "Unlinked / verify manually"
        name=rsn if rsn!="Unlinked / verify manually" else (member.display_name if member else historical_names.get(member_id,f"Member {member_id}"))
        target=await member_archive_thread(store,chat,member_id,name,preferred=min(sources.values(),key=lambda x:x.id))
        for source in sorted(sources.values(),key=lambda x:x.id):
            await merge_member_archive(store,chat,source,target,member_id)
    store.legacy_status("member_consolidation_v2",f"{len(grouped)}:{unresolved}")
    log.info("Member review consolidation complete: %s members, %s unresolved",len(grouped),unresolved)


async def migrate_legacy_reviews(store,chat):
    if store.legacy_status("verified_complete"):
        return
    forum=await legacy_source(chat.guild)
    if forum is None:
        return
    sources={t.id:t for t in await chat.guild.active_threads() if t.parent_id==forum.id}
    async for t in forum.archived_threads(limit=None):
        sources[t.id]=t
    for source in sorted(sources.values(),key=lambda t:t.id):
        await migrate_legacy_thread(store,chat,source)
    # Repeat enumeration before reporting completion, including archived posts.
    latest={t.id for t in await chat.guild.active_threads() if t.parent_id==forum.id}
    async for t in forum.archived_threads(limit=None):
        latest.add(t.id)
    if latest!=set(sources):
        raise ValueError("Forum changed during migration; will retry")
    store.legacy_status("verified_complete",len(sources))
    log.info("Legacy member review migration verified: %s posts",len(sources))


def primary_rsn(member):
    try:
        with closing(sqlite3.connect("wom_multi.db", timeout=5)) as db:
            row = db.execute("SELECT rsn FROM links WHERE guild_id=? AND discord_id=?", (member.guild.id,member.id)).fetchone()
        if row and row[0]:
            return str(row[0])
    except sqlite3.Error:
        log.warning("Member review primary RSN unavailable for %s", member.id)
    return "Unlinked / verify manually"


def plain(value):
    return discord.utils.escape_markdown(discord.utils.escape_mentions(str(value).strip()))


def disciplinary(kind, count):
    return kind == "Strike" and count >= THRESHOLD


def evidence_label(count):
    return f"{count} attachment" + ("s" if count!=1 else "")


def formatted_case(kind,subject,staff,fields,count,timestamp,evidence_count=0):
    sections={k:v for k,v in fields}
    headline=f"{subject}\n**{'Strike' if kind=='Strike' else 'Recorded strikes'} {count}/{THRESHOLD}**"
    blocks=[headline]
    for title,keys in (
        ("Reason",(f"Reason for {kind.lower()}","Reason")),
        ("Incident Description",("Incident description","Incident Description")),
        ("Other Members Involved",("Other members involved","Other Members Involved")),
        ("Action Taken",("Action taken","Action Taken")),
    ):
        value=next((str(sections[k]).strip() for k in keys if k in sections),"")
        if value and not (title=="Other Members Involved" and value.casefold() in ("none","none supplied","n/a")):
            blocks.append(f"**{title}**\n{value}")
    if evidence_count:
        blocks.append(f"**Supporting Evidence**\n{evidence_label(evidence_count)}")
    if disciplinary(kind,count):
        blocks.append(f"**Disciplinary Review Recommended**\n{RECOMMENDATION}")
    embed=discord.Embed(title=f"NOVUS | {kind}",description="\n\n".join(blocks),
                        color=DIARY_RED if disciplinary(kind,count) else CHAMPAGNE,timestamp=timestamp)
    embed.set_footer(text=f"Submitted by {staff}")
    return embed


def case_embed(guild,member,staff,kind,fields,case_id,count,evidence_count=0):
    return formatted_case(kind,member.mention,staff.display_name,fields,count,
                          discord.utils.snowflake_time(case_id),evidence_count)


def modal_title(kind, rsn, display_name):
    # Discord modal titles are limited to 45 characters (including surrogate pairs).
    name = display_name if rsn == "Unlinked / verify manually" else rsn
    text = f"NOVUS | {kind} • {' '.join(name.split())}"
    return text.encode("utf-16-le")[:90].decode("utf-16-le", errors="ignore")


class ReviewModal(discord.ui.Modal):
    def __init__(self,cog,member,kind):
        super().__init__(title=modal_title(kind,primary_rsn(member),member.display_name),timeout=600)
        self.cog,self.member,self.kind = cog,member,kind
        self.reason = discord.ui.TextInput(max_length=300,placeholder="Rule or conduct issue")
        self.detail = discord.ui.TextInput(style=discord.TextStyle.paragraph,max_length=1800,
                                          placeholder="What happened? Include relevant rules and message links.")
        self.related = discord.ui.TextInput(required=False,max_length=350,placeholder="Other RSNs or Discord users")
        self.evidence = discord.ui.FileUpload(required=False,min_values=0,max_values=5)
        self.action = discord.ui.TextInput(style=discord.TextStyle.paragraph,max_length=500,
                                          placeholder="What was done, and by whom? Enter None if pending.")
        self.add_item(discord.ui.Label(text=f"Reason for {kind.lower()}",component=self.reason))
        self.add_item(discord.ui.Label(text="Incident description",component=self.detail))
        self.add_item(discord.ui.Label(text="Other members involved",component=self.related))
        self.add_item(discord.ui.Label(text="Supporting evidence",component=self.evidence))
        self.add_item(discord.ui.Label(text="Action taken",component=self.action))

    async def on_submit(self,interaction):
        # All outgoing messages disable mentions. Evidence is reuploaded only to the private case.
        fields = [(f"Reason for {self.kind.lower()}",self.reason.value.strip()),
                  ("Incident description",self.detail.value.strip()),
                  ("Other members involved",self.related.value.strip()),
                  ("Action taken",self.action.value.strip())]
        await self.cog.submit(interaction,self.member,self.kind,fields,tuple(self.evidence.values or ()))


async def evidence_files(attachments, size_limit):
    if len(attachments)>5 or any(a.size>size_limit for a in attachments):
        raise ValueError("Evidence exceeds the server's attachment limit.")
    files=[]
    try:
        for attachment in attachments:
            files.append(await attachment.to_file())
        return files
    except BaseException:
        for file in files:
            file.close()
        raise


class MemberReviews(commands.Cog):
    def __init__(self,bot):
        self.bot = bot
        self.store = ReviewStore(DATA_DIR / "member_reviews.sqlite3")
        self.lock = asyncio.Lock()

    async def cog_load(self):
        self.retry_alerts.start()

    async def cog_unload(self):
        self.retry_alerts.cancel()

    @app_commands.command(name="warn",description="Record a member warning in a private moderator archive.")
    @app_commands.guild_only()
    @app_commands.describe(member="Member being warned")
    async def warn(self,interaction:discord.Interaction,member:discord.Member):
        await self.open_modal(interaction,member,"Warning")

    @app_commands.command(name="strike",description="Record a member strike in a private moderator archive.")
    @app_commands.guild_only()
    @app_commands.describe(member="Member receiving the strike")
    async def strike(self,interaction:discord.Interaction,member:discord.Member):
        await self.open_modal(interaction,member,"Strike")

    async def open_modal(self,interaction,member,kind):
        if not staff_allowed(interaction):
            await interaction.response.send_message("Novus staff only.",ephemeral=True)
            return
        if member.bot or member.id == interaction.user.id:
            await interaction.response.send_message("Choose a different non-bot member.",ephemeral=True)
            return
        await interaction.response.send_modal(ReviewModal(self,member,kind))

    async def submit(self,interaction,member,kind,fields,attachments=()):
        if not staff_allowed(interaction):
            await interaction.response.send_message("Novus staff only.",ephemeral=True)
            return
        if any(not v for k,v in fields if k in (f"Reason for {kind.lower()}","Incident description","Action taken")):
            await interaction.response.send_message("Reason, description and action taken must not be blank.",ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True,thinking=True)
        async with self.lock:
            try:
                chat=await archive_destination(interaction.guild)
            except discord.HTTPException:
                log.exception("Member review archive permissions could not be verified")
                chat=None
            if not chat:
                await interaction.followup.send("Private moderator archive unavailable or permissions unsafe. Nothing recorded; contact Council.",ephemeral=True)
                return
            existing=self.store.get(interaction.id)
            if existing:
                await interaction.followup.send("This case was already recorded.",ephemeral=True)
                return
            count=self.store.strikes(member.id)+int(kind=="Strike")
            embed=case_embed(interaction.guild,member,interaction.user,kind,fields,interaction.id,count,len(attachments))
            rsn=primary_rsn(member)
            name=member.display_name if rsn=="Unlinked / verify manually" else rsn
            files=[]
            thread=None
            try:
                if attachments:
                    if not chat.permissions_for(interaction.guild.me).attach_files:
                        await interaction.followup.send("Cannot attach evidence to the private archive. Nothing recorded.",ephemeral=True)
                        return
                    files=await evidence_files(attachments,interaction.guild.filesize_limit)
                thread=await member_archive_thread(self.store,chat,member.id,name)
                # No role/user mentions or invites: only current Manage Threads holders can see the case.
                kwargs={"files":files} if files else {}
                sent=await thread.send(embed=embed,allowed_mentions=NONE,**kwargs)
            except (ValueError, OSError, asyncio.TimeoutError, discord.HTTPException, sqlite3.Error):
                log.exception("Member review private archive delivery failed")
                await interaction.followup.send("Unable to complete the private case. No strike was added to the ledger; contact Council before retrying.",ephemeral=True)
                return
            finally:
                for file in files:
                    file.close()
            try:
                row=self.store.record(interaction.id,member.id,kind,interaction.user.id,thread.id,sent.id)
            except sqlite3.Error:
                log.exception("Member review case %s needs ledger reconciliation",thread.id)
                await interaction.followup.send("Private case created, but ledger write failed. Contact Council before resubmitting.",ephemeral=True)
                return
            delivered=await self.notify(chat,row)
            status="Mod-chat notified." if delivered else "Mod-chat notification pending; automatic retry enabled."
            link=f" {thread.jump_url}" if archive_staff(interaction.user) else ""
            await interaction.followup.send(f"{kind} recorded in the private moderator archive.{link} {status}",ephemeral=True,allowed_mentions=NONE)

    async def notify(self,chat,row):
        marker=alert_marker(row["case_id"])
        try:
            async for msg in chat.history(limit=100):
                if msg.author.id!=self.bot.user.id:
                    continue
                if any((e.footer.text or "")==f"Case {row['case_id']}" or
                       (e.footer.text or "")==marker or
                       (e.footer.text or "").endswith(" • "+marker) for e in msg.embeds):
                    self.store.notified(row["case_id"],msg.id)
                    await msg.edit(embed=conduct_alert(msg.created_at),allowed_mentions=NONE)
                    self.store.legacy_status(f"conduct_alert_v4:{msg.id}","1")
                    return True
            # Temporary opaque recovery marker is removed immediately after durable recording.
            msg=await chat.send(embed=conduct_alert(discord.utils.utcnow(),marker),allowed_mentions=NONE,
                                nonce=str(row["case_id"]))
            self.store.notified(row["case_id"],msg.id)
            try:
                await msg.edit(embed=conduct_alert(msg.created_at),allowed_mentions=NONE)
                self.store.legacy_status(f"conduct_alert_v4:{msg.id}","1")
            except discord.HTTPException:
                log.warning("Conduct notification cosmetic cleanup pending")
            return True
        except (discord.HTTPException,sqlite3.Error):
            log.exception("Member review alert pending for case %s",row["case_id"])
            return False

    async def remove_archive_access(self,guild,member_id):
        for thread_id in self.store.archive_thread_ids():
            try:
                thread=await guild.fetch_channel(thread_id)
                if (not isinstance(thread,discord.Thread) or not thread.is_private()
                        or thread.parent_id!=MOD_CHAT_ID or thread.owner_id!=guild.me.id):
                    continue
                if not any(m.id==member_id for m in await thread.fetch_members()):
                    continue
                was_archived,was_locked=thread.archived,thread.locked
                if was_archived:
                    thread=await thread.edit(archived=False,locked=False)
                try:
                    await thread.remove_user(discord.Object(id=member_id))
                finally:
                    if was_archived:
                        await thread.edit(archived=True,locked=was_locked)
            except discord.NotFound:
                continue
            except discord.HTTPException:
                log.exception("Unable to revoke individual member review archive access")

    @commands.Cog.listener()
    async def on_member_update(self,before,after):
        if after.guild.id!=GUILD_ID or not archive_staff(before) or archive_staff(after):
            return
        async with self.lock:
            await self.remove_archive_access(after.guild,after.id)

    @commands.Cog.listener()
    async def on_thread_member_join(self,thread_member):
        thread=thread_member.thread
        if thread.guild.id!=GUILD_ID or thread.id not in self.store.archive_thread_ids():
            return
        if thread_member.id==thread.guild.me.id:
            return
        member=thread.guild.get_member(thread_member.id)
        if member is None:
            try:
                member=await thread.guild.fetch_member(thread_member.id)
            except discord.NotFound:
                return
        if not archive_staff(member):
            async with self.lock:
                await self.remove_archive_access(thread.guild,thread_member.id)

    @tasks.loop(minutes=2)
    async def retry_alerts(self):
        guild=self.bot.get_guild(GUILD_ID)
        if guild is None:
            return
        async with self.lock:
            try:
                chat=await archive_destination(guild)
                if not chat:
                    return
                for row in self.store.pending():
                    await self.notify(chat,row)
                try:
                    await sanitize_review_alerts(self.store,chat)
                    await migrate_legacy_reviews(self.store,chat)
                    await refresh_archive_titles(self.store,chat)
                    await clean_archive_messages(self.store,chat)
                    await final_conduct_cleanup(self.store,chat)
                except (ValueError,OSError,asyncio.TimeoutError,discord.HTTPException,sqlite3.Error):
                    log.exception("Historical member review migration incomplete; originals retained")
            except (sqlite3.Error,discord.HTTPException):
                log.exception("Member review archive permission check or alert retry failed")

    @retry_alerts.before_loop
    async def before_retry(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(MemberReviews(bot))
