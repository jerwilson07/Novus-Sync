"""Official OSRS announcement relay. Only authenticated channel-follow crossposts."""
import asyncio
import datetime as dt
import io
import logging
import re
import sqlite3
from urllib.parse import urlsplit, parse_qs
from zoneinfo import ZoneInfo

import discord
from discord.ext import commands, tasks

log = logging.getLogger(__name__)
GUILD = 1532817291048124466
FEED = 1554662796979863592
DEST = 1534250518107390067
OSRS = 324132423636090880
NEWS = 615203531028168704
CHANGE = 1405134750821388479
SOURCES = {NEWS, CHANGE}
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
    return bool(title and title == headline(b["body"]))


def group_records(records):
    groups = []
    for item in sorted(records, key=lambda r: r["time"]):
        # Never use time proximity alone or merge two records of the same type.
        matches = [g for g in groups if len(g) == 1 and overlaps(g[0], item)]
        if len(matches) == 1:
            matches[0].append(item)
        else:
            groups.append([item])
    return groups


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
    assert len(group_records([a, b, c])) == 2
    result = render_group([a, b])
    assert "[Read](https://oldschool.runescape.com/news/test?x=1)" in result
    assert "[Patch](https://oldschool.runescape.com/news/test?x=2)" in result
    assert "@Game News" not in result
    assert clean("<@&123> **Update**") == "**Update**"


def record(message):
    ref = message.reference
    # Crosspost metadata is populated by Discord, not by the webhook author.
    if not message.webhook_id or not message.flags.is_crossposted or not ref:
        return None
    if ref.guild_id != OSRS or ref.channel_id not in SOURCES or not ref.message_id:
        return None
    source = ref.channel_id
    body = clean(message.content)
    extras = []
    for row in message.components:
        for button in getattr(row, "children", []):
            url = getattr(button, "url", None)
            if url and url not in body and url not in extras:
                label = getattr(button, "label", None) or "Read more"
                extras.append(f"[{label}]({url})")
    for embed in message.embeds:
        if embed.type != "rich" and embed.url and embed.url not in body and not any(embed.url in e for e in extras):
            extras.append(embed.url)
    if extras:
        body = "\n".join(filter(None, (body, *extras)))
    all_text = body + "\n" + "\n".join(str(e.to_dict()) for e in message.embeds)
    return {"key": str(ref.message_id), "source": source, "time": discord.utils.snowflake_time(ref.message_id),
            "body": body, "links": official_links(all_text), "message": message}


