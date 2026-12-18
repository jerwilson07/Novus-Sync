"""Staff-only warning and strike intake; never executes disciplinary sanctions."""
import asyncio
from contextlib import closing
import logging
import io
import hashlib
import html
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
from novus_channels import GUILD_ID, MOD_CHAT_ID, MEMBER_REVIEWS_ID, TRANSCRIPT_CHANNEL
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

    def record(self, case_id, member_id, kind, staff_id, thread_id, message_id=None, split_evidence=False):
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
                if split_evidence:
                    db.execute("INSERT OR IGNORE INTO legacy_review_status(key,value) VALUES (?,?)",
                               (f"conduct_split_pending:{case_id}",str(message_id)))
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


def council_archive_marker(message):
    """Recognize both old text markers and the compact historical embed footer."""
    marker=message.content.split("\n",1)[0]
    if re.fullmatch(r"Original message ID: \d+ \| Part \d+",marker):
        return marker
    if message.embeds:
        marker=(message.embeds[0].footer.text or "").split("\n",1)[0]
        if re.fullmatch(r"Original message ID: \d+ \| Part \d+",marker):
            return marker
    return None


def council_original_metadata(store,record,payload=None):
    """Commit lossless source data on the mounted volume before hiding the JSON preview."""
    path=Path(store.path).resolve()
    if Path("/data").resolve() not in path.parents:
        raise ValueError("Council metadata requires the persistent /data volume")
    filename=f"council-original-{record['message_id']}.json"
    saved=next((row for row in store.saved_metadata(record["message_id"])
                if row["filename"]==filename),None)
    if saved:
        data=bytes(saved["payload"])
    else:
        data=payload if payload is not None else json.dumps(record,ensure_ascii=False,indent=2).encode("utf-8")
    if stable_record(json.loads(data))!=stable_record(record):
        raise ValueError("Council original metadata differs from the source")
    store.preserve_metadata(record["message_id"],filename,data)


def council_history_cards(record,part):
    marker=legacy_marker(record["message_id"],part)
    stamp=datetime.fromisoformat(record["created_at"])
    if part>1:
        card=discord.Embed(description="Additional original evidence",colour=CHAMPAGNE,timestamp=stamp)
        card.set_footer(text=marker)
        return [card]
    cards=[]
    if record["content"]:
        card=discord.Embed(description=record["content"][:4096],colour=CHAMPAGNE)
        card.set_author(name=record["author"][:256])
        cards.append(card)
    # Retain the original embed styling and links, but omit non-sendable Discord
    # preview attributes (type, proxy URLs, provider and video).
    for original in record["embeds"]:
        value={key:original[key] for key in ("title","description","url","color","timestamp","fields","author","footer","thumbnail","image")
               if key in original}
        for key in ("author","footer","thumbnail","image"):
            if key in value:
                allowed={"author":{"name","url","icon_url"},"footer":{"text","icon_url"},
                         "thumbnail":{"url"},"image":{"url"}}[key]
                value[key]={k:v for k,v in value[key].items() if k in allowed}
        card=discord.Embed.from_dict(value)
        if card.colour is None:
            card.colour=CHAMPAGNE
        cards.append(card)
    if not cards:
        card=discord.Embed(description="Original attachment or non-text message",colour=CHAMPAGNE)
        card.set_author(name=record["author"][:256])
        cards=[card]
    first=cards[0]
    prior=first.footer.text
    footer=marker+(("\n"+prior) if prior else "")
    first.set_footer(text=footer[:2048])
    first.timestamp=stamp
    if len(cards)>10 or sum(len(card) for card in cards)>6000:
        # The complete source survives in the verified database. Keep the visible
        # card within the API limits, including any original multi-embed content.
        description=legacy_preview(record).split("\n\n",1)[-1]
        card=discord.Embed(description=description[:3900]+"\n\n*Full original metadata preserved.*",
                           colour=CHAMPAGNE,timestamp=stamp)
        card.set_author(name=record["author"][:256])
        card.set_footer(text=marker)
        cards=[card]
    return cards


async def council_files_match(copied,group):
    if len(copied.attachments)!=len(group):
        return False
    expected=Counter()
    for attachment in group:
        expected[file_digest(await attachment.read())]+=1
    actual=Counter()
    for attachment in copied.attachments:
        actual[file_digest(await attachment.read())]+=1
    return actual==expected


async def clean_council_copy(store,copied,original,part):
    record=legacy_record(original)
    groups=[original.attachments[i:i+9] for i in range(0,len(original.attachments),9)] or [[]]
    if part<1 or part>len(groups):
        raise ValueError("Unexpected Council archive part")
    marker=legacy_marker(original.id,part)
    if council_archive_marker(copied)!=marker:
        raise ValueError("Council archive marker mismatch")
    group=groups[part-1]
    if copied.content.startswith("Original message ID: "):
        if not await copied_part_matches(copied,record,group,part==1):
            raise ValueError("Unverified Council archive copy; not changing it")
        retained=list(copied.attachments)
        payload=None
        if part==1:
            metadata=next(a for a in retained if a.filename==f"original-{original.id}.json")
            payload=await metadata.read()
            retained.remove(metadata)
        council_original_metadata(store,record,payload)
        copied=await copied.edit(content=None,embeds=council_history_cards(record,part),
                                 attachments=retained,allowed_mentions=NONE,suppress=False)
    else:
        council_original_metadata(store,record)
    if council_archive_marker(copied)!=marker or not await council_files_match(copied,group):
        raise ValueError("Council clean archive failed evidence verification")
    return copied


async def copy_council_message(store,target,original,size_limit,existing):
    record=legacy_record(original)
    council_original_metadata(store,record)
    if any(a.size>size_limit for a in original.attachments):
        raise ValueError("Original Council attachment exceeds server upload limit")
    groups=[original.attachments[i:i+9] for i in range(0,len(original.attachments),9)] or [[]]
    for part,group in enumerate(groups,1):
        marker=legacy_marker(original.id,part)
        if marker in existing:
            existing[marker]=await clean_council_copy(store,existing[marker],original,part)
            continue
        files=[]
        try:
            for attachment in group:
                files.append(await attachment.to_file())
            sent=await target.send(embeds=council_history_cards(record,part),
                                   files=files,allowed_mentions=NONE)
            if council_archive_marker(sent)!=marker or not await council_files_match(sent,group):
                raise ValueError("Council archive evidence verification failed")
            existing[marker]=sent
        finally:
            for file in files:
                file.close()


async def restyle_council_history(store,source,destination,prefix):
    """Reformat previously copied bot messages in place, preserving IDs and evidence."""
    last=int(store.legacy_status(prefix+":style_cursor") or 0)
    batch=[m async for m in destination.history(limit=50,oldest_first=True,after=discord.Object(id=last))]
    changed=0
    for msg in batch:
        marker=council_archive_marker(msg)
        if msg.author.id==destination.guild.me.id and marker and msg.content.startswith("Original message ID: "):
            match=re.fullmatch(r"Original message ID: (\d+) \| Part (\d+)",marker)
            original=await source.fetch_message(int(match.group(1)))
            if destination.archived:
                destination=await destination.edit(archived=False)
            await clean_council_copy(store,msg,original,int(match.group(2)))
            changed+=1
        store.legacy_status(prefix+":style_cursor",msg.id)
    if changed:
        log.info("Council %s historical layout verified: %s cards updated in place",destination.name,changed)


async def council_copy_is_verified_duplicate(store,source,copy,bot_user_id):
    """Only a marked bot import with an intact original is eligible for removal."""
    if copy.author.id!=bot_user_id or copy.pinned:
        return False
    marker=council_archive_marker(copy)
    if not marker:
        return False
    match=re.fullmatch(r"Original message ID: (\d+) \| Part (\d+)",marker)
    original_id,part=map(int,match.groups())
    try:
        original=await source.fetch_message(original_id)
    except discord.NotFound:
        # Never remove the only remaining copy.
        return False
    if original.id!=original_id or original.channel.id!=source.id:
        return False
    record=legacy_record(original)
    groups=[original.attachments[i:i+9] for i in range(0,len(original.attachments),9)] or [[]]
    if not 1<=part<=len(groups):
        return False
    group=groups[part-1]
    if copy.content.startswith("Original message ID: "):
        if not await copied_part_matches(copy,record,group,part==1):
            return False
        # Part 1 carries the legacy metadata; the source must also still exist.
        council_original_metadata(store,record)
        return True
    if copy.content or not copy.embeds:
        return False
    # Existing cleaned archive messages have metadata in the persistent store.
    # Do not create a metadata record as proof of provenance during deletion.
    filename=f"council-original-{original_id}.json"
    saved=next((row for row in store.saved_metadata(original_id) if row["filename"]==filename),None)
    if not saved:
        return False
    try:
        if stable_record(json.loads(bytes(saved["payload"])))!=stable_record(record):
            return False
    except (ValueError,UnicodeError):
        return False
    def comparable_cards(cards):
        # Discord adds proxy/media metadata to returned embeds. Compare only
        # the sendable content used by council_history_cards.
        result=[]
        fields=("title","description","url","color","timestamp","fields","author","footer","thumbnail","image")
        nested={"author":{"name","url","icon_url"},"footer":{"text","icon_url"},
                "thumbnail":{"url"},"image":{"url"}}
        for card in cards:
            value={k:v for k,v in card.to_dict().items() if k in fields}
            for key,allowed in nested.items():
                if key in value:
                    value[key]={k:v for k,v in value[key].items() if k in allowed}
            result.append(stable_record(value))
        return result
    if comparable_cards(copy.embeds)!=comparable_cards(council_history_cards(record,part)):
        return False
    return await council_files_match(copy,group)


