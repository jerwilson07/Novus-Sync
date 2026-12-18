"""Official OSRS announcement relay. Only authenticated channel-follow crossposts."""
import asyncio
import datetime as dt
import io
import logging
import re
import sqlite3
from collections import Counter
from types import SimpleNamespace
from urllib.parse import urlsplit, parse_qs
from zoneinfo import ZoneInfo

import discord
from discord.ext import commands, tasks

log = logging.getLogger(__name__)
GUILD = 1532817291048124466
FEED = 1554662796979863592
TRANSCRIPT_RECEIVER = 1533185114593427627
LEGACY_DEST = 1534250518107390067
DEST = 1582873022476320848
COUNCIL_PARENT = 1532825723511767246
# Historical importing was retired at this cutover; never replay earlier announcements.
COUNCIL_CUTOVER = dt.datetime(2026, 12, 17, 4, 32, tzinfo=dt.timezone.utc)
OSRS = 324132423636090880
NEWS = 615203531028168704
CHANGE = 1405134750821388479
SOURCES = {NEWS, CHANGE}
NOVUS_GOLD = 0xD2AA7A
TODAY = dt.date(2026, 12, 9)  # Explicit one-time backfill requested by owner.
NY = ZoneInfo("America/New_York")
HOLD = dt.timedelta(minutes=15)
URL = re.compile(r"https?://[^\s<>()\]]+", re.I)
ROLE = re.compile(r"<@&\d+>|@game[ \t]+news\b", re.I)


def clean(text):
    return ROLE.sub("", text or "").strip()


def official_links(text):
    result = set()
    for match in URL.findall(text):
        url = urlsplit(match.rstrip(".,;!?"))
        host = (url.hostname or "").lower()
        if host == "osrs.game" and url.path.strip("/"):
            result.add("short:" + url.path.rstrip("/").casefold())
            continue
        if host not in {"oldschool.runescape.com", "secure.runescape.com", "www.runescape.com", "runescape.com"}:
            continue
        path = url.path.rstrip("/").lower()
        if "/news/" in path and path.split("/news/", 1)[1]:
            result.add("news/" + path.split("/news/", 1)[1])
        elif "m=news" in path and parse_qs(url.query).get("id"):
            result.add("id:" + parse_qs(url.query)["id"][0])
    return result


def headline(text):
    for line in clean(text).splitlines():
        line = re.sub(r"[\W_]+", " ", URL.sub("", line)).strip().casefold()
        if len(line.split()) >= 4:
            return line
    return ""


def overlaps(a, b):
    if a["source"] == b["source"]:
        return False
    if abs(a["time"] - b["time"]) > dt.timedelta(hours=12):
        return False
    if a["links"] & b["links"]:
        return True
    title = headline(a["body"])
    if title and title == headline(b["body"]):
        return True
    news, changes = (a, b) if a["source"] == NEWS else (b, a)
    local = changes["time"].astimezone(NY)
    date_title = re.search(r"(?im)^\s*#*\s*\**Changelog\s*[-–|:]\s*([A-Za-z]+)\s+(\d{1,2})(?:st|nd|rd|th)?\b", changes["body"])
    return bool(date_title and date_title[1].casefold() == local.strftime("%B").casefold()
                and int(date_title[2]) == local.day
                and news["time"].astimezone(NY).date() == local.date()
                and ("update" in news["body"].casefold() or news["links"])
                and abs(news["time"] - changes["time"]) < dt.timedelta(hours=2))


def group_records(records):
    """One changelog group per local date; preserve each original source section.

    Game news remains separate unless exactly one group overlaps its content.
    Do not merge multiple news announcements merely because they share a date.
    """
    groups = []
    daily = {}
    ordered = sorted(records, key=lambda r: r["time"])
    for item in ordered:
        if item["source"] == CHANGE:
            day = item["time"].astimezone(NY).date()
            daily.setdefault(day, []).append(item)
    groups.extend(daily.values())
    for item in ordered:
        if item["source"] != NEWS:
            continue
        matches = [g for g in daily.values()
                   if not any(r["source"] == NEWS for r in g)
                   and any(overlaps(r, item) for r in g)]
        if len(matches) == 1:
            matches[0].append(item)
        else:
            groups.append([item])
    return sorted(groups, key=lambda g: min(r["time"] for r in g))


def daily_batches(records):
    """Separate news announcements from the single daily changelog batch."""
    days = {}
    for item in sorted(records, key=lambda r: r["time"]):
        day = item["time"].astimezone(NY).date()
        news, changes = days.setdefault(day, ([], []))
        (news if item["source"] == NEWS else changes).append(item)
    return [(day, *days[day]) for day in sorted(days)]


def changelog_title(day):
    n = day.day
    suffix = "th" if 11 <= n % 100 <= 13 else {1:"st", 2:"nd", 3:"rd"}.get(n % 10, "th")
    return f"Changelog | {day:%B} {n}{suffix}"


def render_group(group):
    sections = []
    for rec in sorted(group, key=lambda r: r["source"] != NEWS):
        body = clean(rec["body"])
        # Do not reformat links or strip differing paragraphs.
        if body and body not in sections:
            if sections and rec["source"] == CHANGE:
                sections.append("**Game changelog**")
            sections.append(body)
    return "\n\n".join(sections)


def self_test():
    time = dt.datetime(2026, 12, 9, tzinfo=dt.timezone.utc)
    a = {"source": NEWS, "time": time, "body": "@Game News\n**Update** [Read](https://oldschool.runescape.com/news/test?x=1)"}
    b = {"source": CHANGE, "time": time, "body": "**Details** [Patch](https://oldschool.runescape.com/news/test?x=2)"}
    c = {"source": CHANGE, "time": time, "body": "Unrelated maintenance [Read](https://oldschool.runescape.com/news/other)"}
    for item in (a, b, c):
        item["links"] = official_links(item["body"])
    assert overlaps(a, b) and not overlaps(a, c)
    assert len(group_records([a, b, c])) == 1  # Same-day changelog sections share a thread.
    tomorrow = dict(c, time=time + dt.timedelta(days=1))
    assert len(group_records([a, b, tomorrow])) == 2
    result = render_group([a, b])
    assert "[Read](https://oldschool.runescape.com/news/test?x=1)" in result
    assert "[Patch](https://oldschool.runescape.com/news/test?x=2)" in result
    assert "@Game News" not in result
    assert clean("<@&123> **Update**") == "**Update**"
    late_news = dict(a, time=time + dt.timedelta(minutes=20))
    batches = daily_batches([c, late_news, b, a])
    assert len(batches) == 1 and batches[0][1] == [a, late_news] and batches[0][2] == [c, b]


def record(message):
    ref = message.reference
    # Crosspost metadata is populated by Discord, not by the webhook author.
    if not message.webhook_id or not message.flags.is_crossposted or not ref:
        return None
    if ref.guild_id != OSRS or ref.channel_id not in SOURCES or not ref.message_id:
        return None
    return source_record(message, str(ref.message_id), ref.channel_id,
                         discord.utils.snowflake_time(ref.message_id))


def source_body(message, *, sanitize=True):
    body = clean(message.content) if sanitize else (message.content or "")
    extras = []
    for row in message.components:
        for button in getattr(row, "children", []):
            url = getattr(button, "url", None)
            if url and url not in body and not any(url in e for e in extras):
                label = getattr(button, "label", None) or "Read more"
                extras.append(f"[{label}]({url})")
    for embed in message.embeds:
        if embed.type != "rich" and embed.url and embed.url not in body and not any(embed.url in e for e in extras):
            extras.append(embed.url)
    if extras:
        body = "\n".join(filter(None, (body, *extras)))
    return clean(body) if sanitize else body


def source_record(message, key, source, published):
    body = source_body(message)
    all_text = body + "\n" + "\n".join(str(e.to_dict()) for e in message.embeds)
    return {"key": key, "source": source, "time": published,
            "body": body, "links": official_links(all_text), "message": message}


