"""Opt-in BOTW/ROTW winner posts and private prize claim channels.

Uses the existing persistent WOM-ID links in Novus Sync. Never transfers prizes.
"""
import asyncio
import datetime as dt
import logging
import os
import re
import sqlite3
from urllib.parse import quote
from zoneinfo import ZoneInfo

import aiohttp
import discord
from event_mentions import EVENTS_ROLE_ID, event_announcement_mentions
from event_start_notices import notice_due, send_start_notice
from novus_roles import GENERAL_CHAT_ID
from novus_brand_palette import CHAMPAGNE
from weekly_claim_identity import reward_claim_topic, legacy_claim_topic, claim_topic_matches
from discord.ext import commands, tasks
from common import has_novus_member_role
from novus_roles import STAFF_IDS, ROLE_IDS, GUILD_ID, EVENTS_CHANNEL_ID, NOVUS_ACCENT
from cogs.trial_reminder_actions import private_ticket

log = logging.getLogger(__name__)
GUILD = GUILD_ID
GROUP = 25802
CATEGORY = 1532957347507601419
WOM_CHANNEL_ID = 1533333404286718043
WOM_BOT_ID = 719720369241718837
PLANNING_CHANNEL_ID = 1532825814679289996
HOKAGE_ID = 496478768462954497
API = "https://api.wiseoldman.net/v2"
BASE = "https://wiseoldman.net/competitions/"
UTC = dt.timezone.utc
CUTOFF = dt.datetime(2026, 12, 10, tzinfo=UTC)
DB = "wom_multi.db"
ET = ZoneInfo("America/New_York")
RAID_PREFIXES = ("chambers_of_xeric", "theatre_of_blood", "tombs_of_amascut", "the_fractured_archive")
PAYOUT_STAFF = frozenset(ROLE_IDS[n] for n in ('founder','council','moderator'))
PLANNING_STAFF = STAFF_IDS | {ROLE_IDS["event coordinator"], ROLE_IDS["raid elder"]}



REWARD_PING_STAFF = frozenset(ROLE_IDS[n] for n in ("council", "moderator", "trial moderator"))

LEGACY_WEEKLY_ANNOUNCEMENT_TITLE = "Novus | BOTW & ROTW"
WEEKLY_ANNOUNCEMENT_TITLE = "NOVUS | BOTW & ROTW"
WEEKLY_EVENT_LOCATION = "W346"
LEGACY_WEEKLY_EVENT_LOCATION = "Gielinor"

def weekly_activity_icon(guild, metric):
    """Use available server emoji, without hard-coding unverified IDs."""
    key = re.sub(r"[^a-z0-9]", "", metric.lower())
    aliases = {
        "thecorruptedgauntlet": ("corruptedhunllef", "corruptedgauntlet", "cg", "gauntletcorrupted"),
        "corruptedgauntlet": ("corruptedhunllef", "thecorruptedgauntlet", "cg", "gauntletcorrupted"),
        "thegauntlet": ("crystallinehunllef", "gauntlet"),
        "gauntlet": ("crystallinehunllef", "thegauntlet"),
        "theatreofblood": ("tob", "theaterofblood"),
        "theatreofbloodhardmode": ("tobhm", "hmt", "tob"),
        "chambersofxeric": ("cox",),
        "chambersofxericchallengemode": ("coxcm", "cm", "cox"),
        "tombsofamascut": ("toa",),
        "tombsofamascutexpert": ("toaem", "toaexpert"),
        "thefracturedarchive": ("tfa",),
        "leviathan": ("levi", "dt2leviathan"),
        "whisperer": ("whisp", "dt2whisperer"),
        "nightmare": ("nm",),
        "vardorvis": ("vard",),
        "ducesucellus": ("duke",),
        "dukesucellus": ("duke",),
    }
    emojis = {re.sub(r"[^a-z0-9]", "", emoji.name.lower()): emoji
              for emoji in getattr(guild, "emojis", ()) if getattr(emoji, "available", True)}
    bare = key[3:] if key.startswith("the") else key
    candidates = (*aliases[key], key) if key == "tombsofamascutexpert" else (key, *aliases.get(key, ()), bare, *aliases.get(bare, ()))
    for candidate in candidates:
        if candidate in emojis:
            return f"{emojis[candidate]} "
    return ""

WEEKLY_PLANNING_TITLE = "Novus | Next BOTW & ROTW"
LEGACY_WEEKLY_PLANNING_TITLE = "Next Weekly Competitions"


def weekly_activity_text(guild, metric, url=None, *, bold_link=False):
    name = discord.utils.escape_markdown(metric.replace("_", " ").title().replace(" Of ", " of "))
    activity = f"[{name}]({url})" if url else f"**{name}**"
    if url and bold_link:
        activity = f"**{activity}**"
    return weekly_activity_icon(guild, metric) + activity


WEEKLY_EVENT_END_LINE = "**Ends:** Friday at 2 PM ET"


def weekly_event_description(guild, metrics, urls):
    """Native event card carries the full weekly details and clickable standings."""
    return "\n\n".join(
        [f"**{label}:** {weekly_activity_text(guild, metrics[category], url, bold_link=True)}"
         for category, label, url in zip(
            ("BOTW", "ROTW"), ("Boss of the Week", "Raid of the Week"), urls)]
        + [WEEKLY_EVENT_END_LINE])


def weekly_event_activities(description, ids):
    """Recognise exactly the old or new two-competition description."""
    legacy = r"\*\*(Boss of the Week|Raid of the Week):\*\* ([^\n]+)\n(https://wiseoldman\.net/competitions/([1-9][0-9]*))"
    linked = r"\*\*(Boss of the Week|Raid of the Week):\*\* (?:<a?:[A-Za-z0-9_]+:\d+> )?\[([^\]\n]+)\]\((https://wiseoldman\.net/competitions/([1-9][0-9]*))\)"
    bold_linked = linked.replace(r"\[", r"\*\*\[", 1) + r"\*\*"
    text = description or ""
    for pattern in (legacy, linked, bold_linked):
        suffix = r"\n\n" + re.escape(WEEKLY_EVENT_END_LINE) if pattern == bold_linked else ""
        match = re.fullmatch(pattern + r"\n\n" + pattern + suffix, text)
        if match:
            rows = (match.groups()[:4], match.groups()[4:])
            result = {label: (name, url, int(cid)) for label, name, url, cid in rows}
            if (set(result) == {"Boss of the Week", "Raid of the Week"}
                    and {item[2] for item in result.values()} == set(ids)):
                return result
    return {}


def weekly_location_pending(event,now,bot_id):
    """Only the bot's currently scheduled or active paired event can be migrated."""
    return (event.name=="BOTW & ROTW" and event.creator_id==bot_id
            and event.status in (discord.EventStatus.scheduled,discord.EventStatus.active)
            and event.end_time is not None and event.end_time>now
            and getattr(event,"location",None)==LEGACY_WEEKLY_EVENT_LOCATION)


async def polish_weekly_event_location(event,ids,now,bot_id):
    if not weekly_location_pending(event,now,bot_id) or len(ids)!=2 or not weekly_event_activities(event.description,ids):
        raise ValueError("Weekly event location identity not verified")
    before=(event.id,event.creator_id,event.name,event.description,event.start_time,event.end_time,event.status)
    edited=await event.edit(location=WEEKLY_EVENT_LOCATION,reason="Standardize Novus weekly event world")
    after=(edited.id,edited.creator_id,edited.name,edited.description,edited.start_time,edited.end_time,edited.status)
    if before!=after or edited.location!=WEEKLY_EVENT_LOCATION:
        raise ValueError("Weekly event location readback mismatch")
    log.info("Weekly event location verified event=%s location=%s",edited.id,edited.location)
    return edited


def weekly_schedule_text(start, finish):
    return (f"**Start:** <t:{int(start.timestamp())}:f>\n"
            f"**End:** <t:{int(finish.timestamp())}:f>")


def weekly_announcement_content(guild, event_id, mention=None):
    event_url = f"https://discord.com/events/{guild.id}/{event_id}"
    return "\n".join(filter(None, (mention, f"Mark **Interested** before [Monday's launch]({event_url}).")))


def weekly_announcement_card(guild, event_id, start, finish, metrics, urls):
    """Legacy rich card retained for recognizing/testing prior announcements."""
    card = discord.Embed(title=WEEKLY_ANNOUNCEMENT_TITLE, color=CHAMPAGNE,
        description=weekly_schedule_text(start, finish))
    for category, url in zip(("BOTW", "ROTW"), urls):
        metric = metrics[category]
        card.add_field(name="Boss of the Week" if category == "BOTW" else "Raid of the Week",
            value=weekly_activity_text(guild, metric, url),
            inline=False)
    return card


def legacy_reward_claim_card(row, mention):
    activity = re.sub(r"\b(?:BOTW|ROTW|boss of the week|raid of the week)\b", "", row["title"], flags=re.I).strip(" ~|:-")
    activity = discord.utils.escape_markdown(discord.utils.escape_mentions(activity or row["title"]))
    return discord.Embed(title=f"<:pb1:1572259759548272752> {row['kind']} | Competition Rewards", color=CHAMPAGNE,
        description=f"{mention} · **{activity}**\n"
                    f"<:pb1:1572259759548272752> 1st place · **{row['gain']:,} KC gained**\n\n"
                    "Staff will coordinate reward delivery here.\n\n"
                    f"[View WOM standings]({BASE}{row['competition_id']})")

def reward_claim_card(row):
    activity = re.sub(r"\b(?:BOTW|ROTW|boss of the week|raid of the week)\b", "", row["title"], flags=re.I).strip(" ~|:-")
    activity = discord.utils.escape_markdown(discord.utils.escape_mentions(activity or row["title"]))
    winner = discord.utils.escape_markdown(discord.utils.escape_mentions(row["rsn"]))
    return discord.Embed(title=f"<:pb1:1572259759548272752> {row['kind']} | Reward Claim", color=CHAMPAGNE,
        description=f"**{activity}**\n"
                    f"**Winner:** {winner}\n"
                    f"1st place · **{row['gain']:,} KC gained**\n\n"
                    f"[View WOM Standings]({BASE}{row['competition_id']})")


def reward_card_signature(card):
    # Ignore Discord-generated metadata such as embed type/flags.
    return (card.title, card.description, card.color, len(card.fields))


def reward_opening_matches(message, row, bot_id):
    if message.author.id != bot_id or message.webhook_id is not None or len(message.embeds) != 1 or message.attachments:
        return False
    # Never edit staff/member conversation or unrelated bot messages.
    content = message.content.strip()
    if any(not re.fullmatch(r"<@&\d+>", token) or int(token[3:-1]) not in REWARD_PING_STAFF
           for token in content.split()):
        return False
    card = message.embeds[0]
    if reward_card_signature(card) not in (reward_card_signature(legacy_reward_claim_card(row, f"<@{row['discord_id']}>")),
                                           reward_card_signature(reward_claim_card(row))):
        return False
    components = [child for group in message.components for child in group.children]
    return (len(components) == 1 and components[0].custom_id == f"novus:weeklypayout:{row['competition_id']}"
            and components[0].label in ("Confirm Reward Delivery", "Confirm Delivery")
            and components[0].style == discord.ButtonStyle.success and not components[0].disabled)


def reward_payout_view(cid):
    view = discord.ui.View(timeout=None)
    view.add_item(PayoutButton(cid))
    return view


def flag(name):
    return os.getenv(name, "").lower() == "true"