class OSRSNewsRelay(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.db = sqlite3.connect("osrs_news_relay.db")
        self.db.execute("CREATE TABLE IF NOT EXISTS relayed (source_key TEXT PRIMARY KEY, post_id INTEGER NOT NULL)")
        self.db.execute("CREATE TABLE IF NOT EXISTS relay_settings (name TEXT PRIMARY KEY, value TEXT NOT NULL)")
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

    async def run_scan(self):
        guild = self.bot.get_guild(GUILD)
        if guild is None:
            return
        feed, dest = guild.get_channel(FEED), guild.get_channel(DEST)
        if not isinstance(feed, discord.TextChannel) or not isinstance(dest, discord.TextChannel):
            log.warning("OSRS news relay: missing feed or destination")
            return
        roles = []
        for name in ("member", "trial member"):
            matches = [r for r in guild.roles if r.name.strip().casefold() == name]
            if len(matches) != 1:
                log.warning("OSRS news relay: ambiguous or missing role %s", name)
                return
            roles.append(matches[0])
        incoming, direct = await self.subscriptions(feed), await self.subscriptions(dest)
        permissions = dest.permissions_for(guild.me)
        state = (incoming, direct, self.bot.intents.message_content, permissions.send_messages, permissions.mention_everyone)
        if state != self.last_preflight:
            log.info("OSRS news relay preflight: feed=%s dest=%s incoming=%s direct=%s content=%s send=%s mention=%s",
                     FEED, DEST, incoming, direct, self.bot.intents.message_content,
                     permissions.send_messages, permissions.mention_everyone)
            self.last_preflight = state
        if not self.bot.intents.message_content or not permissions.send_messages:
            return
        if any(not r.mentionable and not permissions.mention_everyone for r in roles):
            log.warning("OSRS news relay: cannot ping membership roles")
            return

        now = discord.utils.utcnow()
        start = dt.datetime.combine(TODAY, dt.time.min, tzinfo=NY).astimezone(dt.timezone.utc)
        # Explicit backfill may use an already-forwarded public announcement;
        # routine delivery requires both official subscriptions to be moved.
        ready = incoming == SOURCES and direct == set()
        after = max(start, now - dt.timedelta(hours=36))
        candidates = await self.history(feed, after)
        backfill = now.astimezone(NY).date() == TODAY and not self.get_setting("backfill_20261209")
        if backfill:
            candidates += await self.history(dest, start)
        deduped = {}
        for item in candidates:
            deduped.setdefault(item["key"], item)
        records = list(deduped.values())
        groups = group_records(records)
        if backfill:
            today_groups = [g for g in groups if any(r["time"].astimezone(NY).date() == TODAY and r["source"] == NEWS for r in g)]
            if today_groups:
                target = max(today_groups, key=lambda g: max(r["time"] for r in g))
                if len(target) > 1 or now - max(r["time"] for r in target) >= HOLD:
                    if await self.deliver(dest, roles, target):
                        self.setting("backfill_20261209", "done")
                        # No additional historical pings on initial setup.
                        self.setting("live_since", now.isoformat())
                    return
            elif not ready:
                log.info("OSRS news relay: waiting for today's verified game-news crosspost")
                return
        if not ready:
            return
        live_since = self.get_setting("live_since")
        if not live_since:
            self.setting("live_since", now.isoformat())
            return
        cutoff = dt.datetime.fromisoformat(live_since)
        for group in groups:
            existing = any(self.post_id(r["key"]) for r in group)
            if not existing and max(r["time"] for r in group) < cutoff:
                continue
            if all(self.post_id(r["key"]) for r in group):
                continue
            if len(group) == 1 and now - group[0]["time"] < HOLD:
                continue
            await self.deliver(dest, roles, group)

    async def deliver(self, dest, roles, group):
        previous = {self.post_id(r["key"]) for r in group} - {None}
        # -1 means a prior attempt is uncertain; do not risk duplicate pings.
        if -1 in previous or len(previous) > 1:
            log.warning("OSRS news relay: ambiguous previous delivery; not sending")
            return False
        if previous and all(self.post_id(r["key"]) for r in group):
            return True
        body = render_group(group)
        files, embeds = [], []
        seen_files, seen_embeds = set(), set()
        perms = dest.permissions_for(dest.guild.me)
        try:
            for item in group:
                msg = item["message"]
                for attachment in msg.attachments:
                    if attachment.url in seen_files:
                        continue
                    seen_files.add(attachment.url)
                    if perms.attach_files and len(files) < 9 and attachment.size <= dest.guild.filesize_limit:
                        try:
                            files.append(await attachment.to_file(use_cached=True))
                            continue
                        except discord.HTTPException:
                            pass
                    body += f"\n[{attachment.filename}]({attachment.url})"
                for embed in msg.embeds:
                    if embed.type != "rich":
                        continue
                    key = str(embed.to_dict())
                    if key not in seen_embeds:
                        seen_embeds.add(key)
                        embeds.append(discord.Embed.from_dict(embed.to_dict()))
            if not perms.embed_links or len(embeds) > 10 or sum(map(len, embeds)) > 6000:
                for e in embeds:
                    body += "\n" + "\n".join(str(v) for v in (e.title, e.description, e.url, e.image.url, e.thumbnail.url) if v)
                    for field in e.fields:
                        body += f"\n{field.name}: {field.value}"
                embeds = []
            if not (body.strip() or files or embeds):
                log.warning("OSRS news relay: empty source content")
                return False
            prefix = " ".join(r.mention for r in roles)
            content = prefix + "\n\n" + body.strip()
            if len(content) > 2000:
                # Preserve all original text and inline URLs in ordered messages,
                # never cut a Markdown line in half. Only the first can ping.
                lines = body.strip().splitlines(keepends=True)
                chunks = [prefix + "\n\n"]
                for line in lines:
                    if len(line) > 1900:
                        if not perms.attach_files:
                            return False
                        files.append(discord.File(io.BytesIO(body.encode()), filename="osrs-announcement.txt"))
                        chunks = [prefix + "\n\nFull announcement attached."]
                        break
                    if len(chunks[-1]) + len(line) > 2000:
                        chunks.append("")
                    chunks[-1] += line
            else:
                chunks = [content]
            # Do not edit a split prior post: append details silently instead.
            # A crash after claim cannot cause another membership ping.
            for item in group:
                self.db.execute("INSERT OR IGNORE INTO relayed VALUES (?, -1)", (item["key"],))
            self.db.commit()
            allowed = discord.AllowedMentions(everyone=False, users=False, roles=roles, replied_user=False)
            if previous:
                # Send supplemental details only, without a second ping.
                new = [r for r in group if self.post_id(r["key"]) == -1]
                detail = render_group(new)
                # Links from the complete combined message remain intact.
                if not perms.attach_files and len(detail) > 1900:
                    raise RuntimeError("Long supplemental detail needs Attach Files")
                if len(detail) > 1900:
                    files.append(discord.File(io.BytesIO(detail.encode()), filename="osrs-changelog.txt"))
                    detail = "Full changelog attached."
                post = await dest.send("**Game changelog / additional details**\n" + detail,
                                       embeds=embeds, files=files[:10], allowed_mentions=discord.AllowedMentions.none())
                post_id = next(iter(previous))
            else:
                post = await dest.send(chunks[0].strip(), embeds=embeds, files=files[:10], allowed_mentions=allowed)
                post_id = post.id
                for chunk in chunks[1:]:
                    if chunk.strip():
                        await dest.send(chunk.strip(), allowed_mentions=discord.AllowedMentions.none())
            for item in group:
                self.db.execute("UPDATE relayed SET post_id=? WHERE source_key=?", (post_id, item["key"]))
            self.db.commit()
            log.info("OSRS news relay posted: destination=%s message=%s sources=%s", DEST, post_id,
                     sorted(r["source"] for r in group))
            return True
        finally:
            for f in files:
                f.close()


async def setup(bot):
    self_test()
    log.info("OSRS news relay self-tests passed")
    await bot.add_cog(OSRSNewsRelay(bot))