class OSRSNewsRelay(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.db = sqlite3.connect("osrs_news_relay.db")
        self.db.execute("CREATE TABLE IF NOT EXISTS relayed (source_key TEXT PRIMARY KEY, post_id INTEGER NOT NULL)")
        self.db.execute("CREATE TABLE IF NOT EXISTS relay_settings (name TEXT PRIMARY KEY, value TEXT NOT NULL)")
        self.initialize_council_queue()
        self.db.commit()
        self.last_preflight = None
        self.scan.start()

    def cog_unload(self):
        self.scan.cancel()
        self.db.close()

    async def subscriptions(self, channel):
        try:
            hooks = await channel.webhooks()
        except discord.HTTPException:
            return None
        return {h.source_channel.id for h in hooks
                if h.type == discord.WebhookType.channel_follower
                and getattr(h.source_guild, "id", None) == OSRS
                and getattr(h.source_channel, "id", None) in SOURCES}

    async def history(self, channel, after):
        records = []
        async for message in channel.history(limit=500, after=after, oldest_first=True):
            item = record(message)
            if item:
                records.append(item)
        return records

    def get_setting(self, name):
        row = self.db.execute("SELECT value FROM relay_settings WHERE name=?", (name,)).fetchone()
        return row[0] if row else None

    def setting(self, name, value):
        self.db.execute("INSERT OR REPLACE INTO relay_settings VALUES (?,?)", (name, value))
        self.db.commit()

    def post_id(self, key):
        row = self.db.execute("SELECT post_id FROM relayed WHERE source_key=?", (key,)).fetchone()
        return row[0] if row else None

    @tasks.loop(seconds=90)
    async def scan(self):
        try:
            await self.run_scan()
        except Exception:
            log.exception("OSRS news relay scan failed")

    @scan.before_loop
    async def before_scan(self):
        await self.bot.wait_until_ready()

    def initialize_council_queue(self):
        self.db.execute("""CREATE TABLE IF NOT EXISTS council_relay_pending (
            source_key TEXT PRIMARY KEY, feed_message_id INTEGER NOT NULL,
            source_channel INTEGER NOT NULL, published_at TEXT NOT NULL,
            feed_channel_id INTEGER NOT NULL DEFAULT 1554662796979863592)""")
        columns = {r[1] for r in self.db.execute("PRAGMA table_info(council_relay_pending)")}
        if "feed_channel_id" not in columns:
            self.db.execute(f"ALTER TABLE council_relay_pending ADD COLUMN feed_channel_id INTEGER NOT NULL DEFAULT {FEED}")
        self.db.execute("""CREATE TABLE IF NOT EXISTS council_receiver_cleanup (
            message_id INTEGER PRIMARY KEY, source_key TEXT NOT NULL, source_channel INTEGER NOT NULL)""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS public_relay_pending (
            source_key TEXT PRIMARY KEY, feed_message_id INTEGER NOT NULL,
            council_message_id INTEGER NOT NULL, source_channel INTEGER NOT NULL,
            published_at TEXT NOT NULL, post_id INTEGER)""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS direct_public_receipts (
            source_key TEXT PRIMARY KEY, parent_id INTEGER NOT NULL, thread_id INTEGER,
            source_channel INTEGER NOT NULL, published_at TEXT NOT NULL)""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS direct_changelog_moves (
            old_parent_id INTEGER PRIMARY KEY, new_parent_id INTEGER, thread_id INTEGER NOT NULL,
            day TEXT NOT NULL)""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS direct_public_parts (
            source_key TEXT NOT NULL, part_index INTEGER NOT NULL, message_id INTEGER NOT NULL,
            PRIMARY KEY(source_key,part_index))""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS council_intake_parts (
            source_key TEXT NOT NULL, part_index INTEGER NOT NULL, message_id INTEGER NOT NULL,
            PRIMARY KEY(source_key,part_index))""")

    async def enqueue_council_feed(self, feed):
        if feed.id not in (FEED, TRANSCRIPT_RECEIVER):
            raise ValueError("Unapproved OSRS intake receiver")
        # Each receiver has its own checkpoint while both follow integrations may
        # coexist. Deduplication remains keyed on the original OSRS message ID.
        cursor_key = ("council_feed_cursor_v1" if feed.id == FEED
                      else "transcript_receiver_cursor_v1")
        cursor = int(self.get_setting(cursor_key) or
                     discord.utils.time_snowflake(COUNCIL_CUTOVER))
        batch = [message async for message in feed.history(
            limit=500, after=discord.Object(id=cursor), oldest_first=True)]
        if not batch:
            return
        with self.db:
            for message in batch:
                item = record(message)
                if not item or item["time"] < COUNCIL_CUTOVER:
                    continue
                if self.post_id(item["key"]) is None:
                    self.db.execute("""INSERT INTO council_relay_pending
                        (source_key,feed_message_id,source_channel,published_at,feed_channel_id)
                        VALUES (?,?,?,?,?)
                        ON CONFLICT(source_key) DO UPDATE SET
                            feed_message_id=excluded.feed_message_id,
                            feed_channel_id=excluded.feed_channel_id
                        WHERE excluded.feed_channel_id=? AND
                            council_relay_pending.feed_channel_id=?""",
                        (item["key"],message.id,item["source"],item["time"].isoformat(),
                         feed.id,TRANSCRIPT_RECEIVER,FEED))
                if feed.id == TRANSCRIPT_RECEIVER:
                    self.db.execute("INSERT OR IGNORE INTO council_receiver_cleanup VALUES (?,?,?)",
                                    (message.id,item["key"],item["source"]))
            self.db.execute("INSERT OR REPLACE INTO relay_settings VALUES (?, ?)",
                            (cursor_key, str(max(m.id for m in batch))))

    async def deliver_council_pending(self, feed, dest, now):
        """No nested threads, no legacy edits, and no historical archive imports."""
        rows = self.db.execute(
            "SELECT source_key,feed_message_id,source_channel,published_at "
            "FROM council_relay_pending WHERE feed_channel_id=? ORDER BY published_at,source_key",
            (feed.id,)).fetchall()
        items = []
        for key, feed_id, source_channel, published in rows:
            prior = self.post_id(key)
            if prior is not None:
                if prior > 0:
                    with self.db:
                        self.db.execute("DELETE FROM council_relay_pending WHERE source_key=?", (key,))
                else:
                    log.warning("OSRS Council relay: pending source %s requires delivery reconciliation", key)
                continue
            try:
                message = await feed.fetch_message(feed_id)
            except discord.NotFound:
                log.warning("OSRS Council relay: original feed message unavailable source=%s; retaining queue", key)
                continue
            item = record(message)
            if (not item or item["key"] != key or item["source"] != source_channel or
                    item["time"] < COUNCIL_CUTOVER or
                    item["time"] != dt.datetime.fromisoformat(published)):
                log.warning("OSRS Council relay: source provenance changed source=%s; retaining queue", key)
                continue
            items.append(item)

        for day, news, changes in daily_batches(items):
            for item in news + changes:
                key = item["key"]
                if self.post_id(key) is not None:
                    continue
                # A persisted negative reservation prevents duplicate retransmission if
                # the process dies after Discord accepts a post but before commit.
                with self.db:
                    self.db.execute("INSERT INTO relayed VALUES (?, -1)", (key,))
                try:
                    if dest.archived:
                        dest = await dest.edit(archived=False)
                    parts = await self.send_intake(dest, item)
                    posted = parts[0]
                except Exception:
                    log.exception("OSRS Council relay: delivery uncertain source=%s; retained for reconciliation", key)
                    return
                with self.db:
                    self.db.execute("UPDATE relayed SET post_id=? WHERE source_key=?", (posted.id, key))
                    self.db.execute("DELETE FROM council_relay_pending WHERE source_key=?", (key,))
                    # Public delivery is gated on a successful Council delivery.
                    # A separate durable reservation prevents replay across restarts.
                    self.db.execute("INSERT OR IGNORE INTO public_relay_pending VALUES (?,?,?,?,?,NULL)",
                                    (key,item["message"].id,posted.id,item["source"],item["time"].isoformat()))
                    self.db.executemany("INSERT INTO council_intake_parts VALUES (?,?,?)",
                                        ((key, i, m.id) for i, m in enumerate(parts)))
                log.info("OSRS Council relay delivered source=%s thread=%s message=%s", key, dest.id, posted.id)

    async def get_public_changelog_parent(self, public, day):
        name = changelog_title(day)
        day_key = f"public_changelog_parent_v1:{day.isoformat()}"
        saved = self.get_setting(day_key)
        if saved:
            posted = await public.fetch_message(int(saved))
            if posted.author.id != self.bot.user.id or posted.content.strip() != name:
                raise ValueError("OSRS public relay: unexpected saved changelog parent")
            return posted
        # Recover a previously created daily card rather than making a duplicate
        # if the process stopped between Discord accepting the send and saving it.
        candidates = [m async for m in public.history(limit=200)
                      if m.author.id == self.bot.user.id and m.content.strip() == name
                      and not m.embeds and not m.attachments
                      and 0 <= (m.created_at.astimezone(NY).date()-day).days <= 7]
        if len(candidates) > 1:
            raise RuntimeError("OSRS public relay: ambiguous same-day changelog parents")
        posted = candidates[0] if candidates else await public.send(
            name, allowed_mentions=discord.AllowedMentions.none())
        self.setting(day_key, str(posted.id))
        return posted

    async def prepare_direct_attachments(self, message):
        """Download and verify all source attachments before reserving a public send."""
        files=[]
        try:
            for attachment in message.attachments:
                try:
                    file=await asyncio.wait_for(attachment.to_file(use_cached=True),timeout=30)
                except (discord.HTTPException,TimeoutError):
                    file=await asyncio.wait_for(attachment.to_file(use_cached=False),timeout=30)
                files.append(file)
                if file.fp.seek(0,2)!=attachment.size:
                    raise ValueError("OSRS direct relay: attachment size mismatch")
                file.fp.seek(0)
            return files
        except BaseException:
            for file in files:
                file.close()
            raise

    def pending_direct_news(self,day):
        """A known same-day news item must be delivered before its changelog."""
        return any(dt.datetime.fromisoformat(published).astimezone(NY).date()==day
                   for (published,) in self.db.execute(
                       "SELECT published_at FROM council_relay_pending WHERE feed_channel_id=? AND source_channel=?",
                       (TRANSCRIPT_RECEIVER,NEWS)))

    async def deliver_direct_pending(self, receiver, public, now=None):
        """Publish authenticated originals directly from transcripts; no Council dependency."""
        if receiver.id != TRANSCRIPT_RECEIVER or public.id != LEGACY_DEST:
            raise ValueError("OSRS direct relay: destination identity mismatch")
        now = now or discord.utils.utcnow()
        rows = self.db.execute(
            "SELECT source_key,feed_message_id,source_channel,published_at "
            "FROM council_relay_pending WHERE feed_channel_id=? ORDER BY published_at,source_key",
            (TRANSCRIPT_RECEIVER,)).fetchall()
        items = []
        for key, mid, source, published in rows:
            if self.post_id(key) is not None:
                log.warning("OSRS direct relay: source %s is reserved; retained for reconciliation",key)
                continue
            when = dt.datetime.fromisoformat(published)
            if now - when < HOLD:
                continue
            try:
                original = await receiver.fetch_message(mid)
            except discord.NotFound:
                log.warning("OSRS direct relay: source missing %s; retained",key)
                continue
            item = record(original)
            if (not item or original.id != mid or original.channel.id != TRANSCRIPT_RECEIVER
                    or item["key"] != key or item["source"] != source or item["time"] != when
                    or when < COUNCIL_CUTOVER):
                log.warning("OSRS direct relay: source changed %s; retained",key)
                continue
            items.append(item)
        for day, news, changes in daily_batches(items):
            for item in news + changes:
                key = item["key"]
                if self.post_id(key) is not None:
                    continue
                if item["source"]==CHANGE and self.pending_direct_news(day):
                    # Includes known news still in the hold window or awaiting a safe retry.
                    continue
                try:
                    files=await self.prepare_direct_attachments(item["message"])
                except (discord.HTTPException,OSError,ValueError,TimeoutError):
                    log.warning("OSRS direct relay: source media unavailable source=%s; will retry before publication",key)
                    continue
                try:
                    # No public write occurs before every attachment is available.
                    with self.db:
                        self.db.execute("INSERT INTO relayed VALUES (?, -1)",(key,))
                    thread = None
                    if item["source"] == NEWS:
                        parts = await self.send_source(public,item,return_parts=True,prepared_files=files)
                        parent = parts[0]
                    else:
                        parent = await self.get_public_changelog_parent(public,day)
                        thread = await self.changelog_thread(public,parent,changelog_title(day))
                        parts = await self.send_source(thread,item,changelog=True,return_parts=True,prepared_files=files)
                        await self.link_changelog(parent,thread)
                    if not parts:
                        raise RuntimeError("OSRS direct relay: no public delivery parts")
                    with self.db:
                        self.db.execute("INSERT INTO direct_public_receipts VALUES (?,?,?,?,?)",
                            (key,parent.id,thread.id if thread else None,item["source"],item["time"].isoformat()))
                        self.db.executemany("INSERT INTO direct_public_parts VALUES (?,?,?)",
                            ((key,i,m.id) for i,m in enumerate(parts)))
                        self.db.execute("UPDATE relayed SET post_id=? WHERE source_key=?",(parent.id,key))
                        self.db.execute("DELETE FROM council_relay_pending WHERE source_key=?",(key,))
                    log.info("OSRS direct relay delivered source=%s public=%s thread=%s",
                             key,parent.id,thread.id if thread else None)
                except Exception:
                    log.exception("OSRS direct relay: delivery uncertain source=%s; original retained",key)
                    return
                finally:
                    for file in files:
                        file.close()

    @staticmethod
    def matches_daily_changelog(message, bot_id, title, url):
        links=[getattr(b,"url",None) for row in message.components for b in getattr(row,"children",())]
        return (message.channel.id == LEGACY_DEST and message.author.id == bot_id
                and message.content.strip() == title and not message.embeds
                and not message.attachments and links == [url])

    async def finish_direct_changelog_moves(self, public):
        """Remove only the obsolete bot-created link after verifying its replacement."""
        rows=self.db.execute("SELECT old_parent_id,new_parent_id,thread_id,day FROM direct_changelog_moves WHERE new_parent_id IS NOT NULL").fetchall()
        for old_id,new_id,thread_id,day_text in rows:
            title=changelog_title(dt.date.fromisoformat(day_text))
            url=f"https://discord.com/channels/{GUILD}/{thread_id}"
            try:
                new=await public.fetch_message(new_id)
                if not self.matches_daily_changelog(new,self.bot.user.id,title,url):
                    continue
                try:
                    old=await public.fetch_message(old_id)
                except discord.NotFound:
                    old=None
                if old is not None:
                    if not self.matches_daily_changelog(old,self.bot.user.id,title,url):
                        continue
                    await old.delete()
            except discord.HTTPException:
                log.warning("OSRS changelog order: old link cleanup pending parent=%s",old_id)
                continue
            with self.db:
                self.db.execute("DELETE FROM direct_changelog_moves WHERE old_parent_id=?",(old_id,))
            log.info("OSRS changelog order: replaced link=%s with=%s thread=%s",old_id,new_id,thread_id)

    async def position_direct_changelogs(self, public):
        """Keep all same-day Game News above its one daily changelog card."""
        if public.id != LEGACY_DEST:
            raise ValueError("OSRS changelog order: wrong destination")
        await self.finish_direct_changelog_moves(public)
        news_by_day={}
        for published,latest in self.db.execute("""SELECT r.published_at, MAX(p.message_id)
            FROM direct_public_receipts r JOIN direct_public_parts p ON p.source_key=r.source_key
            WHERE r.source_channel=? GROUP BY r.source_key""",(NEWS,)):
            day=dt.datetime.fromisoformat(published).astimezone(NY).date()
            news_by_day[day]=max(latest,news_by_day.get(day,0))
        for day,last_news in sorted(news_by_day.items()):
            day_key=f"public_changelog_parent_v1:{day.isoformat()}"
            saved=self.get_setting(day_key)
            if not saved or int(saved)>last_news:
                continue
            old_id=int(saved)
            thread_id=self.get_setting(f"standalone_changelog:{old_id}")
            if not thread_id or not thread_id.isdigit():
                continue
            thread_id=int(thread_id)
            title=changelog_title(day)
            url=f"https://discord.com/channels/{GUILD}/{thread_id}"
            try:
                old=await public.fetch_message(old_id)
                thread=await self.bot.fetch_channel(thread_id)
            except discord.NotFound:
                continue
            if (not self.matches_daily_changelog(old,self.bot.user.id,title,url)
                    or not isinstance(thread,discord.Thread) or thread.id!=thread_id
                    or thread.parent_id!=LEGACY_DEST or thread.is_private() or thread.name!=title):
                log.warning("OSRS changelog order: unverified daily link parent=%s",old_id)
                continue
            prior=self.db.execute("SELECT old_parent_id FROM direct_changelog_moves WHERE old_parent_id=?",(old_id,)).fetchone()
            if prior:
                # A previous ambiguous send must not cause another card.
                candidates=[m async for m in public.history(limit=200)
                            if m.id>last_news and self.matches_daily_changelog(m,self.bot.user.id,title,url)]
                if len(candidates)!=1:
                    log.warning("OSRS changelog order: unresolved move parent=%s",old_id)
                    continue
                new=candidates[0]
            else:
                with self.db:
                    self.db.execute("INSERT INTO direct_changelog_moves VALUES (?,NULL,?,?)",
                                    (old_id,thread_id,day.isoformat()))
                view=discord.ui.View(timeout=None)
                view.add_item(discord.ui.Button(label="View Changelog",style=discord.ButtonStyle.link,url=url))
                try:
                    new=await public.send(title,view=view,allowed_mentions=discord.AllowedMentions.none())
                except discord.HTTPException:
                    log.warning("OSRS changelog order: ambiguous send; keeping original link=%s",old_id)
                    continue
            new=await public.fetch_message(new.id)
            if new.id<=last_news or not self.matches_daily_changelog(new,self.bot.user.id,title,url):
                log.warning("OSRS changelog order: replacement not verified parent=%s",old_id)
                continue
            with self.db:
                self.db.execute("UPDATE direct_changelog_moves SET new_parent_id=? WHERE old_parent_id=?",(new.id,old_id))
                self.db.execute("INSERT OR REPLACE INTO relay_settings VALUES (?,?)",(day_key,str(new.id)))
                self.db.execute("INSERT OR REPLACE INTO relay_settings VALUES (?,?)",(f"standalone_changelog:{new.id}",str(thread_id)))
                self.db.execute("""UPDATE relayed SET post_id=? WHERE source_key IN
                    (SELECT source_key FROM direct_public_receipts WHERE parent_id=? AND source_channel=?)
                    AND post_id=?""",(new.id,old_id,CHANGE,old_id))
                self.db.execute("UPDATE direct_public_receipts SET parent_id=? WHERE parent_id=? AND source_channel=?",
                                (new.id,old_id,CHANGE))
            await self.finish_direct_changelog_moves(public)

    async def cleanup_transcript_receiver(self, receiver, public):
        """Delete only authenticated originals after the complete public delivery is verified."""
        if receiver.id != TRANSCRIPT_RECEIVER or public.id != LEGACY_DEST:
            raise ValueError("Unexpected OSRS receiver cleanup channel")
        rows = self.db.execute("""SELECT c.message_id,c.source_key,c.source_channel,
                   r.parent_id,r.thread_id,r.published_at
            FROM council_receiver_cleanup c JOIN direct_public_receipts r
            ON c.source_key=r.source_key AND c.source_channel=r.source_channel
            ORDER BY c.message_id""").fetchall()
        for mid,key,source,parent_id,thread_id,published in rows:
            if self.post_id(key) != parent_id:
                continue
            part_ids = [r[0] for r in self.db.execute(
                "SELECT message_id FROM direct_public_parts WHERE source_key=? ORDER BY part_index",
                (key,))]
            if not part_ids:
                continue
            try:
                parent = await public.fetch_message(parent_id)
                if (parent.id != parent_id or parent.author.id != self.bot.user.id
                        or parent.channel.id != LEGACY_DEST):
                    continue
                if source == CHANGE:
                    if thread_id is None:
                        continue
                    thread = await self.bot.fetch_channel(thread_id)
                    name = changelog_title(dt.datetime.fromisoformat(published).astimezone(NY).date())
                    url = f"https://discord.com/channels/{GUILD}/{thread_id}"
                    links = [getattr(b,"url",None) for row in parent.components
                             for b in getattr(row,"children",())]
                    if (not isinstance(thread,discord.Thread) or thread.parent_id != LEGACY_DEST
                            or thread.is_private() or thread.name != name or thread.id != thread_id
                            or parent.content.strip() != name or links != [url]):
                        log.warning("OSRS receiver cleanup: changelog access unverified source=%s",key)
                        continue
                    target=thread
                elif source == NEWS and thread_id is None and part_ids[0] == parent_id:
                    target=public
                else:
                    continue
                parts=[await target.fetch_message(pid) for pid in part_ids]
            except discord.NotFound:
                log.warning("OSRS receiver cleanup: public post missing source=%s",key)
                continue
            if any(m.id != pid or m.author.id != self.bot.user.id or m.channel.id != target.id
                   for pid,m in zip(part_ids,parts)):
                log.warning("OSRS receiver cleanup: public proof invalid source=%s",key)
                continue
            try:
                original=await receiver.fetch_message(mid)
            except discord.NotFound:
                original=None
            if original is not None:
                item=record(original)
                if (original.id != mid or original.channel.id != TRANSCRIPT_RECEIVER or not item
                        or item["key"] != key or item["source"] != source
                        or item["time"].isoformat() != published):
                    log.warning("OSRS receiver cleanup: source changed; original retained source=%s",key)
                    continue
                originals=Counter((a.filename,a.size) for a in original.attachments)
                copied=Counter((a.filename,a.size) for m in parts for a in m.attachments)
                if originals-copied:
                    log.warning("OSRS receiver cleanup: public attachment copy incomplete; original retained source=%s",key)
                    continue
                try:
                    await original.delete()
                except discord.NotFound:
                    pass
                except discord.HTTPException:
                    log.warning("OSRS receiver cleanup: deletion failed source=%s; retaining",key)
                    continue
            with self.db:
                self.db.execute("DELETE FROM council_receiver_cleanup WHERE message_id=?",(mid,))
            log.info("OSRS receiver cleanup: verified public source=%s post=%s; transient copy removed",key,parent_id)

    async def deliver_public_pending(self, council, public, now=None):
        """Publish only authenticated announcements successfully delivered in Council."""
        if council.id != DEST or public.id != LEGACY_DEST:
            raise ValueError("OSRS public relay: destination identity mismatch")
        now = now or discord.utils.utcnow()
        rows = self.db.execute(
            "SELECT source_key,feed_message_id,council_message_id,source_channel,published_at,post_id "
            "FROM public_relay_pending ORDER BY published_at,source_key").fetchall()
        for key, feed_id, council_id, source_channel, published, prior in rows:
            if prior is not None:
                if prior < 0:
                    log.warning("OSRS public relay: source %s requires delivery reconciliation",key)
                continue
            if self.post_id(key) != council_id:
                log.warning("OSRS public relay: Council ledger mismatch source=%s",key)
                continue
            published_at = dt.datetime.fromisoformat(published)
            if now - published_at < HOLD:
                continue
            if (source_channel not in SOURCES or published_at < COUNCIL_CUTOVER
                    or discord.utils.snowflake_time(int(key)) != published_at):
                log.warning("OSRS public relay: invalid intake provenance source=%s", key)
                continue
            part_ids = [row[0] for row in self.db.execute(
                "SELECT message_id FROM council_intake_parts WHERE source_key=? ORDER BY part_index",
                (key,))]
            if not part_ids or part_ids[0] != council_id:
                # Older formatted intake cannot prove all content was stored. Do not
                # silently publish from the old feed or replay prior public posts.
                log.warning("OSRS public relay: incomplete Council intake source=%s; retained", key)
                continue
            try:
                parts = [await council.fetch_message(mid) for mid in part_ids]
            except discord.NotFound:
                log.warning("OSRS public relay: Council intake missing source=%s; retained", key)
                continue
            if any(m.id != mid or m.author.id != self.bot.user.id or m.channel.id != DEST
                   for mid, m in zip(part_ids, parts)):
                log.warning("OSRS public relay: Council intake provenance changed source=%s", key)
                continue
            # The Council thread is the authoritative content source. The feed IDs
            # above are authentication/audit metadata only; never reread the feed.
            snapshot = SimpleNamespace(
                content="".join(m.content for m in parts),
                components=[c for m in parts for c in m.components],
                embeds=[e for m in parts for e in m.embeds],
                attachments=[a for m in parts for a in m.attachments])
            item = source_record(snapshot, key, source_channel, published_at)
            if not (item["body"] or snapshot.attachments or snapshot.embeds):
                log.warning("OSRS public relay: empty Council intake source=%s; retained", key)
                continue
            # Reserve before any public write. An ambiguous send is deliberately
            # held for reconciliation rather than ever posting duplicate news.
            with self.db:
                self.db.execute("UPDATE public_relay_pending SET post_id=-1 WHERE source_key=? AND post_id IS NULL",(key,))
            try:
                if source_channel==NEWS:
                    posted=await self.send_source(public,item)
                else:
                    day=item["time"].astimezone(NY).date()
                    name=changelog_title(day)
                    day_key=f"public_changelog_parent_v1:{day.isoformat()}"
                    saved=self.get_setting(day_key)
                    if saved:
                        posted=await public.fetch_message(int(saved))
                        if posted.author.id!=self.bot.user.id:
                            raise ValueError("OSRS public relay: unexpected changelog parent")
                    else:
                        posted=await public.send(name,allowed_mentions=discord.AllowedMentions.none())
                        self.setting(day_key,str(posted.id))
                    thread=await self.changelog_thread(public,posted,name)
                    await self.send_source(thread,item,changelog=True)
                    await self.link_changelog(posted,thread)
            except Exception:
                log.exception("OSRS public relay: delivery uncertain source=%s; retained for reconciliation",key)
                return
            with self.db:
                self.db.execute("UPDATE public_relay_pending SET post_id=? WHERE source_key=?",(posted.id,key))
            log.info("OSRS public relay delivered source=%s council=%s public=%s",key,council_id,posted.id)

    async def run_scan(self):
        guild=self.bot.get_guild(GUILD)
        if guild is None:
            return
        receiver=guild.get_channel(TRANSCRIPT_RECEIVER)
        public=guild.get_channel(LEGACY_DEST)
        receiver_ready=(isinstance(receiver,discord.TextChannel) and receiver.id==TRANSCRIPT_RECEIVER)
        public_ready=(isinstance(public,discord.TextChannel) and public.id==LEGACY_DEST)
        incoming=await self.subscriptions(receiver) if receiver_ready else None
        if receiver_ready:
            perms=receiver.permissions_for(guild.me)
            receiver_ready=all(getattr(perms,name,False) for name in
                               ("view_channel","read_message_history","manage_messages"))
        if public_ready:
            perms=public.permissions_for(guild.me)
            public_ready=all(getattr(perms,name,False) for name in (
                "view_channel","send_messages","read_message_history","embed_links","attach_files",
                "create_public_threads","send_messages_in_threads"))
        legacy_pending=self.db.execute(
            "SELECT COUNT(*) FROM public_relay_pending WHERE post_id IS NULL OR post_id < 0").fetchone()[0]
        old_pending=self.db.execute(
            "SELECT COUNT(*) FROM council_relay_pending WHERE feed_channel_id!=?",
            (TRANSCRIPT_RECEIVER,)).fetchone()[0]
        state=(incoming,receiver_ready,public_ready,legacy_pending,old_pending)
        if state != self.last_preflight:
            log.info("OSRS direct relay preflight: transcripts=%s public=%s incoming=%s ready=%s legacy_pending=%s old_pending=%s",
                     TRANSCRIPT_RECEIVER,LEGACY_DEST,incoming,
                     receiver_ready and public_ready and incoming==SOURCES,legacy_pending,old_pending)
            self.last_preflight=state
        if not receiver_ready or not public_ready or not self.bot.intents.message_content:
            return
        await self.enqueue_council_feed(receiver)
        await self.deliver_direct_pending(receiver,public)
        try:
            await self.position_direct_changelogs(public)
        except discord.HTTPException:
            log.exception("OSRS changelog order: retry on next scan")
        await self.cleanup_transcript_receiver(receiver,public)
        # No dependence on the removed Council thread. Prior incomplete legacy
        # deliveries are deliberately retained for manual reconciliation.
        if legacy_pending or old_pending:
            log.warning("OSRS direct relay: legacy queue retained, pending=%s old=%s",legacy_pending,old_pending)
        await self.verify_existing_public_changelog(public)
        pending,reserved=self.db.execute("""SELECT COUNT(*),COUNT(CASE WHEN r.post_id=-1 THEN 1 END)
            FROM council_relay_pending p LEFT JOIN relayed r ON p.source_key=r.source_key
            WHERE p.feed_channel_id=?""",(TRANSCRIPT_RECEIVER,)).fetchone()
        cleanup=self.db.execute("SELECT COUNT(*) FROM council_receiver_cleanup").fetchone()[0]
        queue_state=(pending,reserved,cleanup)
        if queue_state!=getattr(self,"last_direct_queue_state",None):
            log.info("OSRS direct relay queue: pending=%s uncertain=%s cleanup_pending=%s",*queue_state)
            self.last_direct_queue_state=queue_state

    async def verify_existing_public_changelog(self, public):
        """Read-only check of the exact surviving December 16 public button."""
        if getattr(self,"dec16_public_verified",False):
            return
        try:
            parent=await public.fetch_message(1582755485029900339)
            thread=await self.bot.fetch_channel(1582716059507761293)
        except discord.NotFound:
            log.warning("OSRS Dec16 public changelog: existing button or thread missing")
            self.dec16_public_verified=True
            return
        url=f"https://discord.com/channels/{GUILD}/{thread.id}"
        links=[getattr(b,"url",None) for row in parent.components for b in getattr(row,"children",())]
        valid=(parent.author.id==self.bot.user.id and parent.channel.id==LEGACY_DEST
               and isinstance(thread,discord.Thread) and thread.parent_id==LEGACY_DEST
               and not thread.is_private() and thread.name=="Changelog | December 16th"
               and links==[url])
        log.info("OSRS Dec16 public changelog verification: parent=%s thread=%s valid=%s",parent.id,thread.id,valid)
        self.dec16_public_verified=True

    async def restyle_dec9(self, dest):
        if self.get_setting("dec9_complete_silent_v2"):
            return
        post_id = self.post_id("1580174211849388032")
        if post_id != 1580242249529303191:
            return
        message = await dest.fetch_message(post_id)
        if message.author.id != self.bot.user.id or not message.embeds:
            return
        extra = "**📱 New Player Mobile Updates**\n- We’ve disabled autocorrect and predictive text within the game wherever the in-game keyboard is used.\n  - While we’ve turned the function off within the game, some devices retain overall control of that function. So you may find that your device’s keyboard is still inputting those autocorrected words. This isn’t something we are able to act on, as some devices or keyboard providers don’t follow the app’s request.\n- We’ve added a step to Tutorial Island to introduce how to control the camera on mobile. You’ll only see this guide if you start Tutorial Island on mobile.\n- We’ve updated the Character name selection UI on Tutorial Island to make it clearer for new players, plus to prevent the keyboard covering important info on mobile. This only applies to Tutorial Island, and is shown on both mobile and desktop.\n- To give new adventurers more breathing room when they find themselves on Tutorial Island, all those UI boxes that are usually open and crowding the screen will now be closed by default.\n\n**📱 Android Picture in Picture**\n- Our open beta for Android Picture in Picture is here! It’s currently opt-in so we can monitor feedback and address any issues before we roll it out permanently.\n- Use the following commands in your chat box to enable/disable:\n  - `::pip-on`\n  - `::pip-off`\n- Reminder that some operating systems may overrule settings implemented in the game, which we’re unable to control.\n\n**🪦 The Graveyard**\n- Updated the clickboxes of various obstacles in the Prison of Ræun Agility course.\n  - Made the floating planks and the stepping stone pillars the actual clickboxes.\n  - Changed the clickboxes for larger obstacles, where you previously had to click between them:\n    - The boat hulls as a whole have been made clickable for the shipwreck obstacles.\n    - We’ve moved the gap clickboxes to the ledge you’re jumping to and updated the “jump-to” label to be more descriptive. We’ve also added some little visuals like footprints and icy trails to make it clearer where to click.\n\n**📚 The Fractured Archive**\n- The arrow projectiles now correctly target and hit Moia and the Archive Guardian, instead of her feet and his tentacles.\n- The Fractured Archive has been added to the Boss Kill section of the Adventure Log in the POH.\n- When Ocellus drops to 0HP, all players and spectators will now see it zero-out, not just the player making the final hit.\n- Gathering Sprites are no longer able to escape into the walls of the lobby mining area.\n- Rondache charges now correctly reset when teleporting, bringing it in-line with the behaviour of similar items like Zorya’s tome.\n- We updated a handful of TFA animations to be even more fitting for their environment.\n- The Obligator’s attack animations have been updated to function correctly in additional locations where they previously didn’t, such as at Nex against the icicles.\n- Fixed the base of The Smorks’ turret so that it no longer rotates.\n- Zorya’s tome’s VFX correctly plays when using the special attack in PvP.\n- Spectators heading into the loot room after a unique chest has been opened will now be able to see the unique item inside the chest, if it hasn’t been picked up yet.\n\n**🪦 Hardcore Worlds**\n- After dying in the Wilderness, you’ll no longer be able to enter there until you have regained a total level of 200, or until 3 days have passed.\n- Fixed an issue that was causing some Hardcore World death broadcasts not to appear."
        old = next((e.description for e in message.embeds if e.description and "**🔧 Other Changes**" in e.description), None)
        if not old:
            log.warning("OSRS news relay edit: existing changelog not found")
            return
        old = old[old.index("**🔧 Other Changes**"):]
        content = clean(message.content)
        # Discord permits 6000 aggregate embed characters and 2000 message
        # characters. Move the first whole section into message text if needed.
        sections = extra.split("\n\n")
        first = "\n\n".join(sections)
        if len(first) + len(old) > 6000:
            # Prefer preserving the entire changelog across the same message.
            moved = []
            while sections and len("\n\n".join(sections)) + len(old) > 6000:
                moved.append(sections.pop(0))
            content += "\n\n" + "\n\n".join(moved)
            first = "\n\n".join(sections)
        embeds = [discord.Embed(description=body, colour=NOVUS_GOLD) for body in (first, old) if body]
        if len(content) > 2000 or any(len(e.description) > 4096 for e in embeds) or sum(map(len, embeds)) > 6000:
            log.warning("OSRS news relay edit: full changelog exceeds message limits")
            # Still honor the explicit request to remove mentions.
            await message.edit(content=clean(message.content), allowed_mentions=discord.AllowedMentions.none())
            return
        await message.edit(content=content, embeds=embeds, allowed_mentions=discord.AllowedMentions.none())
        self.setting("dec9_complete_silent_v2", "done")
        log.info("OSRS news relay existing post updated full changelog, no pings: message=%s", post_id)

    async def manual_dec9(self, dest, roles, now):
        # Owner supplied the exact source messages because follows do not backfill.
        keys = ("1580174211849388032", "1580176620780785665")
        if self.get_setting("backfill_20261209") or any(self.post_id(k) is not None for k in keys):
            return
        if now.astimezone(NY).date() != TODAY:
            return
        news = "Mobile updates for budding adventurers are here, alongside Android Picture-in-Picture support! 📲\n\nPlus, clickbox adjustments for the Prison of Ræun, TFA fixes and more! 🔲\n\nhttps://osrs.game/Mobile-QoL-&-More\n\n**Earlier update timing notice**\nPSA: 📢 Today’s game update is being delayed by ~30 minutes while we work to resolve a technical issue with the in-game interface.\n\nThe 45-minute countdown timer will begin at 11:15am UTC with the game update launching at 12:00pm UTC.\n\nDowntime will be minimal, as is normal with regular game updates."
        changes = "**🔧 Other Changes**\n- All Members' weapons will now retain their idle, walk, run and turn animations in F2P worlds. For example, The Obligator’s chain draping idle animation will persist when you hop from a Members to a F2P world.\n- The Soulreaper axe's special attack now prevents teleportation immediately after it's used in PvP, consistently with other special attacks.\n- The 'Unstuff' option on various stuffed fish has been fixed so that their stuffing can be removed, if desired.\n- Fixed various Z-buffer issues including:\n  - Goblin skirts not rendering correctly.\n  - Shelves clipping into the wall at The Shrimp and Parrot pub in Brimhaven.\n  - The lift platform clipping into the ground during Royal Trouble.\n  - The flickering of tiles on the floor at the mine area of the Forgettable Tale…\n  - And more!\n- The Grand Exchange history screen now correctly shows commas when showing 1,000 and up.\n- The Ornamented Iban staff now uses the correct blast animation.\n- We fixed an issue causing you to be unable to reclaim the Abyssal Needle for free from the Rift-guardian after having bought the Abyssal Needle from the reward shop.\n- We fixed the animations of the dwarfs attending the meeting during The Giant Dwarf, no more unexpected stretching!\n- The Leagues Tutor will no longer misinform players about the status of Leagues VI: Demonic Pacts.\n- An icon has been moved to the correct place in the House Options menu.\n- Personal bests at Doom of the Mokhaiotl will now show the correct time, and only when you’ve beaten your previous PB.\n- Dying on a Hardcore Ironman account while you have an active de-iron timer will no longer reset that timer. Your account will revert to a regular Ironman account, but your timer to revert to non-iron will continue.\n- Two-handed spear type weapons, such as the Sunspear and more, are now being held correctly by the body type B player characters.\n- Slayer Masters Aya and Turael can now be politely asked to stop recommending different Slayer Masters, both in-person and through Astral Contact. There are two ways to do this:\n  - When they next ask you if you want to go to a higher level Slayer Master, you’ll receive a dialogue option to ask them to stop.\n  - You can talk to them about the difficulty of your assignments and follow through the dialogue until you’re able to ask them to stop checking your level.\n- We’ve made sure that clan names will no longer be cut off from the Clan Recruitment board.\n- The chat message letting you know your Ironwood or Rosewood blowpipe has ran out of darts will no longer mention scales.\n- The routefinding has been improved for players clicking the Shilo Village stepping stone.\n- You’ll now be able to pass the Mithril rocks on Crandor Island when travelling from south to north.\n\n**☠️ PvP Rota**\nThe PvP rota has moved to **Period B:**\n- 560 - (UK) - PvP World\n- 319 - (US) - Bounty Hunter World\n- 579 - (US) - High-Risk PvP World\n- 561 - (UK) - Free-to-Play PvP World\n- 580 - (US) - LMS Competitive\n\nWorld 390 (AUS) for LMS Competitive has been __**de-activated**__ with this rota.\n\nWorld 569 (AUS) for Bounty Hunter has been **__de-activated__** with this rota.\n\nThe PvP Arena is using **'Max/Med'** loadouts in Ranked Duels and Tournaments this week."
        prefix = " ".join(r.mention for r in roles)
        content = news
        if len(content) > 2000 or len(changes) > 4096 or not dest.permissions_for(dest.guild.me).embed_links:
            log.warning("OSRS news relay manual backfill: missing embed permission or size limit")
            return
        # Persist claim before send, so restarting cannot double-ping.
        for key in keys:
            self.db.execute("INSERT OR IGNORE INTO relayed VALUES (?, -1)", (key,))
        self.db.commit()
        post = await dest.send(content, embed=discord.Embed(description=changes, colour=NOVUS_GOLD),
                               allowed_mentions=discord.AllowedMentions.none())
        for key in keys:
            self.db.execute("UPDATE relayed SET post_id=? WHERE source_key=?", (post.id, key))
        self.db.commit()
        self.setting("backfill_20261209", "done")
        log.info("OSRS news relay manual backfill posted: destination=%s message=%s", DEST, post.id)

    async def consolidate_dec16(self, dest):
        """One-time safe repair of duplicate bot-created December 16 link posts.

        Preserve the old thread and all source messages. Never delete a channel,
        thread or member message. Do not touch cards with unverified provenance.
        """
        if self.get_setting("dec16_changelog_consolidated_v1"):
            return
        title = "Changelog | December 16th"
        parents = [m async for m in dest.history(limit=150)
                   if m.author.id == self.bot.user.id and m.content.strip() == title]
        if len(parents) < 2:
            return
        parents.sort(key=lambda m: m.id)
        verified = []
        for parent in parents:
            saved = self.get_setting(f"standalone_changelog:{parent.id}")
            if not saved or not saved.isdigit():
                log.warning("OSRS news relay Dec16 repair: unverified parent; no cleanup")
                return
            thread = await self.bot.fetch_channel(int(saved))
            if not isinstance(thread, discord.Thread) or thread.parent_id != dest.id or thread.name != title:
                return
            link = f"https://discord.com/channels/{dest.guild.id}/{thread.id}"
            urls = [getattr(b, "url", None) for row in parent.components
                    for b in getattr(row, "children", ())]
            if urls != [link] or parent.attachments or parent.embeds:
                return
            messages = [m async for m in thread.history(limit=201, oldest_first=True)]
            if not messages or len(messages) >= 201 or any(
                m.author.id != self.bot.user.id or m.attachments or m.components or
                any(e.type != "rich" or e.image or e.thumbnail or e.video for e in m.embeds)
                for m in messages):
                log.warning("OSRS news relay Dec16 repair: thread contains discussion or unsupported media; manual review required")
                return
            verified.append((parent, thread, messages))
        primary, target, original = verified[0]
        def signature(message):
            # All accepted messages are bot-generated text/rich text embeds.
            return (message.content or "", tuple(
                (e.title, e.description, e.url, e.colour.value if e.colour else None,
                 tuple((f.name, f.value, f.inline) for f in e.fields),
                 e.footer.text, e.author.name) for e in message.embeds))
        if target.archived:
            await target.edit(archived=False)
        existing = {signature(m) for m in original}
        for parent, thread, messages in verified[1:]:
            for message in messages:
                sig = signature(message)
                if sig in existing:
                    continue
                await target.send(content=message.content or None,
                                  embeds=[discord.Embed.from_dict(e.to_dict()) for e in message.embeds],
                                  allowed_mentions=discord.AllowedMentions.none())
                existing.add(sig)
        readback = {signature(m) async for m in target.history(limit=201)}
        if not all(signature(m) in readback for _, _, messages in verified for m in messages):
            log.warning("OSRS news relay Dec16 repair: readback incomplete; no cleanup")
            return
        # Point future source updates to the retained parent before removing
        # redundant bot-owned link messages. Old threads remain intact.
        for parent, thread, _ in verified[1:]:
            self.db.execute("UPDATE relayed SET post_id=? WHERE post_id=?", (primary.id, parent.id))
            self.db.commit()
            await parent.delete()
            log.info("OSRS news relay Dec16 duplicate link removed: parent=%s retained=%s preserved_thread=%s",
                     parent.id, primary.id, thread.id)
        self.setting("dec16_changelog_consolidated_v1", "done")
        log.info("OSRS news relay Dec16 changelog consolidation verified: parent=%s thread=%s",
                 primary.id, target.id)

    async def ensure_changelog_last(self, dest, day, news, changes):
        """Move only the bot-owned link, not its thread, after late same-day news."""
        change_ids = {self.post_id(r["key"]) for r in changes}
        news_ids = {self.post_id(r["key"]) for r in news}
        if len(change_ids) != 1 or any(not isinstance(x, int) or x <= 0 for x in change_ids | news_ids):
            return
        old_id = next(iter(change_ids))
        title = changelog_title(day)
        old = await dest.fetch_message(old_id)
        if old.author.id != self.bot.user.id:
            return
        standalone = old.content.strip() == title and not old.attachments and not old.embeds
        if standalone and old_id > max(news_ids, default=0):
            return
        if not standalone and old_id not in news_ids:
            log.warning("OSRS news relay: nonstandard changelog parent; no move")
            return
        key = f"changelog_move:{old_id}"
        if self.get_setting(key):
            return
        saved = self.get_setting(f"standalone_changelog:{old_id}")
        if not saved or not saved.isdigit():
            return
        thread = await self.bot.fetch_channel(int(saved))
        if not isinstance(thread, discord.Thread) or thread.parent_id != dest.id or thread.name != title:
            return
        url = f"https://discord.com/channels/{dest.guild.id}/{thread.id}"
        links = [getattr(b, "url", None) for row in old.components for b in getattr(row, "children", ())]
        if links != [url]:
            return
        # Fail closed on an uncertain HTTP send: do not blindly post a duplicate.
        self.setting(key, "sending")
        view = discord.ui.View(timeout=None)
        view.add_item(discord.ui.Button(label="View Changelog", style=discord.ButtonStyle.link, url=url))
        new = await dest.send(title, view=view, allowed_mentions=discord.AllowedMentions.none())
        if new.author.id != self.bot.user.id or new.channel.id != dest.id:
            raise RuntimeError("OSRS news relay: unexpected replacement link")
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO relay_settings VALUES (?,?)",
                            (f"standalone_changelog:{new.id}", str(thread.id)))
            for item in changes:
                self.db.execute("UPDATE relayed SET post_id=? WHERE source_key=? AND post_id=?",
                                (new.id, item["key"], old_id))
            self.db.execute("UPDATE relay_settings SET value=? WHERE name=?",
                            (f"moved:{new.id}:{thread.id}:{int(standalone)}", key))
        await self.finish_changelog_moves(dest)
        log.info("OSRS news relay changelog positioned below news: parent=%s thread=%s", new.id, thread.id)

    async def finish_changelog_moves(self, dest):
        """Remove a redundant link only after verifying its replacement."""
        rows = self.db.execute("SELECT name,value FROM relay_settings WHERE name LIKE 'changelog_move:%' AND value LIKE 'moved:%'").fetchall()
        for key, value in rows:
            old_id = int(key.split(":")[1])
            _, new_id, thread_id, standalone = value.split(":")
            url = f"https://discord.com/channels/{dest.guild.id}/{thread_id}"
            def links(message):
                return [getattr(b, "url", None) for row in message.components for b in getattr(row, "children", ())]
            try:
                new = await dest.fetch_message(int(new_id))
                if new.author.id != self.bot.user.id or links(new) != [url]:
                    continue
                try:
                    old = await dest.fetch_message(old_id)
                except discord.NotFound:
                    self.setting(key, "done")
                    continue
                if old.author.id != self.bot.user.id:
                    continue
                if links(old) == [url]:
                    if standalone == "1":
                        if old.content.strip() != new.content.strip() or old.embeds or old.attachments:
                            continue
                        await old.delete()
                    else:
                        await old.edit(view=None, allowed_mentions=discord.AllowedMentions.none())
                elif links(old) or standalone == "1":
                    continue
                self.setting(key, "done")
            except discord.HTTPException:
                log.warning("OSRS news relay: changelog link cleanup pending; thread preserved")

    async def changelog_thread(self, dest, parent, name):
        key = f"standalone_changelog:{parent.id}"
        saved = self.get_setting(key)
        if saved:
            thread = await self.bot.fetch_channel(int(saved))
        else:
            # Recover the exact public button target if the registry entry is
            # absent, or an unlinked active bot-owned same-day thread.
            urls=[getattr(b,"url",None) for row in parent.components for b in getattr(row,"children",())]
            prefix=f"https://discord.com/channels/{dest.guild.id}/"
            if urls:
                if len(urls)!=1 or not urls[0] or not urls[0].startswith(prefix) or not urls[0][len(prefix):].isdigit():
                    raise RuntimeError("OSRS changelog: unexpected existing button")
                thread=await self.bot.fetch_channel(int(urls[0][len(prefix):]))
            else:
                candidates=[t for t in dest.threads if t.name==name[:100]
                            and t.owner_id==self.bot.user.id and not t.is_private()]
                if len(candidates)>1:
                    raise RuntimeError("OSRS changelog: ambiguous existing same-day threads")
                thread=candidates[0] if candidates else await dest.create_thread(
                    name=name[:100],type=discord.ChannelType.public_thread,auto_archive_duration=1440)
            self.setting(key,str(thread.id))
        if (not isinstance(thread, discord.Thread) or thread.parent_id != dest.id or thread.id == parent.id
                or thread.is_private() or thread.name != name[:100] or thread.locked):
            raise RuntimeError("OSRS news relay: unexpected standalone thread destination")
        if thread.archived:
            await thread.edit(archived=False)
        return thread

    async def clean_thread_notices(self, dest):
        # Only remove Discord's thread-created system messages for threads
        # managed by this relay. Keep the news, linked threads, and all discussion.
        known = {1580242249529303191}
        for (value,) in self.db.execute(
                "SELECT value FROM relay_settings WHERE name LIKE 'standalone_changelog:%'"):
            if value.isdigit():
                known.add(int(value))
        async for msg in dest.history(limit=100):
            if msg.type != discord.MessageType.thread_created or msg.author.id != self.bot.user.id:
                continue
            if not msg.reference or msg.reference.channel_id not in known:
                continue
            try:
                await msg.delete()
                log.info("OSRS news relay thread notice removed: message=%s thread=%s",
                         msg.id, msg.reference.channel_id)
            except discord.NotFound:
                pass
            except discord.Forbidden:
                log.warning("OSRS news relay missing permission to delete thread notice")
                return

    async def link_changelog(self, parent, thread):
        view = discord.ui.View(timeout=None)
        view.add_item(discord.ui.Button(label="View Changelog", style=discord.ButtonStyle.link,
                                       url=f"https://discord.com/channels/{parent.guild.id}/{thread.id}"))
        await parent.edit(view=view, allowed_mentions=discord.AllowedMentions.none())
        await self.clean_thread_notices(parent.channel)

    async def move_dec9_to_standalone(self, dest):
        if self.get_setting("dec9_standalone_v1"):
            return
        if not self.get_setting("dec9_thread_exact_v2"):
            return
        parent = await dest.fetch_message(1580242249529303191)
        if parent.author.id != self.bot.user.id:
            return
        old = await self.bot.fetch_channel(parent.id)
        if not isinstance(old, discord.Thread) or old.parent_id != dest.id:
            raise RuntimeError("OSRS news relay: unexpected original thread")
        messages = [m async for m in old.history(limit=101, oldest_first=True)]
        notes = [m for m in messages if m.id != parent.id and m.author.id == self.bot.user.id
                 and m.embeds and any(e.description and ("New Player Mobile Updates" in e.description
                 or "Other Changes" in e.description) for e in m.embeds)]
        if len(notes) != 2 or not any("PvP Rota" in (e.description or "") for m in notes for e in m.embeds):
            log.warning("OSRS news relay standalone migration: complete original changelog not found")
            return
        thread = await self.changelog_thread(dest, parent, "Changelog | December 9th")
        existing = set()
        async for m in thread.history(limit=100):
            if m.author.id == self.bot.user.id:
                existing.update(e.description for e in m.embeds if e.description)
        for m in notes:
            if all(e.description in existing for e in m.embeds):
                continue
            await thread.send(content=m.content or None,
                              embeds=[discord.Embed.from_dict(e.to_dict()) for e in m.embeds],
                              allowed_mentions=discord.AllowedMentions.none())
        verified = set()
        async for m in thread.history(limit=100):
            if m.author.id == self.bot.user.id:
                verified.update(e.description for e in m.embeds if e.description)
        if not all(e.description in verified for m in notes for e in m.embeds):
            raise RuntimeError("OSRS news relay: standalone verification failed")
        await self.link_changelog(parent, thread)
        self.setting("dec9_standalone_v1", str(thread.id))
        log.info("OSRS news relay standalone changelog verified: parent=%s thread=%s", parent.id, thread.id)
        # Remove the obsolete attached copy only if it has no member discussion.
        # Otherwise archive it and keep the history accessible.
        note_ids = {m.id for m in notes}
        safe_to_remove = len(messages) < 101 and all(
            m.id == parent.id or m.id in note_ids or m.type == discord.MessageType.thread_starter_message
            for m in messages)
        try:
            if safe_to_remove:
                await old.delete(reason="Replaced duplicate attached changelog with verified standalone thread")
                log.info("OSRS news relay old attached changelog removed: thread=%s", old.id)
            elif not old.archived:
                await old.edit(archived=True)
                log.info("OSRS news relay old attached changelog archived to preserve discussion: thread=%s", old.id)
        except discord.HTTPException:
            log.warning("OSRS news relay could not retire old thread; new linked thread remains available")

    async def move_dec9_to_thread(self, dest):
        if self.get_setting("dec9_thread_exact_v2"):
            return
        post_id = self.post_id("1580174211849388032")
        if post_id != 1580242249529303191 or not self.get_setting("dec9_complete_silent_v2"):
            return
        parent = await dest.fetch_message(post_id)
        if parent.author.id != self.bot.user.id:
            return
        descriptions = ["# Changelog - December 9th\n\n**📱 New Player Mobile Updates**\n- We’ve disabled autocorrect and predictive text within the game wherever the in-game keyboard is used.\n  - While we’ve turned the function off within the game, some devices retain overall control of that function. So you may find that your device’s keyboard is still inputting those autocorrected words. This isn’t something we are able to act on, as some devices or keyboard providers don’t follow the app’s request.\n- We’ve added a step to Tutorial Island to introduce how to control the camera on mobile. You’ll only see this guide if you start Tutorial Island on mobile.\n- We’ve updated the Character name selection UI on Tutorial Island to make it clearer for new players, plus to prevent the keyboard covering important info on mobile. This only applies to Tutorial Island, and is shown on both mobile and desktop.\n- To give new adventurers more breathing room when they find themselves on Tutorial Island, all those UI boxes that are usually open and crowding the screen will now be closed by default.\n\n**📱 Android Picture in Picture**\n- Our open beta for Android Picture in Picture is here! It’s currently opt-in so we can monitor feedback and address any issues before we roll it out permanently.\n- Use the following commands in your chat box to enable/disable:\n  - ::pip-on\n  - ::pip-off\n- Reminder that some operating systems may overrule settings implemented in the game, which we’re unable to control.\n\n**🪦 The Graveyard**\n- Updated the clickboxes of various obstacles in the Prison of Ræun Agility course.\n  - Made the floating planks and the stepping stone pillars the actual clickboxes.\n  - Changed the clickboxes for larger obstacles, where you previously had to click between them:\n    - The boat hulls as a whole have been made clickable for the shipwreck obstacles.\n    - We’ve moved the gap clickboxes to the ledge you’re jumping to and updated the “jump-to” label to be more descriptive. We’ve also added some little visuals like footprints and icy trails to make it clearer where to click.\n\n**📚 The Fractured Archive**\n- The arrow projectiles now correctly target and hit Moia and the Archive Guardian, instead of her feet and his tentacles.\n- The Fractured Archive has been added to the Boss Kill section of the Adventure Log in the POH.\n- When Ocellus drops to 0HP, all players and spectators will now see it zero-out, not just the player making the final hit.\n- Gathering Sprites are no longer able to escape into the walls of the lobby mining area.\n- Rondache charges now correctly reset when teleporting, bringing it in-line with the behaviour of similar items like Zorya’s tome.\n- We updated a handful of TFA animations to be even more fitting for their environment.\n- The Obligator’s attack animations have been updated to function correctly in additional locations where they previously didn’t, such as at Nex against the icicles.\n- Fixed the base of The Smorks’ turret so that it no longer rotates.\n- Zorya’s tome’s VFX correctly plays when using the special attack in PvP.\n- Spectators heading into the loot room after a unique chest has been opened will now be able to see the unique item inside the chest, if it hasn’t been picked up yet.\n\n**🪦 Hardcore Worlds**\n- After dying in the Wilderness, you’ll no longer be able to enter there until you have regained a total level of 200, or until 3 days have passed.\n- Fixed an issue that was causing some Hardcore World death broadcasts not to appear.", "**🔧 Other Changes**\n- All Members' weapons will now retain their idle, walk, run and turn animations in F2P worlds. For example, The Obligator’s chain draping idle animation will persist when you hop from a Members to a F2P world.\n- The Soulreaper axe's special attack now prevents teleportation immediately after it's used in PvP, consistently with other special attacks.\n- The 'Unstuff' option on various stuffed fish has been fixed so that their stuffing can be removed, if desired.\n- Fixed various Z-buffer issues including:\n  - Goblin skirts not rendering correctly.\n  - Shelves clipping into the wall at The Shrimp and Parrot pub in Brimhaven.\n  - The lift platform clipping into the ground during Royal Trouble.\n  - The flickering of tiles on the floor at the mine area of the Forgettable Tale…\n  - And more!\n- The Grand Exchange history screen now correctly shows commas when showing 1,000 and up.\n- The Ornamented Iban staff now uses the correct blast animation.\n- We fixed an issue causing you to be unable to reclaim the Abyssal Needle for free from the Rift-guardian after having bought the Abyssal Needle from the reward shop.\n- We fixed the animations of the dwarfs attending the meeting during The Giant Dwarf, no more unexpected stretching!\n- The Leagues Tutor will no longer misinform players about the status of Leagues VI: Demonic Pacts.\n- An icon has been moved to the correct place in the House Options menu.\n- Personal bests at Doom of the Mokhaiotl will now show the correct time, and only when you’ve beaten your previous PB.\n- Dying on a Hardcore Ironman account while you have an active de-iron timer will no longer reset that timer. Your account will revert to a regular Ironman account, but your timer to revert to non-iron will continue.\n- Two-handed spear type weapons, such as the Sunspear and more, are now being held correctly by the body type B player characters.\n- Slayer Masters Aya and Turael can now be politely asked to stop recommending different Slayer Masters, both in-person and through Astral Contact. There are two ways to do this:\n  - When they next ask you if you want to go to a higher level Slayer Master, you’ll receive a dialogue option to ask them to stop.\n  - You can talk to them about the difficulty of your assignments and follow through the dialogue until you’re able to ask them to stop checking your level.\n- We’ve made sure that clan names will no longer be cut off from the Clan Recruitment board.\n- The chat message letting you know your Ironwood or Rosewood blowpipe has ran out of darts will no longer mention scales.\n- The routefinding has been improved for players clicking the Shilo Village stepping stone.\n- You’ll now be able to pass the Mithril rocks on Crandor Island when travelling from south to north.\n\n**☠️ PvP Rota**\nThe PvP rota has moved to **Period B:**\n- 560 - (UK) - PvP World\n- 319 - (US) - Bounty Hunter World\n- 579 - (US) - High-Risk PvP World\n- 561 - (UK) - Free-to-Play PvP World\n- 580 - (US) - LMS Competitive\n\nWorld 390 (AUS) for LMS Competitive has been __**de-activated**__ with this rota.\n\nWorld 569 (AUS) for Bounty Hunter has been **__de-activated__** with this rota.\n\nThe PvP Arena is using **'Max/Med'** loadouts in Ranked Duels and Tournaments this week."]
        news = "Mobile updates for budding adventurers are here, alongside Android Picture-in-Picture support! 📲\n\nPlus, clickbox adjustments for the Prison of Ræun, TFA fixes and more! 🔲\n\nhttps://osrs.game/Mobile-QoL-&-More\n\nPSA: 📢  Today’s game update is being delayed by ~30 minutes while we work to resolve a technical issue with the in-game interface.\n\nThe 45-minute countdown timer will begin at 11:15am UTC with the game update launching at 12:00pm UTC.\n\nDowntime will be minimal, as is normal with regular game updates."
        assert all(len(t) <= 4096 for t in descriptions)
        thread = await self.changelog_thread(dest, parent, "Changelog | December 9th")
        existing = []
        async for msg in thread.history(limit=100, oldest_first=True):
            if msg.author.id == self.bot.user.id and msg.embeds and any(
                e.description and ("New Player Mobile Updates" in e.description or
                "Android Picture in Picture" in e.description or
                "Other Changes" in e.description) for e in msg.embeds):
                existing.append(msg)
        for i, description in enumerate(descriptions):
            embed = discord.Embed(description=description, colour=NOVUS_GOLD)
            if i < len(existing):
                if existing[i].embeds[0].description != description:
                    await existing[i].edit(content=None, embeds=[embed], allowed_mentions=discord.AllowedMentions.none())
            else:
                await thread.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        # Delete only superseded bot-generated changelog blocks, after copying.
        for msg in existing[len(descriptions):]:
            await msg.delete()
        retained = [e for e in parent.embeds if e.type == "rich" and not (
            e.description and any(s in e.description for s in ("Android Picture in Picture", "Other Changes", "The Graveyard")))]
        await parent.edit(content=news, embeds=retained, allowed_mentions=discord.AllowedMentions.none())
        self.setting("dec9_thread_v1", str(thread.id))
        self.setting("dec9_thread_exact_v2", "done")
        log.info("OSRS news relay exact December 9 changelog in public thread: parent=%s thread=%s", parent.id, thread.id)

    async def title_dec9(self, dest):
        if self.get_setting("dec9_title_v1"):
            return
        if not self.get_setting("dec9_standalone_v1"):
            return
        parent = await dest.fetch_message(1580242249529303191)
        if parent.author.id != self.bot.user.id:
            return
        heading = "# Update | December 9th"
        if not parent.content.startswith(heading + "\n"):
            content = heading + "\n\n" + parent.content
            if len(content) > 2000:
                log.warning("OSRS news relay heading exceeds Discord message limit")
                return
            await parent.edit(content=content, allowed_mentions=discord.AllowedMentions.none())
        self.setting("dec9_title_v1", "done")
        log.info("OSRS news relay existing update title added: parent=%s", parent.id)

    async def send_intake(self, channel, item):
        """Store unformatted original announcement content in Council, without pings."""
        raw = dict(item, body=source_body(item["message"], sanitize=False))
        return await self.send_source(channel, raw, intake=True)

    async def send_source(self, channel, item, changelog=False, heading=None, intake=False, return_parts=False, prepared_files=None):
        body = item["body"]
        if heading:
            body = f"# {heading}\n\n{body}"
        if not intake and not changelog and item["source"] == NEWS:
            date = item["time"].astimezone(NY)
            day = date.day
            suffix = "th" if 11 <= day % 100 <= 13 else {1:"st",2:"nd",3:"rd"}.get(day % 10,"th")
            body = f"# Update | {date:%B} {day}{suffix}\n\n" + body
        msg = item["message"]
        files, embeds = (prepared_files if prepared_files is not None else []), []
        try:
            if prepared_files is None:
                for attachment in msg.attachments:
                    try:
                        files.append(await attachment.to_file(use_cached=True))
                    except discord.HTTPException:
                        body += f"\n[{attachment.filename}]({attachment.url})"
            for embed in msg.embeds:
                if embed.type == "rich":
                    copied = discord.Embed.from_dict(embed.to_dict())
                    if changelog:
                        copied.colour = NOVUS_GOLD
                    embeds.append(copied)
            if not body and not files and not embeds:
                raise RuntimeError("OSRS relay: empty source")
            limit = 4096 if changelog else 2000
            pieces, part = [], ""
            for line in body.splitlines(keepends=True):
                if len(line) > limit:
                    if not intake:
                        raise RuntimeError("OSRS relay: source line exceeds Discord limit")
                    if part:
                        pieces.append(part)
                        part = ""
                    while len(line) > limit:
                        pieces.append(line[:limit])
                        line = line[limit:]
                if len(part) + len(line) > limit:
                    pieces.append(part)
                    part = ""
                part += line
            if part:
                pieces.append(part)
            if not pieces:
                pieces = [""]
            first = pieces.pop(0)
            if changelog and first and len(embeds) < 10 and sum(map(len, embeds)) + len(first) <= 6000:
                embeds.insert(0, discord.Embed(description=first, colour=NOVUS_GOLD))
                first = ""
            if len(first) > 2000:
                pieces.insert(0, first)
                first = ""
            if not first and not embeds and not files and pieces:
                part = pieces.pop(0)
                embeds.append(discord.Embed(description=part, colour=NOVUS_GOLD))
            posted = await channel.send(content=first or None, embeds=embeds, files=files,
                                        allowed_mentions=discord.AllowedMentions.none())
            posted_parts = [posted]
            for part in pieces:
                if changelog or len(part) > 2000:
                    posted_parts.append(await channel.send(embed=discord.Embed(description=part, colour=NOVUS_GOLD),
                                       allowed_mentions=discord.AllowedMentions.none()))
                else:
                    posted_parts.append(await channel.send(part, allowed_mentions=discord.AllowedMentions.none()))
            return posted_parts if intake or return_parts else posted
        finally:
            if prepared_files is None:
                for f in files:
                    f.close()

    async def deliver(self, dest, roles, group):
        change_parents = {self.post_id(r["key"]) for r in group if r["source"] == CHANGE} - {None}
        news_parents = {self.post_id(r["key"]) for r in group if r["source"] == NEWS} - {None}
        previous = change_parents | news_parents
        if -1 in previous or len(change_parents) > 1 or len(news_parents) > 1:
            log.warning("OSRS news relay: ambiguous prior delivery; leaving source intact")
            return False
        pending = [r for r in group if self.post_id(r["key"]) is None]
        if not pending:
            return True
        perms = dest.permissions_for(dest.guild.me)
        if not (perms.create_public_threads and perms.send_messages_in_threads and perms.embed_links):
            log.warning("OSRS news relay: missing public thread or embed permissions; not sending")
            return False
        existing = change_parents or news_parents
        parent = await dest.fetch_message(next(iter(existing))) if existing else None
        if parent is not None and parent.author.id != self.bot.user.id:
            raise RuntimeError("OSRS news relay: unexpected existing parent")
        for item in sorted(pending, key=lambda r: r["source"] != NEWS):
            date = item["time"].astimezone(NY)
            day = date.day
            suffix = "th" if 11 <= day % 100 <= 13 else {1:"st",2:"nd",3:"rd"}.get(day % 10,"th")
            name = f"Changelog | {date:%B} {day}{suffix}"
            self.db.execute("INSERT INTO relayed VALUES (?, -1)", (item["key"],))
            self.db.commit()
            if item["source"] == NEWS:
                posted = await self.send_source(dest, item)
                # A late news post must not replace the existing changelog parent.
                if parent is None:
                    parent = posted
                self.db.execute("UPDATE relayed SET post_id=? WHERE source_key=?", (posted.id, item["key"]))
                self.db.commit()
                log.info("OSRS news relay posted source=%s parent=%s", item["key"], posted.id)
                continue
            else:
                if parent is None:
                    parent = await dest.send(name, allowed_mentions=discord.AllowedMentions.none())
                thread = await self.changelog_thread(dest, parent, name)
                await self.send_source(thread, item, changelog=True)
                await self.link_changelog(parent, thread)
            self.db.execute("UPDATE relayed SET post_id=? WHERE source_key=?", (parent.id, item["key"]))
            self.db.commit()
            log.info("OSRS news relay posted source=%s parent=%s", item["key"], parent.id)
        return True


async def setup(bot):
    self_test()
    log.info("OSRS news relay self-tests passed")
    await bot.add_cog(OSRSNewsRelay(bot))