def workflow_flags():
    """Non-secret startup diagnostics; never log environment values or credentials."""
    names = ("WOM_WINNER_CLAIMS_ENABLED", "WOM_WINNER_CLAIMS_WRITE",
             "WOM_WINNER_ANNOUNCEMENTS_ENABLED", "WOM_WINNER_SELECTION_ENABLED",
             "WOM_AUTO_CREATE_ENABLED", "WOM_WEEKLY_PUBLICATION_ENABLED",
             "WOM_WINNER_PREFLIGHT_ONLY", "NATIVE_REWARD_ARCHIVE_ENABLED")
    return {name: flag(name) for name in names}


def parse_time(value):
    t = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    if t.tzinfo is None:
        raise ValueError("Missing timezone")
    return t.astimezone(UTC)

def kind(row):
    if row.get("groupId") != GROUP or row.get("type") != "classic":
        return None
    title = row.get("title", "")
    a = bool(re.search(r"\b(?:BOTW|boss of the week)\b", title, re.I))
    b = bool(re.search(r"\b(?:ROTW|raid of the week)\b", title, re.I))
    return ("BOTW" if a else "ROTW") if a != b else None

def ranked_players(row):
    """Use WOM's ranked metric, including the combined total for multi-metric raids."""
    metrics = row.get("metrics") or [{"metric": row.get("metric")}]
    names = [m["metric"] for m in metrics]
    if not names or any(not isinstance(m, str) or not m for m in names):
        raise ValueError("Missing competition metrics")
    ranked = "total" if len(names) > 1 else names[0]
    parts = row["participations"]
    if not isinstance(parts, list) or len(parts) != row["participantCount"]:
        raise ValueError("Incomplete standings")
    result = []
    for p in parts:
        values = [d["values"]["gained"] for d in p["deltas"] if d["metric"] == ranked]
        if len(values) != 1 or type(values[0]) not in (int, float):
            raise ValueError("Unverified participant gain")
        gain = values[0]
        if gain > 0:
            if not float(gain).is_integer():
                raise ValueError("Non-integral KC")
            player = p["player"]
            if player["id"] != p["playerId"]:
                raise ValueError("Mismatched WOM player")
            result.append((int(gain), int(player["id"]), str(player.get("displayName") or player["username"])))
    result.sort(reverse=True)
    return result

def winning_player(row):
    result = ranked_players(row)
    if not result or (len(result) > 1 and result[0][0] == result[1][0]):
        return None
    return result[0]

def selection_deadline(end):
    local = end.astimezone(ET)
    sunday = local.date() + dt.timedelta(days=(6-local.weekday()) % 7)
    return dt.datetime.combine(sunday, dt.time(9), tzinfo=ET)

def weekly_creation_at(end):
    """Saturday 9 AM Eastern, independently of the Sunday selection cutoff."""
    return selection_deadline(end) - dt.timedelta(days=1)


def normalize_metric(value):
    return re.sub(r"[^a-z0-9]+", "_", value.casefold()).strip("_")

def is_raid(metric):
    return any(metric == prefix or metric.startswith(prefix + "_") for prefix in RAID_PREFIXES)

def eligible_metrics(player, category):
    bosses = player.get("latestSnapshot", {}).get("data", {}).get("bosses")
    if not isinstance(bosses, dict) or not bosses:
        raise ValueError("WOM boss metric catalog unavailable")
    return sorted(key for key, item in bosses.items()
                  if isinstance(key, str) and isinstance(item, dict)
                  and item.get("metric") == key
                  and is_raid(key) == (category == "ROTW"))

def resolve_metric(value, allowed):
    normalized = normalize_metric(value)
    aliases = {"cox": "chambers_of_xeric", "cox_cm": "chambers_of_xeric_challenge_mode",
               "tob": "theatre_of_blood", "tob_hm": "theatre_of_blood_hard_mode",
               "toa": "tombs_of_amascut", "toa_expert": "tombs_of_amascut_expert",
               "tfa": "the_fractured_archive"}
    key = aliases.get(normalized, normalized)
    return key if key in allowed else None

def reserve_selection(cid, winner, metric, now, *, recorded=False):
    with sqlite3.connect(DB, timeout=15) as c:
        return c.execute("""INSERT OR IGNORE INTO weekly_activity_selections
                         (competition_id,discord_id,metric,selected_at,post_state)
                         VALUES (?,?,?,?,?)""",
                         (cid,winner,metric,now.isoformat(),"recorded" if recorded else "sending")).rowcount == 1

def selection_row(cid):
    with sqlite3.connect(DB, timeout=15) as c:
        c.row_factory = sqlite3.Row
        return c.execute("SELECT * FROM weekly_activity_selections WHERE competition_id=?", (cid,)).fetchone()

def selection_confirmed(selection):
    return selection is not None and selection["post_state"] in ("recorded", "sent")

def selection_posted(cid, message_id):
    with sqlite3.connect(DB, timeout=15) as c:
        c.execute("UPDATE weekly_activity_selections SET post_state='sent', message_id=? WHERE competition_id=? AND post_state='sending'",
                  (message_id,cid))

def ended_notice_ids(message, now):
    """Trust only the official WOM app in the configured guild and channel."""
    if (getattr(message.guild, "id", None) != GUILD
            or getattr(message.channel, "id", None) != WOM_CHANNEL_ID
            or getattr(message.author, "id", None) != WOM_BOT_ID
            or not message.author.bot or message.webhook_id
            or not CUTOFF <= message.created_at <= now
            or now-message.created_at > dt.timedelta(days=3)):
        return {}
    notices = {}
    for embed in message.embeds:
        title = embed.title or ""
        match = re.fullmatch(r"https://wiseoldman\.net/competitions/([1-9][0-9]*)/?", embed.url or "")
        if match and title.lower().endswith("has ended!"):
            notices[int(match.group(1))] = message.created_at
    return notices


def completed_pairs(rows, now):
    """Only announce an unambiguous pair from the same completed competition window."""
    windows = {}
    for row in rows:
        category = kind(row)
        if not category:
            continue
        start, end = parse_time(row["startsAt"]), parse_time(row["endsAt"])
        if end < CUTOFF or not start < end <= now or now-end > dt.timedelta(days=3):
            continue
        windows.setdefault((start,end), []).append((category,int(row["id"])))
    return [(end, dict(entries)) for (_,end),entries in windows.items()
            if len(entries) == 2 and {category for category,_ in entries} == {"BOTW","ROTW"}
            and len({cid for _,cid in entries}) == 2]

def public_winners_card(boss, raid, standings=None, number=None):
    title = "Weekly Winners" if number is None else f"Weekly Winners #{number}"
    card = discord.Embed(title=title, color=CHAMPAGNE)
    for row, label in ((boss,"Boss of the Week"),(raid,"Raid of the Week")):
        # Escape untrusted WOM title text, while keeping the original competition link.
        activity = re.sub(r"\b(?:BOTW|ROTW|boss of the week|raid of the week)\b", "", row["title"], flags=re.I).strip(" ~|:-")
        activity = discord.utils.escape_markdown(activity or row["title"])
        podium = f"<@{row['discord_id']}> · **{row['gain']:,} KC**"
        if standings is not None:
            entries = standings[row["competition_id"]][:3]
            lines = []
            for index, (gain, pid, rsn) in enumerate(entries):
                name = discord.utils.escape_markdown(discord.utils.escape_mentions(rsn))
                if index == 0:
                    name = f"<@{row['discord_id']}>"
                lines.append(f"{('<:pb1:1572259759548272752>','<:pb2:1572259827885940928>','<:pb3:1572260053191491634>')[index]} {name} · **{gain:,} KC**")
            podium = "\n".join(lines)
        card.add_field(name=label,value=f"**{activity}**\n{podium}\n[Standings]({BASE}{row['competition_id']})",inline=False)
    return card

def announcement_row(boss_id, raid_id):
    with sqlite3.connect(DB, timeout=15) as c:
        c.row_factory = sqlite3.Row
        return c.execute("SELECT rowid AS number, * FROM weekly_winner_announcements WHERE boss_id=? AND raid_id=?", (boss_id, raid_id)).fetchone()

def winner_view(boss, raid, standings=None, number=None, *, now=None):
    now = dt.datetime.now(UTC) if now is None else now
    selection_enabled = flag("WOM_WINNER_SELECTION_ENABLED")
    deadline = selection_deadline(parse_time(boss["end_at"])) if selection_enabled else None
    card = public_winners_card(boss, raid, standings, number)
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.TextDisplay(f"<@&{EVENTS_ROLE_ID}>"))
    container = discord.ui.Container(accent_colour=CHAMPAGNE)
    container.add_item(discord.ui.TextDisplay(f"## {card.title}"))
    intro = "First-place winners: claim your reward"
    if selection_enabled:
        intro += " and select next week's activity below."
        intro += f"\n-# Selection deadline: <t:{int(deadline.timestamp())}:f>"
    else:
        intro += " below."
    container.add_item(discord.ui.TextDisplay(intro))
    for row, field in zip((boss, raid), card.fields):
        container.add_item(discord.ui.Separator())
        container.add_item(discord.ui.TextDisplay(f"### {field.name}\n{field.value}"))
        cid = row["competition_id"]
        paid = payout_row(cid)
        selected = selection_row(cid)
        if paid and selection_confirmed(selected):
            continue
        buttons = discord.ui.ActionRow()
        if selection_enabled:
            button = SelectButton(row["kind"], cid)
            if selection_confirmed(selected):
                button.item.disabled = True
                button.item.label = "Selection Confirmed"
            elif now >= deadline:
                button.item.disabled = True
                button.item.label = "Selection Closed"
            buttons.add_item(button)
        button = ClaimButton(cid)
        if paid:
            button.item.disabled = True
            button.item.label = "Reward Delivered"
        elif row["ticket_state"] == "created":
            button.item.disabled = True
            button.item.label = "Reward Claimed"
        buttons.add_item(button)
        container.add_item(buttons)
    view.add_item(container)
    return view


def canonical_winner_components(components):
    """Compare Discord's returned component tree with the intended layout.

    Discord assigns numeric component IDs and may emit optional default fields
    on readback. Do not ignore custom IDs, labels, contents, colors or state.
    """
    def normalize(component):
        value = dict(component)
        value.pop("id", None)
        if "components" in value:
            value["components"] = [normalize(child) for child in value["components"]]
        if value.get("type") == 2:
            value.setdefault("disabled", False)
        elif value.get("type") == 14:
            value.setdefault("divider", True)
            value.setdefault("spacing", 1)
        elif value.get("type") == 17:
            value.setdefault("spoiler", False)
        return value
    return [normalize(component) for component in components]


def winner_message_matches(message, view):
    if getattr(message, "content", None) or getattr(message, "embeds", ()):
        return False
    actual = [component.to_dict() for component in getattr(message, "components", ())]
    return canonical_winner_components(actual) == canonical_winner_components(view.to_components())


async def edit_winner_announcement_if_changed(message, view):
    if winner_message_matches(message, view):
        return False
    await message.edit(content=None, embeds=[], view=view, allowed_mentions=discord.AllowedMentions.none())
    log.info("Weekly winner announcement updated message=%s", message.id)
    return True


def reserve_announcement(boss_id, raid_id):
    with sqlite3.connect(DB, timeout=15) as c:
        return c.execute("INSERT OR IGNORE INTO weekly_winner_announcements (boss_id,raid_id,state) VALUES (?,?,'sending')",
                         (boss_id,raid_id)).rowcount == 1