async def cleanup_council_history_batch(store,source,destination,bot_user_id,prefix):
    """Scan a bounded batch; preserve native messages and every unverified copy."""
    if store.legacy_status(prefix+":cleanup_complete"):
        return
    cursor=int(store.legacy_status(prefix+":cleanup_cursor") or 0)
    batch=[m async for m in destination.history(limit=50,oldest_first=True,
                                                after=discord.Object(id=cursor))]
    removed=0
    for message in batch:
        try:
            verified=await council_copy_is_verified_duplicate(store,source,message,bot_user_id)
        except ValueError:
            verified=False
        if verified:
            try:
                await message.delete()
            except discord.NotFound:
                # Another approved cleanup may already have deleted this exact copy.
                pass
            removed+=1
        elif message.author.id==bot_user_id and council_archive_marker(message):
            log.warning("Council %s import retained: message=%s; original or evidence not verified",
                        destination.name,message.id)
        store.legacy_status(prefix+":cleanup_cursor",str(message.id))
    if removed:
        log.info("Council %s imported duplicate cleanup: removed=%s; source and native messages retained",
                 destination.name,removed)
    if len(batch)<50:
        store.legacy_status(prefix+":cleanup_complete","1")
        log.info("Council %s imported duplicate cleanup scan complete; historical importer disabled",
                 destination.name)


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
    if thread.auto_archive_duration!=1440:
        thread=await thread.edit(auto_archive_duration=1440)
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
    kind="Conduct Report" if is_report else "Note"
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
    kind="Conduct Report"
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
        blocks.append(f"**Status**\n{status}")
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


# Discord always renders attachments before embeds in a single message. Keep
# transcript references, record cards, and uploaded evidence in separate posts.
CONDUCT_CARD_TITLES=frozenset({
    "NOVUS | Historical Report","NOVUS | Conduct Report","NOVUS | Warning",
    "NOVUS | Strike","NOVUS | Historical Note","NOVUS | Note","NOVUS | Supporting Evidence",
})
TRANSCRIPT_REFERENCE=re.compile(r"<#(\d{17,20})>|https?://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/channels/(\d{17,20})/(\d{17,20})(?:/(\d{17,20}))?")
OLD_FORM_PROMPT=re.compile(
    r"^(?:[•*\-]\s*)?(?:please provide a clear (?:and\s+)?(?:detailed\s+)?explanation of (?:the )?incident\(s\),? including:|"
    r"please post the reason (?:for the report|here)[.:]?|please explain (?:what happened|the action taken)[.:]?)$",
    re.I,
)


async def transcript_references(guild,text):
    result=[]
    for match in TRANSCRIPT_REFERENCE.finditer(text or ""):
        mention,guild_id,channel_id,_=match.groups()
        if guild_id and int(guild_id)!=guild.id:
            continue
        cid=int(mention or channel_id)
        if cid!=TRANSCRIPT_CHANNEL:
            channel=guild.get_channel_or_thread(cid)
            if channel is None:
                try:
                    channel=await guild.fetch_channel(cid)
                except (discord.NotFound,discord.Forbidden):
                    continue
            if getattr(channel,"parent_id",None)!=TRANSCRIPT_CHANNEL:
                continue
        if match[0] not in result:
            result.append(match[0])
    return result


def transcript_card(refs):
    return discord.Embed(title="NOVUS | Transcripts",color=CHAMPAGNE,
                         description="\n".join(f"• {ref}" if ref.startswith("<#") else f"• [View ticket transcript]({ref})" for ref in refs))


def report_transcript_card(number,receipt_url):
    return discord.Embed(title="NOVUS | Transcript",color=CHAMPAGNE,
                         description=f"[Report ticket #{number}]({receipt_url})")


def transcript_link_view(url):
    view=discord.ui.View(timeout=None)
    view.add_item(discord.ui.Button(label="View Transcript",style=discord.ButtonStyle.link,url=url))
    return view


def matches_report_transcript(message,bot_id,embed,url):
    if message.author.id!=bot_id or message.content or message.attachments or len(message.embeds)!=1:
        return False
    actual=message.embeds[0]
    return (actual.title==embed.title and actual.description==embed.description and actual.colour==embed.colour
            and any(getattr(child,"label",None)=="View Transcript" and getattr(child,"url",None)==url
                    for row in message.components for child in row.children))


async def recorded_report_link_valid(thread,message_id,bot_id,embed,url):
    """A missing message is repairable; changed or inaccessible content is not."""
    try:
        message=await thread.fetch_message(message_id)
    except discord.NotFound as exc:
        # Discord error 10008 is Unknown Message, not a missing channel.
        if exc.code!=10008:
            raise
        return False
    if not matches_report_transcript(message,bot_id,embed,url):
        raise ValueError("Recorded conduct transcript link changed; staff review required")
    return True


async def find_verified_report_links(thread,bot_id,embed,url):
    """Refuse duplicates and conflicting cards pointing to the same receipt."""
    existing=[]
    async for message in thread.history(limit=None):
        if matches_report_transcript(message,bot_id,embed,url):
            existing.append(message)
        elif any(card.title==embed.title and card.description==embed.description
                 for card in message.embeds):
            raise ValueError("Conflicting conduct transcript link requires review")
    if len(existing)>1:
        raise ValueError("Duplicate report transcript links require review")
    return existing


def redundant_conduct_notes(messages,subject,bot_id):
    """Only attachment-free bot notes that repeat an already recorded status or template prompt."""
    statuses=set()
    for msg in messages:
        if msg.author.id!=bot_id:
            continue
        for card in msg.embeds:
            if card.title in ("NOVUS | Warning","NOVUS | Strike","NOVUS | Conduct Report","NOVUS | Historical Report"):
                if card.title in ("NOVUS | Warning","NOVUS | Strike"):
                    statuses.add(card.title.split(" | ")[-1].casefold())
                for match in re.finditer(r"(?im)^\s*\*\*Status\*\*\s*\n\s*([^\n]+)",card.description or ""):
                    statuses.add(match[1].strip().lstrip("•*- ").casefold())
    protected={m.reference.message_id for m in messages if m.reference and m.reference.message_id}
    seen=set()
    remove=[]
    for msg in messages:
        if (msg.author.id!=bot_id or msg.id in protected or msg.pinned or msg.reactions
                or msg.content or msg.attachments or msg.components or msg.stickers or msg.reference
                or len(msg.embeds)!=1):
            continue
        card=msg.embeds[0]
        if card.title not in ("NOVUS | Note","NOVUS | Historical Note") or card.fields:
            continue
        body=(card.description or "").strip()
        status=re.fullmatch(r"(?i)(.*?)\s*[-–—|]\s*Status\s*:\s*(.+)",body)
        duplicate_status=bool(status and status[1].strip().casefold()==subject.casefold()
                              and status[2].strip().casefold() in statuses)
        exact=(body,card.footer.text,card.timestamp)
        duplicate=bool(body and exact in seen)
        if duplicate_status or duplicate or not body or OLD_FORM_PROMPT.fullmatch(body):
            remove.append(msg)
        else:
            seen.add(exact)
    return remove


async def verified_legacy_transcript_ref(guild,archive,raw):
    """Resolve a specific original receipt or transcript thread, never a generic channel link."""
    match=TRANSCRIPT_REFERENCE.fullmatch(raw)
    if not match:
        return None
    mention,gid,cid,mid=match.groups()
    if gid and int(gid)!=guild.id:
        return None
    cid=int(mention or cid)
    try:
        channel=archive if cid==archive.id else await guild.fetch_channel(cid)
        if cid!=archive.id and (not isinstance(channel,discord.Thread) or channel.parent_id!=archive.id):
            return None
        if mid:
            message=await channel.fetch_message(int(mid))
            return message.jump_url
        if cid!=archive.id:
            return channel.jump_url
    except (discord.NotFound,discord.Forbidden):
        return None
    return None


