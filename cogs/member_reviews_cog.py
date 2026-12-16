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

    def record(self, case_id, member_id, kind, staff_id, thread_id):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("SELECT * FROM member_reviews WHERE case_id=?", (case_id,)).fetchone()
            if prior:
                return prior
            count = db.execute("SELECT COUNT(*) FROM member_reviews WHERE member_id=? AND kind='Strike'", (member_id,)).fetchone()[0]
            count += int(kind == "Strike")
            db.execute("INSERT INTO member_reviews(case_id,member_id,kind,staff_id,thread_id,strike_count) VALUES (?,?,?,?,?,?)",
                       (case_id,member_id,kind,staff_id,thread_id,count))
            return db.execute("SELECT * FROM member_reviews WHERE case_id=?", (case_id,)).fetchone()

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


async def sanitize_review_alerts(store,chat):
    if store.legacy_status("anonymous_alerts_v2"):
        return
    ids={row["case_id"] for row in store.archive_rows()}
    if ids:
        # Include earlier alerts for these cases, even if an alert was not recorded in the ledger.
        async for msg in chat.history(limit=None,after=discord.Object(id=min(ids))):
            if msg.author.id!=chat.guild.me.id or len(msg.embeds)!=1:
                continue
            e=msg.embeds[0]
            footer=e.footer.text or ""
            if not footer.startswith("Case ") or not footer[5:].isdigit() or int(footer[5:]) not in ids:
                continue
            if e.title not in ("NOVUS | Confidential Member Review","NOVUS | Warning Recorded",
                               "NOVUS | Strike Recorded","NOVUS | Disciplinary Review Required"):
                continue
            safe=discord.Embed(title="NOVUS | Confidential Member Review",color=CHAMPAGNE,timestamp=e.timestamp)
            safe.set_author(name="Member Reviews",icon_url=novus_icon_url(chat.guild))
            safe.description="A confidential member review has been recorded. Moderator and above may access the private archive."
            safe.set_footer(text=footer)
            await msg.edit(content=None,embed=safe,allowed_mentions=NONE)
    store.legacy_status("anonymous_alerts_v2","1")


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


def member_archive_title(name):
    return bounded_thread_title("",name," | Conduct Record")


def legacy_subject_id(record,original,linked_names,known_ids):
    # Only explicit subject fields/labels or exact whole-name titles can establish identity.
    # Never extract identities from the narrative, reporter or other involved members.
    subjects=[]
    def add(label,value):
        label=" ".join(re.sub(r"[^a-z0-9 ]","",str(label).casefold()).split())
        if label in {"subject","member","member reviewed","member name","member rsn","rsn",
                     "subject rsn","subject rsns","discord id","discord user id","discord username",
                     "subject discord id","discord idsusernames","discord id username",
                     "primary rsn","subject rsns discord idsusernames"}:
            subjects.append(str(value).strip())
    def scan(content):
        for line in str(content or "").splitlines():
            line=line.strip().lstrip("#> ").replace("**","").replace("__","")
            if ":" in line:
                label,value=line.split(":",1)
                add(label,value)
    scan(record.get("content"))
    for embed in record.get("embeds",[]):
        scan(embed.get("description"))
        for field in embed.get("fields",[]):
            add(field.get("name",""),field.get("value",""))
            if str(field.get("name","")).casefold()=="subject":
                scan(field.get("value",""))
    explicit=set()
    for value in subjects:
        explicit.update(int(x) for x in re.findall(r"<@!?(\d{17,20})>|(?<!\d)(\d{17,20})(?!\d)",value) for x in x if x)
        clean=value.strip("*_ \x60").casefold()
        explicit.update(linked_names.get(clean,set()))
    if len(explicit)>1:
        return None
    if len(explicit)==1:
        candidate=next(iter(explicit))
        return candidate if candidate in known_ids else None
    title_parts=[x.strip().casefold() for x in original.split("|")]
    candidates=set()
    for part in title_parts:
        candidates.update(linked_names.get(part,set()))
    return next(iter(candidates)) if len(candidates)==1 else None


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