def announcement_posted(boss_id, raid_id, message_id):
    with sqlite3.connect(DB, timeout=15) as c:
        c.execute("UPDATE weekly_winner_announcements SET state='sent',message_id=? WHERE boss_id=? AND raid_id=? AND state='sending'",
                  (message_id,boss_id,raid_id))

def published_selection_pairs():
    with sqlite3.connect(DB, timeout=15) as c:
        return c.execute("SELECT boss_id,raid_id FROM weekly_winner_announcements WHERE state='sent'").fetchall()

def reserve_selection_handoff(boss_id, raid_id):
    with sqlite3.connect(DB, timeout=15) as c:
        return c.execute("INSERT OR IGNORE INTO weekly_selection_handoffs (boss_id,raid_id,state) VALUES (?,?,'sending')",
                         (boss_id,raid_id)).rowcount == 1

def finish_selection_handoff(boss_id, raid_id, message_id):
    with sqlite3.connect(DB, timeout=15) as c:
        c.execute("UPDATE weekly_selection_handoffs SET state='sent',message_id=? WHERE boss_id=? AND raid_id=? AND state='sending'",
                  (message_id,boss_id,raid_id))
        c.execute("UPDATE weekly_activity_selections SET post_state='sent',message_id=? WHERE competition_id IN (?,?) AND post_state='recorded'",
                  (message_id,boss_id,raid_id))

def next_competition_window(end):
    end = end.astimezone(ET)
    friday = end.date() + dt.timedelta(days=(4-end.weekday()) % 7)
    start = dt.datetime.combine(friday + dt.timedelta(days=3), dt.time(10), tzinfo=ET)
    finish = dt.datetime.combine(friday + dt.timedelta(days=7), dt.time(14), tzinfo=ET)
    return start, finish

def combined_selection_card(rows, selections, guild=None, created=None, event_id=None):
    """Mirror public weekly competition styling while retaining staff handoff details."""
    card = discord.Embed(title=WEEKLY_PLANNING_TITLE, color=CHAMPAGNE)
    start, finish = next_competition_window(parse_time(rows[0]["end_at"]))
    destination = (f"[View Event](https://discord.com/events/{guild.id}/{event_id})"
                   if event_id else f"[Open Novus on WOM](https://wiseoldman.net/groups/{GROUP})")
    card.description = f"{weekly_schedule_text(start, finish)}\n{destination}"
    for row, selected in zip(rows, selections):
        category = row["kind"]
        label = "Boss of the Week" if category == "BOTW" else "Raid of the Week"
        if selection_confirmed(selected):
            url = f"{BASE}{created[category]}" if created and category in created else None
            value = weekly_activity_text(guild, selected["metric"], url)
            get_member = getattr(guild, "get_member", None)
            # Use a true guild mention, even when the member is not cached.
            selector = f"<@{row['discord_id']}>"
            value += f"\nSelected by {selector}"
        else:
            value = "No selection submitted. Staff may choose."
        if category == "BOTW":
            value += "\n\u200b"
        card.add_field(name=label, value=value, inline=False)
    return card


def reserve_followup(cid, action):
    if action not in ("reminder","fallback"):
        raise ValueError("Invalid followup action")
    with sqlite3.connect(DB, timeout=15) as c:
        return c.execute("INSERT OR IGNORE INTO weekly_selection_followups (competition_id,action,state) VALUES (?,?,'sending')",
                         (cid,action)).rowcount == 1

def followup_done(cid, action):
    with sqlite3.connect(DB, timeout=15) as c:
        c.execute("UPDATE weekly_selection_followups SET state='sent' WHERE competition_id=? AND action=? AND state='sending'",(cid,action))

def due_followup(end, now, selected, dm_state):
    if selected:
        return None
    deadline = selection_deadline(end)
    if now >= deadline:
        return "fallback" if now < deadline + dt.timedelta(days=1) else None
    reminder = deadline - dt.timedelta(days=1)
    if now >= reminder and dm_state == "sent":
        return "reminder"
    return None

def payout_row(cid):
    with sqlite3.connect(DB, timeout=15) as c:
        return c.execute('SELECT staff_id, confirmed_at FROM weekly_payouts WHERE competition_id=?',(cid,)).fetchone()

def initialize():
    with sqlite3.connect(DB, timeout=15) as c:
        c.execute('CREATE TABLE IF NOT EXISTS weekly_payouts (competition_id INTEGER PRIMARY KEY, staff_id INTEGER NOT NULL, confirmed_at TEXT NOT NULL)')
        c.execute("""CREATE TABLE IF NOT EXISTS weekly_prize_claims (
            competition_id INTEGER PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL,
            end_at TEXT NOT NULL, player_id INTEGER NOT NULL, rsn TEXT NOT NULL,
            gain INTEGER NOT NULL, discord_id INTEGER NOT NULL, observed_at TEXT NOT NULL,
            dm_state TEXT NOT NULL DEFAULT 'pending', ticket_state TEXT NOT NULL DEFAULT 'none',
            ticket_id INTEGER
        )""")
        c.execute("""CREATE TABLE IF NOT EXISTS weekly_activity_selections (
            competition_id INTEGER PRIMARY KEY, discord_id INTEGER NOT NULL,
            metric TEXT NOT NULL, selected_at TEXT NOT NULL,
            post_state TEXT NOT NULL, message_id INTEGER
        )""")
        c.execute("""CREATE TABLE IF NOT EXISTS weekly_winner_announcements (
            boss_id INTEGER NOT NULL UNIQUE, raid_id INTEGER NOT NULL UNIQUE,
            state TEXT NOT NULL, message_id INTEGER,
            PRIMARY KEY (boss_id,raid_id)
        )""")
        c.execute("""CREATE TABLE IF NOT EXISTS weekly_selection_handoffs (
            boss_id INTEGER NOT NULL UNIQUE, raid_id INTEGER NOT NULL UNIQUE,
            state TEXT NOT NULL, message_id INTEGER, PRIMARY KEY (boss_id,raid_id)
        )""")
        c.execute("""CREATE TABLE IF NOT EXISTS weekly_wom_creation (
            source_id INTEGER PRIMARY KEY, state TEXT NOT NULL, wom_id INTEGER
        )""")
        c.execute("""CREATE TABLE IF NOT EXISTS weekly_publication (
            wom_id INTEGER NOT NULL, stage TEXT NOT NULL, object_id INTEGER,
            PRIMARY KEY (wom_id,stage)
        )""")
        c.execute("""CREATE TABLE IF NOT EXISTS weekly_selection_followups (
            competition_id INTEGER NOT NULL, action TEXT NOT NULL,
            state TEXT NOT NULL, PRIMARY KEY (competition_id,action)
        )""")

def linked_discord_id(player_id):
    with sqlite3.connect(DB, timeout=15) as c:
        rows = c.execute("""SELECT discord_id FROM links WHERE guild_id=? AND wom_id=?
                    UNION SELECT discord_id FROM alt_links WHERE guild_id=? AND wom_id=?""",
                    (GUILD, player_id, GUILD, player_id)).fetchall()
    return int(rows[0][0]) if len(rows) == 1 else None

def claim_row(cid):
    with sqlite3.connect(DB, timeout=15) as c:
        c.row_factory = sqlite3.Row
        return c.execute("SELECT * FROM weekly_prize_claims WHERE competition_id=?", (cid,)).fetchone()

def update_state(cid, column, old, new):
    if column not in ("dm_state", "ticket_state"):
        raise ValueError("Invalid state column")
    with sqlite3.connect(DB, timeout=15) as c:
        return c.execute(f"UPDATE weekly_prize_claims SET {column}=? WHERE competition_id=? AND {column}=?",
                         (new, cid, old)).rowcount == 1

def save_observation(cid, category, title, end, winner, discord_id, now):
    gain, pid, rsn = winner
    with sqlite3.connect(DB, timeout=15) as c:
        existing = c.execute("SELECT dm_state, player_id, gain, discord_id, end_at, kind FROM weekly_prize_claims WHERE competition_id=?", (cid,)).fetchone()
        if existing is None:
            c.execute("""INSERT INTO weekly_prize_claims
                (competition_id,kind,title,end_at,player_id,rsn,gain,discord_id,observed_at)
                VALUES (?,?,?,?,?,?,?,?,?)""",
                (cid,category,title,end.isoformat(),pid,rsn,gain,discord_id,now.isoformat()))
            return False
        if existing[0] != "pending":
            return False
        if tuple(existing[1:]) != (pid,gain,discord_id,end.isoformat(),category):
            c.execute("""UPDATE weekly_prize_claims SET kind=?,title=?,end_at=?,player_id=?,rsn=?,
                      gain=?,discord_id=?,observed_at=? WHERE competition_id=? AND dm_state='pending'""",
                      (category,title,end.isoformat(),pid,rsn,gain,discord_id,now.isoformat(),cid))
            return False
    return True

class ClaimButton(discord.ui.DynamicItem[discord.ui.Button], template=r"novus:weeklyclaim:(?P<cid>[1-9]\d*)"):
    def __init__(self, cid):
        self.cid = int(cid)
        super().__init__(discord.ui.Button(label="Claim Reward", style=discord.ButtonStyle.success,
                         custom_id=f"novus:weeklyclaim:{self.cid}"))
    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["cid"])
    async def callback(self, interaction):
        cog = interaction.client.get_cog("WeeklyPrizeClaims")
        if cog is None:
            await interaction.response.send_message("Prize claim is unavailable. Please contact staff.", ephemeral=True)
            return
        await cog.claim(interaction, self.cid)

class PayoutButton(discord.ui.DynamicItem[discord.ui.Button], template=r"novus:weeklypayout:(?P<cid>[1-9]\d*)"):
    def __init__(self, cid):
        self.cid = int(cid)
        super().__init__(discord.ui.Button(label="Confirm Delivery", style=discord.ButtonStyle.success, custom_id=f"novus:weeklypayout:{self.cid}"))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["cid"])

    async def callback(self, interaction):
        cog = interaction.client.get_cog("WeeklyPrizeClaims")
        if cog is None:
            await interaction.response.send_message("Reward confirmation unavailable.", ephemeral=True)
            return
        await cog.confirm_payout(interaction, self.cid)

class SelectButton(discord.ui.DynamicItem[discord.ui.Button],
                   template=r"novus:weeklyselect:(?P<category>BOTW|ROTW):(?P<cid>[1-9]\d*)"):
    def __init__(self, category, cid):
        self.category, self.cid = category, int(cid)
        label = "Select Next Raid" if category == "ROTW" else "Select Next Boss"
        super().__init__(discord.ui.Button(label=label, style=discord.ButtonStyle.primary,
                         custom_id=f"novus:weeklyselect:{category}:{self.cid}"))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["category"], match["cid"])

    async def callback(self, interaction):
        cog = interaction.client.get_cog("WeeklyPrizeClaims")
        if cog is None:
            await interaction.response.send_message("Selection unavailable. Contact staff.", ephemeral=True)
            return
        await cog.open_selection(interaction, self.cid, self.category)

class ActivityModal(discord.ui.Modal):
    def __init__(self, cog, cid, category):
        super().__init__(title="Select Next Raid" if category == "ROTW" else "Select Next Boss", timeout=300)
        self.cog, self.cid = cog, cid
        self.activity = discord.ui.TextInput(label="WOM activity name", max_length=100,
            placeholder="e.g. TFA, CoX CM" if category == "ROTW" else "e.g. Phantom Muspah")
        self.add_item(self.activity)

    async def on_submit(self, interaction):
        await self.cog.validate_selection(interaction, self.cid, self.activity.value)