def legacy_identity_lead(text,subject,member_id,*,html_text=False):
    """A name/ID, even inside a transcript, is only a staff-review lead."""
    text=text or ""
    # Names in legacy ticket filenames are usually channel slugs.
    parts=re.split(r"[\s_-]+",subject.strip())
    pattern=r"(?<![\w])"+r"[\s_-]+".join(re.escape(p) for p in parts if p)+r"(?![\w])"
    bodies=[text]
    if html_text:
        # Match both source markup (IDs/mentions) and visible text; do not execute HTML.
        bodies.append(html.unescape(re.sub(r"<[^>]{1,1000}>"," ",text)))
    identity=r"(?<!\d)"+str(member_id)+r"(?!\d)"
    return any(bool(re.search(identity,b)) or (bool(subject.strip()) and bool(re.search(pattern,b,re.I))) for b in bodies)


def legacy_reference_candidates(record,subject,member_id):
    """A mention/name is a lead, not proof of the report's subject."""
    body=historical_body(record)
    return legacy_identity_lead(body,subject,member_id)


def historical_receipt_window(created,dates):
    # A ticket can be closed or imported substantially later than the incident.
    # Broad bounds apply to discovery only; never establish a subject from timing.
    return not dates or any(-45*86400<=(created-d).total_seconds()<=120*86400 for d in dates)


def polish_conduct_card(embed, fallback_subject=None, refs=()):
    card=embed.copy()
    if card.title=="NOVUS | Historical Report":
        card.title="NOVUS | Conduct Report"
    elif card.title=="NOVUS | Historical Note":
        card.title="NOVUS | Note"
    body=card.description or ""
    lines=[]
    for i,line in enumerate(body.splitlines()):
        normalized=line.strip().replace("**","").replace("__","")
        bullet=normalized.lstrip("•*- ")
        if OLD_FORM_PROMPT.fullmatch(normalized):
            continue
        if bullet in refs:
            # The same exact link/mention is now at the top of the thread.
            continue
        if i==0 and fallback_subject and re.fullmatch(r"<@!?\d+>",line.strip()):
            line=plain(fallback_subject)
        if normalized=="Historical Status":
            line="**Status**"
        lines.append(line)
    body=re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    body=re.sub(r"(?m)^\*\*([^*\n]+)\*\*\s*\n(?=\*\*[^*\n]+\*\*)","",body)
    card.description=body
    return card


def is_transcript_attachment(attachment):
    return bool(re.search(r"transcript",attachment.filename,re.I) and
                re.search(r"\.(?:html?|txt|pdf|json|zip)$",attachment.filename,re.I))


def layout_attachment_digest(data):
    return hashlib.sha256(data).hexdigest()


def card_signature(embed):
    # The server may inject the rich type and flags; these do not change the card.
    data=embed.to_dict()
    return {k:v for k,v in data.items() if k not in ("type","flags")}


def layout_marker(thread_id,slot):
    return f"Conduct layout {thread_id}:{slot}"


async def remove_rename_notices(thread,messages=None):
    if messages is None:
        messages=[m async for m in thread.history(limit=None)]
    removed=0
    blocked=0
    for msg in messages:
        if msg.type!=discord.MessageType.channel_name_change:
            continue
        try:
            await msg.delete()
            removed+=1
        except discord.NotFound:
            pass
        except discord.HTTPException:
            blocked+=1
    return removed,blocked


async def build_conduct_plan(store,thread,messages):
    # Only rewrite our already-formatted archive copies, never staff messages.
    cards=[m for m in messages if m.author.id==thread.guild.me.id
           and len(m.embeds)==1 and m.embeds[0].title in CONDUCT_CARD_TITLES
           and not m.content and not m.components and not m.stickers]
    if not cards:
        return {"sources":[],"parts":[]}
    # Preserve pinned/reacted/replied-to posts rather than invalidating staff history.
    protected={m.reference.message_id for m in messages if m.reference and m.reference.message_id}
    refs=[]
    covered_refs=set()
    transcript_parts=[]
    reports=[]
    notes=[]
    evidence=[]
    for msg in cards:
        raw=legacy_record(msg)
        store.preserve_metadata(msg.id,f"layout-source-{msg.id}.json",json.dumps(raw,ensure_ascii=False).encode())
        card=msg.embeds[0]
        card_refs=await transcript_references(thread.guild,card.description)
        for ref in card_refs:
            if ref not in refs:
                refs.append(ref)
        fallback=None
        subject=re.match(r"^<@!?(\d+)>\s*(?:\n|$)",card.description or "")
        if subject:
            uid=int(subject[1])
            if thread.guild.get_member(uid) is None:
                try:
                    await thread.guild.fetch_member(uid)
                except discord.NotFound:
                    fallback=clean_conduct_name(thread.name)
        cleaned=polish_conduct_card(card,fallback,card_refs)
        # Group a transcript-only note with the transcript links, preserving its
        # original footer and timestamp. Other authored notes stay with the reports.
        is_note=cleaned.title in ("NOVUS | Note","NOVUS | Supporting Evidence")
        text=cleaned.description or ""
        reference_only=bool(card_refs and not msg.attachments and
            re.fullmatch(r"\s*(?:see\s+)?"+re.escape(card_refs[0])+r"(?:\s+for (?:the )?original (?:warning|report|ticket|transcript))?\s*[.!]?\s*",card.description or "",re.I))
        # A stock attachment-only note adds no information; its attribution is
        # carried forward on the evidence post instead.
        empty_note=bool(is_note and msg.attachments and
            re.fullmatch(r"(?:Supporting material\.\s*)?(?:\*\*Supporting Evidence\*\*\s*)?\d+ attachments?\s*",text,re.I))
        if reference_only:
            covered_refs.update(card_refs)
            cleaned=card.copy()
            cleaned.title="NOVUS | Transcript"
            transcript_parts.append({"source":msg.id,"embed":cleaned.to_dict(),"content":"","files":[],"report":False})
        elif not empty_note:
            (notes if is_note else reports).append({"source":msg.id,"embed":cleaned.to_dict(),"content":"","files":[],"report":not is_note})
        # Retain every attachment's bytes, including any non-image document.
        for is_transcript in (True,False):
            files=[]
            for attachment in msg.attachments:
                if is_transcript_attachment(attachment)!=is_transcript:
                    continue
                payload=await attachment.read()
                files.append({"id":attachment.id,"digest":layout_attachment_digest(payload),"size":len(payload)})
            if files:
                label=""
                if empty_note:
                    label=card.footer.text or "Supporting evidence"
                    if card.timestamp:
                        label+=f" • <t:{int(card.timestamp.timestamp())}:f>"
                (transcript_parts if is_transcript else evidence).append(
                    {"source":msg.id,"embed":None,"content":label,"files":files,"report":False})
    index=[]
    # One concise link panel; no empty transcript heading.
    refs=[r for r in refs if r not in covered_refs]
    if refs:
        # Discord has a 4096-character embed description limit.
        for start in range(0,len(refs),20):
            index.append({"source":None,"embed":transcript_card(refs[start:start+20]).to_dict(),"content":"","files":[],"report":False})
    parts=index+transcript_parts+reports+notes+evidence
    in_place=(not index and not transcript_parts and not evidence and
              [p["source"] for p in parts]==[m.id for m in cards])
    if not in_place and any(m.pinned or m.reactions or m.id in protected for m in cards):
        raise ValueError("Conduct layout would replace a pinned, reacted-to or replied-to record")
    return {"sources":[m.id for m in cards],"parts":parts,"in_place":in_place}


async def verify_layout_part(message,part,bot_id):
    if message.author.id!=bot_id:
        raise ValueError("Unexpected conduct copy author")
    expected=[card_signature(discord.Embed.from_dict(part["embed"]))] if part["embed"] else []
    if [card_signature(e) for e in message.embeds]!=expected:
        raise ValueError("Conduct copy embed does not match")
    actual=Counter([(a.size,layout_attachment_digest(await a.read())) for a in message.attachments])
    wanted=Counter((a["size"],a["digest"]) for a in part["files"])
    if actual!=wanted:
        raise ValueError("Conduct copy evidence failed byte verification")