async def read_legacy_starter(chat,row):
    target=await chat.guild.fetch_channel(row["target_id"])
    if not isinstance(target,discord.Thread) or not target.is_private() or target.parent_id!=chat.id:
        raise ValueError("Unexpected legacy archive destination")
    original=None
    record=None
    async for msg in target.history(limit=None,oldest_first=True):
        if msg.author.id!=chat.guild.me.id:
            continue
        if msg.content.startswith("NOVUS | Legacy Member Review"):
            for line in msg.content.splitlines():
                if line.startswith("**Original post:** "):
                    original=line.removeprefix("**Original post:** ").strip()
                    break
        if msg.content.startswith(legacy_marker(row["source_id"],1)+"\n"):
            for attachment in msg.attachments:
                if attachment.filename==f"original-{row['source_id']}.json":
                    record=json.loads(await attachment.read())
                    if record.get("message_id")!=row["source_id"]:
                        raise ValueError("Unexpected original report identity")
                    break
        if original and record is not None:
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
        key=f"conduct_title_v1:{row['thread_id']}"
        if store.legacy_status(key):
            continue
        thread=await chat.guild.fetch_channel(row["thread_id"])
        if not isinstance(thread,discord.Thread) or not thread.is_private() or thread.parent_id!=chat.id:
            continue
        if thread.name.endswith(" | Member Reviews"):
            name=thread.name.removesuffix(" | Member Reviews")
        elif thread.name.endswith(" | Conduct Record"):
            store.legacy_status(key,"1")
            continue
        else:
            member=chat.guild.get_member(row["member_id"])
            if member is None:
                try:
                    member=await chat.guild.fetch_member(row["member_id"])
                except discord.NotFound:
                    member=None
            rsn=primary_rsn(member) if member else "Unlinked / verify manually"
            name=rsn if rsn!="Unlinked / verify manually" else (member.display_name if member else f"Member {row['member_id']}")
        if await safe_archive_rename(chat,thread.id,member_archive_title(name)):
            store.legacy_status(key,"1")


async def refresh_archive_titles(store,chat):
    await sanitize_review_alerts(store,chat)
    await rename_conduct_records(store,chat)
    if not store.legacy_status("verified_complete"):
        return
    if store.legacy_status("member_consolidation_v1"):
        return
    names,known=await archive_identities(chat.guild)
    mapped={}
    for row in store.archive_rows():
        mapped.setdefault(row["thread_id"],set()).add(row["member_id"])
    grouped={}
    unresolved=0
    for row in store.completed_migrations():
        source,original,record=await read_legacy_starter(chat,row)
        members=mapped.get(source.id,set())
        member_id=next(iter(members)) if len(members)==1 else legacy_subject_id(record,original,names,known)
        if member_id is None:
            unresolved+=1
            date=extract_legacy_date(record,row["source_id"])
            await safe_archive_rename(chat,source.id,legacy_display_title(original,date))
            continue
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
        name=rsn if rsn!="Unlinked / verify manually" else (member.display_name if member else f"Member {member_id}")
        target=await member_archive_thread(store,chat,member_id,name,preferred=min(sources.values(),key=lambda x:x.id))
        for source in sorted(sources.values(),key=lambda x:x.id):
            await merge_member_archive(store,chat,source,target,member_id)
    await chat.send(f"NOVUS | Member Review Consolidation\nVerified canonical member archives: **{len(grouped)}**. Historical posts requiring identity review: **{unresolved}**. Older copied threads are retained as locked backups; no strikes were added.",allowed_mentions=NONE)
    store.legacy_status("member_consolidation_v1",f"{len(grouped)}:{unresolved}")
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
    marker="NOVUS | Legacy Review Migration Verified"
    async for message in chat.history(limit=100):
        if message.author.id==chat.guild.me.id and message.content.startswith(marker):
            store.legacy_status("verified_complete",len(sources))
            return
    await chat.send(f"{marker}\nCopied and checked **{len(sources)}** historical forum posts into private moderator archives. Original forum and its contents have not been deleted. Historical unstructured records do not add strikes automatically. Council should check the copies before manually deleting the original forum.",allowed_mentions=NONE)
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