class ActivityPicker(discord.ui.View):
    def __init__(self,cog,cid,metrics,page=0):
        super().__init__(timeout=300)
        if not metrics:
            raise ValueError("No eligible activities")
        total_pages=(len(metrics)+24)//25
        if not 0 <= page < total_pages:
            raise ValueError("Activity page out of range")
        self.cog,self.cid,self.metrics,self.page = cog,cid,metrics,page
        picker = discord.ui.Select(placeholder=f"Select activity (Page {page+1} of {total_pages})",options=[discord.SelectOption(label=m.replace("_"," ").title()[:100],value=m) for m in metrics[page*25:(page+1)*25]])
        async def choose(interaction):
            if cog.authorized_selection(interaction,cid) is None:
                await interaction.response.send_message("Selection unavailable or expired. Contact staff.",ephemeral=True)
                return
            await cog.confirm_selection(interaction,cid,picker.values[0])
        picker.callback=choose
        self.add_item(picker)
        if total_pages>1:
            for label,delta in (("Previous Page",-1),("Next Page",1)):
                button=discord.ui.Button(label=label,style=discord.ButtonStyle.secondary,disabled=not 0 <= page+delta < total_pages,row=1)
                async def move(interaction,delta=delta):
                    if cog.authorized_selection(interaction,cid) is None:
                        await interaction.response.send_message("Selection unavailable or expired. Contact staff.",ephemeral=True)
                        return
                    if not 0 <= page+delta < total_pages:
                        await interaction.response.defer()
                        return
                    await interaction.response.edit_message(view=ActivityPicker(cog,cid,metrics,page+delta))
                button.callback=move
                self.add_item(button)

class ConfirmSelection(discord.ui.View):
    def __init__(self, cog, cid, metric, winner):
        super().__init__(timeout=180)
        self.cog, self.cid, self.metric, self.winner = cog, cid, metric, winner

    @discord.ui.button(label="Confirm Selection", style=discord.ButtonStyle.success)
    async def confirm(self, interaction, button):
        if interaction.user.id != self.winner:
            await interaction.response.send_message("This selection belongs to another member.", ephemeral=True)
            return
        await self.cog.confirm_selection(interaction, self.cid, self.metric)