async def copy_layout_part(store,thread,part,slot,messages):
    # Recovery marker stays until the new message ID is durably committed.
    key=f"conduct_order_copy_v1:{thread.id}:{slot}"
    marker=layout_marker(thread.id,slot)
    target_id=store.legacy_status(key)
    if target_id:
        target=await thread.fetch_message(int(target_id))
    else:
        matches=[m for m in messages if m.author.id==thread.guild.me.id and
                 m.content==marker]
        if len(matches)>1:
            raise ValueError("Duplicate conduct layout recovery marker")
        if matches:
            target=matches[0]
        else:
            kwargs={}
            files=[]
            try:
                if part["embed"]:
                    kwargs["embed"]=discord.Embed.from_dict(part["embed"])
                if part["files"]:
                    source=await thread.fetch_message(part["source"])
                    attachments={a.id:a for a in source.attachments}
                    for spec in part["files"]:
                        attachment=attachments[spec["id"]]
                        payload=await attachment.read()
                        if layout_attachment_digest(payload)!=spec["digest"]:
                            raise ValueError("Original evidence changed during conduct layout")
                        files.append(discord.File(io.BytesIO(payload),filename=attachment.filename,description=attachment.description))
                    kwargs["files"]=files
                target=await thread.send(content=marker,allowed_mentions=NONE,**kwargs)
            finally:
                for file in files:
                    file.close()
        await verify_layout_part(target,part,thread.guild.me.id)
        store.legacy_status(key,target.id)
    # Verify again even after a restart or previously committed copy.
    await verify_layout_part(target,part,thread.guild.me.id)
    if target.content!=(part["content"] or ""):
        target=await target.edit(content=part["content"] or None,allowed_mentions=NONE)
    if target.content!=(part["content"] or ""):
        raise ValueError("Conduct copy text did not match")
    return target


async def organize_conduct_records(store,chat):
    if not store.legacy_status("member_consolidation_v2"):
        return
    completed=0
    blocked=0
    outstanding=0
    for thread_id in sorted(store.archive_thread_ids()):
        key=f"conduct_order_v1:{thread_id}"
        if store.legacy_status(key):
            continue
        if store.consolidated(thread_id) or store.legacy_status(f"blank_template:{thread_id}"):
            continue
        try:
            thread=await chat.guild.fetch_channel(thread_id)
        except discord.NotFound:
            continue
        if (not isinstance(thread,discord.Thread) or not thread.is_private()
                or thread.parent_id!=chat.id or not thread.name.endswith(" | Conduct Record")
                or not await safe_archive_rename(chat,thread.id,thread.name)):
            continue
        # Don't organize an archive until its original migration render is finished.
        if not store.legacy_status(f"conduct_final_visual_v2:{thread_id}"):
            outstanding+=1
            continue
        archived,locked=thread.archived,thread.locked
        try:
            if archived or locked:
                thread=await thread.edit(archived=False,locked=False)
            if thread.auto_archive_duration!=1440:
                thread=await thread.edit(auto_archive_duration=1440)
            messages=[m async for m in thread.history(limit=None,oldest_first=True)]
            removed,denied=await remove_rename_notices(thread,messages)
            blocked+=denied
            plan_key=f"conduct_order_plan_v1:{thread_id}"
            saved=store.legacy_status(plan_key)
            if saved:
                plan=json.loads(saved)
            else:
                plan=await build_conduct_plan(store,thread,messages)
                store.legacy_status(plan_key,json.dumps(plan,ensure_ascii=False))
            replacements={}
            for slot,part in enumerate(plan["parts"]):
                if plan.get("in_place"):
                    target=await thread.fetch_message(part["source"])
                    desired=discord.Embed.from_dict(part["embed"])
                    if card_signature(target.embeds[0])!=card_signature(desired):
                        target=await target.edit(embed=desired,allowed_mentions=NONE)
                    await verify_layout_part(target,part,chat.guild.me.id)
                else:
                    target=await copy_layout_part(store,thread,part,slot,messages)
                if part["report"]:
                    replacements[part["source"]]=target.id
                if part["source"]:
                    # Preserve original author/timestamp/report metadata under the
                    # new ID as well as under the old ID.
                    for row in store.saved_metadata(part["source"]):
                        store.preserve_metadata(target.id,row["filename"],bytes(row["payload"]))
            # Every separate post was verified; repoint case ledger message IDs
            # transactionally before removing old bot copies, never the source forum.
            with closing(store.connect()) as db,db:
                for old,new in replacements.items():
                    db.execute("UPDATE member_review_messages SET message_id=? WHERE message_id=?",(new,old))
            # If staff replied/reacted/pinned while copying, keep the original.
            current=[m async for m in thread.history(limit=None)]
            protected={m.reference.message_id for m in current if m.reference and m.reference.message_id}
            for msg in current:
                if not plan.get("in_place") and msg.id in plan["sources"]:
                    if msg.author.id!=chat.guild.me.id or msg.pinned or msg.reactions or msg.id in protected:
                        raise ValueError("Conduct old copy acquired staff history; retained")
                    await msg.delete()
            store.legacy_status(key,"1" if not denied else "rename notices blocked")
            completed+=1
            log.info("Conduct layout verified: %s ordered posts; %s rename notices removed; %s blocked",
                     len(plan["parts"]),removed,denied)
        except (ValueError,KeyError,OSError,discord.HTTPException,sqlite3.Error):
            outstanding+=1
            log.exception("Conduct layout incomplete; remaining originals retained")
        finally:
            if archived or locked:
                await thread.edit(archived=archived,locked=locked)
    if completed or outstanding:
        log.info("Conduct layout summary: %s records verified, %s pending, %s rename notices blocked",
                 completed,outstanding,blocked)


async def split_new_case_evidence(store,thread,message):
    if not message.attachments:
        return
    part={"source":message.id,"embed":None,"content":"","files":[],"report":False}
    for a in message.attachments:
        data=await a.read()
        part["files"].append({"id":a.id,"size":len(data),"digest":layout_attachment_digest(data)})
    messages=[m async for m in thread.history(limit=None)]
    # Distinct namespace from the one-time ordering plan.
    await copy_layout_part(store,thread,part,f"case-{message.id}",messages)
    # Keep the original combined message until its separate evidence is verified.
    await message.edit(attachments=[],allowed_mentions=NONE)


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