def case_embed(guild, member, staff, kind, fields, case_id, count):
    e = discord.Embed(title=f"NOVUS | {kind}",
                      color=DIARY_RED if disciplinary(kind,count) else CHAMPAGNE,
                      timestamp=discord.utils.utcnow())
    e.set_author(name="Member Review", icon_url=novus_icon_url(guild))
    e.add_field(name="Subject",value=f"{member.mention} · {plain(member)}\nDiscord ID: `{member.id}`\nPrimary RSN: **{plain(primary_rsn(member))}**",inline=False)
    for label, value in fields:
        if label == "Incident description":
            e.description = f"**Incident description**\n{value}"
        else:
            e.add_field(name=label,value=value or "None supplied",inline=False)
    e.add_field(name="Recorded strikes",value=f"**{count}** / {THRESHOLD} review threshold",inline=False)
    if disciplinary(kind,count):
        e.add_field(name="Disciplinary review recommended",value=RECOMMENDATION,inline=False)
    e.set_footer(text=f"Submitted by {staff} ({staff.id}) • Case {case_id}")
    return e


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
        self.add_item(discord.ui.Label(text="Supporting evidence",description="Upload up to 5 screenshots, clips or other files.",component=self.evidence))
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
            embed=case_embed(interaction.guild,member,interaction.user,kind,fields,interaction.id,count)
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
                    embed.add_field(name="Supporting evidence",value=f"{len(files)} file(s) attached below.",inline=False)
                thread=await member_archive_thread(self.store,chat,member.id,name)
                embed.title=f"NOVUS | {kind} | {discord.utils.snowflake_time(interaction.id).date().isoformat()}"
                # No role/user mentions or invites: only current Manage Threads holders can see the case.
                kwargs={"files":files} if files else {}
                await thread.send(embed=embed,allowed_mentions=NONE,**kwargs)
            except (ValueError, OSError, asyncio.TimeoutError, discord.HTTPException, sqlite3.Error):
                log.exception("Member review private archive delivery failed")
                await interaction.followup.send("Unable to complete the private case. No strike was added to the ledger; contact Council before retrying.",ephemeral=True)
                return
            finally:
                for file in files:
                    file.close()
            try:
                row=self.store.record(interaction.id,member.id,kind,interaction.user.id,thread.id)
            except sqlite3.Error:
                log.exception("Member review case %s needs ledger reconciliation",thread.id)
                await interaction.followup.send("Private case created, but ledger write failed. Contact Council before resubmitting.",ephemeral=True)
                return
            delivered=await self.notify(chat,row)
            status="Mod-chat notified." if delivered else "Mod-chat notification pending; automatic retry enabled."
            link=f" {thread.jump_url}" if archive_staff(interaction.user) else ""
            await interaction.followup.send(f"{kind} recorded in the private moderator archive.{link} {status}",ephemeral=True,allowed_mentions=NONE)

    async def notify(self,chat,row):
        marker=f"Case {row['case_id']}"
        try:
            # Recover a successful send if the process stopped before saving its message ID.
            async for msg in chat.history(limit=100):
                if msg.author.id == self.bot.user.id and any(e.footer.text == marker for e in msg.embeds):
                    self.store.notified(row["case_id"],msg.id)
                    return True
            # Parent mod-chat includes Trial Moderators. Never publish subject, reporter,
            # warning/strike type, strike count, evidence or escalation in this shared channel.
            embed=discord.Embed(title="NOVUS | Confidential Member Review",
                                color=CHAMPAGNE,timestamp=discord.utils.utcnow())
            embed.set_author(name="Member Reviews",icon_url=novus_icon_url(chat.guild))
            embed.description="A new confidential member review has been recorded. Moderator and above may access the private archive."
            # Do not render a private channel mention in the shared parent; it could reveal the case title.
            embed.set_footer(text=marker)
            msg=await chat.send(embed=embed,allowed_mentions=NONE)
            self.store.notified(row["case_id"],msg.id)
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
                except (ValueError,OSError,asyncio.TimeoutError,discord.HTTPException,sqlite3.Error):
                    log.exception("Historical member review migration incomplete; originals retained")
            except (sqlite3.Error,discord.HTTPException):
                log.exception("Member review archive permission check or alert retry failed")

    @retry_alerts.before_loop
    async def before_retry(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(MemberReviews(bot))