class WeeklyPrizeClaims(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.lock = asyncio.Lock()

    async def cog_load(self):
        log.info("Weekly prize workflow switches: %s", workflow_flags())
        if not flag("WOM_WINNER_CLAIMS_ENABLED"):
            log.info("Weekly prize workflow disabled by configuration")
            return
        if not os.getenv("NOVUS_DATA_DIR"):
            log.error("Weekly prize claims require persistent NOVUS_DATA_DIR; disabled")
            return
        initialize()
        self.bot.add_dynamic_items(ClaimButton, SelectButton, PayoutButton)
        self.scan.start()
        self.start_notices.start()
        log.info("Weekly prize workflow scanner scheduled; persistent storage configured")

    def cog_unload(self):
        self.scan.cancel()
        self.start_notices.cancel()
        self.bot.remove_dynamic_items(ClaimButton, SelectButton, PayoutButton)

    @tasks.loop(seconds=20)
    async def start_notices(self):
        # Independent of WOM's quarter-hour scanner so reminders land at the start.
        if not flag("WOM_WEEKLY_PUBLICATION_ENABLED") or flag("WOM_WINNER_PREFLIGHT_ONLY"):
            return
        try:
            guild = self.bot.get_guild(GUILD)
            root = os.getenv("NOVUS_DATA_DIR")
            if guild is None or not root or os.path.realpath(root) != os.path.realpath(os.getcwd()):
                return
            now = dt.datetime.now(UTC)
            for event in await guild.fetch_scheduled_events():
                due = notice_due(event, now, self.bot.user.id)
                # Edit only a known, recently started active event; never replay a late notice.
                refresh = (event.creator_id == self.bot.user.id
                           and event.status == discord.EventStatus.active
                           and event.start_time <= now < event.start_time + dt.timedelta(hours=24)
                           and (event.end_time is None or now < event.end_time))
                location_pending=weekly_location_pending(event,now,self.bot.user.id)
                if event.name != "BOTW & ROTW" or not (due or refresh or location_pending):
                    continue
                # Only our own verified, paired WOM publication is eligible.
                with sqlite3.connect(DB, timeout=15) as conn:
                    ids = {row[0] for row in conn.execute(
                        "SELECT wom_id FROM weekly_publication WHERE stage='event' AND object_id=?",
                        (event.id,))}
                if len(ids) != 2:
                    continue
                by_kind = weekly_event_activities(event.description, ids)
                if not by_kind:
                    continue
                if location_pending:
                    event=await polish_weekly_event_location(event,ids,now,self.bot.user.id)
                if not (due or refresh):
                    continue
                labels = ("Boss of the Week", "Raid of the Week")
                metrics = {category: normalize_metric(by_kind[label][0])
                           for category, label in zip(("BOTW", "ROTW"), labels)}
                urls = tuple(by_kind[label][1] for label in labels)
                desired_description = weekly_event_description(guild, metrics, urls)
                # Only change the description of the already ledger-verified event.
                # Leave dates, event status, participants and existing event ID alone.
                if event.description != desired_description and (due or refresh):
                    attempted = getattr(self, "_weekly_description_refreshes", None)
                    if attempted is None:
                        attempted = self._weekly_description_refreshes = set()
                    if event.id not in attempted:
                        attempted.add(event.id)
                        try:
                            edited = await event.edit(description=desired_description)
                            if edited.description == desired_description:
                                log.info("Weekly event description refreshed in place event=%s", event.id)
                            else:
                                log.warning("Weekly event description readback mismatch event=%s", event.id)
                        except discord.HTTPException:
                            log.warning("Weekly event description edit unavailable event=%s", event.id, exc_info=True)
                activities = [weekly_activity_text(guild, normalize_metric(by_kind[label][0]))
                              for label in ("Boss of the Week", "Raid of the Week")]
                legacy = ("This week's **BOTW & ROTW** are officially underway! Good luck at "
                          + " and ".join(activities) + f". [View Event]({event.url})")
                previous = ("**NOVUS | Weekly Competitions Are Live!**\n"
                            f"**BOTW:** {activities[0]}\n"
                            f"**ROTW:** {activities[1]}\n\n"
                            f"Good luck, everyone! [View Event]({event.url})")
                previous_heading = ("## NOVUS | Weekly Competitions Are Live!\n\n"
                                    f"**BOTW:** {activities[0]}\n"
                                    f"**ROTW:** {activities[1]}\n\n"
                                    f"*Good luck, everyone!* [View Event]({event.url})")
                linked_activities = [
                    weekly_activity_text(guild, normalize_metric(by_kind[label][0]), by_kind[label][1])
                    for label in ("Boss of the Week", "Raid of the Week")
                ]
                previous_linked = ("## NOVUS | Weekly Competitions Are Live!\n\n"
                                   f"**BOTW:** {linked_activities[0]}\n"
                                   f"**ROTW:** {linked_activities[1]}\n\n"
                                   f"*Good luck, everyone!* [View Event]({event.url})")
                # Suppress only WOM website unfurls; retain the native event card.
                quiet_links = [
                    weekly_activity_text(guild, normalize_metric(by_kind[label][0]), f"<{by_kind[label][1]}>")
                    for label in ("Boss of the Week", "Raid of the Week")
                ]
                content = ("## NOVUS | Weekly Competitions Are Live!\n\n"
                           f"**BOTW:** {quiet_links[0]}\n"
                           f"**ROTW:** {quiet_links[1]}\n\n"
                           f"*Good luck, everyone!* [View Event]({event.url})")
                if due and await send_start_notice(guild, DB, event, content):
                    log.info("Weekly event start notice delivered event=%s", event.id)
                elif refresh:
                    refreshed = getattr(self, "_refreshed_start_notice_ids", None)
                    if refreshed is None:
                        refreshed = self._refreshed_start_notice_ids = set()
                    if event.id in refreshed:
                        continue
                    with sqlite3.connect(DB, timeout=15) as conn:
                        exists = conn.execute(
                            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='event_start_notices'"
                        ).fetchone()
                        row = conn.execute(
                            "SELECT message_id FROM event_start_notices WHERE event_id=?", (event.id,)
                        ).fetchone() if exists else None
                    if not row or not row[0]:
                        continue
                    channel = await guild.fetch_channel(GENERAL_CHAT_ID)
                    if (not isinstance(channel, discord.TextChannel)
                            or channel.id != GENERAL_CHAT_ID or channel.guild.id != GUILD):
                        continue
                    try:
                        message = await channel.fetch_message(row[0])
                    except discord.NotFound:
                        refreshed.add(event.id)
                        continue
                    if message.author.id == self.bot.user.id and message.content in (legacy, previous, previous_heading, previous_linked):
                        await message.edit(content=content, allowed_mentions=discord.AllowedMentions.none())
                        log.info("Weekly event start notice refreshed in place event=%s", event.id)
                    refreshed.add(event.id)
        except Exception:
            log.exception("Weekly event start notice check failed; uncertain sends will not be duplicated")

    @start_notices.before_loop
    async def before_start_notices(self):
        await self.bot.wait_until_ready()

    async def get(self, path, params=None):
        headers = {}
        if os.getenv("WOM_API_KEY"):
            headers["x-api-key"] = os.environ["WOM_API_KEY"]
        from wom_read_retry import get_json
        _, data = await get_json(self.bot.http_session, API+path, params=params, headers=headers,
                                 timeout=aiohttp.ClientTimeout(total=30), raise_status=True)
        return data

    async def review_competition(self, guild, row, now, *, ended_notice=None):
        category = kind(row)
        if not category:
            return
        end = parse_time(row["endsAt"])
        if end < CUTOFF or end > now or now-end > dt.timedelta(days=3):
            return
        cid = int(row["id"])
        prior = claim_row(cid)
        if prior and prior["dm_state"] != "pending":
            return
        confirmed_end = ended_notice is not None and end <= ended_notice <= now and ended_notice-end <= dt.timedelta(hours=2)
        if not confirmed_end and now-end < dt.timedelta(minutes=30):
            return
        detail = await self.get(f"/competitions/{cid}")
        if detail["id"] != cid or kind(detail) != category or parse_time(detail["endsAt"]) != end:
            raise ValueError("Competition detail did not match list")
        winner = winning_player(detail)
        if winner is None:
            log.warning("Weekly prize competition=%s tied or no positive gains; staff review", cid)
            return
        gain, pid, rsn = winner
        discord_id = linked_discord_id(pid)
        if discord_id is None:
            log.warning("Weekly prize competition=%s no unique verified Discord link; staff review", cid)
            return
        member = await guild.fetch_member(discord_id)
        if member.bot or not has_novus_member_role(member):
            log.warning("Weekly prize competition=%s member eligibility unverified; staff review", cid)
            return
        stable = save_observation(cid,category,detail["title"],end,winner,discord_id,now)
        if not stable and not confirmed_end:
            return
        saved = claim_row(cid)
        if not confirmed_end and now-parse_time(saved["observed_at"]) < dt.timedelta(minutes=15):
            return
        if not flag("WOM_WINNER_CLAIMS_WRITE"):
            log.info("Weekly prize dry-run: competition=%s kind=%s unique winner linked; events post eligible", cid, category)
            return
        # A stable observation is ready for the paired announcement.
        update_state(cid,"dm_state","pending","ready")

    async def announce_winners(self, guild, rows, now):
        if not (flag("WOM_WINNER_CLAIMS_WRITE") and flag("WOM_WINNER_ANNOUNCEMENTS_ENABLED")):
            return
        for end, pair in completed_pairs(rows,now):
            publish_at = end.astimezone(ET) + dt.timedelta(minutes=30)
            if now < publish_at:
                continue
            boss, raid = claim_row(pair["BOTW"]), claim_row(pair["ROTW"])
            if not all(row is not None and row["dm_state"] in ("ready", "sent")
                       and parse_time(row["end_at"]) == end and linked_discord_id(row["player_id"]) == row["discord_id"]
                       for row in (boss,raid)):
                continue
            channel = await self.events_channel(guild)
            for row in (boss,raid):
                member = await guild.fetch_member(row["discord_id"])
                if member.bot or not has_novus_member_role(member):
                    raise ValueError("Winner membership not verified")
            standings = {}
            for row in (boss,raid):
                cid = row["competition_id"]
                detail = await self.get(f"/competitions/{cid}")
                ranked = ranked_players(detail)
                if winning_player(detail) != (row["gain"],row["player_id"],row["rsn"]):
                    break
                standings[cid] = ranked
            if len(standings) != 2:
                continue
            fresh = reserve_announcement(pair["BOTW"],pair["ROTW"])
            record = announcement_row(pair["BOTW"],pair["ROTW"])
            view = winner_view(boss, raid, standings, record["number"], now=now)
            try:
                if fresh:
                    message = await channel.send(view=view,allowed_mentions=event_announcement_mentions(guild,channel)["allowed_mentions"])
                    announcement_posted(pair["BOTW"],pair["ROTW"],message.id)
                    log.info("Weekly winner announcement published message=%s competitions=%s",message.id,pair)
                elif record["state"] == "sent" and record["message_id"]:
                    message = await channel.fetch_message(record["message_id"])
                    if message.author.id != self.bot.user.id:
                        raise ValueError("Announcement ownership mismatch")
                    await edit_winner_announcement_if_changed(message, view)
                else:
                    continue
                for row in (boss,raid):
                    update_state(row["competition_id"],"dm_state","ready","sent")
            except Exception:
                log.exception("Weekly winner announcement delivery uncertain ids=%s; staff review",pair)

    async def refresh_announcement(self, guild, cid):
        # Rebuild from persisted state; never create another public message here.
        try:
            with sqlite3.connect(DB, timeout=15) as c:
                c.row_factory = sqlite3.Row
                record = c.execute(
                    "SELECT rowid AS number, * FROM weekly_winner_announcements WHERE state='sent' AND (boss_id=? OR raid_id=?)",
                    (cid, cid)).fetchone()
            if not record or not record["message_id"]:
                return
            boss, raid = claim_row(record["boss_id"]), claim_row(record["raid_id"])
            if not boss or not raid:
                return
            standings = {}
            for row in (boss, raid):
                detail = await self.get(f"/competitions/{row['competition_id']}")
                if winning_player(detail) != (row["gain"], row["player_id"], row["rsn"]):
                    raise ValueError("Winner standings changed; staff review required")
                standings[row["competition_id"]] = ranked_players(detail)
            channel = await self.events_channel(guild)
            message = await channel.fetch_message(record["message_id"])
            if message.author.id != self.bot.user.id:
                raise ValueError("Announcement ownership mismatch")
            await edit_winner_announcement_if_changed(
                message, winner_view(boss, raid, standings, record["number"]))
        except Exception:
            log.exception("Weekly announcement refresh failed competition=%s; scan will retry", cid)

    async def ensure_next_wom(self, rows, selections, now):
        """Reconcile existing competitions before any write; never retry uncertain POSTs."""
        if not flag("WOM_AUTO_CREATE_ENABLED") or flag("WOM_WINNER_PREFLIGHT_ONLY"):
            return {}
        if (len(rows)!=2 or len(selections)!=2 or {r["kind"] for r in rows}!={"BOTW","ROTW"}
                or len({r["competition_id"] for r in rows})!=2
                or parse_time(rows[0]["end_at"])!=parse_time(rows[1]["end_at"])
                or not all(selection_confirmed(s) for s in selections)):
            return {}
        if any(s["discord_id"]!=r["discord_id"] or is_raid(s["metric"])!=(r["kind"]=="ROTW")
               for r,s in zip(rows,selections)):
            raise ValueError("Conflicting persisted winner selections")
        end = parse_time(rows[0]["end_at"])
        start, finish = next_competition_window(end)
        if now < weekly_creation_at(end) or now >= min(finish, start+dt.timedelta(days=1)):
            return {}
        code = os.getenv("WOM_GROUP_VERIFICATION_CODE")
        if not code and now < start:
            raise ValueError("WOM group verification credential unavailable")
        # A late restart can reconcile existing WOM competitions, never create them.
        created = {}
        for row, selection in zip(rows, selections):
            cid, category, metric = row["competition_id"], row["kind"], selection["metric"]
            candidates = []
            for offset in range(0, 5000, 50):
                page = await self.get(f"/groups/{GROUP}/competitions", {"limit":50,"offset":offset})
                if not isinstance(page,list):
                    raise ValueError("Invalid WOM competition listing")
                candidates.extend(page)
                if len(page) < 50:
                    break
            else:
                raise ValueError("Incomplete WOM competition listing; creation withheld")
            overlapping = [c for c in candidates if kind(c) == category and parse_time(c["startsAt"]) < finish and parse_time(c["endsAt"]) > start]
            if overlapping:
                if len(overlapping) != 1:
                    raise ValueError("Multiple overlapping WOM competitions; staff review")
                candidate = await self.get(f"/competitions/{overlapping[0]['id']}")
                metrics = [m["metric"] for m in candidate.get("metrics", [])] or [candidate.get("metric")]
                if (kind(candidate) != category or metrics != [metric]
                        or parse_time(candidate["startsAt"]) != start or parse_time(candidate["endsAt"]) != finish):
                    raise ValueError("Conflicting existing WOM competition; staff review")
                wom_id = int(candidate["id"])
            else:
                if now >= start:
                    continue
                with sqlite3.connect(DB, timeout=15) as c:
                    reserved = c.execute("INSERT OR IGNORE INTO weekly_wom_creation(source_id,state) VALUES (?,'sending')",(cid,)).rowcount
                if not reserved:
                    log.warning("WOM creation already reserved source=%s; awaiting reconciliation",cid)
                    continue
                payload = {"title": f"{category} | {metric.replace('_',' ').title()}", "metrics":[metric],
                           "startsAt":start.astimezone(UTC).isoformat(), "endsAt":finish.astimezone(UTC).isoformat(),
                           "groupId":GROUP, "groupVerificationCode":code}
                headers = {"x-api-key":os.environ["WOM_API_KEY"]} if os.getenv("WOM_API_KEY") else {}
                async with self.bot.http_session.post(API+"/competitions",json=payload,headers=headers,
                                                      timeout=aiohttp.ClientTimeout(total=30)) as response:
                    if response.status not in (200,201):
                        raise RuntimeError(f"WOM competition creation returned HTTP {response.status}; staff review")
                    result = await response.json()
                candidate = result.get("competition",result)
                wom_id = int(candidate["id"])
                verified = await self.get(f"/competitions/{wom_id}")
                metrics = [m["metric"] for m in verified.get("metrics", [])] or [verified.get("metric")]
                if (kind(verified) != category or metrics != [metric]
                        or parse_time(verified["startsAt"]) != start or parse_time(verified["endsAt"]) != finish):
                    raise ValueError("Created WOM competition verification failed; staff review")
            with sqlite3.connect(DB, timeout=15) as c:
                c.execute("INSERT INTO weekly_wom_creation(source_id,state,wom_id) VALUES (?,'verified',?) ON CONFLICT(source_id) DO UPDATE SET state='verified',wom_id=excluded.wom_id",(cid,wom_id))
            created[category] = wom_id
            log.info("Weekly WOM competition verified source=%s wom=%s",cid,wom_id)
        return created

    async def publish_next_week(self, guild, rows, selections, created, now):
        """Publish one paired event and one paired announcement, never a split duplicate."""
        if not flag("WOM_WEEKLY_PUBLICATION_ENABLED") or set(created) != {"BOTW","ROTW"}:
            return
        if guild.id != GUILD or len(rows)!=2 or len(selections)!=2 or {r["kind"] for r in rows} != {"BOTW","ROTW"}:
            raise ValueError("Invalid weekly competition pair")
        if not all(selection_confirmed(s) for s in selections):
            return
        end = parse_time(rows[0]["end_at"])
        if parse_time(rows[1]["end_at"]) != end:
            raise ValueError("Competition end times differ")
        start, finish = next_competition_window(end)
        if not weekly_creation_at(end) <= now < min(finish, start+dt.timedelta(days=1)):
            return
        reconcile_only = now >= start
        ids = (created["BOTW"],created["ROTW"])
        if any(type(cid) is not int or cid<=0 for cid in ids) or ids[0]==ids[1]:
            raise ValueError("Invalid WOM competition IDs")
        metrics = {row["kind"]:selected["metric"] for row,selected in zip(rows,selections)}
        channel = await self.events_channel(guild)
        bot_id = self.bot.user.id
        urls = tuple(f"{BASE}{cid}" for cid in ids)
        title = "BOTW & ROTW"

        def reserve(stage):
            # Reuse the existing per-competition ledger, atomically reserving
            # BOTH IDs. Any legacy split or uncertain write blocks a new send.
            with sqlite3.connect(DB,timeout=15) as conn:
                conn.execute("BEGIN IMMEDIATE")
                previous=conn.execute("SELECT wom_id,object_id FROM weekly_publication WHERE wom_id IN (?,?) AND stage=?",(*ids,stage)).fetchall()
                if previous:
                    return False
                conn.executemany("INSERT INTO weekly_publication(wom_id,stage) VALUES (?,?)",[(cid,stage) for cid in ids])
                return True

        def record(stage, object_id):
            with sqlite3.connect(DB,timeout=15) as conn:
                conn.execute("BEGIN IMMEDIATE")
                previous=conn.execute("SELECT object_id FROM weekly_publication WHERE wom_id IN (?,?) AND stage=?",(*ids,stage)).fetchall()
                if any(row[0] is not None and row[0]!=object_id for row in previous):
                    raise ValueError("Conflicting prior weekly publication; staff review")
                conn.executemany("INSERT INTO weekly_publication VALUES (?,?,?) ON CONFLICT(wom_id,stage) DO UPDATE SET object_id=excluded.object_id",[(cid,stage,object_id) for cid in ids])

        def references(text):
            return {int(value) for value in re.findall(r"https://wiseoldman\.net/competitions/([0-9]+)(?![0-9])",text or "")} & set(ids)

        def event_refs(event):
            return references(f"{getattr(event,'location','')}\n{event.description or ''}")

        def post_refs(message):
            parts=[message.content or ""]
            for embed in message.embeds:
                parts.extend([embed.url or "",embed.description or ""])
                parts.extend(field.value for field in embed.fields)
            return references("\n".join(parts))

        def verify_event(event):
            if (event_refs(event)!=set(ids) or event.start_time!=start
                    or event.end_time!=finish or event.name!=title
                    or getattr(event,"creator_id",None)!=bot_id
                    or getattr(event,"status",None)==discord.EventStatus.cancelled):
                raise ValueError("Existing weekly event is split or conflicts; staff review")

        def native_post_content(message,event_id):
            return message.content in {
                weekly_announcement_content(guild,event_id),
                weekly_announcement_content(guild,event_id,f"<@&{EVENTS_ROLE_ID}>"),
            }

        def verify_post(message,event_id):
            if message.author.id!=bot_id or getattr(message,"webhook_id",None):
                raise ValueError("Existing weekly announcement author conflicts; staff review")
            if not message.embeds and native_post_content(message,event_id):
                return
            # Migrate only a legacy, paired rich card linked to this exact event.
            if (post_refs(message)!=set(ids)
                    or len(message.embeds)!=1 or message.embeds[0].title not in (title, LEGACY_WEEKLY_ANNOUNCEMENT_TITLE, WEEKLY_ANNOUNCEMENT_TITLE)
                    or f"https://discord.com/events/{guild.id}/{event_id}" not in ((message.content or "") + "\n" + (message.embeds[0].description or ""))):
                raise ValueError("Existing weekly announcement is split or conflicts; staff review")

        events=await guild.fetch_scheduled_events()
        matching=[event for event in events if event_refs(event)]
        # Never publish alongside an unlinked/manual weekly event in the
        # same time window. Staff can reconcile it without automatic deletion.
        if any(not event_refs(e) and e.start_time<finish and e.end_time and e.end_time>start
               and re.search(r"\b(?:BOTW|ROTW|boss of the week|raid of the week)\b",e.name,re.I) for e in events):
            raise ValueError("Unlinked weekly event already exists; staff review")
        if len(matching)>1:
            raise ValueError("Multiple weekly events already exist; staff review")
        # Check posts before creating anything, including split legacy posts.
        with sqlite3.connect(DB,timeout=15) as conn:
            known_posts = {row[0] for row in conn.execute(
                "SELECT object_id FROM weekly_publication WHERE wom_id IN (?,?) AND stage='post' AND object_id IS NOT NULL",ids)}
        posts=[]
        async for message in channel.history(limit=None,after=selection_deadline(end)-dt.timedelta(days=2)):
            if (message.id in known_posts or post_refs(message)
                    or (matching and native_post_content(message,matching[0].id))):
                posts.append(message)
        if (len(posts)>1 or len(known_posts)>1
                or (posts and (posts[0].author.id!=bot_id or (known_posts and posts[0].id not in known_posts)))):
            raise ValueError("Conflicting weekly announcements; staff review")
        if matching:
            event=matching[0]
            verify_event(event)
        else:
            if posts:
                raise ValueError("Existing weekly announcement without verified event; staff review")
            if reconcile_only:
                return
            if not reserve("event"):
                log.warning("Combined weekly event reserved but missing boss=%s raid=%s; staff review",*ids)
                return
            description=weekly_event_description(guild, metrics, urls)
            sent=await guild.create_scheduled_event(name=title,start_time=start,end_time=finish,
                entity_type=discord.EntityType.external,privacy_level=discord.PrivacyLevel.guild_only,
                location=WEEKLY_EVENT_LOCATION,description=description)
            event=await guild.fetch_scheduled_event(sent.id)
            verify_event(event)
            if event.creator_id!=bot_id:
                raise ValueError("Created weekly event author mismatch")
        record("event",event.id)
        desired_description = weekly_event_description(guild, metrics, urls)
        if event.description != desired_description:
            activities = weekly_event_activities(event.description, ids)
            if (not activities or activities["Boss of the Week"][2] != ids[0]
                    or activities["Raid of the Week"][2] != ids[1]
                    or any(normalize_metric(activities[label][0]) != normalize_metric(metrics[category])
                           for category,label in zip(("BOTW","ROTW"),("Boss of the Week","Raid of the Week")))):
                raise ValueError("Weekly event description identity mismatch; staff review")
            before = (event.id, event.creator_id, event.name, event.start_time, event.end_time,
                      event.status, event.location)
            await event.edit(description=desired_description)
            event = await guild.fetch_scheduled_event(event.id)
            verify_event(event)
            if before != (event.id,event.creator_id,event.name,event.start_time,event.end_time,
                          event.status,event.location) or event.description != desired_description:
                raise ValueError("Weekly event description readback mismatch")
            log.info("Weekly native event description polished in place event=%s",event.id)
        if posts:
            message=posts[0]
            verify_post(message,event.id)
            mention = f"<@&{EVENTS_ROLE_ID}>"
            if not (message.content or "").startswith(mention + "\n"):
                mention = None
            content = weekly_announcement_content(guild, event.id, mention)
            if message.embeds or message.content != content:
                # Remove only the authored rich embed, not the native event
                # link preview or the event itself. Do not notify the role again.
                await message.edit(content=content,embeds=[],allowed_mentions=discord.AllowedMentions.none())
                message=await channel.fetch_message(message.id)
                verify_post(message,event.id)
                if message.content != content or message.embeds:
                    raise ValueError("Native-only weekly announcement readback mismatch")
                log.info("Combined weekly announcement native-only verified in place message=%s",message.id)
        else:
            if reconcile_only:
                return event.id
            if not reserve("post"):
                log.warning("Combined weekly announcement reserved but missing boss=%s raid=%s; staff review",*ids)
                return
            announcement = event_announcement_mentions(guild,channel)
            # The native event link in the message lets members open the upcoming
            # event and mark Interested before Monday, without another ping/post.
            announcement["content"] = weekly_announcement_content(guild, event.id, announcement["content"])
            sent=await channel.send(**announcement)
            message=await channel.fetch_message(sent.id)
            verify_post(message,event.id)
        record("post",message.id)
        log.info("Combined weekly Discord publication verified boss=%s raid=%s event=%s message=%s",*ids,event.id,message.id)
        return event.id

    async def combined_selection_handoffs(self, guild, now):
        # The caller holds the shared interaction/scan lock. Keep uncertain
        # sends reserved for staff reconciliation instead of pinging twice.
        for boss_id, raid_id in published_selection_pairs():
            try:
                rows = [claim_row(cid) for cid in (boss_id, raid_id)]
                if not all(rows) or rows[0]["kind"] != "BOTW" or rows[1]["kind"] != "ROTW":
                    continue
                end = parse_time(rows[0]["end_at"])
                start, finish = next_competition_window(end)
                if parse_time(rows[1]["end_at"]) != end or now < end or now >= min(finish, start+dt.timedelta(days=1)):
                    continue
                late_handoff = now >= selection_deadline(end)+dt.timedelta(days=1)
                selections = [selection_row(cid) for cid in (boss_id, raid_id)]
                if any(s is not None and not selection_confirmed(s) for s in selections):
                    log.warning("Combined weekly handoff withheld: uncertain prior selection %s/%s",boss_id,raid_id)
                    continue
                if not all(selection_confirmed(s) for s in selections) and now < selection_deadline(end):
                    continue
                # The persisted pair is authoritative. Missing or uncertain staff
                # messages must not block WOM creation or public reconciliation.
                created, event_id = {}, None
                if now >= weekly_creation_at(end) and all(selection_confirmed(s) for s in selections):
                    try:
                        created = await self.ensure_next_wom(rows,selections,now)
                        event_id = await self.publish_next_week(guild,rows,selections,created,now)
                    except Exception:
                        log.exception("Weekly automation needs review boss=%s raid=%s",boss_id,raid_id)
                with sqlite3.connect(DB, timeout=15) as c:
                    handoff = c.execute("SELECT state,message_id FROM weekly_selection_handoffs WHERE boss_id=? AND raid_id=?",(boss_id,raid_id)).fetchone()
                    if handoff and (handoff[0] != "sent" or not handoff[1]):
                        continue
                if late_handoff and not handoff:
                    continue
                if handoff:
                    channel = await self.planning_channel(guild)
                    message = await channel.fetch_message(handoff[1])
                    if (message.author.id != self.bot.user.id or len(message.embeds) != 1
                            or message.embeds[0].title not in (LEGACY_WEEKLY_PLANNING_TITLE, WEEKLY_PLANNING_TITLE)):
                        raise ValueError("Combined handoff identity mismatch")
                    if now < weekly_creation_at(end):
                        # Repair an already-delivered premature manual request in place.
                        # It has already notified staff; never send a second ping.
                        if all(selection_confirmed(s) for s in selections):
                            pending = "Selections confirmed. Automatic WOM creation is scheduled for Saturday at 9 AM ET."
                            if message.content != pending:
                                await message.edit(content=pending,allowed_mentions=discord.AllowedMentions.none())
                        continue
                    if (late_handoff or message.content == "Upcoming WOM competitions verified.") and (len(created)!=2 or not event_id):
                        # Keep a previously verified handoff intact on incomplete evidence.
                        continue
                    card = combined_selection_card(rows,selections,guild,created,event_id)
                    existing = message.embeds[0]
                    content = ("Upcoming WOM competitions verified." if event_id else
                               "Weekly automation requires staff review. Check existing WOM competitions before creating any."
                               if all(selection_confirmed(s) for s in selections) else "A weekly selection is missing. Please review the upcoming WOM competitions.")
                    if existing.to_dict() != card.to_dict() or message.content != content:
                        await message.edit(content=content,embed=card,allowed_mentions=discord.AllowedMentions.none())
                        log.info("Combined weekly planning card refreshed in place message=%s",message.id)
                    continue
                if now < weekly_creation_at(end):
                    continue
                with sqlite3.connect(DB, timeout=15) as c:
                    if c.execute("SELECT 1 FROM weekly_selection_followups WHERE competition_id IN (?,?) AND action='fallback'",(boss_id,raid_id)).fetchone():
                        continue
                legacy = [(row,s) for row,s in zip(rows,selections) if s is not None and s["post_state"]=="sent"]
                # Two independently delivered historical handoffs need no new ping.
                if len(legacy)==2:
                    continue
                channel = await self.planning_channel(guild)
                message = None
                if legacy:
                    row,s = legacy[0]
                    if not s["message_id"]:
                        raise ValueError("Legacy selection message ID missing")
                    try:
                        message = await channel.fetch_message(s["message_id"])
                    except discord.NotFound as exc:
                        if exc.code != 10008:
                            raise
                        # A deleted legacy message is not a dependency of the
                        # saved selections. The reserved combined send below
                        # recovers the handoff without modifying reward state.
                        log.info("Deleted legacy selection handoff message=%s; recovering from saved selections", s["message_id"])
                    if message is not None:
                        expected_title = f"Next {row['kind']} | {s['metric'].replace('_',' ').title()}"
                        if (message.author.id!=self.bot.user.id or len(message.embeds)!=1
                                or message.embeds[0].title!=expected_title
                                or message.embeds[0].url!=f"{BASE}{row['competition_id']}"
                                or message.content!=f"<@{HOKAGE_ID}> Please create the upcoming WOM competition."):
                            raise ValueError("Legacy selection handoff identity mismatch")
                card = combined_selection_card(rows,selections,guild,created,event_id)
                if not reserve_selection_handoff(boss_id,raid_id):
                    continue
                if event_id:
                    content = "Upcoming WOM competitions verified."
                elif all(selection_confirmed(s) for s in selections):
                    content = "Weekly automation requires staff review. Check existing WOM competitions before creating any."
                else:
                    content = "A weekly selection is missing. Please review the upcoming WOM competitions."
                if message is None:
                    message = await channel.send(content=content,embed=card,
                        allowed_mentions=discord.AllowedMentions.none())
                else:
                    # Preserve this week's already-delivered notification and its replies.
                    await message.edit(content=content,embed=card,allowed_mentions=discord.AllowedMentions.none())
                finish_selection_handoff(boss_id,raid_id,message.id)
                log.info("Combined weekly selection handoff delivered boss=%s raid=%s message=%s",boss_id,raid_id,message.id)
            except Exception:
                log.exception("Combined weekly selection handoff requires review boss=%s raid=%s",boss_id,raid_id)

    async def selection_followups(self, guild, now):
        if not (flag("WOM_WINNER_CLAIMS_WRITE") and flag("WOM_WINNER_SELECTION_ENABLED")):
            return
        with sqlite3.connect(DB, timeout=15) as c:
            c.row_factory = sqlite3.Row
            rows = c.execute("SELECT * FROM weekly_prize_claims WHERE dm_state IN ('sent','review','sending')").fetchall()
        paired = {cid for pair in published_selection_pairs() for cid in pair}
        await self.combined_selection_handoffs(guild,now)
        for row in rows:
            cid = row["competition_id"]
            try:
                selected = selection_row(cid)
                action = due_followup(parse_time(row["end_at"]),now,
                    selection_confirmed(selected),row["dm_state"])
                if action == "fallback" and cid in paired:
                    continue
                if not action or (selected is not None and action == "reminder"):
                    continue
                with sqlite3.connect(DB, timeout=15) as c:
                    if c.execute("SELECT 1 FROM weekly_selection_followups WHERE competition_id=? AND action=?",(cid,action)).fetchone():
                        continue
                if action == "reminder":
                    member = await guild.fetch_member(row["discord_id"])
                    if member.bot or not has_novus_member_role(member) or linked_discord_id(row["player_id"]) != member.id:
                        continue
                    if not reserve_followup(cid,action):
                        continue
                    card = discord.Embed(title=f"Next {row['kind']} | Reminder",color=NOVUS_ACCENT,
                        description=f"Choose next week's activity by <t:{int(selection_deadline(parse_time(row['end_at'])).timestamp())}:f>.")
                    view = discord.ui.View(timeout=None)
                    view.add_item(SelectButton(row["kind"],cid))
                    channel = await self.events_channel(guild)
                    await channel.send(content=member.mention,embed=card,view=view,allowed_mentions=discord.AllowedMentions(users=[member]))
                else:
                    channel = await self.planning_channel(guild)
                    if not reserve_followup(cid,action):
                        continue
                    reason = ("Selection delivery needs review." if selected is not None
                              else "No confirmed selection. Staff may choose.")
                    card = discord.Embed(title=f"Next {row['kind']} | Staff Selection",color=NOVUS_ACCENT,
                        description=f"<@{row['discord_id']}> · {reason}")
                    card.url = f"{BASE}{cid}"
                    await channel.send(embed=card,allowed_mentions=discord.AllowedMentions.none())
                followup_done(cid,action)
            except Exception:
                log.exception("Weekly selection followup failed competition=%s; staff review",cid)

    async def live_preflight(self, guild, rows, now):
        """Read-only Discord/WOM preflight. Never sends a message or creates a channel."""
        data_dir = os.getenv("NOVUS_DATA_DIR")
        if not data_dir or os.path.realpath(os.getcwd()) != os.path.realpath(data_dir):
            raise RuntimeError("Prize database is not in configured persistent directory")
        with sqlite3.connect(f"file:{DB}?mode=ro",uri=True,timeout=15) as c:
            for table in ("links","alt_links"):
                c.execute(f"SELECT guild_id,discord_id,wom_id FROM {table} LIMIT 1").fetchall()
        category = await guild.fetch_channel(CATEGORY)
        general = await guild.fetch_channel(EVENTS_CHANNEL_ID)
        me = guild.me
        if me is None or not isinstance(category,discord.CategoryChannel) or category.guild.id != GUILD:
            raise RuntimeError("General ticket category or bot membership not verified")
        if any(guild.get_role(rid) is None for rid in STAFF_IDS):
            raise RuntimeError("Canonical staff role missing")
        perms = category.permissions_for(me)
        if not perms.manage_channels or not perms.manage_roles:
            raise RuntimeError("Missing ticket creation or overwrite permissions")
        if not isinstance(general,discord.TextChannel) or general.guild.id != GUILD:
            raise RuntimeError("Events channel missing")
        perms = general.permissions_for(me)
        if not (perms.view_channel and perms.send_messages and perms.embed_links):
            raise RuntimeError("Missing events channel permissions")
        await self.planning_channel(guild)
        log.info("Weekly winner preflight: database, events channel, planning and ticket permissions verified")
        for row in rows:
            category = kind(row)
            if not category or not parse_time(row["startsAt"]) <= now <= parse_time(row["endsAt"]) + dt.timedelta(days=3):
                continue
            cid = int(row["id"])
            detail = await self.get(f"/competitions/{cid}")
            if detail["id"] != cid or kind(detail) != category:
                raise ValueError("Competition identity mismatch")
            winner = winning_player(detail)
            if winner is None:
                log.info("Weekly winner preflight competition=%s leader unresolved",cid)
                continue
            discord_id = linked_discord_id(winner[1])
            eligible = False
            if discord_id is not None:
                try:
                    member = await guild.fetch_member(discord_id)
                    eligible = not member.bot and has_novus_member_role(member)
                except discord.NotFound:
                    pass
            log.info("Weekly winner preflight competition=%s unique_link=%s eligible_member=%s",cid,discord_id is not None,eligible)

    async def recent_ended_notices(self, guild, now):
        channel = await guild.fetch_channel(WOM_CHANNEL_ID)
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != GUILD:
            raise ValueError("WOM notification channel identity mismatch")
        notices = {}
        async for message in channel.history(limit=100, after=now-dt.timedelta(hours=3)):
            notices.update(ended_notice_ids(message, now))
        return notices

    @commands.Cog.listener()
    async def on_message(self, message):
        if not flag("WOM_WINNER_CLAIMS_ENABLED") or not os.getenv("NOVUS_DATA_DIR"):
            return
        now = dt.datetime.now(UTC)
        if ended_notice_ids(message, now):
            await self.scan()

    @tasks.loop(time=[dt.time(hour=h, minute=m, tzinfo=ET) for h in range(24) for m in (0,15,30,45)])
    async def scan(self):
        async with self.lock:
            try:
                guild = self.bot.get_guild(GUILD)
                if guild is None:
                    return
                now = dt.datetime.now(UTC)
                if flag("WOM_WINNER_CLAIMS_WRITE") and not flag("WOM_WINNER_PREFLIGHT_ONLY"):
                    await self.refresh_open_reward_claims(guild)
                # Fetch recent competitions only; no retroactive award of historical prizes.
                rows = await self.get(f"/groups/{GROUP}/competitions", {"limit":50,"offset":0})
                if not isinstance(rows,list):
                    raise ValueError("Unexpected competition list")
                if flag("WOM_WINNER_PREFLIGHT_ONLY"):
                    await self.live_preflight(guild, rows, now)
                    return
                try:
                    notices = await self.recent_ended_notices(guild, now)
                except Exception:
                    log.warning("WOM notification history unavailable; using polling safeguards", exc_info=True)
                    notices = {}
                review_errors = 0
                for row in rows:
                    try:
                        await self.review_competition(guild,row,now,ended_notice=notices.get(int(row["id"])))
                    except Exception:
                        review_errors += 1
                        log.exception("Weekly prize review failed competition=%s",row.get("id"))
                await self.announce_winners(guild,rows,now)
                await self.selection_followups(guild,now)
                log.info("Weekly prize scan completed competitions=%s weekly=%s review_errors=%s end_notices=%s",
                         len(rows), sum(kind(row) is not None for row in rows), review_errors, len(notices))
            except Exception:
                log.exception("Weekly prize scan failed; retry next interval")

    @scan.before_loop
    async def before_scan(self):
        await self.bot.wait_until_ready()
        await self.scan()

    def authorized_selection(self, interaction, cid):
        if flag("WOM_WINNER_PREFLIGHT_ONLY") or not (flag("WOM_WINNER_CLAIMS_ENABLED") and flag("WOM_WINNER_CLAIMS_WRITE") and flag("WOM_WINNER_SELECTION_ENABLED")):
            return None
        row = claim_row(cid)
        if (row is None or row["discord_id"] != interaction.user.id
                or row["dm_state"] not in ("sending","sent")
                or dt.datetime.now(UTC) >= selection_deadline(parse_time(row["end_at"]))
                or linked_discord_id(row["player_id"]) != interaction.user.id):
            return None
        return row

    async def open_selection(self, interaction, cid, category):
        row = self.authorized_selection(interaction, cid)
        if row is None or row["kind"] != category:
            await interaction.response.send_message("Selection unavailable or expired. Contact staff.", ephemeral=True)
            return
        if selection_row(cid):
            await interaction.response.send_message("Your selection is already recorded.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        try:
            metrics = await self.available_metrics(row)
            await interaction.followup.send("Choose next week's activity. Your selection is final.",view=ActivityPicker(self,cid,metrics),ephemeral=True)
        except Exception:
            await interaction.followup.send("Could not load activities.",ephemeral=True)

    async def available_metrics(self, row):
        player = await self.get("/players/" + quote(row["rsn"], safe=""))
        if player.get("id") != row["player_id"]:
            raise ValueError("WOM identity changed; staff verification required")
        return eligible_metrics(player,row["kind"])

    async def validate_selection(self, interaction, cid, value):
        await interaction.response.defer(ephemeral=True)
        try:
            row = self.authorized_selection(interaction,cid)
            if row is None or selection_row(cid):
                await interaction.followup.send("Selection unavailable or already recorded.",ephemeral=True)
                return
            metric = resolve_metric(value, await self.available_metrics(row))
            if not metric:
                await interaction.followup.send("That activity is not eligible. Use the WOM activity name and try again.",ephemeral=True)
                return
            name = metric.replace("_"," ").title()
            await interaction.followup.send(f"Select **{name}** for next week?",view=ConfirmSelection(self,cid,metric,row["discord_id"]),ephemeral=True)
        except Exception:
            log.exception("Weekly selection validation failed competition=%s",cid)
            await interaction.followup.send("Could not verify the activity. Try again or contact staff.",ephemeral=True)

    async def events_channel(self, guild):
        channel = await guild.fetch_channel(EVENTS_CHANNEL_ID)
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != GUILD:
            raise ValueError("Events channel unavailable")
        perms = channel.permissions_for(guild.me)
        if not (perms.view_channel and perms.send_messages and perms.embed_links):
            raise ValueError("Events channel permissions unavailable")
        return channel

    async def planning_channel(self, guild):
        channel = await guild.fetch_channel(PLANNING_CHANNEL_ID)
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != GUILD:
            raise ValueError("Event planning channel unavailable")
        if channel.permissions_for(guild.default_role).view_channel:
            raise ValueError("Event planning channel is public")
        for role in guild.roles:
            if role.id not in PLANNING_STAFF and not role.permissions.administrator and not role.is_bot_managed():
                if channel.permissions_for(role).view_channel:
                    raise ValueError("Non-staff role can see event planning")
        for target, overwrite in channel.overwrites.items():
            if overwrite.view_channel is True and not isinstance(target, discord.Role):
                if target.id != guild.me.id and (not isinstance(target, discord.Member) or not any(r.id in PLANNING_STAFF for r in target.roles)):
                    raise ValueError("Unexpected member access to event planning")
        if not channel.permissions_for(guild.me).send_messages:
            raise ValueError("Bot cannot send to event planning")
        return channel

    async def confirm_selection(self, interaction, cid, metric):
        await interaction.response.edit_message(content="Recording selection…",view=None)
        async with self.lock:
            try:
                row = self.authorized_selection(interaction,cid)
                if row is None or selection_row(cid):
                    await interaction.followup.send("Selection unavailable or already recorded.",ephemeral=True)
                    return
                guild = self.bot.get_guild(GUILD)
                if guild is None:
                    raise ValueError("Guild unavailable")
                member = await guild.fetch_member(row["discord_id"])
                if not has_novus_member_role(member):
                    raise ValueError("Winner membership not verified")
                if metric not in await self.available_metrics(row):
                    raise ValueError("Activity no longer eligible")
                if not any(cid in pair for pair in published_selection_pairs()):
                    raise ValueError("Published competition pair unavailable")
                if not reserve_selection(cid,row["discord_id"],metric,dt.datetime.now(UTC),recorded=True):
                    await interaction.followup.send("Your selection is already recorded.",ephemeral=True)
                    return
                name = metric.replace("_"," ").title()
                log.info("Weekly selection recorded competition=%s; combined handoff pending",cid)
                await self.refresh_announcement(guild, cid)
                await self.combined_selection_handoffs(guild,dt.datetime.now(UTC))
                await interaction.edit_original_response(content=f"Confirmed: **{name}**.",view=None)
                await asyncio.sleep(5)
                await interaction.delete_original_response()
            except Exception:
                log.exception("Weekly selection confirmation failed competition=%s",cid)
                await interaction.followup.send("Could not confirm delivery. Contact staff before submitting again.",ephemeral=True)

    async def confirm_payout(self, interaction, cid):
        await interaction.response.defer(ephemeral=True)
        async with self.lock:
            row = claim_row(cid)
            if (flag("WOM_WINNER_PREFLIGHT_ONLY") or not flag("WOM_WINNER_CLAIMS_ENABLED")
                    or not flag("WOM_WINNER_CLAIMS_WRITE")
                    or interaction.guild_id != GUILD or not isinstance(interaction.user, discord.Member)
                    or not any(role.id in PAYOUT_STAFF for role in interaction.user.roles)
                    or row is None or row["ticket_state"] != "created"
                    or row["ticket_id"] != interaction.channel_id
                    or row["discord_id"] == interaction.user.id):
                await interaction.followup.send("Only moderators and above in this ticket can confirm reward delivery.", ephemeral=True)
                return
            now = dt.datetime.now(UTC)
            with sqlite3.connect(DB, timeout=15) as c:
                inserted = c.execute("INSERT OR IGNORE INTO weekly_payouts VALUES (?,?,?)",
                    (cid, interaction.user.id, now.isoformat())).rowcount
            staff_id, confirmed_at = payout_row(cid)
            log.info("Weekly payout recorded competition=%s staff=%s at=%s new=%s", cid, staff_id, confirmed_at, inserted)
            # Keep the action retryable until the native archive is verified.
            # The original confirmer and timestamp never change on retry.
            marker = f"NOVUS_PAYOUT_RECEIPT:{cid}"
            receipt_text = (
                f"**Reward Delivered in Full** — {row['kind']} | {row['title']}\n"
                f"Winner: <@{row['discord_id']}> ({row['rsn']})\n"
                f"Confirmed by <@{staff_id}> at <t:{int(parse_time(confirmed_at).timestamp())}:F>\n"
                f"-# {marker}"
            )
            try:
                receipt = None
                async for message in interaction.channel.history(limit=None):
                    if message.author.id == self.bot.user.id and message.content.endswith(marker):
                        receipt = message
                        break
                if receipt is None:
                    receipt = await interaction.channel.send(receipt_text, allowed_mentions=discord.AllowedMentions.none())
                verified = await interaction.channel.fetch_message(receipt.id)
                if verified.author.id != self.bot.user.id or verified.content != receipt_text:
                    raise RuntimeError("Payout receipt verification failed")
            except Exception:
                log.exception("Weekly payout receipt verification failed competition=%s", cid)
                await interaction.followup.send("Reward delivery recorded. Receipt not verified; retry confirmation without delivering the reward again.", ephemeral=True)
                return
            await self.refresh_announcement(interaction.guild, cid)
            native = self.bot.get_cog("NativeTicketCog")
            if not (native and native.production and flag("NATIVE_REWARD_ARCHIVE_ENABLED")):
                await interaction.followup.send(
                    "Reward delivery recorded and receipt verified. Ticket retained until native transcript archival is available.",
                    ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
                return
            await interaction.followup.send(
                "Reward delivery recorded. Verifying transcript before closing this ticket.",
                ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            try:
                await native.archive_reward_claim(interaction.guild,interaction.user.id,cid,row["discord_id"],row["ticket_id"])
                update_state(cid,"ticket_state","created","closed")
                log.info("Weekly reward claim archived and closed competition=%s",cid)
            except Exception:
                log.exception("Weekly reward archive withheld or requires reconciliation competition=%s",cid)
                try:
                    await interaction.followup.send("Payout remains recorded. Archive or closure could not be verified; staff must review before retrying.",ephemeral=True)
                except discord.NotFound:
                    pass

    async def refresh_open_reward_claims(self, guild):
        """Migrate only independently recorded, unpaid, private legacy reward tickets."""
        with sqlite3.connect(DB, timeout=15) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute("""SELECT c.* FROM weekly_prize_claims c
                LEFT JOIN weekly_payouts p ON c.competition_id=p.competition_id
                WHERE c.ticket_state='created' AND c.ticket_id IS NOT NULL
                AND p.competition_id IS NULL""").fetchall()
        for row in rows:
            cid = row["competition_id"]
            try:
                channel = await guild.fetch_channel(row["ticket_id"])
                if (not isinstance(channel, discord.TextChannel) or channel.guild.id != GUILD
                        or channel.category_id != CATEGORY
                        or channel.topic != legacy_claim_topic(cid, row["discord_id"])):
                    continue
                member = await guild.fetch_member(row["discord_id"])
                if not private_ticket(channel, member):
                    continue
                matches = [message async for message in channel.history(limit=30, oldest_first=True)
                           if reward_opening_matches(message, row, self.bot.user.id)]
                if len(matches) != 1:
                    log.warning("Weekly reward claim layout withheld competition=%s: opening card not unique", cid)
                    continue
                message = matches[0]
                await message.edit(content=None, embed=reward_claim_card(row),
                                   view=reward_payout_view(cid), allowed_mentions=discord.AllowedMentions.none())
                fresh = await channel.fetch_message(message.id)
                if (not reward_opening_matches(fresh, row, self.bot.user.id) or fresh.content
                        or reward_card_signature(fresh.embeds[0]) != reward_card_signature(reward_claim_card(row))
                        or fresh.components[0].children[0].label != "Confirm Delivery"):
                    raise RuntimeError("Reward opening card readback mismatch")
                topic = reward_claim_topic(row["kind"], cid)
                await channel.edit(topic=topic, reason="Standardize Novus reward claim presentation")
                verified = await guild.fetch_channel(channel.id)
                if verified.topic != topic or not private_ticket(verified, member):
                    raise RuntimeError("Reward claim topic or privacy readback mismatch")
                log.info("Weekly reward claim layout verified competition=%s channel=%s", cid, channel.id)
            except discord.NotFound:
                continue
            except Exception:
                log.exception("Weekly reward claim layout refresh failed competition=%s", cid)

    async def claim(self, interaction, cid):
        await interaction.response.defer(ephemeral=True)
        async with self.lock:
            row = claim_row(cid)
            if flag("WOM_WINNER_PREFLIGHT_ONLY") or not flag("WOM_WINNER_CLAIMS_ENABLED") or not flag("WOM_WINNER_CLAIMS_WRITE") or row is None or row["discord_id"] != interaction.user.id or row["dm_state"] not in ("sending","sent"):
                await interaction.followup.send("This prize claim is unavailable or does not belong to you.",ephemeral=True)
                return
            if row["ticket_state"] != "none":
                link = f"https://discord.com/channels/{GUILD}/{row['ticket_id']}" if row["ticket_id"] else ""
                await interaction.followup.send("A claim is already recorded. "+(link or "Contact staff if you need help."),ephemeral=True)
                return
            guild = self.bot.get_guild(GUILD)
            if guild is None:
                await interaction.followup.send("Server unavailable. Please contact staff.",ephemeral=True)
                return
            category = await guild.fetch_channel(CATEGORY)
            if not isinstance(category,discord.CategoryChannel) or category.guild.id != GUILD:
                await interaction.followup.send("Ticket category unavailable. Please contact staff.",ephemeral=True)
                return
            member = await guild.fetch_member(interaction.user.id)
            if not has_novus_member_role(member) or linked_discord_id(row["player_id"]) != member.id:
                await interaction.followup.send("Your clan membership or account link needs staff verification.",ephemeral=True)
                return
            me = guild.me
            # Reuse the canonical staff policy from existing general tickets.
            staff = [guild.get_role(rid) for rid in STAFF_IDS]
            if me is None or any(role is None for role in staff) or not category.permissions_for(me).manage_channels:
                await interaction.followup.send("Ticket permissions need staff verification. Please contact staff.",ephemeral=True)
                log.warning("Weekly prize ticket preflight failed competition=%s",cid)
                return
            perms = {guild.default_role: discord.PermissionOverwrite(view_channel=False),
                     member:discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True,attach_files=True),
                     me:discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True,manage_channels=True,attach_files=True,embed_links=True)}
            for role in staff:
                perms[role] = discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True,attach_files=True,embed_links=True)
            marker = reward_claim_topic(row["kind"], cid)
            existing = [ch for ch in category.text_channels if claim_topic_matches(ch.topic, cid, member.id)]
            if existing:
                log.warning("Unrecorded weekly claim channel competition=%s; staff review",cid)
                await interaction.followup.send("An existing claim needs staff review. Please contact staff.",ephemeral=True)
                return
            if not update_state(cid,"ticket_state","none","creating"):
                await interaction.followup.send("A claim is already in progress.",ephemeral=True)
                return
            try:
                slug = re.sub(r"[^a-z0-9-]","-",row["rsn"].lower()).strip("-") or str(member.id)
                channel = await guild.create_text_channel(f"{row['kind'].lower()}-claim-{slug}"[:100],
                    category=category,overwrites=perms,topic=marker,reason=f"Competition prize claim {cid}")
                channel = await guild.fetch_channel(channel.id)
                if not private_ticket(channel, member):
                    log.error("Weekly prize ticket privacy verification failed competition=%s channel=%s", cid, channel.id)
                    raise RuntimeError("Claim channel privacy not verified")
                with sqlite3.connect(DB,timeout=15) as c:
                    c.execute("UPDATE weekly_prize_claims SET ticket_state='created',ticket_id=? WHERE competition_id=?",
                              (channel.id,cid))
                await channel.send(embed=reward_claim_card(row), view=reward_payout_view(cid),
                    allowed_mentions=discord.AllowedMentions.none())
                await interaction.followup.send(f"Your reward claim: {channel.mention}",ephemeral=True)
                await self.refresh_announcement(guild, cid)
            except Exception:
                log.exception("Weekly prize ticket creation incomplete competition=%s; staff review",cid)
                await interaction.followup.send("Your claim may have been created. Please contact staff rather than opening another.",ephemeral=True)


async def setup(bot):
    await bot.add_cog(WeeklyPrizeClaims(bot))
