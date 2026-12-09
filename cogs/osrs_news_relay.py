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
NOVUS_GOLD = 0xC7A45B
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
        roles = []  # News is silent; no membership role notifications.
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

        now = discord.utils.utcnow()
        start = dt.datetime.combine(TODAY, dt.time.min, tzinfo=NY).astimezone(dt.timezone.utc)
        # Explicit backfill may use an already-forwarded public announcement;
        # routine delivery requires both official subscriptions to be moved.
        await self.restyle_dec9(dest)
        ready = incoming == SOURCES and direct == set()
        if ready:
            await self.manual_dec9(dest, roles, now)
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
        # Put detailed changelog underneath the main news, in a gold embed.
        news_body = render_group([r for r in group if r["source"] == NEWS])
        change_body = render_group([r for r in group if r["source"] == CHANGE])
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
                        copied = discord.Embed.from_dict(embed.to_dict())
                        if item['source'] == CHANGE:
                            copied.colour = NOVUS_GOLD
                        embeds.append(copied)
            if not perms.embed_links or len(embeds) > 10 or sum(map(len, embeds)) > 6000:
                for e in embeds:
                    body += "\n" + "\n".join(str(v) for v in (e.title, e.description, e.url, e.image.url, e.thumbnail.url) if v)
                    for field in e.fields:
                        body += f"\n{field.name}: {field.value}"
                embeds = []
            if (not previous and change_body and perms.embed_links
                    and len(change_body) <= 4096 and len(embeds) < 10
                    and sum(map(len, embeds)) + len(change_body) <= 6000
                    and body == render_group(group)):
                embeds.insert(0, discord.Embed(description=change_body, colour=NOVUS_GOLD))
                body = news_body
            if not (body.strip() or files or embeds):
                log.warning("OSRS news relay: empty source content")
                return False
            prefix = " ".join(r.mention for r in roles)
            content = body.strip()
            if len(content) > 2000:
                # Preserve all original text and inline URLs in ordered messages,
                # never cut a Markdown line in half. Only the first can ping.
                lines = body.strip().splitlines(keepends=True)
                chunks = [""]
                for line in lines:
                    if len(line) > 1900:
                        if not perms.attach_files:
                            return False
                        files.append(discord.File(io.BytesIO(body.encode()), filename="osrs-announcement.txt"))
                        chunks = ["Full announcement attached."]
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
            allowed = discord.AllowedMentions.none()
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
                if detail and perms.embed_links and len(detail) <= 4096 and len(embeds) < 10 and sum(map(len, embeds)) + len(detail) <= 6000:
                    embeds.insert(0, discord.Embed(description=detail, colour=NOVUS_GOLD))
                    detail = ""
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