async def audit_legacy_cutover(store,chat):
    # Read-only Discord reconciliation; no messages, permissions or threads are changed.
    if not store.legacy_status("verified_complete") or not store.legacy_status("member_consolidation_v2"):
        return
    try:
        forum=await chat.guild.fetch_channel(MEMBER_REVIEWS_ID)
    except discord.NotFound as exc:
        # Discord's Unknown Channel is expected after staff retire the original forum.
        # Do not mark this as a fresh PASS, erase migration markers, or touch records.
        # Other failures (including missing access and unknown resources) still propagate.
        if exc.code != 10003:
            raise
        log.info("Legacy cutover audit skipped: original forum no longer exists; prior migration markers retained (not a new verification)")
        return
    if not isinstance(forum,discord.ForumChannel):
        raise ValueError("Legacy audit source is not a forum")
    sources={t.id:t for t in await chat.guild.active_threads() if t.parent_id==forum.id}
    async for t in forum.archived_threads(limit=None):
        sources[t.id]=t
    mappings={r["source_id"]:r["target_id"] for r in store.completed_migrations()}
    if set(sources)!=set(mappings):
        raise ValueError("Legacy audit source mapping mismatch")
    expected={}
    actual={}
    metadata={}
    count=0
    for source_id,source in sources.items():
        target_id=mappings[source_id]
        seen=set()
        while store.consolidated(target_id):
            if target_id in seen:
                raise ValueError("Legacy audit consolidation cycle")
            seen.add(target_id)
            target_id=store.consolidated(target_id)["target_id"]
        if source_id==1551711354753261748 or store.legacy_status(f"blank_template:{target_id}"):
            originals=[m async for m in source.history(limit=None)]
            if (source.name.strip().casefold()!="template" or len(originals)!=1
                    or originals[0].attachments or originals[0].embeds
                    or subject_values(legacy_record(originals[0]))
                    or "please post the reason" not in originals[0].content.casefold()
                    or "subject of the report" not in originals[0].content.casefold()):
                raise ValueError(f"Legacy audit template exclusion unsafe: {source_id}")
            log.info("Legacy cutover audit excluded verified blank template: %s",source_id)
            continue
        if target_id not in actual:
            try:
                target=await chat.guild.fetch_channel(target_id)
            except discord.NotFound as exc:
                # Recover stale mappings by exact original message IDs in live archive metadata.
                starter=await source.fetch_message(source_id)
                wanted_record=stable_record(legacy_record(starter))
                candidates=[]
                for candidate_id in sorted(store.archive_thread_ids()-{target_id}):
                    try:
                        candidate=await chat.guild.fetch_channel(candidate_id)
                    except discord.NotFound:
                        continue
                    if not isinstance(candidate,discord.Thread) or candidate.parent_id!=chat.id or not candidate.is_private():
                        continue
                    found=False
                    async for message in candidate.history(limit=None):
                        for saved in store.saved_metadata(message.id):
                            record=json.loads(bytes(saved["payload"]))
                            if stable_record(record)==wanted_record:
                                found=True
                        for attachment in message.attachments:
                            if attachment.filename==f"original-{source_id}.json":
                                if stable_record(json.loads(await attachment.read()))==wanted_record:
                                    found=True
                        if found:
                            break
                    if found:
                        candidates.append(candidate)
                if len(candidates)!=1:
                    raise ValueError(f"Legacy audit missing destination: source {source_id}, target {target_id}, exact candidates {len(candidates)}") from exc
                target=candidates[0]
                target_id=target.id
                log.info("Legacy cutover audit recovered stale mapping: source %s, target %s",source_id,target_id)
            await verify_legacy_target(chat,target)
            actual[target_id]=Counter()
            metadata[target_id]={}
            async for msg in target.history(limit=None):
                for row in store.saved_metadata(msg.id):
                    record=json.loads(bytes(row["payload"]))
                    if isinstance(record,dict) and "message_id" in record:
                        metadata[target_id].setdefault(record["message_id"],[]).append(record)
                for attachment in msg.attachments:
                    payload=await attachment.read()
                    if re.fullmatch(r"original-\\d+\\.json",attachment.filename):
                        record=json.loads(payload)
                        metadata[target_id].setdefault(record["message_id"],[]).append(record)
                    else:
                        actual[target_id][file_digest(payload)]+=1
        wanted=expected.setdefault(target_id,Counter())
        async for msg in source.history(limit=None):
            count+=1
            record=stable_record(legacy_record(msg))
            if not any(stable_record(saved)==record for saved in metadata[target_id].get(msg.id,[])):
                raise ValueError(f"Legacy audit missing or changed metadata: source {source_id}, message {msg.id}")
            for attachment in msg.attachments:
                wanted[file_digest(await attachment.read())]+=1
    for target_id,wanted in expected.items():
        if wanted-actual[target_id]:
            raise ValueError(f"Legacy audit missing evidence in target {target_id}")
    log.info("Legacy cutover audit PASS: %s source posts, %s original messages, %s evidence files, %s destination threads",
             len(sources),count,sum(sum(c.values()) for c in expected.values()),len(actual))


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
        self.audit_lock = asyncio.Lock()

    async def cog_load(self):
        self.retry_alerts.start()
        self.sync_council_history.start()
        log.info("Native audit listener loaded; guild_messages=%s message_content=%s",self.bot.intents.guild_messages,self.bot.intents.message_content)

    async def cog_unload(self):
        self.retry_alerts.cancel()
        self.sync_council_history.cancel()

    async def sync_report_transcripts(self,guild,number=None):
        async with self.lock:
            chat=await archive_destination(guild)
            if chat:
                await self._sync_report_transcripts(chat,number=number)

    async def _sync_report_transcripts(self,chat,number=None):
        tickets=self.bot.get_cog("NativeTicketCog")
        if tickets is None or not tickets.production or not tickets.viewer_origin:
            return
        guild=chat.guild
        # Explicit historical backfill for a staff-approved report association.
        # The participant ledger, staff creator, canonical conduct identity,
        # and original immutable receipt all have to exist.
        backfill=os.getenv("NATIVE_CONDUCT_REPORT_BACKFILL","").strip()
        if number is None and backfill and not getattr(self,"_report_backfill_done",False):
            try:
                raw,sep,name=backfill.partition(":")
                if not sep or not raw.isdecimal() or not name.strip():
                    raise ValueError("Malformed historical report association")
                n=int(raw)
                record=await asyncio.to_thread(tickets.store.get,n)
                if not record or record.kind!="report" or record.state!="deleted":
                    raise ValueError("Historical report unavailable")
                owner=await guild.fetch_member(record.owner_id)
                if owner.bot or not any(r.id in STAFF_IDS for r in owner.roles):
                    raise ValueError("Historical report creator not verified as staff")
                names,_=await archive_identities(guild)
                ids=names.get(name.strip().casefold(),set())
                if len(ids)!=1:
                    raise ValueError("Historical subject identity ambiguous")
                uid=next(iter(ids))
                thread_id=await asyncio.to_thread(self.store.member_thread,uid)
                if not thread_id:
                    raise ValueError("Existing historical conduct record unavailable")
                thread=await guild.fetch_channel(thread_id)
                if (clean_conduct_name(thread.name).casefold()!=name.strip().casefold()
                        or not await safe_archive_rename(chat,thread.id,thread.name)):
                    raise ValueError("Historical conduct record mismatch")
                if await tickets.viewer_archive(n) is None:
                    raise ValueError("Historical report archive not verified")
                await asyncio.to_thread(tickets.store.backfill_report_subject,n,uid)
                self._report_backfill_done=True
                log.info("Conduct historical report association verified ticket=%s thread=%s",n,thread.id)
            except Exception as exc:
                log.warning("Conduct historical report association blocked reason=%s",type(exc).__name__)
        routes=await asyncio.to_thread(tickets.store.report_conduct_routes,number)
        # Recheck recorded native links on startup and once per day, not every
        # two-minute retry. An explicit ticket reconciliation checks immediately.
        checks=getattr(self,"_report_link_checks",None)
        if checks is None:
            checks=self._report_link_checks={}
        for n,member_id in routes:
            key=f"conduct_report_transcript_v1:{n}:{member_id}"
            marker=self.store.legacy_status(key)
            clock=asyncio.get_running_loop().time
            if marker and number is None and key in checks and clock()-checks[key]<86400:
                continue
            try:
                record=await asyncio.to_thread(tickets.store.get,n)
                if not record or record.kind!="report" or record.state!="deleted" or not record.transcript_id:
                    raise ValueError("Archived report identity changed")
                archive=await tickets.private_archive_channel(guild)
                receipt=await archive.fetch_message(record.transcript_id)
                url=f"{tickets.viewer_origin}/tickets/{n}"
                if receipt.author.id!=guild.me.id or not any(getattr(c,"url",None)==url and getattr(c,"label",None)=="View Transcript" for row in receipt.components for c in row.children):
                    raise ValueError("Verified receipt link unavailable")
                embed=report_transcript_card(n,receipt.jump_url)
                thread_id=await asyncio.to_thread(self.store.member_thread,member_id)
                thread=None
                if thread_id:
                    thread=await guild.fetch_channel(thread_id)
                    if not await safe_archive_rename(chat,thread.id,thread.name):
                        raise ValueError("Private conduct destination unavailable")
                if marker:
                    if thread is None or not str(marker).isdecimal():
                        raise ValueError("Recorded report route requires review")
                    if await recorded_report_link_valid(thread,int(marker),guild.me.id,embed,url):
                        checks[key]=clock()
                        log.info("Conduct report transcript marker verified ticket=%s thread=%s link=%s",n,thread.id,marker)
                        continue
                    # Only an explicitly missing message is repaired; an edited
                    # or inaccessible message is not replaced or duplicated.
                data=await tickets.viewer_archive(n)
                if data is None:
                    raise ValueError("Archived report digest unavailable")
                from native_ticket_viewer import Transcript
                transcript=Transcript(data,n)
                if (transcript.manifest.get("kind")!="report" or transcript.manifest.get("owner_id")!=record.owner_id
                        or transcript.manifest.get("channel_id")!=record.channel_id):
                    raise ValueError("Archived report manifest mismatch")
                if thread is None:
                    try:
                        member=await guild.fetch_member(member_id)
                        if member.bot:
                            raise ValueError("Invalid report subject")
                        rsn=primary_rsn(member)
                        name=member.display_name if rsn=="Unlinked / verify manually" else rsn
                    except discord.NotFound:
                        # Don't guess a departed subject's name from another
                        # participant. Use only their own archived messages.
                        author=next((m for m in transcript.manifest["messages"] if m.get("author_id")==member_id),None)
                        if not author or not author.get("display_name"):
                            raise ValueError("Departed report subject name unavailable")
                        name=author["display_name"]
                    thread=await member_archive_thread(self.store,chat,member_id,name)
                existing=await find_verified_report_links(thread,guild.me.id,embed,url)
                if not existing and (thread.archived or thread.locked):
                    thread=await thread.edit(archived=False,locked=False)
                sent=existing[0] if existing else await thread.send(embed=embed,view=transcript_link_view(url),allowed_mentions=NONE)
                verified=await thread.fetch_message(sent.id)
                if not matches_report_transcript(verified,guild.me.id,embed,url):
                    raise ValueError("Conduct transcript link readback failed")
                self.store.legacy_status(key,verified.id)
                checks[key]=clock()
                log.info("Conduct report transcript linked and verified ticket=%s thread=%s receipt=%s link=%s",n,thread.id,receipt.id,verified.id)
            except Exception as exc:
                log.warning("Conduct report transcript link pending ticket=%s subject=%s reason=%s",n,member_id,type(exc).__name__)

    async def audit_conduct_transcripts(self,chat):
        """Restore specific preserved references; inventory unresolved older receipts, never guess."""
        tickets=self.bot.get_cog("NativeTicketCog")
        if not tickets or not tickets.production:
            raise ValueError("Native transcript verification unavailable")
        guild=chat.guild
        archive=await tickets.private_archive_channel(guild)
        unresolved=[]
        total=linked=restored=removed=blocked=0
        for row in self.store.canonical_threads():
            try:
                thread=await guild.fetch_channel(row["thread_id"])
                if not await safe_archive_rename(chat,thread.id,thread.name):
                    raise ValueError("Unsafe conduct archive")
                subject=clean_conduct_name(thread.name)
                messages=[m async for m in thread.history(limit=None,oldest_first=True)]
                total+=1
                current=set()
                original=set()
                dates=[]
                reports=0
                attached=0
                for msg in messages:
                    if msg.author.id!=guild.me.id:
                        continue
                    for card in msg.embeds:
                        if card.title in ("NOVUS | Warning","NOVUS | Strike","NOVUS | Conduct Report","NOVUS | Historical Report"):
                            reports+=1
                            if card.timestamp:
                                dates.append(card.timestamp)
                    attached+=sum(1 for a in msg.attachments if is_transcript_attachment(a) or re.fullmatch(r"novus-ticket-\d+\.zip",a.filename))
                    for ref in await transcript_references(guild,historical_body(legacy_record(msg))):
                        resolved=await verified_legacy_transcript_ref(guild,archive,ref)
                        if resolved:
                            current.add(resolved)
                    for saved in self.store.saved_metadata(msg.id):
                        try:
                            raw=json.loads(bytes(saved["payload"]))
                        except (ValueError,TypeError):
                            continue
                        if not isinstance(raw,dict):
                            continue
                        for ref in await transcript_references(guild,historical_body(raw)):
                            resolved=await verified_legacy_transcript_ref(guild,archive,ref)
                            if resolved:
                                original.add(resolved)
                missing=original-current
                duplicates=redundant_conduct_notes(messages,subject,guild.me.id)
                rename_notices=[m for m in messages if m.type==discord.MessageType.channel_name_change]
                was_archived,was_locked=thread.archived,thread.locked
                if missing or duplicates or rename_notices:
                    if was_archived or was_locked:
                        thread=await thread.edit(archived=False,locked=False)
                    try:
                        for url in sorted(missing):
                            embed=discord.Embed(title="NOVUS | Transcript",color=CHAMPAGNE,description=f"[Original report transcript]({url})")
                            sent=await thread.send(embed=embed,view=transcript_link_view(url),allowed_mentions=NONE)
                            verified=await thread.fetch_message(sent.id)
                            if not matches_report_transcript(verified,guild.me.id,embed,url):
                                raise ValueError("Restored transcript link readback failed")
                            current.add(url)
                            restored+=1
                        for msg in duplicates:
                            # Preserve original bytes and attribution before hiding
                            # only an attachment-free, redundant rendered note.
                            self.store.preserve_metadata(msg.id,f"redundant-conduct-note-{msg.id}.json",json.dumps(legacy_record(msg),ensure_ascii=False).encode())
                            await msg.delete()
                            removed+=1
                        cleared,denied=await remove_rename_notices(thread,rename_notices)
                        removed+=cleared
                        blocked+=denied
                    finally:
                        if was_archived or was_locked:
                            await thread.edit(archived=was_archived,locked=was_locked)
                if current or attached:
                    linked+=1
                if reports>len(current)+attached or not (current or attached):
                    unresolved.append((row["member_id"],thread.id,subject,dates,reports,len(current)+attached))
                log.info("Conduct transcript audit record thread=%s subject=%s reports=%s specific_links=%s transcript_files=%s",thread.id,row["member_id"],reports,len(current),attached)
            except Exception as exc:
                blocked+=1
                log.warning("Conduct transcript audit record blocked thread=%s reason=%s",row["thread_id"],type(exc).__name__)

        # Legacy receipts may be filed under a reporter's name, use a slug,
        # or be closed weeks after an incident. Search a bounded wider inventory.
        # Results are review leads only; no inferred links or disciplinary writes.
        candidates={r[0]:set() for r in unresolved}
        byte_budget=48*1024*1024
        scan_deadline=asyncio.get_running_loop().time()+120
        def scan_time_left():
            return max(0,scan_deadline-asyncio.get_running_loop().time())
        scanned=attempted=downloaded=failed=skipped=threads_scanned=0
        async def inspect_receipt(msg):
            nonlocal byte_budget,scanned,attempted,downloaded,failed,skipped
            scanned+=1
            if not (msg.author.bot or msg.webhook_id):
                return
            possible=[r for r in unresolved if historical_receipt_window(msg.created_at,r[3])]
            if not possible:
                return
            raw=legacy_record(msg)
            for uid,_,subject,_,_,_ in possible:
                if legacy_reference_candidates(raw,subject,uid):
                    candidates[uid].add((msg.channel.id,msg.id,"receipt"))
                if any(legacy_identity_lead(a.filename,subject,uid) for a in msg.attachments):
                    candidates[uid].add((msg.channel.id,msg.id,"attachment filename"))
            for a in msg.attachments:
                if not re.search(r"\.(?:html?|txt)$",a.filename,re.I):
                    continue
                if scan_time_left()<=0 or attempted>=150 or not 0<a.size<=min(4*1024*1024,byte_budget):
                    skipped+=1
                    continue
                # Charge the advertised size even when a CDN read fails; total
                # attempts and bytes remain bounded across inaccessible files.
                attempted+=1
                byte_budget-=a.size
                try:
                    data=await asyncio.wait_for(a.read(),timeout=min(8,scan_time_left()))
                    if len(data)!=a.size:
                        failed+=1
                        continue
                    downloaded+=1
                    body=data.decode("utf-8",errors="replace")
                except (discord.HTTPException,TimeoutError,OSError):
                    failed+=1
                    continue
                for uid,_,subject,_,_,_ in possible:
                    if legacy_identity_lead(body,subject,uid,html_text=True):
                        candidates[uid].add((msg.channel.id,msg.id,"transcript text"))
        if unresolved:
            async for msg in archive.history(limit=1800):
                if not scan_time_left():
                    break
                await inspect_receipt(msg)
            transcript_threads={t.id:t for t in await guild.active_threads() if t.parent_id==archive.id}
            for private in (False,True):
                try:
                    async for t in archive.archived_threads(private=private,limit=500):
                        if not scan_time_left():
                            break
                        transcript_threads[t.id]=t
                except (discord.Forbidden,discord.HTTPException):
                    blocked+=1
            for t in sorted(transcript_threads.values(),key=lambda thread:thread.id,reverse=True):
                created=discord.utils.snowflake_time(t.id)
                relevant=[r for r in unresolved if historical_receipt_window(created,r[3])]
                if not relevant:
                    continue
                for uid,_,subject,_,_,_ in relevant:
                    if legacy_identity_lead(t.name,subject,uid):
                        candidates[uid].add((t.id,0,"thread name"))
                if not scan_time_left() or threads_scanned>=160 or scanned>=2600:
                    blocked+=1
                    continue
                threads_scanned+=1
                try:
                    async for msg in t.history(limit=min(60,2600-scanned)):
                        if not scan_time_left():
                            break
                        await inspect_receipt(msg)
                except (discord.Forbidden,discord.NotFound):
                    blocked+=1
        for uid,thread_id,subject,dates,reports,count in unresolved:
            # Multiple signals on one receipt should not crowd out other leads.
            # Prioritize actual transcript/filename hits over incidental mentions.
            grouped={}
            for cid,mid,kind in candidates[uid]:
                grouped.setdefault((cid,mid),set()).add(kind)
            priority={"transcript text":0,"attachment filename":1,"thread name":2,"receipt":3}
            ranked=sorted(((cid,mid,sorted(kinds)) for (cid,mid),kinds in grouped.items()),
                          key=lambda row:(min(priority[k] for k in row[2]),-len(row[2]),-row[1],-row[0]))
            log.info("Conduct transcript audit unresolved thread=%s subject=%s reports=%s verified_refs=%s candidate_count=%s candidates=%s",thread_id,uid,reports,count,len(ranked),ranked[:20])
        log.info("Conduct transcript search coverage receipts=%s threads=%s attempted=%s downloaded=%s unavailable=%s skipped=%s time_budget_exhausted=%s",scanned,threads_scanned,attempted,downloaded,failed,skipped,not bool(scan_time_left()))
        log.info("Conduct transcript audit complete records=%s with_transcript=%s restored_links=%s redundant_or_rename_removed=%s unresolved=%s blocked=%s",total,linked,restored,removed,len(unresolved),blocked)

    @commands.Cog.listener()
    async def on_raw_message_delete(self,payload):
        if payload.guild_id!=GUILD_ID:
            return
        guild=self.bot.get_guild(GUILD_ID)
        if guild is None:
            return
        log.info("Native audit delete event received channel=%s",payload.channel_id)
        ignored={1532825723511767246,MOD_CHAT_ID,1554662796979863592,1534250518107390067}
        try:
            channel=guild.get_channel_or_thread(payload.channel_id) or await guild.fetch_channel(payload.channel_id)
            parent=getattr(channel,"parent",None)
            if channel.id in ignored or getattr(channel,"parent_id",None) in ignored:
                return
            if any(getattr(c,"name","").casefold() in {"event-planning","event planning","audit logs","osrs updates"} for c in (channel,parent)):
                return
            message=payload.cached_message
            if message is not None and message.author.bot:
                return
            destination=await self.moderation_audit_destination(guild)
            if destination is None:
                return
            if message is None:
                description=f"Message deleted in <#{channel.id}>. Original author and content unavailable."
            else:
                description=f"**Message sent by {message.author.mention} deleted in <#{channel.id}>**\n\n{message.content or '(No text content)'}"
            embed=discord.Embed(description=description[:4096],colour=discord.Colour.red(),timestamp=datetime.now(timezone.utc))
            embed.set_footer(text=f"Message ID: {payload.message_id}")
            if message is not None:
                embed.set_author(name=str(message.author),icon_url=message.author.display_avatar.url)
                if message.attachments:
                    embed.add_field(name="Attachments",value="\n".join(a.filename for a in message.attachments)[:1024],inline=False)
            if destination.archived:
                await destination.edit(archived=False)
            files=[]
            if message is not None:
                for attachment in message.attachments[:10]:
                    if attachment.size>min(guild.filesize_limit,8*1024*1024):
                        continue
                    try:
                        files.append(await attachment.to_file(use_cached=True))
                    except (discord.HTTPException,OSError):
                        log.info("Native audit deleted attachment unavailable")
            try:
                await destination.send(embed=embed,files=files,allowed_mentions=NONE)
            except discord.HTTPException:
                if not files:
                    raise
                await destination.send(embed=embed,allowed_mentions=NONE)
            finally:
                for file in files:
                    file.close()
            log.info("Native audit deletion delivered")
        except Exception:
            log.exception("Native audit deletion delivery failed")

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self,payload):
        if payload.guild_id!=GUILD_ID:
            return
        from types import SimpleNamespace
        cached={m.id:m for m in payload.cached_messages}
        for message_id in sorted(payload.message_ids):
            await self.on_raw_message_delete(SimpleNamespace(guild_id=payload.guild_id,channel_id=payload.channel_id,message_id=message_id,cached_message=cached.get(message_id)))

    @commands.Cog.listener()
    async def on_message_edit(self,before,after):
        if (after.guild is None or after.guild.id!=GUILD_ID or after.author.bot
                or before.content==after.content):
            return
        channel=after.channel
        ignored={1532825723511767246,MOD_CHAT_ID,1554662796979863592,1534250518107390067}
        if channel.id in ignored or getattr(channel,"parent_id",None) in ignored:
            return
        if any(getattr(c,"name","").casefold() in {"event-planning","event planning","audit logs","osrs updates"} for c in (channel,getattr(channel,"parent",None))):
            return
        try:
            destination=await self.moderation_audit_destination(after.guild)
            embed=discord.Embed(description=f"**Message edited by {after.author.mention} in {channel.mention}**",
                colour=discord.Colour.orange(),timestamp=after.edited_at or datetime.now(timezone.utc))
            embed.add_field(name="Before",value=(before.content or "(No text content)")[:1024],inline=False)
            embed.add_field(name="After",value=(after.content or "(No text content)")[:1024],inline=False)
            embed.add_field(name="Source",value=f"[Jump to message]({after.jump_url})",inline=False)
            embed.set_footer(text=f"Message ID: {after.id}")
            if destination.archived:
                await destination.edit(archived=False)
            await destination.send(embed=embed,allowed_mentions=NONE)
            log.info("Native audit edit delivered")
        except Exception:
            log.exception("Native audit edit delivery failed")

    async def council_log_destination(self,guild,name,*,create_if_missing=True):
        if guild.id!=GUILD_ID or name not in {"Audit Logs","OSRS Updates"}:
            raise ValueError("Unexpected Council log destination")
        council=await guild.fetch_channel(1532825723511767246)
        if not isinstance(council,discord.TextChannel) or council.permissions_for(guild.default_role).view_channel:
            raise ValueError("Council log parent is not restricted")
        allowed={ROLE_IDS["council"],ROLE_IDS["founder"]}
        # Reject role-based access that could expose the public thread even to uncached members.
        for role in guild.roles:
            if (role.id not in allowed and not role.is_bot_managed()
                    and not role.permissions.administrator and council.permissions_for(role).view_channel):
                raise ValueError(f"Unexpected Council viewer role: {role.id}")
        def unauthorized(member):
            return (not member.bot and not member.guild_permissions.administrator
                    and not any(role.id in allowed for role in member.roles)
                    and council.permissions_for(member).view_channel)
        if any(unauthorized(member) for member in guild.members):
            raise ValueError("Council parent visible to non-Council members")
        for target,overwrite in council.overwrites.items():
            if isinstance(target,discord.Role) or overwrite.view_channel is not True:
                continue
            member=guild.get_member(target.id)
            if member is None:
                try:
                    member=await guild.fetch_member(target.id)
                except discord.NotFound:
                    continue
            if unauthorized(member):
                raise ValueError("Unexpected direct Council viewer")
        async with self.audit_lock:
            candidates={t.id:t for t in await guild.active_threads()
                        if t.parent_id==council.id and t.name==name and not t.is_private()}
            async for t in council.archived_threads(limit=None):
                if t.name==name and not t.is_private():
                    candidates[t.id]=t
            if len(candidates)>1:
                raise ValueError(f"Multiple Council {name} threads")
            destination=next(iter(candidates.values()),None)
            if destination is None:
                if not create_if_missing:
                    raise ValueError(f"Existing Council {name} thread not found")
                destination=await council.create_thread(name=name,type=discord.ChannelType.public_thread,
                    auto_archive_duration=1440,reason="Native Council logging")
            if destination.parent_id!=council.id or destination.is_private():
                raise ValueError("Council log destination mismatch")
            return destination

    async def moderation_audit_destination(self,guild):
        return await self.council_log_destination(guild,"Audit Logs")

    @commands.Cog.listener()
    async def on_audit_log_entry_create(self,entry):
        if entry.guild.id!=GUILD_ID or entry.user is None or entry.user.bot:
            return
        action=entry.action.name
        labels={"ban":"Member banned","unban":"Member unbanned","kick":"Member kicked","role_create":"Role created","role_update":"Role updated","role_delete":"Role deleted","channel_create":"Channel created","channel_update":"Channel updated","channel_delete":"Channel deleted","overwrite_create":"Channel permissions created","overwrite_update":"Channel permissions updated","overwrite_delete":"Channel permissions removed","guild_update":"Server updated","member_role_update":"Member roles changed","invite_create":"Invite created","invite_delete":"Invite deleted"}
        if action=="member_update":
            before=entry.before
            after=entry.after
            if hasattr(after,"timed_out_until"):
                labels[action]="Member timed out" if after.timed_out_until else "Member timeout removed"
            elif hasattr(after,"nick"):
                labels[action]="Nickname changed"
        if action not in labels:
            return
        try:
            destination=await self.moderation_audit_destination(entry.guild)
            if destination is None:
                return
            target=entry.target
            target_id=getattr(target,"id",None)
            target_label=getattr(target,"mention",None) or str(target)
            colour=discord.Colour.red() if action in {"ban","kick"} or action.endswith("delete") else discord.Colour.green() if action=="unban" or action.endswith("create") else discord.Colour.orange()
            embed=discord.Embed(description=f"**{labels[action]}: {target_label}**\nBy {entry.user.mention}",colour=colour,timestamp=entry.created_at)
            changes=[]
            for key,value in entry.after:
                if key in {"permissions","allow","deny"} and isinstance(value,discord.Permissions):
                    previous=getattr(entry.before,key,discord.Permissions.none())
                    if isinstance(previous,discord.Permissions):
                        changes.extend(f"{key}: {name} {'enabled' if enabled else 'disabled'}" for name,enabled in value if getattr(previous,name,None)!=enabled)
                elif key in {"name","nick","timed_out_until","slowmode_delay","nsfw","topic"}:
                    changes.append(f"{key}: {getattr(entry.before,key,None)} → {value}")
            if action=="member_role_update":
                added=getattr(entry.after,"roles",[]) or []
                removed=getattr(entry.before,"roles",[]) or []
                changes.extend(f"Added: {role.name}" for role in added)
                changes.extend(f"Removed: {role.name}" for role in removed)
            if changes:
                embed.add_field(name="Changes",value="\n".join(changes)[:1024],inline=False)
            if entry.reason:
                embed.add_field(name="Reason",value=entry.reason[:1024],inline=False)
            embed.set_author(name=str(entry.user),icon_url=entry.user.display_avatar.url)
            embed.set_footer(text=f"Target ID: {target_id or 'Unknown'} | Audit ID: {entry.id}")
            if destination.archived:
                await destination.edit(archived=False)
            await destination.send(embed=embed,allowed_mentions=NONE)
            log.info("Native moderation audit delivered action=%s",action)
        except Exception:
            log.exception("Native moderation audit delivery failed")

    @commands.Cog.listener("on_message")
    async def on_audit_invite_message(self,message):
        if message.guild is None or message.guild.id!=GUILD_ID or message.author.bot:
            return
        channel=message.channel
        ignored={1532825723511767246,MOD_CHAT_ID,1554662796979863592,1534250518107390067}
        if channel.id in ignored or getattr(channel,"parent_id",None) in ignored:
            return
        if any(getattr(c,"name","").casefold() in {"event-planning","event planning","audit logs","osrs updates"} for c in (channel,getattr(channel,"parent",None))):
            return
        invites=re.findall(r"(?:https?://)?(?:discord\.gg/|discord(?:app)?\.com/invite/)[A-Za-z0-9-]+",message.content,re.I)
        if not invites:
            return
        try:
            destination=await self.moderation_audit_destination(message.guild)
            if destination is None:
                return
            embed=discord.Embed(description=f"**Invite posted by {message.author.mention} in {channel.mention}**\n"+ "\n".join(dict.fromkeys(invites))[:3000]+f"\n[Jump to message]({message.jump_url})",colour=discord.Colour.orange(),timestamp=message.created_at)
            embed.set_author(name=str(message.author),icon_url=message.author.display_avatar.url)
            embed.set_footer(text=f"Message ID: {message.id}")
            if destination.archived:
                await destination.edit(archived=False)
            await destination.send(embed=embed,allowed_mentions=NONE)
            log.info("Native audit invite delivered")
        except Exception:
            log.exception("Native audit invite delivery failed")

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
                previous_thread=self.store.member_thread(member.id)
                thread=await member_archive_thread(self.store,chat,member.id,name)
                if previous_thread is None and not any([m.type!=discord.MessageType.channel_name_change
                        async for m in thread.history(limit=None)]):
                    self.store.legacy_status(f"conduct_order_v1:{thread.id}","1")
                ordered=bool(self.store.legacy_status(f"conduct_order_v1:{thread.id}"))
                # No role/user mentions or invites: only current Manage Threads holders can see the case.
                refs=await transcript_references(interaction.guild,embed.description)
                if refs and ordered:
                    for start in range(0,len(refs),20):
                        await thread.send(embed=transcript_card(refs[start:start+20]),allowed_mentions=NONE)
                    embed=polish_conduct_card(embed,refs=refs)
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
                row=self.store.record(interaction.id,member.id,kind,interaction.user.id,thread.id,sent.id,split_evidence=bool(attachments and ordered))
            except sqlite3.Error:
                log.exception("Member review case %s needs ledger reconciliation",thread.id)
                await interaction.followup.send("Private case created, but ledger write failed. Contact Council before resubmitting.",ephemeral=True)
                return
            try:
                if attachments and ordered:
                    await split_new_case_evidence(self.store,thread,sent)
                    self.store.legacy_status(f"conduct_split_pending:{interaction.id}","done")
                await remove_rename_notices(thread)
            except (ValueError,OSError,discord.HTTPException,sqlite3.Error):
                log.exception("New conduct evidence formatting pending; original retained")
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

    @commands.Cog.listener()
    async def on_message(self,message):
        if (message.guild is None or message.guild.id!=GUILD_ID
                or message.type!=discord.MessageType.channel_name_change
                or not isinstance(message.channel,discord.Thread)
                or message.channel.parent_id!=MOD_CHAT_ID
                or not message.channel.is_private()
                or message.channel.owner_id!=message.guild.me.id
                or message.channel.id not in self.store.archive_thread_ids()
                or not message.channel.name.endswith(" | Conduct Record")):
            return
        try:
            await message.delete()
        except discord.HTTPException:
            log.info("Discord did not permit removal of a conduct rename notice")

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

    @tasks.loop(seconds=45)
    async def sync_council_history(self):
        """Remove verified imported duplicates; never copy or remove source messages."""
        guild=self.bot.get_guild(GUILD_ID)
        if guild is None:
            return
        for source_id,destination_id,destination_name in (
                (1554662796979863592,1582873012301201548,"Audit Logs"),
                (1534250518107390067,1582873022476320848,"OSRS Updates")):
            prefix=f"council_history_v1:{source_id}:{destination_id}"
            if self.store.legacy_status(prefix+":cleanup_complete"):
                continue
            try:
                destination=await self.council_log_destination(guild,destination_name)
                if destination.id!=destination_id:
                    raise ValueError("Council archive destination changed; stop cleanup")
                source=await guild.fetch_channel(source_id)
                if (not isinstance(source,discord.TextChannel) or source.guild.id!=GUILD_ID
                        or source.id in {destination.parent_id,MOD_CHAT_ID,destination.id}):
                    raise ValueError("Unexpected Council archive source")
                await cleanup_council_history_batch(self.store,source,destination,guild.me.id,prefix)
            except (ValueError,OSError,discord.DiscordException,sqlite3.Error):
                log.exception("Council %s duplicate cleanup blocked; source retained",destination_name)

    @sync_council_history.before_loop
    async def before_council_history(self):
        await self.bot.wait_until_ready()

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
                await self._sync_report_transcripts(chat)
                if os.getenv("NATIVE_CONDUCT_TRANSCRIPT_AUDIT")=="true" and not getattr(self,"_conduct_transcript_audit_done",False):
                    self._conduct_transcript_audit_done=True
                    try:
                        await self.audit_conduct_transcripts(chat)
                    except Exception:
                        log.exception("Conduct transcript audit incomplete; no uncertain link published")
                for row in self.store.pending():
                    await self.notify(chat,row)
                try:
                    await sanitize_review_alerts(self.store,chat)
                    await migrate_legacy_reviews(self.store,chat)
                    await refresh_archive_titles(self.store,chat)
                    await clean_archive_messages(self.store,chat)
                    await final_conduct_cleanup(self.store,chat)
                    await organize_conduct_records(self.store,chat)
                    if not getattr(self,"_cutover_audit_attempted",False):
                        self._cutover_audit_attempted=True
                        try:
                            await audit_legacy_cutover(self.store,chat)
                        except (ValueError,KeyError,OSError,discord.HTTPException,sqlite3.Error):
                            log.exception("Legacy cutover audit BLOCKED; retain original forum")
                    for row in self.store.archive_rows():
                        pending=self.store.legacy_status(f"conduct_split_pending:{row['case_id']}")
                        if not pending or pending=="done":
                            continue
                        thread=await chat.guild.fetch_channel(row["thread_id"])
                        if not await safe_archive_rename(chat,thread.id,thread.name):
                            continue
                        archived,locked=thread.archived,thread.locked
                        if archived or locked:
                            thread=await thread.edit(archived=False,locked=False)
                        try:
                            message=await thread.fetch_message(int(pending))
                            await split_new_case_evidence(self.store,thread,message)
                            self.store.legacy_status(f"conduct_split_pending:{row['case_id']}","done")
                        finally:
                            if archived or locked:
                                await thread.edit(archived=archived,locked=locked)
                except (ValueError,OSError,asyncio.TimeoutError,discord.HTTPException,sqlite3.Error):
                    log.exception("Historical member review migration incomplete; originals retained")
            except (sqlite3.Error,discord.HTTPException):
                log.exception("Member review archive permission check or alert retry failed")

    @retry_alerts.before_loop
    async def before_retry(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(MemberReviews(bot))


