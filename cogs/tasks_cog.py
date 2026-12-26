import discord
from copy import deepcopy
from novus_logging import start_logged_task, check, notice, alert_staff
from discord import app_commands
from discord.ext import tasks, commands
from zoneinfo import ZoneInfo
import sqlite3
import datetime
import calendar
import logging
import asyncio
import os
from contextlib import closing
import re
import json

from common import (
    WOM_API_KEY, sanitize_rsn, has_non_clan_role, clan_sync_link_rows,
    has_novus_member_role, is_active_novus_member_link,
    find_primary_wom_membership, wom_display_rsn,
    nickname_rsn_parts, nickname_rsn_segments,
)
from rsn_spelling import resolve as resolve_rsn_spelling, save_chat_spelling
from novus_roles import ROLE_IDS as CANONICAL_ROLE_IDS, TENURE_IDS
from cp_role_authority import legacy_tenure_writes
from novus_brand_palette import CHAMPAGNE
from novus_emojis import EMOJIS
from departure_guard import roster_index
from clan_chat_spelling import (CHANNEL_ID as CLAN_CHAT_CHANNEL_ID, WEBHOOK_NAME,
                                extract_senders, linked_roster_names, trusted_message)
from tenure_history import (
    cumulative_effective_join, record_roster, refresh_activity_history,
    set_manual_previous_tenure, prior_tenure, get_tenure_diagnostics,
    apply_tenure_resets, get_tenure_reset, REJOIN_POLICY_EFFECTIVE, parse_timestamp,
    tenure_grace_review_required,
)


logger = logging.getLogger("WOMBot")


# Informational report labels are plain text so Discord mobile does not
# need its local user cache to resolve a mention. IDs remain internal.
def report_member_label(guild, member_id):
    member = guild.get_member(int(member_id))
    name = getattr(member, "display_name", None) if member else None
    if not isinstance(name, str) or not name.strip():
        name = f"Member …{str(member_id)[-6:]}"
    return discord.utils.escape_mentions(discord.utils.escape_markdown(" ".join(name.split())))


def promotion_rank_label(guild, rank):
    name = str(rank).strip()
    key = name.casefold()
    ca_tier = {"master ca": "master", "grandmaster ca": "grandmaster"}.get(key)
    emoji_key = ca_tier or key
    emoji = next((e for e in guild.emojis if e.name.casefold() == emoji_key and e.available), None)
    if ca_tier:
        emoji = emoji or EMOJIS[ca_tier]
    label = f"{ca_tier.title()} CA" if ca_tier else name.upper() if key in {"ca", "gm"} else name.title()
    return f"{emoji} {label}" if emoji else label


def daily_profile_link(member_id, name):
    name = " ".join(str(name).split()).replace("[", "(").replace("]", ")")
    name = discord.utils.escape_mentions(discord.utils.escape_markdown(name)).replace(r"\|", "|")
    return f"[{name}](https://discord.com/users/{int(member_id)})"


def promotion_entry_label(entry, *, clickable=False):
    member = entry["member"]
    name = " ".join(member.display_name.split()) or f"Member …{str(member.id)[-6:]}"
    rsn = str(entry["rsn"])
    if rsn.casefold() != member.display_name.strip().casefold():
        name += f" ({rsn})"
    name = daily_profile_link(member.id, name) if clickable else inline_audit_name(name)
    return (f"- {name}: "
            f"{promotion_rank_label(member.guild, entry['current_rank'])} → "
            f"{promotion_rank_label(member.guild, entry['target_rank'])}")


def upcoming_promotion_label(entry, *, clickable=False):
    # The countdown is based on the eligibility calendar date, not the join hour.
    # A midnight UTC timestamp may display the preceding date in Discord.
    day = entry["eligible_at"].date()
    date_label = f"{day.strftime('%B')} {day.day}, {day.year}"
    remaining = entry["days_until"]
    if clickable:
        return f"{promotion_entry_label(entry, clickable=True)} {'today' if remaining == 0 else f'in {remaining}d'}"
    return f"{promotion_entry_label(entry, clickable=clickable)} on {date_label} ({'Today' if remaining == 0 else f'{remaining}d'})"


def render_promotion_names(value, guild):
    # The raw staff report is retained for internal acknowledgement logic.
    # Cap labels at the original mention length to preserve embed limits.
    def label(match):
        name = report_member_label(guild, match.group(1))
        limit = len(match.group(0))
        if len(name) > limit:
            name = name[:limit - 1].rstrip("\\") + "…"
        return name
    return re.sub(r"<@!?(\d+)>", label, value)


def inline_audit_name(name):
    # Keep a literal label in a single inline code span, not an actual mention.
    return "`" + str(name).replace("`", "'").replace("\n", " ").strip() + "`"


AUTO_TENURE_HEADING = "Automatic Discord Tenure Promotions"
AUTO_CA_HEADING = "Automatic Discord CA Promotions"
AUTO_PROMOTION_HEADINGS = (AUTO_TENURE_HEADING, AUTO_CA_HEADING)
_AUTO_EMOJI = r"<a?:[A-Za-z0-9_]+:\d+>\s*"
_AUTO_RANK = r"(none|squire|duellist|inquisitor|expert|knight|paladin)"
_AUTO_TENURE_ROW = re.compile(
    r"^(?P<prefix>[-•] .+?: )(?:" + _AUTO_EMOJI + r")?`?" + _AUTO_RANK +
    r"`?\s*→\s*(?:" + _AUTO_EMOJI + r")?`?" + _AUTO_RANK + r"`?$", re.I)
_AUTO_CA_ROW = re.compile(
    r"^(?P<status>\S+) (?P<mention><@!?\d+>) → (?:" + _AUTO_EMOJI +
    r")?\*\*(?P<tier>Master|Grandmaster) CA\*\* \((?P<state>awarded|Discord pending)\)$", re.I)


def raw_automatic_promotion_line(heading, line):
    """Restore the stable report format before retry merging/award acknowledgement."""
    if heading.startswith(AUTO_TENURE_HEADING):
        match = _AUTO_TENURE_ROW.fullmatch(line)
        if match:
            return f"{match['prefix']}`{match[2].lower()}` → `{match[3].lower()}`"
    elif heading.startswith(AUTO_CA_HEADING):
        match = _AUTO_CA_ROW.fullmatch(line)
        if match:
            status = check() if match["state"].lower() == "awarded" else "⚠️"
            return f"{status} {match['mention']} → **{match['tier'].title()} CA** ({match['state']})"
    return line


def automatic_promotion_line(heading, line, guild):
    if heading.startswith(AUTO_TENURE_HEADING):
        match = _AUTO_TENURE_ROW.fullmatch(line)
        if match:
            return (f"{match['prefix']}{promotion_rank_label(guild, match[2])} → "
                    f"{promotion_rank_label(guild, match[3])}")
    elif heading.startswith(AUTO_CA_HEADING):
        match = _AUTO_CA_ROW.fullmatch(line)
        if match:
            tier = match["tier"].title()
            emoji = next((e for e in guild.emojis if e.name.casefold() == tier.casefold()
                          and e.available), None)
            rank_icon = f"{emoji} " if emoji else ""
            status = check() if match["state"].lower() == "awarded" else "🟡"
            return f"{status} {match['mention']} → {rank_icon}**{tier} CA** ({match['state']})"
    return line


def manual_tenure_promotion_line(line, guild):
    formatted = automatic_promotion_line(AUTO_TENURE_HEADING, line, guild)
    match = re.match(r"^([-•] )<@!?(\d+)>: ", formatted)
    if not match:
        return formatted
    member_id = int(match.group(2))
    member = guild.get_member(member_id)
    name = getattr(member, "display_name", None) or f"Member …{str(member_id)[-6:]}"
    return match.group(1) + inline_audit_name(" ".join(name.split())) + ": " + formatted[match.end():]


def mobile_staff_promotion_embed(embed, guild):
    # Embed.copy() can share mutable fields; isolate the original for edit detection.
    result = discord.Embed.from_dict(deepcopy(embed.to_dict()))
    for i, field in enumerate(result.fields):
        if field.name.startswith(AUTO_PROMOTION_HEADINGS):
            value = "\n".join(automatic_promotion_line(field.name, line, guild)
                              for line in field.value.splitlines())
            if len(value) <= 1024 and len(result) - len(field.value) + len(value) <= 6000:
                result.set_field_at(i, name=field.name, value=value, inline=field.inline)
            continue
        if not field.name.startswith(("In-Game Promotions Due Today", "Overdue In-Game Promotions")):
            continue
        lines = []
        for line in field.value.splitlines():
            match = re.match(r"^([-•] )(.+?)(: .+)$", line)
            if match and not match.group(2).startswith("`") and not _DAILY_PROFILE_LINK.fullmatch(match.group(2)):
                name = re.sub(r"\\([_*~|\\])", r"\1", match.group(2))
                mention = re.fullmatch(r"<@!?(\d+)>", name)
                if mention:
                    name = report_member_label(guild, mention.group(1))
                line = match.group(1) + inline_audit_name(name) + match.group(3)
            lines.append(line)
        value = "\n".join(lines)
        if len(value) <= 1024:
            result.set_field_at(i, name=field.name, value=value, inline=field.inline)
    return result



# Daily audit presentation is reversible: report recovery and retry merging
# continue using the original headings and Discord IDs.
_DAILY_DISPLAY_HEADINGS = {
    "Account Link and Name Updates": "Account Updates",
    "Automatic Discord Tenure Promotions": "Discord Promotions",
    "Automatic Discord CA Promotions": "Discord CA Promotions",
    "Linked Members With No Active RSN": "Members Without Active RSNs",
}
_DAILY_PROFILE_LINK = re.compile(r"\[(?:\\.|[^\]\\])*\]\(https://discord\.com/users/(\d+)\)")
_DAILY_ACCOUNT_LINK_FIELDS = ("In-Game Promotions Due Today", "Overdue In-Game Promotions", "Upcoming In-Game Promotions", "Users Removed")
_DAILY_FIELD_SPACER = "\n\u2800"
_DAILY_LEGACY_SPACER = "\n\u200b"


def daily_audit_date_label(day):
    date = datetime.date.fromisoformat(day)
    return f"{date.strftime('%B')} {date.day}, {date.year}"


def canonical_daily_audit_embed(embed):
    result = discord.Embed.from_dict(deepcopy(embed.to_dict()))
    for index, field in enumerate(result.fields):
        name = field.name
        for original, display in _DAILY_DISPLAY_HEADINGS.items():
            if name.startswith(display + " ("):
                name = original + name[len(display):]
                break
        value = field.value.removesuffix(_DAILY_FIELD_SPACER).removesuffix(_DAILY_LEGACY_SPACER)
        # Keep exact account labels and IDs for in-game rows and departed members.
        if not name.startswith(_DAILY_ACCOUNT_LINK_FIELDS):
            value = _DAILY_PROFILE_LINK.sub(lambda match: f"<@{match.group(1)}>", value)
        if name.startswith(AUTO_TENURE_HEADING):
            value = "\n".join("- " + line[len(check()) + 1:] if line.startswith(check() + " ") else line for line in value.splitlines())
        result.set_field_at(index, name=name, value=value, inline=field.inline)
    return result


def plain_daily_rsn_labels(value):
    """Remove code boxes while protecting literal RSN punctuation."""
    def label(match):
        name = discord.utils.escape_mentions(discord.utils.escape_markdown(match.group(1)))
        return name.replace(r"\|", "|")
    return re.sub(r"\x60([^\x60\n]+)\x60", label, value)


def daily_audit_display_embed(embed, guild, day):
    # Explicit labels remain legible even when Discord's mobile mention cache
    # is cold. The profile URL retains the member ID without generating pings.
    result = mobile_staff_promotion_embed(canonical_daily_audit_embed(embed), guild)
    result.title = "NOVUS | Daily Audit (Incomplete)" if (result.title or "").endswith("(Incomplete)") else "NOVUS | Daily Audit"
    result.colour = discord.Colour(CHAMPAGNE)
    result.set_footer(text=daily_audit_date_label(day))
    get_member = getattr(guild, "get_member", None)

    def profile_label(match):
        member_id = match.group(1)
        member = get_member(int(member_id)) if callable(get_member) else None
        name = getattr(member, "display_name", None)
        if not isinstance(name, str) or not name.strip():
            name = f"Member …{member_id[-6:]}"
        return daily_profile_link(member_id, name)

    # For existing reports that predate account links, use a unique exact
    # current display name only. Never guess at duplicate or absent members.
    members_by_name = {}
    for member in getattr(guild, "members", ()):
        display = getattr(member, "display_name", "")
        if isinstance(display, str) and display.strip():
            key = " ".join(display.split()).casefold()
            members_by_name.setdefault(key, []).append(member)

    def link_legacy_account_row(line):
        match = re.match(r"^([-•] )(.+?)(: .+)$", line)
        if not match or _DAILY_PROFILE_LINK.fullmatch(match.group(2)):
            return line
        label = match.group(2).strip("`")
        candidates = members_by_name.get(label.casefold(), [])
        if len(candidates) != 1:
            return line
        return match.group(1) + daily_profile_link(candidates[0].id, label) + match.group(3)

    for index, field in enumerate(result.fields):
        name = field.name
        for original, display in _DAILY_DISPLAY_HEADINGS.items():
            if name.startswith(original + " ("):
                name = display + name[len(original):]
                break
        value = field.value
        if field.name.startswith(("Account Link and Name Updates", "In-Game Promotions Due Today",
                                  "Overdue In-Game Promotions", "Upcoming In-Game Promotions", "Users Removed (")):
            value = plain_daily_rsn_labels(value)
        if field.name.startswith(AUTO_TENURE_HEADING):
            value = "\n".join(check() + " " + line[2:] if _AUTO_TENURE_ROW.fullmatch(line) else line for line in value.splitlines())
        if field.name.startswith(("In-Game Promotions Due Today", "Overdue In-Game Promotions", "Upcoming In-Game Promotions")):
            def normalize_ca(line):
                before, sep, ranks = line.partition(": ")
                if not sep:
                    return line
                ranks = re.sub(r"(?i)(?:<a?:[A-Za-z0-9_]+:\d+>\s*)?\b(grandmaster|master) ca\b",
                               lambda m: promotion_rank_label(guild, m.group(1) + " CA"), ranks)
                return before + sep + ranks
            value = "\n".join(link_legacy_account_row(normalize_ca(line)) for line in value.splitlines())
        if field.name.startswith("Upcoming In-Game Promotions"):
            def compact_date(match):
                remaining = match.group(1).lower()
                return " today" if remaining == "today" else " in " + ("1d" if remaining == "tomorrow" else remaining)
            # Normalize both original date strings and the previous compact layout.
            value = re.sub(r" on [A-Za-z]+ \d{1,2}(?:, \d{4})? \((Today|Tomorrow|\d+d)\)(?=\n|$)", compact_date, value, flags=re.I)
        value = re.sub(r"<@!?(\d+)>", profile_label, value)
        spacer = _DAILY_FIELD_SPACER if index < len(result.fields) - 1 else ""
        if len(value + spacer) <= 1024 and len(result) - len(field.name) - len(field.value) + len(name) + len(value + spacer) <= 6000:
            result.set_field_at(index, name=name, value=value + spacer, inline=field.inline)
        elif len(value) <= 1024 and len(result) - len(field.name) - len(field.value) + len(name) + len(value) <= 6000:
            result.set_field_at(index, name=name, value=value, inline=field.inline)
        else:
            # Keep every existing row rather than truncate or drop an ID.
            result.set_field_at(index, name=name, value=field.value, inline=field.inline)
    return result


NOVUS_TENURE_REPORT_EXEMPT_IDS = frozenset({299996847194505217})  # Siq: intentional access-only exception


def remove_exempt_tenure_rows(embed):
    result = discord.Embed.from_dict(deepcopy(embed.to_dict()))
    for i in reversed(range(len(result.fields))):
        field = result.fields[i]
        if not field.name.startswith(("Member Role Without Tenure (", "Linked Members With No Active RSN (")):
            continue
        lines = field.value.splitlines()
        retained = [line for line in lines if not any(
            re.match(r"^[-•] <@!?" + str(member_id) + r">", line)
            for member_id in NOVUS_TENURE_REPORT_EXEMPT_IDS)]
        if len(retained) == len(lines):
            continue
        if not retained:
            result.remove_field(i)
        else:
            # Retain the original total minus the removed visible rows.
            name = re.sub(r"\((\d+)\)$", lambda m: f"({max(0, int(m.group(1))-len(lines)+len(retained))})", field.name)
            result.set_field_at(i, name=name, value="\n".join(retained), inline=field.inline)
    if not result.fields:
        result.add_field(name="No Action Needed", value="No actionable changes.", inline=False)
    return result


def is_daily_audit_embed(embed, day, *, complete=False):
    """Recognize both the historical and new layouts for recovery/readback."""
    title = embed.title or ""
    footer = embed.footer.text or ""
    if title in ("Daily Audit", "NOVUS | Daily Audit") or (not complete and title in ("Daily Audit (Incomplete)", "NOVUS | Daily Audit (Incomplete)")):
        return footer in (day, daily_audit_date_label(day))
    legacy_title = title.startswith("Sync Complete") or (not complete and title.startswith("Sync Incomplete"))
    return legacy_title and f"Daily audit • {day}" in (embed.description or "") and footer in ("Novus Sync", "Novus Sync - Staff Sync")


def restore_daily_promotion_mentions(embed, guild, promotion_audit=None):
    """Restore historical plain-text labels only when they identify one member."""
    result = embed.copy()
    by_name = {}
    for member in guild.members:
        by_name.setdefault(report_member_label(guild, member.id).casefold(), []).append(member)
    audit = promotion_audit or {}
    for index, field in enumerate(result.fields):
        if not field.name.startswith(("Automatic Discord Tenure Promotions", "In-Game Promotions Due Today",
                                      "Overdue In-Game Promotions", "Automatic Discord CA Promotions")):
            continue
        lines = field.value.splitlines()
        converted = []
        for line in lines:
            # Historical format: "- Display name: rank → rank" (CA uses an arrow).
            match = re.match(r"^(- )?(.+?)(: | → )(.+)$", line)
            if match and not match.group(2).startswith("<@"):
                members = by_name.get(match.group(2).casefold(), [])
                if len(members) == 1:
                    line = (match.group(1) or "") + members[0].mention + match.group(3) + match.group(4)
            converted.append(line)
        if field.name.startswith(("In-Game Promotions Due Today", "Overdue In-Game Promotions")):
            # Distinguish primary and alt rows only if current verified account
            # evidence reproduces the historical member/rank rows exactly.
            rows = audit.get("due_today" if field.name.startswith("In-Game Promotions Due Today") else "overdue", [])
            candidates = {}
            for entry in rows:
                key = f"- {entry['member'].mention}: {entry['current_rank']} → {entry['target_rank']}"
                if field.name.startswith("Overdue"):
                    key += f" ({entry['overdue_days']}d overdue)"
                candidates.setdefault(key, []).append(entry["rsn"])
            for line in dict.fromkeys(converted):
                rsns = candidates.get(line, [])
                positions = [i for i, value in enumerate(converted) if value == line]
                if rsns and len(rsns) == len(positions) and len(set(rsns)) == len(rsns):
                    for pos, rsn in zip(positions, rsns):
                        converted[pos] = line.replace(": ", f" (`{rsn}`): ", 1)
        value = "\n".join(converted)
        if len(value) <= 1024:
            result.set_field_at(index, name=field.name, value=value, inline=field.inline)
    return result



# ============================================================
# NOVUS CONFIGURATION
# ============================================================

# Discord staff roles
COUNCIL_ROLE_ID = 1532830356875513906
MODERATOR_ROLE_ID = 1532830960062693396
TRIAL_MOD_ROLE_ID = 1533587986204069908
NOVUS_GUILD_ID = 1532817291048124466

# Users with these Discord roles may use staff sync commands.
NOVUS_COMMAND_ROLE_IDS = {
    COUNCIL_ROLE_ID,
    MODERATOR_ROLE_ID,
    TRIAL_MOD_ROLE_ID,
}
TENURE_CREDIT_ROLE_IDS = {COUNCIL_ROLE_ID, MODERATOR_ROLE_ID}

# WOM staff rank -> Discord staff role
NOVUS_STAFF_WOM_ROLES = {
    "quester": COUNCIL_ROLE_ID,
    "explorer": MODERATOR_ROLE_ID,
    "gamer": TRIAL_MOD_ROLE_ID,
}

# Standard Novus membership / tenure ranks.
NOVUS_TENURE_ROLES = {
    "squire",
    "duellist",
    "inquisitor",
    "expert",
    "knight",
    "paladin",
}

# Trial Member in WOM/in-game. Trials are not yet on the tenure ladder.
NOVUS_TRIAL_WOM_RANKS = {
    "gnome_child",
}

# Discord role held by active trial members.
NOVUS_TRIAL_DISCORD_ROLE_NAME = "trial member"

# Tenure mappings must never be allowed to manage these protected roles.
# Membership approval is staff-controlled. Tenure sync must not grant Member.
# Staff role changes retain their separate verification safeguards.
PROTECTED_NON_TENURE_ROLE_NAMES = frozenset({
    "member", "trial member", "moderator", "trial moderator", "council",
    "founder", "verified", "clan friend",
    "master", "grandmaster", "master ca", "grandmaster ca",
    "event coordinator", "raid elder", "infernal", "challenger", "vanguard", "paragon",
})
PROTECTED_NON_TENURE_ROLE_IDS = frozenset({
    COUNCIL_ROLE_ID, MODERATOR_ROLE_ID, TRIAL_MOD_ROLE_ID, 1532829195657285843,
    1537939642366828574, 1537939595977695315,
    1555579727031435436, 1558352664167972864, 1572838827796463707,
    1537939415429546045, 1537939281409081354, 1537939200295444540,
    1534651761246212238, 1533946244018344016, 1533530993393401989,
    1534581044274270388,
})


# Default staff channel for the scheduled noon Novus report.
NOVUS_MOD_CHAT_CHANNEL_ID = 1532835276567613531

# Promotion thresholds measured from the in-game clan join date.
#
# Squire is the initial Full Member rank.
# Later ranks are based on completed months.
PROMOTION_THRESHOLDS = [
    ("paladin", 12),
    ("knight", 9),
    ("expert", 6),
    ("inquisitor", 3),
    ("duellist", 1),
    ("squire", 0),
]

# Used to compare how far along the normal rank ladder someone is.
TENURE_RANK_ORDER = {
    "squire": 0,
    "duellist": 1,
    "inquisitor": 2,
    "expert": 3,
    "knight": 4,
    "paladin": 5,
}

TRIAL_ENDING_SOON_DAYS = 7


# ============================================================
# HELPERS
# ============================================================

def has_novus_command_permission(member: discord.Member) -> bool:
    return any(
        (role.id in NOVUS_COMMAND_ROLE_IDS or role.id == 1532829195657285843)
        for role in member.roles
    )


def build_wom_headers():
    headers = {
        "User-Agent": "NovusRoleSync/1.0"
    }

    if WOM_API_KEY:
        headers["x-api-key"] = WOM_API_KEY

    return headers


def expected_tenure_rank(
    joined_at: datetime.datetime,
    now: datetime.datetime | None = None
) -> str:
    """Return the tenure rank earned on the exact calendar eligibility date."""
    if joined_at is None:
        return "squire"

    now = now or datetime.datetime.now(
        ZoneInfo("America/New_York")
    )

    if now.tzinfo is None:
        now = now.replace(
            tzinfo=ZoneInfo("America/New_York")
        )
    else:
        now = now.astimezone(
            ZoneInfo("America/New_York")
        )

    for role_name, required_months in PROMOTION_THRESHOLDS:
        eligible_at = add_calendar_months(
            joined_at,
            required_months
        )

        if now.date() >= eligible_at.date():
            return role_name

    return "squire"


def parse_wom_datetime(value):
    if not value:
        return None

    try:
        # WOM timestamps generally use ISO-8601 format.
        value = value.replace("Z", "+00:00")

        parsed = datetime.datetime.fromisoformat(value)

        if parsed.tzinfo is None:
            parsed = parsed.replace(
                tzinfo=datetime.timezone.utc
            )

        return parsed

    except Exception:
        return None


def get_membership_joined_at(membership: dict):
    """Return WOM clientSyncJoinedAt from either membership or player data."""
    player = membership.get("player", {})

    joined_value = membership.get("clientSyncJoinedAt")

    if joined_value is None:
        joined_value = player.get("clientSyncJoinedAt")

    return parse_wom_datetime(joined_value)


def add_calendar_months(start: datetime.datetime, months: int) -> datetime.datetime:
    """Add whole calendar months while safely clamping end-of-month dates."""
    month_index = start.month - 1 + months
    year = start.year + month_index // 12
    month = month_index % 12 + 1
    day = min(
        start.day,
        calendar.monthrange(year, month)[1]
    )

    return start.replace(
        year=year,
        month=month,
        day=day
    )


def tenure_eligible_at(joined_at: datetime.datetime, rank: str):
    """Return the date/time a member becomes eligible for a tenure rank."""
    required_months = next(
        (
            months
            for role_name, months in PROMOTION_THRESHOLDS
            if role_name == rank
        ),
        None
    )

    if required_months is None:
        return None

    return add_calendar_months(
        joined_at,
        required_months
    )


def next_tenure_rank(rank: str):
    """Return the next normal tenure rank, or None at Paladin."""
    ordered = [
        "squire",
        "duellist",
        "inquisitor",
        "expert",
        "knight",
        "paladin",
    ]

    try:
        index = ordered.index(rank)
    except ValueError:
        return None

    if index + 1 >= len(ordered):
        return None

    return ordered[index + 1]
def build_wom_server_nickname(
    primary_rsn: str,
    active_alts: list[str] | None = None,
    current_nickname: str | None = None
) -> str:
    """Build a Discord server nickname from the current WOM primary + alts.

    The primary and each verified, linked in-clan alt retain their exact
    capitalization from the WOM roster. Preserve the member's existing
    '/' versus '|' separator style when possible.
    """
    if not primary_rsn:
        return ""

    active_alts = active_alts or []

    if (
        current_nickname
        and "/" in current_nickname
        and "|" not in current_nickname
    ):
        separator = " / "
    else:
        separator = " | "

    parts = [primary_rsn]
    seen = {
        primary_rsn.casefold()
    }

    for alt_rsn in active_alts:
        if not alt_rsn:
            continue

        key = alt_rsn.casefold()
        if key in seen:
            continue

        candidate = separator.join(
            parts + [alt_rsn]
        )

        # Discord server nicknames are limited to 32 characters. Keep only
        # complete RSNs; never truncate an account name to squeeze an alt in.
        if len(candidate) > 32:
            break

        parts.append(
            alt_rsn
        )
        seen.add(
            key
        )

    # Parentheses are display annotations, not extra linked accounts.
    # Preserve them for the matching verified RSN, even on case correction,
    # but never sacrifice a complete verified RSN for an annotation.
    annotations = {
        sanitize_rsn(rsn).casefold(): annotation
        for rsn, annotation in nickname_rsn_segments(current_nickname)
        if annotation
    }
    for index, rsn in enumerate(parts):
        annotation = annotations.get(sanitize_rsn(rsn).casefold())
        if annotation:
            candidate = parts.copy()
            candidate[index] = f"{rsn} {annotation}"
            if len(separator.join(candidate)) <= 32:
                parts = candidate

    return separator.join(parts)



def nickname_alts_with_wom_safety(
    cursor,
    guild_id: int,
    discord_id: int,
    current_nickname: str | None,
    verified_alts: list[str],
    now: datetime.datetime | None = None,
    in_clan_names: dict[str, str] | None = None,
) -> list[str]:
    """Use current verified WOM alts; avoid guessing missing identities.

    Only accounts explicitly linked to this Discord member and verified in
    the current WOM roster should appear. WOM is authoritative for casing.
    Do not infer alt ownership from an existing Discord nickname: an in-clan
    but unlinked name is not proof that it belongs to this member.
    Missing linked alts are handled by a 24-hour removal guard during sync.
    """
    cursor.execute(
        """
        SELECT rsn, wom_id FROM alt_links
        WHERE guild_id = ? AND discord_id = ?
        ORDER BY rowid
        """,
        (guild_id, discord_id),
    )
    saved_alts = cursor.fetchall()
    # WOM writes underscores and hyphens as spaces in RSNs. Use precisely
    # the same normalization as /autolink when deciding who is in-clan.
    def key_for(name):
        return sanitize_rsn(name).casefold()

    verified_names = {
        key_for(alt): alt for alt in verified_alts if alt
    }
    visible = []
    seen = set()
    for alt_rsn, _wom_id in saved_alts:
        if not alt_rsn:
            continue
        key = key_for(alt_rsn)
        if key in verified_names and key not in seen:
            visible.append(verified_names[key])
            seen.add(key)

    return visible


def nickname_removal_needs_confirmation(
    current_nickname: str | None,
    proposed_nickname: str | None,
    missing_linked_alts: list[str],
) -> bool:
    """Delay stripping a formerly displayed linked alt missing from WOM.

    A temporary WOM roster omission should not immediately remove a linked
    account from a nickname. Verified primary/alt additions, renames, and
    capitalization corrections can otherwise apply immediately.
    """
    if not current_nickname or not missing_linked_alts:
        return False

    def normalized(name: str) -> str:
        return sanitize_rsn(name).casefold()

    current_alts = {
        normalized(part.strip())
        for part in nickname_rsn_parts(current_nickname)[1:]
        if part.strip()
    }
    proposed_alts = {
        normalized(part.strip())
        for part in nickname_rsn_parts(proposed_nickname)[1:]
        if part.strip()
    }
    missing_keys = {
        normalized(alt) for alt in missing_linked_alts if alt
    }
    return bool((current_alts - proposed_alts) & missing_keys)


def is_case_only_nickname_change(current_name: str | None, proposed_name: str | None) -> bool:
    """Only bypass the grace period when the entire displayed RSN is unchanged except casing."""
    return bool(
        current_name
        and proposed_name
        and current_name != proposed_name
        and current_name.casefold() == proposed_name.casefold()
    )


def nickname_rsn_key(value):
    return "|".join(
        sanitize_rsn(part).casefold()
        for part in nickname_rsn_parts(value)
        if part.strip()
    )


async def notify_unresolved_nickname(cursor, guild, member, proposed):
    """At most one DM attempt per outstanding verified nickname mismatch."""
    cursor.execute(
        """CREATE TABLE IF NOT EXISTS nickname_resync_notices (
            guild_id INTEGER NOT NULL,
            discord_id INTEGER NOT NULL,
            proposed_key TEXT NOT NULL,
            PRIMARY KEY (guild_id, discord_id)
        )"""
    )
    key = nickname_rsn_key(proposed)
    row = cursor.execute(
        "SELECT proposed_key FROM nickname_resync_notices WHERE guild_id=? AND discord_id=?",
        (guild.id, member.id),
    ).fetchone()
    if not key or (row and row[0] == key):
        return
    # Save the attempt even if DMs are disabled, to avoid daily retries.
    cursor.execute(
        """INSERT INTO nickname_resync_notices (guild_id, discord_id, proposed_key)
           VALUES (?, ?, ?) ON CONFLICT(guild_id, discord_id)
           DO UPDATE SET proposed_key=excluded.proposed_key""",
        (guild.id, member.id, key),
    )
    cursor.connection.commit()  # Release writer before Discord I/O.
    channels = [c for c in guild.text_channels if c.id == 1533538493714792539]
    channel = channels[0] if len(channels) == 1 else None
    link = channel.jump_url if channel else None
    if channel:
        exists = cursor.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='verification_panels'"
        ).fetchone()
        if exists:
            panel = cursor.execute(
                "SELECT channel_id, message_id FROM verification_panels WHERE guild_id=?",
                (guild.id,),
            ).fetchone()
            if panel and panel[0] == channel.id:
                try:
                    message = await channel.fetch_message(panel[1])
                    if any(
                        getattr(component, "custom_id", None) == "novus:verify:rsn:v1"
                        for action_row in message.components
                        for component in action_row.children
                    ):
                        link = message.jump_url
                except discord.HTTPException:
                    pass
    destination = f"[Verify Your RSN]({link})" if link else "the verification channel in Novus"
    try:
        await member.send(
            "**RSN Update Detected**\n\n"
            "Your Discord nickname no longer matches your verified Novus WOM account(s), "
            "and Novus Sync could not update it automatically.\n\n"
            f"**Current nickname:** {discord.utils.escape_markdown(member.display_name)}\n"
            f"**Expected nickname:** {discord.utils.escape_markdown(proposed)}\n\n"
            f"Please use {destination} or </rsn:1575000836361162773> in the Novus server. "
            "List your primary account first. If verification cannot change your nickname, contact staff.\n\n"
            "This does not reset your clan tenure or change your saved account links.",
            allowed_mentions=discord.AllowedMentions.none(),
        )
    except discord.Forbidden:
        logger.info("RSN reminder DM unavailable for %s", member.id)
    except discord.HTTPException:
        logger.warning("RSN reminder DM failed for %s", member.id)


def clear_nickname_resync_notice(cursor, guild_id, discord_id):
    cursor.execute(
        """CREATE TABLE IF NOT EXISTS nickname_resync_notices (
            guild_id INTEGER NOT NULL,
            discord_id INTEGER NOT NULL,
            proposed_key TEXT NOT NULL,
            PRIMARY KEY (guild_id, discord_id)
        )"""
    )
    cursor.execute(
        "DELETE FROM nickname_resync_notices WHERE guild_id=? AND discord_id=?",
        (guild_id, discord_id),
    )


def ensure_staff_role_removal_candidates(cursor):
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS staff_role_removal_candidates (
            guild_id INTEGER NOT NULL,
            discord_id INTEGER NOT NULL,
            role_id INTEGER NOT NULL,
            observed_wom_role TEXT NOT NULL,
            first_seen_at TEXT NOT NULL,
            PRIMARY KEY (guild_id, discord_id, role_id)
        )
        """
    )


def clear_staff_role_removal_candidates(cursor, guild_id, discord_id=None):
    """Discard staff-removal evidence after an unverifiable role-sync check."""
    ensure_staff_role_removal_candidates(cursor)
    query = "DELETE FROM staff_role_removal_candidates WHERE guild_id = ?"
    args = (guild_id,)
    if discord_id is not None:
        query += " AND discord_id = ?"
        args += (discord_id,)
    cursor.execute(query, args)


def has_verifiable_wom_roster(group_data, group_id=None):
    """Validate unique stable identities, expected group and declared roster count."""
    if not isinstance(group_data,dict):
        return False
    return roster_index(group_data,group_id if group_id is not None else group_data.get("id")) is not None

def is_mapped_tenure_role(guild, rank, role):
    if rank not in NOVUS_TENURE_ROLES or role is None or role.id in PROTECTED_NON_TENURE_ROLE_IDS:
        return False
    if guild.id==NOVUS_GUILD_ID:
        return role.id==CANONICAL_ROLE_IDS[rank]
    return getattr(role,"name","").strip().casefold()==rank


def staff_role_removal_confirmed(
    cursor,
    guild_id: int,
    discord_id: int,
    role_id: int,
    observed_wom_role: str | None,
    now: datetime.datetime | None = None,
) -> bool:
    """Require matching verified WOM evidence, with no interrupted check."""
    ensure_staff_role_removal_candidates(cursor)
    key = (guild_id, discord_id, role_id)
    observed_wom_role = (observed_wom_role or "").strip().casefold()
    if not observed_wom_role:
        cursor.execute(
            """DELETE FROM staff_role_removal_candidates
               WHERE guild_id = ? AND discord_id = ? AND role_id = ?""",
            key,
        )
        return False

    # Do not reuse timers created before unverifiable checks reset them.
    observed_wom_role = f"verified-v2:{observed_wom_role}"
    now = now or datetime.datetime.now(datetime.timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=datetime.timezone.utc)

    cursor.execute(
        """SELECT observed_wom_role, first_seen_at
           FROM staff_role_removal_candidates
           WHERE guild_id = ? AND discord_id = ? AND role_id = ?""",
        key,
    )
    row = cursor.fetchone()
    if not row or row[0] != observed_wom_role:
        cursor.execute(
            """INSERT INTO staff_role_removal_candidates
               (guild_id, discord_id, role_id, observed_wom_role, first_seen_at)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(guild_id, discord_id, role_id)
               DO UPDATE SET observed_wom_role = excluded.observed_wom_role,
                             first_seen_at = excluded.first_seen_at""",
            (*key, observed_wom_role, now.isoformat()),
        )
        return False

    first_seen_at = datetime.datetime.fromisoformat(row[1])
    if first_seen_at.tzinfo is None:
        first_seen_at = first_seen_at.replace(tzinfo=datetime.timezone.utc)
    return now - first_seen_at >= datetime.timedelta(hours=24)


def nickname_change_confirmed(
    cursor,
    guild_id: int,
    discord_id: int,
    current_nickname: str | None,
    proposed_nickname: str | None,
    now: datetime.datetime | None = None,
) -> bool:
    """Require the identical WOM-derived nickname on checks >=24h apart.

    Changes to a pending candidate reset the clock. A match to the current
    nickname clears stale pending changes. No actual Discord edit occurs here.
    """
    now = now or datetime.datetime.now(datetime.timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=datetime.timezone.utc)

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS nickname_change_candidates (
            guild_id INTEGER NOT NULL,
            discord_id INTEGER NOT NULL,
            proposed_nickname TEXT NOT NULL,
            first_seen_at TEXT NOT NULL,
            PRIMARY KEY (guild_id, discord_id)
        )
        """
    )

    if not proposed_nickname or proposed_nickname == current_nickname:
        cursor.execute(
            """DELETE FROM nickname_change_candidates
               WHERE guild_id = ? AND discord_id = ?""",
            (guild_id, discord_id),
        )
        return False

    cursor.execute(
        """SELECT proposed_nickname, first_seen_at
           FROM nickname_change_candidates
           WHERE guild_id = ? AND discord_id = ?""",
        (guild_id, discord_id),
    )
    row = cursor.fetchone()
    if not row or row[0] != proposed_nickname:
        cursor.execute(
            """INSERT INTO nickname_change_candidates
               (guild_id, discord_id, proposed_nickname, first_seen_at)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(guild_id, discord_id)
               DO UPDATE SET proposed_nickname = excluded.proposed_nickname,
                             first_seen_at = excluded.first_seen_at""",
            (guild_id, discord_id, proposed_nickname, now.isoformat()),
        )
        return False

    first_seen = datetime.datetime.fromisoformat(row[1])
    if first_seen.tzinfo is None:
        first_seen = first_seen.replace(tzinfo=datetime.timezone.utc)
    return now - first_seen >= datetime.timedelta(hours=24)



# Sync result categories used by both automatic and manual sync reports.
SKIPPED_SYNC_STATUSES = {
    "not_linked",
    "membership_unverified",
    "staff_role_missing",
    "tenure_not_mapped",
    "unsupported_rank",
}

FAILED_SYNC_STATUSES = {
    "forbidden",
    "error",
    "inactive_cleanup_forbidden",
    "inactive_cleanup_error",
}


def format_sync_issue(member: discord.Member, result: dict) -> str:
    """Return a concise, staff-friendly description of a sync issue."""
    status = result.get("status", "unknown")
    rsn = result.get("rsn") or "Unknown RSN"
    wom_role = result.get("wom_role")

    reasons = {
        "not_linked": "Discord member is not linked",
        "membership_unverified": "WOM membership not verified; Discord roles retained (check saved RSN/ID and recent renames)",
        "staff_role_missing": "Matching Discord staff role was not found",
        "tenure_not_mapped": "WOM tenure rank is not mapped",
        "unsupported_rank": "WOM rank is not managed by Novus Sync",
        "forbidden": "Discord permission or role hierarchy prevented the update",
        "error": "Unexpected role sync error",
        "inactive_cleanup_forbidden": (
            "Could not remove inactive Member/tenure roles due to Discord permissions"
        ),
        "inactive_cleanup_error": (
            "Unexpected error while removing inactive Member/tenure roles"
        ),
    }

    reason = reasons.get(
        status,
        status.replace("_", " ").title()
    )

    line = f"- {member.mention} (`{rsn}`) - {reason}"

    if wom_role:
        line += f" (`{wom_role}`)"

    return line


def classify_sync_issue(result: dict) -> str:
    """Classify a non-success sync result as skipped or failed."""
    status = result.get("status")

    if status in FAILED_SYNC_STATUSES:
        return "failed"

    return "skipped"


MISSING_TENURE_REPORT_DAYS = 7


def member_ids_without_tenure(members, tenure_role_ids=(), role_changes=None):
    """Evaluate Discord roles, including successful edits not yet in the cache."""
    tenure_role_ids = set(tenure_role_ids)
    role_changes = role_changes or {}
    flagged = set()
    for member in members:
        if getattr(member, "bot", False) or member.id in NOVUS_TENURE_REPORT_EXEMPT_IDS:
            continue
        roles = {role.id: role for role in member.roles}
        added, removed = role_changes.get(member.id, ((), ()))
        for role in removed:
            roles.pop(role.id, None)
        roles.update((role.id, role) for role in added)
        if any(role.id in (CANONICAL_ROLE_IDS["clan friend"], CANONICAL_ROLE_IDS["trial member"]) for role in roles.values()):
            continue
        if not any(role.id == CANONICAL_ROLE_IDS["member"] or role.name.strip().casefold() == "member" for role in roles.values()):
            continue
        if any(
            role.id in tenure_role_ids or role.name.strip().casefold() in NOVUS_TENURE_ROLES
            for role in roles.values()
        ):
            continue
        flagged.add(member.id)
    return flagged


def missing_tenure_report_due(member_ids, saved_dates, today):
    """Return first-time and weekly reminders without mutating the saved state."""
    cutoff = (today - datetime.timedelta(days=MISSING_TENURE_REPORT_DAYS)).isoformat()
    last_reported = {
        member_id: stamp for member_id, stamp in saved_dates.items()
        if isinstance(stamp, str) and cutoff < stamp <= today.isoformat()
    }
    due = sorted(member_id for member_id in member_ids if str(member_id) not in last_reported)
    return due, last_reported



def weekly_sync_issues(cursor, guild_id, scope, sections, today):
    """Show new/changed warnings now and unchanged warnings every seven days.

    Scope is separate for private manual syncs and shared staff reports so
    a private command cannot silence a warning for the rest of staff.
    """
    key = f"weekly_sync_issues_v1:{guild_id}:{scope}"
    row = cursor.execute("SELECT value FROM bot_stats WHERE key=?", (key,)).fetchone()
    try:
        saved = json.loads(row[0]) if row else {}
        if not isinstance(saved, dict):
            saved = {}
    except (TypeError, ValueError):
        saved = {}
    due, retained = {}, {}
    for heading, lines in sections.items():
        due[heading] = []
        for line in dict.fromkeys(lines):
            issue = heading + "\n" + line
            stamp = saved.get(issue)
            try:
                previous = datetime.date.fromisoformat(stamp)
            except (TypeError, ValueError):
                previous = None
            if previous is not None and previous <= today:
                retained[issue] = previous.isoformat()
            if previous is None or previous > today or (today-previous).days >= 7:
                due[heading].append(line)
    return key, due, retained, saved


def acknowledge_weekly_sync_issues(state, visible_lines, today):
    """Start a cooldown only for complete warning lines actually delivered."""
    key, due, retained, saved = state
    visible = set(visible_lines)
    dates = dict(retained)
    for heading, lines in due.items():
        for line in lines:
            if line in visible:
                dates[heading+"\n"+line] = today.isoformat()
    if dates == saved:
        return
    with sqlite3.connect("wom_multi.db") as conn:
        conn.execute("INSERT OR REPLACE INTO bot_stats (key,value) VALUES (?,?)",
                     (key,json.dumps(dates)))


def deduplicate_skipped_link_issues(skipped, missing_links):
    """A missing-membership warning belongs in the link section, once."""
    missing_ids = {m.group(1) for line in missing_links
                   if (m := re.search(r"<@!?(\d+)>", line))}
    return [line for line in skipped if not (
        "WOM membership not verified" in line
        and (m := re.search(r"<@!?(\d+)>", line))
        and m.group(1) in missing_ids
    )]

# ============================================================
# TASK COG
# ============================================================

class TasksCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._nov11_catchup_task = None
        self._requested_reset_sync_task = None
        self._requested_staff_update_task = None
        self._one_time_case_sync_task = None
        self._last_staff_report_message_ids = {}
        self._nickname_pass_lock = asyncio.Lock()
        self._manual_reconciliation_locks = {}
        self._nickname_catchup_task = start_logged_task(
            self._run_requested_nickname_catchup(), name="novus-nickname-catchup-until-verified")

        self.sync_roles_loop.start()
        self.history_backfill_loop.start()
        self.nickname_only_loop.start()
        self._sully_spelling_audit_task = start_logged_task(self._audit_sully_spelling(), name="novus-sully-spelling-audit")
        self.cleanup_inactive_guilds.start()
        self.backup_database.start()
        self.update_stats.start()
        self.check_reminders.start()
        self._scheduler_recovery_attempts = {}
        self.scheduler_health_loop.start()

    def cog_unload(self):
        self.sync_roles_loop.cancel()
        self.history_backfill_loop.cancel()
        self.nickname_only_loop.cancel()
        if self._nickname_catchup_task and not self._nickname_catchup_task.done():
            self._nickname_catchup_task.cancel()
        if self._requested_reset_sync_task:
            self._requested_reset_sync_task.cancel()
        if self._requested_staff_update_task:
            self._requested_staff_update_task.cancel()
        self.cleanup_inactive_guilds.cancel()
        self.backup_database.cancel()
        self.update_stats.cancel()
        self.check_reminders.cancel()
        self.scheduler_health_loop.cancel()
        if self._nov11_catchup_task and not self._nov11_catchup_task.done():
            self._nov11_catchup_task.cancel()
        if self._one_time_case_sync_task and not self._one_time_case_sync_task.done():
            self._one_time_case_sync_task.cancel()

    # ========================================================
    # CLAN FRIEND EXCLUSION
    # ========================================================

    @commands.Cog.listener()
    async def on_ready(self):
        # Run the existing one-time startup migrations.
        for guild in self.bot.guilds:
            try:
                conn = sqlite3.connect("wom_multi.db")
                try:
                    cursor = conn.cursor()

                    migration_key = (
                        f"mod_chat_log_channel_v1:{guild.id}"
                    )
                    cursor.execute(
                        """
                        SELECT value
                        FROM bot_stats
                        WHERE key = ?
                        """,
                        (migration_key,)
                    )
                    migration_done = cursor.fetchone()

                    if not migration_done:
                        target_channel = guild.get_channel(
                            NOVUS_MOD_CHAT_CHANNEL_ID
                        )

                        if target_channel is not None:
                            bot_member = guild.get_member(
                                self.bot.user.id
                            )
                            permissions = target_channel.permissions_for(
                                bot_member
                            )

                            if (
                                permissions.send_messages
                                and permissions.embed_links
                            ):
                                cursor.execute(
                                    """
                                    UPDATE guild_configs
                                    SET log_channel_id = ?
                                    WHERE guild_id = ?
                                    """,
                                    (
                                        NOVUS_MOD_CHAT_CHANNEL_ID,
                                        guild.id
                                    )
                                )

                                if cursor.rowcount:
                                    cursor.execute(
                                        """
                                        INSERT OR REPLACE INTO bot_stats
                                        (key, value)
                                        VALUES (?, ?)
                                        """,
                                        (
                                            migration_key,
                                            str(
                                                NOVUS_MOD_CHAT_CHANNEL_ID
                                            )
                                        )
                                    )
                                    logger.info(
                                        "Moved Novus sync log channel to "
                                        "#mod-chat (%s) for guild %s",
                                        NOVUS_MOD_CHAT_CHANNEL_ID,
                                        guild.id
                                    )

                    notice_key = (
                        f"mod_chat_test_notice_v1:{guild.id}"
                    )
                    cursor.execute(
                        """
                        SELECT value
                        FROM bot_stats
                        WHERE key = ?
                        """,
                        (notice_key,)
                    )
                    notice_sent = cursor.fetchone()

                    if not notice_sent:
                        target_channel = guild.get_channel(
                            NOVUS_MOD_CHAT_CHANNEL_ID
                        )

                        if target_channel is not None:
                            bot_member = guild.get_member(
                                self.bot.user.id
                            )
                            permissions = target_channel.permissions_for(
                                bot_member
                            )

                            if permissions.send_messages:
                                try:
                                    await target_channel.send(
                                        "Testing: WOM Sync logs will be posted here "
                                        "daily at 12 PM EST following Auto-Link and "
                                        "SyncAll runs performed internally."
                                    )
                                    cursor.execute(
                                        """
                                        INSERT OR REPLACE INTO bot_stats
                                        (key, value)
                                        VALUES (?, ?)
                                        """,
                                        (
                                            notice_key,
                                            datetime.datetime.now().isoformat()
                                        )
                                    )
                                    logger.info(
                                        "Sent one-time Novus Sync test notice "
                                        "to #mod-chat (%s) for guild %s",
                                        NOVUS_MOD_CHAT_CHANNEL_ID,
                                        guild.id
                                    )
                                except discord.Forbidden:
                                    logger.warning(
                                        "Could not send one-time Novus Sync "
                                        "test notice to #mod-chat (%s)",
                                        NOVUS_MOD_CHAT_CHANNEL_ID
                                    )
                                except Exception:
                                    logger.exception(
                                        "Failed to send one-time Novus Sync "
                                        "test notice to #mod-chat (%s)",
                                        NOVUS_MOD_CHAT_CHANNEL_ID
                                    )

                    council_notice_key = (
                        f"inactive_member_cleanup_notice_v2:{guild.id}"
                    )
                    cursor.execute(
                        """
                        SELECT value
                        FROM bot_stats
                        WHERE key = ?
                        """,
                        (council_notice_key,)
                    )
                    council_notice_sent = cursor.fetchone()

                    if not council_notice_sent:
                        council_channel = guild.get_channel(1532825723511767246)

                        if isinstance(council_channel, discord.TextChannel) and council_channel.guild.id == NOVUS_GUILD_ID and not council_channel.permissions_for(guild.default_role).view_channel:
                            bot_member = guild.get_member(
                                self.bot.user.id
                            )
                            permissions = council_channel.permissions_for(
                                bot_member
                            )

                            if permissions.send_messages:
                                try:
                                    await council_channel.send(
                                        "**Novus Sync Update**\n\n"
                                        "Novus Sync will now automatically remove stale **Member**, "
                                        "tenure, and **Trial Member** Discord roles when the linked "
                                        "account is no longer active in the appropriate WOM clan role. "
                                        "Saved account/tenure history is preserved for future rejoins.\n\n"
                                        "Cleanup actions will be included in the normal sync reports."
                                    )
                                    cursor.execute(
                                        """
                                        INSERT OR REPLACE INTO bot_stats
                                        (key, value)
                                        VALUES (?, ?)
                                        """,
                                        (
                                            council_notice_key,
                                            datetime.datetime.now().isoformat()
                                        )
                                    )
                                    logger.info(
                                        "Sent inactive-member cleanup update "
                                        "to #council-chat for guild %s",
                                        guild.id
                                    )
                                except discord.Forbidden:
                                    logger.warning(
                                        "Could not send inactive-member cleanup "
                                        "update to #council-chat for guild %s",
                                        guild.id
                                    )
                                except Exception:
                                    logger.exception(
                                        "Failed to send inactive-member cleanup "
                                        "update to #council-chat for guild %s",
                                        guild.id
                                    )

                    moderator_recruitment_key = (
                        f"moderator_recruitment_notice_v1:{guild.id}"
                    )
                    cursor.execute(
                        """
                        SELECT value
                        FROM bot_stats
                        WHERE key = ?
                        """,
                        (moderator_recruitment_key,)
                    )
                    moderator_recruitment_sent = cursor.fetchone()

                    if not moderator_recruitment_sent:
                        general_channel = guild.get_channel(1532817292205883514)

                        if isinstance(general_channel, discord.TextChannel) and general_channel.guild.id == NOVUS_GUILD_ID:
                            bot_member = guild.get_member(
                                self.bot.user.id
                            )
                            permissions = general_channel.permissions_for(
                                bot_member
                            )

                            if permissions.send_messages:
                                try:
                                    embed = discord.Embed(
                                        title="✦ NOVUS STAFF APPLICATIONS OPEN",
                                        description=(
                                            "Want to take a bigger role in Novus?\n\n"
                                            "We’re accepting **Moderator applications** from active, "
                                            "dependable members who want to **foster engagement, "
                                            "strengthen the community, and help Novus continue to grow.**\n\n"
                                            "If you’re someone who shows up, gets involved, and wants "
                                            "to help shape the community, we’d like to hear from you.\n\n"
                                            "**Think you’d be a good fit? Apply now in "
                                            "<#1533481323883401216>.**"
                                        ),
                                        color=0xD2AA7A
                                    )
                                    embed.set_footer(
                                        text="Novus Sync - Announcement"
                                    )
                                    await general_channel.send(
                                        embed=embed
                                    )
                                    cursor.execute(
                                        """
                                        INSERT OR REPLACE INTO bot_stats
                                        (key, value)
                                        VALUES (?, ?)
                                        """,
                                        (
                                            moderator_recruitment_key,
                                            datetime.datetime.now().isoformat()
                                        )
                                    )
                                    logger.info(
                                        "Sent moderator recruitment notice "
                                        "to #general-chat for guild %s",
                                        guild.id
                                    )
                                except discord.Forbidden:
                                    logger.warning(
                                        "Could not send moderator recruitment "
                                        "notice to #general-chat for guild %s",
                                        guild.id
                                    )
                                except Exception:
                                    logger.exception(
                                        "Failed to send moderator recruitment "
                                        "notice to #general-chat for guild %s",
                                        guild.id
                                    )

                    pb_board_notice_key = (
                        f"pb_board_launch_notice_v1:{guild.id}"
                    )
                    cursor.execute(
                        """
                        SELECT value
                        FROM bot_stats
                        WHERE key = ?
                        """,
                        (pb_board_notice_key,)
                    )
                    pb_board_notice_sent = cursor.fetchone()

                    if not pb_board_notice_sent:
                        general_channel = guild.get_channel(1532817292205883514)
                        pb_channel = guild.get_channel(1568280192936443934)

                        if isinstance(general_channel, discord.TextChannel) and general_channel.guild.id == NOVUS_GUILD_ID:
                            bot_member = guild.get_member(
                                self.bot.user.id
                            )
                            permissions = general_channel.permissions_for(
                                bot_member
                            )

                            if (
                                permissions.send_messages
                                and permissions.embed_links
                            ):
                                try:
                                    board_ref = (
                                        pb_channel.mention
                                        if pb_channel is not None
                                        else "#pb-leaderboard"
                                    )
                                    embed = discord.Embed(
                                        title="✦ NOVUS PB BOARD IS LIVE",
                                        description=(
                                            f"Our new **Personal Best leaderboard** is now live in "
                                            f"{board_ref}.\n\n"
                                            "**Submitting a PB**\n"
                                            "Use **`/pbsubmit`** and select the raid or boss, "
                                            "enter your completion time, choose the party members, "
                                            "and include proof if you have it.\n\n"
                                            "If proof is needed afterward, staff can request it and "
                                            "you can add it with **`/pbproof`**.\n\n"
                                            "Once approved by staff, your record is automatically "
                                            "added to the leaderboard.\n\n"
                                            f"Check out {board_ref} and start submitting your PBs."
                                        ),
                                        color=0xD2AA7A
                                    )
                                    embed.set_footer(
                                        text="Novus Sync - Personal Bests"
                                    )
                                    await general_channel.send(
                                        embed=embed
                                    )
                                    cursor.execute(
                                        """
                                        INSERT OR REPLACE INTO bot_stats
                                        (key, value)
                                        VALUES (?, ?)
                                        """,
                                        (
                                            pb_board_notice_key,
                                            datetime.datetime.now().isoformat()
                                        )
                                    )
                                    logger.info(
                                        "Sent PB board launch notice "
                                        "to #general-chat for guild %s",
                                        guild.id
                                    )
                                except discord.Forbidden:
                                    logger.warning(
                                        "Could not send PB board launch "
                                        "notice to #general-chat for guild %s",
                                        guild.id
                                    )
                                except Exception:
                                    logger.exception(
                                        "Failed to send PB board launch "
                                        "notice to #general-chat for guild %s",
                                        guild.id
                                    )

                    conn.commit()
                finally:
                    conn.close()
            except sqlite3.Error:
                logger.exception("Novus startup migrations failed for guild %s", guild.id)

        # The normal noon schedule remains unchanged. This is a one-day
        # recovery for the 11 Nov noon report interrupted by redeployments,
        # plus the requested short Council update.
        if self._nov11_catchup_task is None or self._nov11_catchup_task.done():
            self._nov11_catchup_task = start_logged_task(
                self._post_nov11_catchup_once(), name="sync-noon-catchup"
            )

        if self._requested_reset_sync_task is None or self._requested_reset_sync_task.done():
            self._requested_reset_sync_task = start_logged_task(
                self._run_requested_reset_sync(), name="sync-requested-reset"
            )

        if self._requested_staff_update_task is None or self._requested_staff_update_task.done():
            self._requested_staff_update_task = start_logged_task(
                self._post_requested_staff_update(), name="sync-staff-update"
            )

        # Hourly nickname reconciliation now replaces the old startup-only pass.

    async def _post_requested_staff_update(self):
        """Deliver the November 17 weekly schedule note to #mod-chat once."""
        await self.bot.wait_until_ready()
        day = datetime.datetime.now(ZoneInfo("America/New_York")).date()
        if day != datetime.date(2026, 11, 17):
            return
        guild = self.bot.get_guild(NOVUS_GUILD_ID)
        if guild is None:
            return
        key = f"novus_weekly_schedule_note_20261117:{guild.id}"
        conn = sqlite3.connect("wom_multi.db")
        try:
            if self._one_time_delivery_sent(conn.cursor(), key):
                return
        finally:
            conn.close()

        channel = guild.get_channel(NOVUS_MOD_CHAT_CHANNEL_ID)
        role = guild.get_role(MODERATOR_ROLE_ID)
        if channel is None or channel.id != NOVUS_MOD_CHAT_CHANNEL_ID or role is None or guild.me is None:
            logger.warning("Novus weekly schedule note: verified channel or Moderator role unavailable")
            return
        permissions = channel.permissions_for(guild.me)
        if not permissions.send_messages:
            logger.warning("Novus weekly schedule note: missing Send Messages")
            return
        try:
            message = await channel.send(
                f"{role.mention}\n" + "**Novus weekly Discord schedule**\nAll MEE6 reminders below are at **5:00 PM Eastern**.\n\n• **Tuesday** · LFG\n• **Wednesday** · Raid Academy and PB Leaderboard\n• **Thursday** · Clan Ranks\n• **Friday** · LFG\n• **Saturday** · Raid Academy\n• **Sunday** · PB Leaderboard\n\nNovus Role Sync will still post its Auto-Link + SyncAll report here daily at **noon Eastern**.\n\nIf you have ideas to make the Discord easier to use or improve the clan as a whole, please share them here. Feedback on the reminder timing or frequency is welcome too.",
                allowed_mentions=discord.AllowedMentions(
                    everyone=False, users=False, roles=[role], replied_user=False,
                ),
                nonce="novus-schedule-261117",
            )
            self._mark_one_time_delivery(key, message.id)
            logger.info(
                "Posted Novus weekly schedule note channel=%s message=%s role=%s can_notify=%s",
                channel.id, message.id, role.id, permissions.mention_everyone or role.mentionable,
            )
        except (discord.HTTPException, sqlite3.Error):
            logger.exception("Could not deliver Novus weekly schedule note")

    async def _run_requested_reset_sync(self):
        """Keep the scheduled extra-sync guard; no named tenure exceptions."""
        await self.bot.wait_until_ready()
        guild = self.bot.get_guild(NOVUS_GUILD_ID)
        if guild is not None:
            await self._run_nov26_staff_sync(guild)

    async def _run_nov26_staff_sync(self, guild):
        """One requested extra Auto-Link + SyncAll, without changing noon scheduling."""
        if datetime.datetime.now(ZoneInfo("America/New_York")).date() != datetime.date(2026, 11, 29):
            return
        key = f"novus_extra_staff_sync_20261129_completed_ca:{guild.id}"
        with sqlite3.connect("wom_multi.db") as conn:
            cursor = conn.cursor()
            if self._one_time_delivery_sent(cursor, key):
                return
            config = cursor.execute(
                "SELECT group_id, nickname_enforcement, dm_notifications_on FROM guild_configs WHERE guild_id=?",
                (guild.id,),
            ).fetchone()
        if not config or config[0] != 25802:
            logger.warning("Novus extra staff sync skipped: WOM group unverified")
            return
        channel = guild.get_channel(NOVUS_MOD_CHAT_CHANNEL_ID)
        if channel is None or guild.me is None:
            logger.warning("Novus extra staff sync skipped: #mod-chat unavailable")
            return
        permissions = channel.permissions_for(guild.me)
        if not permissions.send_messages or not permissions.embed_links:
            logger.warning("Novus extra staff sync skipped: missing #mod-chat permissions")
            return
        self._last_staff_report_message_ids.pop(guild.id, None)
        logger.info("Novus requested extra staff sync started guild=%s", guild.id)
        try:
            target = await channel.fetch_message(1576557350884475084)
            if target.author.id != self.bot.user.id or not target.embeds:
                return
            old_embed = discord.Embed.from_dict(target.embeds[0].to_dict())
            if old_embed.footer.text != "Novus Sync - Staff Sync":
                old_embed.set_footer(text="Novus Sync - Staff Sync")
                await target.edit(embed=old_embed,allowed_mentions=discord.AllowedMentions.none())
                logger.info("Novus existing staff report footer standardized message=%s",target.id)
            await self.sync_guild(
                guild, config[0], NOVUS_MOD_CHAT_CHANNEL_ID, config[1], config[2],
                report_message_id=target.id,
            )
            message_id = self._last_staff_report_message_ids.get(guild.id)
            if message_id:
                self._mark_one_time_delivery(key, message_id)
                logger.info("Novus requested extra staff sync completed #mod-chat message=%s", message_id)
            else:
                logger.warning("Novus requested extra staff sync ended without confirmed report")
        except Exception:
            logger.exception("Novus requested extra staff sync failed")


    async def _run_one_time_case_sync(self):
        """Run the requested nickname-only pass once, independently of noon sync."""
        await self.bot.wait_until_ready()
        guild = self.bot.get_guild(NOVUS_GUILD_ID)
        if guild is None:
            return
        key = f"requested_silent_displayname_sync_20261113_below_council:{guild.id}"
        try:
            conn = sqlite3.connect("wom_multi.db")
            try:
                config = conn.execute(
                    "SELECT group_id FROM guild_configs WHERE guild_id = ?",
                    (guild.id,),
                ).fetchone()
                if not config or not config[0] or conn.execute(
                    "SELECT 1 FROM bot_stats WHERE key = ?", (key,)
                ).fetchone():
                    return
                links = conn.execute(
                    "SELECT discord_id, rsn, wom_id FROM links WHERE guild_id = ?",
                    (guild.id,),
                ).fetchall()
                alts_by_member = {}
                for discord_id, rsn, wom_id in conn.execute(
                    """SELECT discord_id, rsn, wom_id FROM alt_links
                       WHERE guild_id = ? ORDER BY rowid""",
                    (guild.id,),
                ):
                    alts_by_member.setdefault(discord_id, []).append((rsn, wom_id))
            finally:
                conn.close()

            group, _ = await self.get_wom_group(config[0])
            memberships = group.get("memberships") if isinstance(group, dict) else None
            if not isinstance(memberships, list) or not memberships:
                logger.warning("One-time Novus nickname pass deferred: WOM roster unavailable")
                return
            council_role = guild.get_role(COUNCIL_ROLE_ID)
            if council_role is None:
                logger.warning("One-time Novus nickname pass deferred: Council role unavailable")
                return
            if not guild.chunked:
                await guild.chunk()

            def is_requested_member(member, rsn=None):
                return any(
                    re.split(r"\s*[|/]\s*", name or "", maxsplit=1)[0].casefold()
                    == "xaffluence"
                    for name in (rsn, member.name, member.nick)
                )

            counts = {}
            linked_ids = {row[0] for row in links}
            for member in guild.members:
                if member.id not in linked_ids and is_requested_member(member):
                    logger.info("Novus nickname-only xaffluence outcome=not_linked")
            for discord_id, rsn, wom_id in links:
                member = guild.get_member(discord_id)
                if member is None:
                    counts["not_in_cache"] = counts.get("not_in_cache", 0) + 1
                    continue
                alts = alts_by_member.get(discord_id, ())
                spellings = {}
                conn = sqlite3.connect("wom_multi.db")
                try:
                    for name, player_id in [(rsn, wom_id), *alts]:
                        entry = find_primary_wom_membership(name, player_id, memberships)
                        if entry is not None:
                            player = entry["player"]
                            spellings[player.get("id")] = resolve_rsn_spelling(
                                conn.cursor(), guild.id, member.id, player, name, read_only=True)
                finally:
                    conn.close()
                status = await self._sync_nickname_only(
                    member, council_role, rsn, wom_id, memberships,
                    alts, spellings=spellings,
                )
                counts[status] = counts.get(status, 0) + 1
                if is_requested_member(member, rsn):
                    entry = find_primary_wom_membership(rsn, wom_id, memberships)
                    logger.info(
                        "Novus nickname-only xaffluence outcome=%s current=%r WOM=%r",
                        status, member.nick,
                        entry["player"].get("displayName") if entry else None,
                    )

            await self._mark_nickname_pass_complete(key)
            logger.info(
                "One-time silent Novus nickname-only pass completed guild=%s links=%s outcomes=%s",
                guild.id, len(links), counts,
            )
        except Exception:
            logger.exception("One-time Novus nickname-only pass failed for guild %s", guild.id)

    @staticmethod
    async def _mark_nickname_pass_complete(key):
        completed_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
        for attempt in range(30):
            conn = sqlite3.connect("wom_multi.db", timeout=0.1)
            try:
                conn.execute(
                    "INSERT OR IGNORE INTO bot_stats (key, value) VALUES (?, ?)",
                    (key, completed_at),
                )
                conn.commit()
                return
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc).lower() or attempt == 29:
                    raise
            finally:
                conn.close()
            # The startup history task can hold a write lock across a WOM
            # request. Yield so that task can finish and release its lock.
            await asyncio.sleep(1)

    @staticmethod
    async def _sync_nickname_only(member, council_role, rsn, wom_id, memberships, alts, *, spellings=None, respect_actual_hierarchy=False, removal_check=None):
        """Apply verified WOM spellings without roles, link edits, reports or DMs."""
        if member.bot or has_non_clan_role(member):
            return "excluded"
        if member.id == member.guild.owner_id:
            return "guild_owner"
        if respect_actual_hierarchy:
            bot_member = member.guild.me
            if bot_member is None or not bot_member.guild_permissions.manage_nicknames:
                return "nickname_permission_missing"
            if bot_member.top_role <= member.top_role:
                return "hierarchy_protected"
        elif member.top_role >= council_role:
            return "council_or_higher"

        primary = find_primary_wom_membership(rsn, wom_id, memberships)
        if primary is None:
            if removal_check is not None:
                removal_check(member.nick, member.nick)
            return "unverified_primary"
        spellings = spellings or {}
        primary_name = spellings.get(primary["player"].get("id")) or wom_display_rsn(primary["player"], rsn)
        if not primary_name:
            return "unverified_primary"

        verified_alts, missing_alts = [], []
        for alt_rsn, alt_wom_id in alts:
            entry = find_primary_wom_membership(alt_rsn, alt_wom_id, memberships)
            if entry is None:
                missing_alts.append(alt_rsn)
            else:
                verified_alts.append(spellings.get(entry["player"].get("id")) or wom_display_rsn(entry["player"], alt_rsn))

        desired = build_wom_server_nickname(primary_name, verified_alts, member.nick)
        if member.nick == desired:
            if removal_check is not None:
                removal_check(desired, desired)
            logger.debug("Novus nickname-only already matched %s (%s): %r", member, member.id, desired)
            return "already_matched"
        needs_guard = nickname_removal_needs_confirmation(member.nick, desired, missing_alts)
        if needs_guard:
            if removal_check is None or not removal_check(member.nick, desired):
                return "missing_alt_deferred"
        elif removal_check is not None:
            removal_check(desired, desired)
        try:
            await member.edit(nick=desired, reason="Novus WOM nickname-only sync")
            live = await member.guild.fetch_member(member.id)
            if live.nick != desired:
                logger.warning("Novus nickname edit not confirmed discord=%s", member.id)
                return "discord_error"
            if removal_check is not None:
                removal_check(desired, desired)
        except discord.Forbidden:
            logger.warning(
                "Novus nickname-only edit denied for %s (%s): %r -> %r",
                member, member.id, member.nick, desired,
            )
            return "discord_denied"
        except discord.HTTPException:
            logger.exception("Novus nickname-only edit failed for %s (%s)", member, member.id)
            return "discord_error"
        logger.info(
            "Novus nickname-only updated %s (%s): %r -> %r",
            member, member.id, member.nick, desired,
        )
        return "updated"

    @staticmethod
    def _nov11_catchup_day():
        return datetime.datetime.now(
            ZoneInfo("America/New_York")
        ).date() == datetime.date(2026, 11, 11)

    @staticmethod
    def _one_time_delivery_sent(cursor, key):
        cursor.execute("SELECT value FROM bot_stats WHERE key = ?", (key,))
        return cursor.fetchone() is not None

    @staticmethod
    def _mark_one_time_delivery(key, message_id):
        conn = sqlite3.connect("wom_multi.db")
        try:
            conn.execute(
                "INSERT OR REPLACE INTO bot_stats (key, value) VALUES (?, ?)",
                (key, str(message_id)),
            )
            conn.commit()
        finally:
            conn.close()

    async def _post_nov11_catchup_once(self):
        """Exactly-once catch-up on Nov 11; never affects future noon runs."""
        if not self._nov11_catchup_day():
            return
        await self.bot.wait_until_ready()

        # The only authorized target for these Novus announcements.
        guild = self.bot.get_guild(1532817291048124466)
        if guild is None:
            logger.warning("Nov 11 catch-up skipped: Novus guild not cached")
            return

        council_key = f"novus_council_sync_update_20261111:{guild.id}"
        noon_key = f"novus_noon_catchup_20261111:{guild.id}"
        conn = sqlite3.connect("wom_multi.db")
        try:
            cursor = conn.cursor()
            cursor.execute(
                """SELECT group_id, nickname_enforcement,
                          dm_notifications_on FROM guild_configs
                   WHERE guild_id = ?""",
                (guild.id,),
            )
            config = cursor.fetchone()
            council_sent = self._one_time_delivery_sent(cursor, council_key)
            noon_sent = self._one_time_delivery_sent(cursor, noon_key)
        finally:
            conn.close()

        if not council_sent and self._nov11_catchup_day():
            council_channel = guild.get_channel(1532825723511767246)
            if council_channel is None:
                logger.warning("Novus Council update: #council-chat not found")
            else:
                bot_member = guild.me
                can_send = (
                    bot_member is not None
                    and council_channel.permissions_for(bot_member).send_messages
                )
                if not can_send:
                    logger.warning("Novus Council update: missing send permission")
                else:
                    try:
                        message = await council_channel.send(
                            "**Novus Role Sync Update**\n\n"
                            "• Verified WOM username changes now update Discord "
                            "server nicknames, including primary and linked alts.\n"
                            "• Any nickname addition, rename or removal requires "
                            "24 hours of consistent WOM confirmation.\n"
                            "• Alts missing from Novus are removed from the displayed "
                            "nickname after that grace period (e.g. "
                            "`Mavara | Ozilda` → `Mavara`). "
                            "Saved links and tenure history remain intact.\n"
                            "• Auto-Link now checks approved historical RSNs without "
                            "guessing on ambiguous accounts. Stable WOM IDs prevent "
                            "recycled usernames from taking over existing links.\n\n"
                            "The daily sync/report continues at **12 PM Eastern** "
                            "in <#1532835276567613531>. "
                            "Regression tests passed."
                        )
                        self._mark_one_time_delivery(council_key, message.id)
                        logger.info(
                            "Novus Council update posted to channel=%s message=%s",
                            council_channel.id, message.id,
                        )
                    except (discord.HTTPException, sqlite3.Error):
                        logger.exception("Novus Council update could not be delivered")

        if not noon_sent and self._nov11_catchup_day():
            if not config or not config[0]:
                logger.warning("Novus noon catch-up: guild WOM group unconfigured")
                return
            report_channel = guild.get_channel(NOVUS_MOD_CHAT_CHANNEL_ID)
            bot_member = guild.me
            if (
                report_channel is None
                or bot_member is None
                or not report_channel.permissions_for(bot_member).send_messages
                or not report_channel.permissions_for(bot_member).embed_links
            ):
                logger.warning(
                    "Novus noon catch-up: #mod-chat absent or missing permission"
                )
                return
            self._last_staff_report_message_ids.pop(guild.id, None)
            try:
                logger.info("Novus noon catch-up started for guild %s", guild.id)
                await self.sync_guild(
                    guild, config[0], NOVUS_MOD_CHAT_CHANNEL_ID,
                    config[1], config[2],
                )
                sent_message_id = self._last_staff_report_message_ids.get(
                    guild.id
                )
                if sent_message_id:
                    self._mark_one_time_delivery(noon_key, sent_message_id)
                    logger.info(
                        "Novus noon catch-up successfully posted to "
                        "#mod-chat message=%s", sent_message_id,
                    )
                else:
                    logger.warning(
                        "Novus noon catch-up finished without a confirmed "
                        "#mod-chat report for guild %s", guild.id,
                    )
            except Exception:
                logger.exception(
                    "Novus noon catch-up failed for guild %s", guild.id
                )

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member):
        # Once someone becomes a Clan Friend, inactive staff-removal
        # evidence is no longer valid, but their primary and alt links stay.
        if not has_non_clan_role(after) or has_non_clan_role(before):
            return
        try:
            conn = sqlite3.connect("wom_multi.db")
            try:
                clear_staff_role_removal_candidates(conn.cursor(), after.guild.id, after.id)
                conn.commit()
            finally:
                conn.close()
        except sqlite3.Error:
            logger.exception("Could not clear staff-removal evidence for %s", after.id)

    # ========================================================
    # WOM API
    # ========================================================

    async def get_wom_group(self, group_id: int):
        url = (
            f"https://api.wiseoldman.net/v2/groups/{group_id}"
        )

        try:
            from wom_read_retry import get_json
            status, data = await get_json(self.bot.http_session, url,
                                          headers=build_wom_headers(), timeout=30)
            if status != 200:
                logger.error("WOM API returned status %s for group %s", status, group_id)
                return None, status
            if not has_verifiable_wom_roster(data,group_id):
                logger.warning("WOM roster validation failed group=%s; withholding sync",group_id)
                return None, 200
            return data, 200

        except Exception as e:
            logger.error(
                f"WOM API request failed for group "
                f"{group_id}: {e}"
            )
            return None, None

    # ========================================================
    # HISTORICAL CLAN TENURE
    # ========================================================

    async def prepare_tenure_history(self, cursor, guild, group_data):
        if not has_verifiable_wom_roster(group_data):
            return
        group_id = group_data.get("id")
        if not isinstance(group_id, int):
            return
        memberships = group_data.get("memberships", [])
        cursor.connection.commit()
        await refresh_activity_history(
            self.bot.http_session, build_wom_headers(),
            cursor, guild.id, group_id
        )
        apply_tenure_resets(cursor, guild.id, group_id, memberships)
        if guild.id == NOVUS_GUILD_ID and group_id == 25802:
            # Council identified Silky by Discord nickname, not a verified RSN.
            # Resolve the existing stable primary link and compare real join dates.
            self.reconcile_silky_rejoin(cursor, guild, group_id, memberships)
        record_roster(cursor, guild.id, group_id, memberships)
        cursor.connection.commit()
        # Audit all members; apply only explicitly verified retrospective receipts.
        if guild.id == NOVUS_GUILD_ID and group_id == 25802:
            try:
                from tenure_reconciliation import live_audit_report, apply_live_confirmed_rejoins, historical_grace_audit, historical_grace_holds
                for correction in apply_live_confirmed_rejoins(cursor, guild.id, group_id, memberships):
                    logger.info("Novus verified retrospective tenure correction: %s", correction)
                cursor.connection.commit()
                report = live_audit_report(cursor, guild.id, group_id, memberships)
                if report != getattr(self, "_retrospective_tenure_report", None):
                    self._retrospective_tenure_report = report
                    from collections import Counter
                    logger.info("Novus retrospective tenure audit counts=%s", dict(Counter(row["status"] for row in report)))
                    names = {row["player"]["id"]: row["player"].get("username") for row in memberships}
                    for row in report:
                        if row["status"] != "already_correct":
                            logger.info("Novus retrospective tenure audit rsn=%s record=%s", names.get(row["player_id"]), row)
                historical = historical_grace_audit(cursor, guild.id, group_id, memberships)
                self._historical_grace_holds = historical_grace_holds(historical)
                if historical != getattr(self, "_historical_grace_audit", None):
                    self._historical_grace_audit = historical
                    from collections import Counter
                    logger.info("Novus 48h historical tenure audit counts=%s",
                                dict(Counter(row["historical_status"] for row in historical)))
                    for row in historical:
                        if row["historical_status"].startswith(("review_", "historical_")):
                            logger.info("Novus 48h historical tenure audit candidate=%s", row)
            except Exception:
                cursor.connection.rollback()
                logger.exception("Novus retrospective tenure audit deferred")
        if guild.id == NOVUS_GUILD_ID and group_id == 25802:
            try:
                from cp_rejoin_evidence import capture
                # Ownership evidence is separate; a capture failure must not
                # roll back or interfere with confirmed legacy tenure history.
                summary=capture(cursor, guild, group_data)
                cursor.connection.commit()
                if summary["captured"] or summary["held"]:
                    logger.info("CP rejoin evidence captured=%d held=%d",summary["captured"],summary["held"])
            except Exception:
                cursor.connection.rollback()
                logger.exception("CP rejoin evidence withheld; will retry")

    async def reconcile_pending_rejoin_roles(self, cursor, guild, group_data):
        """Retry only verified post-policy reset owners after a fresh WOM read."""
        group_id=group_data.get("id")
        if guild.id!=NOVUS_GUILD_ID or group_id!=25802 or not has_verifiable_wom_roster(group_data,group_id):
            return
        active_ids={row["player"]["id"] for row in group_data["memberships"]}
        pending=cursor.execute("""SELECT g.player_id,g.reset_at FROM tenure_gap_resets g
            WHERE g.guild_id=? AND g.group_id=? AND g.departure_at>=?
            AND NOT EXISTS (SELECT 1 FROM tenure_reset_role_receipts r
                WHERE r.guild_id=g.guild_id AND r.group_id=g.group_id
                AND r.player_id=g.player_id AND r.reset_at=g.reset_at)
            UNION SELECT e.player_id,e.reset_at FROM tenure_staff_exceptions e
            WHERE e.guild_id=? AND e.group_id=? AND e.request_key LIKE 'verified-retrospective-rejoin:%'
            AND NOT EXISTS (SELECT 1 FROM tenure_reset_role_receipts r
                WHERE r.guild_id=e.guild_id AND r.group_id=e.group_id
                AND r.player_id=e.player_id AND r.reset_at=e.reset_at)
            ORDER BY reset_at,player_id""",(guild.id,group_id,REJOIN_POLICY_EFFECTIVE.isoformat(),
                                             guild.id,group_id)).fetchall()
        for player_id,reset_at in pending:
            if get_tenure_reset(cursor, guild.id, group_id, player_id) != parse_timestamp(reset_at):
                continue
            if player_id not in active_ids:
                continue
            owners=cursor.execute("""SELECT discord_id FROM links WHERE guild_id=? AND wom_id=?
                UNION SELECT discord_id FROM alt_links WHERE guild_id=? AND wom_id=?""",
                (guild.id,player_id,guild.id,player_id)).fetchall()
            if len(owners)!=1:
                continue
            did=owners[0][0]
            primary=cursor.execute("SELECT wom_id FROM links WHERE guild_id=? AND discord_id=?",(guild.id,did)).fetchall()
            if len(primary)!=1 or primary[0][0] not in active_ids:
                continue
            cursor.connection.commit()
            try:
                member=await guild.fetch_member(did)
                if not has_novus_member_role(member) or has_non_clan_role(member):
                    continue
                result=await self.sync_one_member(guild,member,group_data,cursor,tenure_only=True)
                expected=result.get("expected_tenure_role")
                if result.get("status")!="success" or expected is None or result.get("missing_alts"):
                    continue
                verified=await guild.fetch_member(did)
                held={role.id for role in verified.roles if role.id in TENURE_IDS}
                if held!={expected.id} or result.get("tenure_status") in ("retained_rank","not_mapped"):
                    continue
                cursor.execute("""INSERT OR IGNORE INTO tenure_reset_role_receipts VALUES (?,?,?,?)""",
                    (guild.id,group_id,player_id,reset_at))
                cursor.connection.commit()
                logger.info("Verified rejoin tenure role reconciled player=%s reset=%s",player_id,reset_at)
            except Exception:
                logger.exception("Rejoin tenure role reconciliation pending player=%s",player_id)
                cursor.connection.rollback()

    def reconcile_silky_rejoin(self, cursor, guild, group_id, memberships):
        """Apply Council-confirmed long absence using Silky's verified stable IDs."""
        key = "silky_rejoin_verified_20261130_v1"
        if self._one_time_delivery_sent(cursor, key):
            return
        did, wid = 793910695816593469, 2549259
        link = cursor.execute("SELECT wom_id FROM links WHERE guild_id=? AND discord_id=?", (guild.id,did)).fetchone()
        if not link or link[0]!=wid:
            logger.warning("Silky confirmed reset pending: stable primary link unavailable")
            return
        target=next((m for m in memberships if isinstance(m,dict) and isinstance(m.get("player"),dict) and m["player"].get("id")==wid),None)
        joined=get_membership_joined_at(target) if target else None
        confirmed=datetime.datetime(2026,11,20,tzinfo=datetime.timezone.utc)
        if joined is None or joined!=confirmed:
            logger.warning("Silky confirmed reset pending: WOM join date differs from verified date: %s",joined)
            return
        cursor.execute("""INSERT OR IGNORE INTO tenure_staff_exceptions
            (guild_id,group_id,request_key,player_id,reset_at) VALUES (?,?,?,?,?)""",
            (guild.id,group_id,f"confirmed-long-absence-20261130:{wid}",wid,confirmed.isoformat()))
        if get_tenure_reset(cursor,guild.id,group_id,wid)!=confirmed:
            logger.warning("Silky reset not confirmed wom_id=%s",wid)
            return
        cursor.execute("INSERT OR REPLACE INTO bot_stats (key,value) VALUES (?,?)",(key,str(wid)))
        cursor.connection.commit()
        logger.info("Silky verified rejoin tenure reset wom_id=%s actual_join=%s",wid,confirmed.isoformat())


    # ========================================================
    # ALT ACCOUNT VERIFICATION
    # ========================================================

    def sync_alt_links_in_database(
        self,
        cursor,
        guild_id: int,
        discord_id: int,
        wom_by_id: dict,
        wom_by_username: dict
    ):
        """
        Resolve and refresh linked alt identities.

        Alts outside Novus remain linked. Only current in-clan alts count,
        and a confirmed departure starts a new tenure stint on rejoin.
        """

        cursor.execute(
            """
            SELECT rsn, wom_id
            FROM alt_links
            WHERE guild_id = ?
            AND discord_id = ?
            ORDER BY rowid
            """,
            (
                guild_id,
                discord_id
            )
        )

        alts = cursor.fetchall()
        verified = []
        missing = []

        for alt_rsn, alt_wom_id in alts:
            membership = None

            if alt_wom_id:
                membership = wom_by_id.get(
                    alt_wom_id
                )

            if membership is None and alt_wom_id is None and alt_rsn:
                membership = wom_by_username.get(
                    alt_rsn.lower()
                )

            if membership is None:
                missing.append(
                    alt_rsn
                )
                continue

            player = membership.get(
                "player",
                {}
            )
            wom_reported_alt_rsn = resolve_rsn_spelling(cursor, guild_id, discord_id, player, alt_rsn)

            # WOM is authoritative for display casing, even when the RSN
            # only differs from the stored link by capitalization.
            current_alt_rsn = wom_reported_alt_rsn or alt_rsn

            current_alt_id = player.get(
                "id",
                alt_wom_id
            )

            if (
                current_alt_id != alt_wom_id
                or (
                    current_alt_rsn
                    and alt_rsn
                    and current_alt_rsn != alt_rsn
                )
            ):
                cursor.execute(
                    """
                    UPDATE alt_links
                    SET rsn = ?, wom_id = ?
                    WHERE guild_id = ?
                    AND discord_id = ?
                    AND rsn = ?
                    """,
                    (
                        current_alt_rsn,
                        current_alt_id,
                        guild_id,
                        discord_id,
                        alt_rsn
                    )
                )

            verified.append(
                current_alt_rsn
            )

        return verified, missing

    def get_linked_account_tenures(
        self,
        cursor,
        guild_id: int,
        group_id: int,
        discord_id: int,
        memberships: list
    ):
        """Return independent tenure snapshots for every linked in-clan RSN."""

        wom_by_id = {
            membership["player"]["id"]: membership
            for membership in memberships
            if isinstance(membership, dict)
            and isinstance(membership.get("player"), dict)
            and membership["player"].get("id") is not None
        }

        wom_by_username = {
            membership["player"]["username"].lower(): membership
            for membership in memberships
            if isinstance(membership, dict)
            and isinstance(membership.get("player"), dict)
            and membership["player"].get("username")
        }

        cursor.execute(
            """
            SELECT rsn, wom_id
            FROM links
            WHERE guild_id = ?
            AND discord_id = ?
            """,
            (
                guild_id,
                discord_id
            )
        )
        primary = cursor.fetchone()

        cursor.execute(
            """
            SELECT rsn, wom_id
            FROM alt_links
            WHERE guild_id = ?
            AND discord_id = ?
            ORDER BY rowid
            """,
            (
                guild_id,
                discord_id
            )
        )
        alts = cursor.fetchall()

        account_rows = []

        if primary:
            account_rows.append(
                (
                    "primary",
                    primary[0],
                    primary[1]
                )
            )

        account_rows.extend(
            (
                "alt",
                alt_rsn,
                alt_wom_id
            )
            for alt_rsn, alt_wom_id in alts
        )

        snapshots = []
        seen_player_ids = set()

        for account_type, stored_rsn, stored_wom_id in account_rows:
            membership = None

            if stored_wom_id is not None:
                membership = wom_by_id.get(
                    stored_wom_id
                )

            if membership is None and stored_wom_id is None and stored_rsn:
                membership = wom_by_username.get(
                    stored_rsn.lower()
                )

            if membership is None:
                continue

            player = membership.get(
                "player",
                {}
            )
            player_id = player.get(
                "id"
            )

            if player_id in seen_player_ids:
                continue

            if player_id is not None:
                seen_player_ids.add(
                    player_id
                )

            wom_reported_rsn = resolve_rsn_spelling(cursor, guild_id, discord_id, player, stored_rsn, read_only=True)

            current_rsn = wom_reported_rsn or stored_rsn

            raw_role = membership.get("role")
            wom_role = raw_role.strip().casefold() if isinstance(raw_role, str) else ""
            joined_at = get_membership_joined_at(
                membership
            )

            reset_at = get_tenure_reset(cursor, guild_id, group_id, player_id)
            effective_joined_at, prior_service = cumulative_effective_join(
                cursor, guild_id, group_id, player_id, joined_at,
            )
            tenure_review = tenure_grace_review_required(cursor, guild_id, group_id, player_id, joined_at)
            if (guild_id == NOVUS_GUILD_ID and group_id == 25802 and joined_at is not None
                    and getattr(self, "_historical_grace_holds", {}).get(player_id) == joined_at):
                tenure_review = True
            if tenure_review:
                effective_joined_at = None
            if reset_at and (joined_at is None or joined_at < reset_at):
                joined_at = reset_at

            expected_rank = None
            eligible_at = None
            next_rank = None
            next_eligible_at = None

            if effective_joined_at and wom_role not in NOVUS_TRIAL_WOM_RANKS:
                expected_rank = expected_tenure_rank(effective_joined_at)
                eligible_at = tenure_eligible_at(effective_joined_at, expected_rank)
                next_rank = next_tenure_rank(expected_rank)
                if next_rank:
                    next_eligible_at = tenure_eligible_at(effective_joined_at, next_rank)

            snapshots.append(
                {
                    "account_type": account_type,
                    "rsn": current_rsn,
                    "player_id": player_id,
                    "wom_role": wom_role,
                    "joined_at": joined_at,
                    "effective_joined_at": effective_joined_at,
                    "tenure_review": tenure_review,
                    "prior_service": prior_service,
                    "reset_at": reset_at,
                    "expected_rank": expected_rank,
                    "eligible_at": eligible_at,
                    "next_rank": next_rank,
                    "next_eligible_at": next_eligible_at,
                    "membership": membership,
                }
            )

        return snapshots

    def get_highest_discord_tenure_basis(
        self,
        account_tenures: list
    ):
        """Choose the highest independently earned linked-account tenure rank."""
        if any(account.get("tenure_review") for account in account_tenures):
            return None

        eligible = [
            account
            for account in account_tenures
            if account.get(
                "expected_rank"
            ) in TENURE_RANK_ORDER
        ]

        if not eligible:
            return None

        return max(
            eligible,
            key=lambda account: TENURE_RANK_ORDER[
                account["expected_rank"]
            ]
        )

    def get_promotion_audit_entries(
        self,
        cursor,
        guild: discord.Guild,
        group_data: dict,
        upcoming_days: int = 14
    ):
        """
        Audit in-game promotions for primary and alt RSNs separately.

        Each account is compared only with its own WOM rank and its own
        cumulative tenure. An already-awarded Discord CA rank takes priority
        on the primary account; linked alts retain independent tenure checks.
        """

        memberships = group_data.get(
            "memberships",
            []
        )
        group_id = group_data.get(
            "id"
        )

        cursor.execute(
            """
            SELECT DISTINCT discord_id
            FROM links
            WHERE guild_id = ?
            """,
            (guild.id,)
        )

        discord_ids = [
            row[0]
            for row in cursor.fetchall()
        ]

        today = datetime.datetime.now(
            ZoneInfo("America/New_York")
        ).date()

        due_today = []
        overdue = []
        upcoming = []
        missing_join_dates = []
        active_accounts = 0

        for discord_id in discord_ids:
            member = guild.get_member(
                discord_id
            )

            if (
                member is None
                or has_non_clan_role(member)
                or not has_novus_member_role(member)
            ):
                continue

            accounts = self.get_linked_account_tenures(
                cursor,
                guild.id,
                group_id,
                discord_id,
                memberships
            )

            active_accounts += len(
                accounts
            )

            ca_entry = None
            if guild.id == NOVUS_GUILD_ID and group_id == 25802:
                from cogs.runeprofile_cog import ingame_ca_promotion
                ca_entry = ingame_ca_promotion(cursor, member, accounts, today)
                if ca_entry:
                    (overdue if ca_entry["overdue_days"] else due_today).append(ca_entry)

            for account in accounts:
                if ca_entry and account.get("player_id") == ca_entry["player_id"]:
                    continue
                wom_role = account.get(
                    "wom_role"
                )
                joined_at = account.get(
                    "joined_at"
                )
                expected_rank = account.get(
                    "expected_rank"
                )

                if wom_role in NOVUS_TRIAL_WOM_RANKS:
                    continue

                if joined_at is None:
                    missing_join_dates.append(
                        {
                            "member": member,
                            **account,
                        }
                    )
                    continue

                # Staff/special WOM ranks still contribute to Discord tenure,
                # but they are not waiting for a normal in-game tenure rank.
                if (
                    wom_role not in TENURE_RANK_ORDER
                    or expected_rank not in TENURE_RANK_ORDER
                ):
                    continue

                current_level = TENURE_RANK_ORDER[
                    wom_role
                ]
                expected_level = TENURE_RANK_ORDER[
                    expected_rank
                ]

                if current_level < expected_level:
                    eligible_at = tenure_eligible_at(
                        account["effective_joined_at"],
                        expected_rank
                    )
                    eligible_date = eligible_at.date()

                    entry = {
                        "member": member,
                        **account,
                        "current_rank": wom_role,
                        "target_rank": expected_rank,
                        "eligible_at": eligible_at,
                        "overdue_days": max(
                            (
                                today
                                - eligible_date
                            ).days,
                            0
                        ),
                    }

                    if eligible_date == today:
                        due_today.append(
                            entry
                        )
                    elif eligible_date < today:
                        overdue.append(
                            entry
                        )

                    continue

                next_rank = next_tenure_rank(
                    wom_role
                )

                if not next_rank:
                    continue

                next_eligible_at = tenure_eligible_at(
                    account["effective_joined_at"],
                    next_rank
                )

                days_until = (
                    next_eligible_at.date()
                    - today
                ).days

                if (
                    days_until >= 1
                    and days_until <= upcoming_days
                ):
                    upcoming.append(
                        {
                            "member": member,
                            **account,
                            "current_rank": wom_role,
                            "target_rank": next_rank,
                            "eligible_at": next_eligible_at,
                            "days_until": days_until,
                        }
                    )

        due_today.sort(
            key=lambda entry: entry["rsn"].lower()
        )
        overdue.sort(
            key=lambda entry: entry["overdue_days"],
            reverse=True
        )
        upcoming.sort(
            key=lambda entry: entry["days_until"]
        )

        return {
            "due_today": due_today,
            "overdue": overdue,
            "upcoming": upcoming,
            "missing_join_dates": missing_join_dates,
            "active_accounts": active_accounts,
        }

    def get_link_audit_entries(
        self,
        cursor,
        guild: discord.Guild,
        group_data: dict
    ):
        """Return actionable Discord/WOM linking exceptions for staff."""

        memberships = group_data.get(
            "memberships",
            []
        )

        cursor.execute(
            """
            SELECT discord_id, rsn, wom_id
            FROM links
            WHERE guild_id = ?
            """,
            (guild.id,)
        )
        primary_links = clan_sync_link_rows(guild, cursor.fetchall())

        cursor.execute(
            """
            SELECT discord_id, rsn, wom_id
            FROM alt_links
            WHERE guild_id = ?
            """,
            (guild.id,)
        )
        alt_links = clan_sync_link_rows(guild, cursor.fetchall())

        wom_by_id = {
            membership["player"]["id"]: membership
            for membership in memberships
            if isinstance(membership, dict)
            and isinstance(
                membership.get("player"),
                dict
            )
            and membership["player"].get("id") is not None
        }

        wom_by_name = {
            membership["player"]["username"].casefold(): membership
            for membership in memberships
            if isinstance(membership, dict)
            and isinstance(
                membership.get("player"),
                dict
            )
            and membership["player"].get("username")
        }

        linked_wom_ids = set()
        linked_rsn_keys = set()

        for (
            discord_id,
            stored_rsn,
            stored_wom_id
        ) in (
            primary_links
            + alt_links
        ):
            membership = None

            if stored_wom_id is not None:
                membership = wom_by_id.get(
                    stored_wom_id
                )

            if (
                membership is None
                and stored_rsn
            ):
                membership = wom_by_name.get(
                    stored_rsn.casefold()
                )

            if membership is None:
                continue

            player = membership.get(
                "player",
                {}
            )
            player_id = player.get(
                "id"
            )
            rsn = player.get(
                "username"
            )

            if player_id is not None:
                linked_wom_ids.add(
                    player_id
                )

            if rsn:
                linked_rsn_keys.add(
                    rsn.casefold()
                )

        linked_members_without_active_rsn = []

        for (
            discord_id,
            stored_rsn,
            stored_wom_id
        ) in primary_links:
            member = guild.get_member(
                discord_id
            )

            if (
                member is None
                or has_non_clan_role(
                    member
                )
                or not has_novus_member_role(
                    member
                )
            ):
                continue

            accounts = self.get_linked_account_tenures(
                cursor,
                guild.id,
                group_data.get("id"),
                discord_id,
                memberships
            )

            if not accounts:
                linked_members_without_active_rsn.append(
                    f"- {member.mention}: "
                    "no linked RSN is currently active in Novus"
                )

        unlinked_full_wom_accounts = []

        for membership in memberships:
            wom_role = (
                membership.get(
                    "role",
                    ""
                ).lower()
            )

            if wom_role in NOVUS_TRIAL_WOM_RANKS:
                continue

            player = membership.get(
                "player",
                {}
            )
            player_id = player.get(
                "id"
            )
            rsn = player.get(
                "username"
            )

            if (
                player_id in linked_wom_ids
                or (
                    rsn
                    and rsn.casefold()
                        in linked_rsn_keys
                )
            ):
                continue

            if rsn:
                unlinked_full_wom_accounts.append(
                    f"- `{rsn}` "
                    f"({wom_role or 'unknown rank'})"
                )

        unlinked_full_wom_accounts.sort(
            key=str.casefold
        )

        return {
            "unlinked_full_wom_accounts": (
                unlinked_full_wom_accounts
            ),
            "linked_members_without_active_rsn": (
                linked_members_without_active_rsn
            ),
        }

    # ========================================================
    # ROLE SYNC ENGINE
    # ========================================================

    async def remove_inactive_member_roles(
        self,
        cursor,
        guild: discord.Guild,
        member: discord.Member
    ):
        """Remove only mapped tenure roles; never touch the Member role.

        Saved links and audit history are preserved. Confirmed departures
        prevent old service from counting on rejoin.
        """
        if not legacy_tenure_writes(guild.id):
            return {"status": "inactive_cp_owned", "roles_removed": []}

        cursor.execute(
            """
            SELECT wom_role, discord_role_id
            FROM role_mappings
            WHERE guild_id = ?
            """,
            (guild.id,)
        )

        mapped_tenure_role_ids = {
            discord_role_id
            for wom_role, discord_role_id
            in cursor.fetchall()
            if wom_role
            and wom_role.casefold()
                in NOVUS_TENURE_ROLES
        }

        roles_to_remove = []

        for role in member.roles:
            role_name = (
                getattr(
                    role,
                    "name",
                    ""
                )
                .strip()
                .casefold()
            )

            if (
                (
                    role.id in TENURE_IDS if guild.id==NOVUS_GUILD_ID else role_name in NOVUS_TENURE_ROLES
                )
                and role_name not in PROTECTED_NON_TENURE_ROLE_NAMES
                and role.id not in PROTECTED_NON_TENURE_ROLE_IDS
            ):
                if (
                    not getattr(
                        role,
                        "managed",
                        False
                    )
                    and not role.is_default()
                ):
                    roles_to_remove.append(
                        role
                    )

        if not roles_to_remove:
            return {
                "status": "inactive_member_cleaned",
                "roles_removed": [],
            }

        cursor.connection.commit()
        try:
            await member.remove_roles(
                *roles_to_remove,
                reason=(
                    "No linked RSN is currently active "
                    "in the Novus WOM roster"
                )
            )
        except discord.Forbidden:
            return {
                "status": "inactive_cleanup_forbidden",
                "roles_removed": [],
            }
        except Exception:
            logger.exception(
                "Failed inactive-member role cleanup for %s (%s)",
                member,
                member.id
            )
            return {
                "status": "inactive_cleanup_error",
                "roles_removed": [],
            }

        return {
            "status": "inactive_member_cleaned",
            "roles_removed": [
                role.name
                for role in roles_to_remove
            ],
        }

    async def sync_one_member(
        self,
        guild: discord.Guild,
        member: discord.Member,
        group_data: dict,
        cursor,
        *,
        tenure_only: bool = False,
    ):
        """
        Sync one linked Discord member.

        Primary and alt accounts accrue tenure separately. Discord uses the
        highest eligible linked account. A verified reset can lower the
        mapped tenure role, but a roster gap cannot.
        """

        if has_non_clan_role(
            member
        ):
            clear_staff_role_removal_candidates(cursor, guild.id, member.id)
            return {
                "status": "non_clan_ignored"
            }

        if not has_novus_member_role(
            member
        ):
            clear_staff_role_removal_candidates(cursor, guild.id, member.id)
            return {
                "status": "not_current_member"
            }

        if not has_verifiable_wom_roster(group_data):
            clear_staff_role_removal_candidates(cursor, guild.id, member.id)
            return {
                "status": "membership_unverified"
            }

        cursor.execute(
            """
            SELECT rsn, wom_id, dm_notifications_on
            FROM links
            WHERE guild_id = ?
            AND discord_id = ?
            """,
            (
                guild.id,
                member.id
            )
        )

        link = cursor.fetchone()

        if not link:
            clear_staff_role_removal_candidates(cursor, guild.id, member.id)
            return {
                "status": "not_linked"
            }

        rsn, wom_id, user_dm_on = link

        memberships = group_data.get(
            "memberships",
            []
        )

        wom_by_id = {
            membership["player"]["id"]: membership
            for membership in memberships
            if isinstance(membership, dict)
            and isinstance(
                membership.get("player"),
                dict
            )
            and membership["player"].get("id") is not None
        }

        wom_by_username = {
            membership["player"]["username"].lower(): membership
            for membership in memberships
            if isinstance(membership, dict)
            and isinstance(
                membership.get("player"),
                dict
            )
            and membership["player"].get("username")
        }

        # ----------------------------------------------------
        # PRIMARY ACCOUNT
        # ----------------------------------------------------

        membership = None

        if wom_id:
            membership = wom_by_id.get(
                wom_id
            )

        if (
            membership is None
            and wom_id is None
            and rsn
        ):
            membership = wom_by_username.get(
                rsn.lower()
            )

        current_rsn = rsn
        current_wom_id = wom_id
        current_wom_role = ""
        primary_rsn_changed = False
        previous_primary_rsn = rsn
        nickname_updated_from_wom = False
        nickname_update_failed = False

        if membership is not None:
            player = membership.get(
                "player",
                {}
            )

            wom_reported_rsn = resolve_rsn_spelling(cursor, guild.id, member.id, player, rsn)

            # Display the exact current WOM capitalization while keeping
            # player-ID matching independent of letter case.
            current_rsn = wom_reported_rsn or rsn

            current_wom_id = player.get(
                "id"
            )

            raw_role = membership.get("role")
            current_wom_role = raw_role.strip().casefold() if isinstance(raw_role, str) else ""

            primary_rsn_changed = bool(
                current_rsn
                and rsn
                and current_rsn.casefold()
                    != rsn.casefold()
            )

            if (
                current_wom_id != wom_id
                or current_rsn != rsn
            ):
                cursor.execute(
                    """
                    UPDATE links
                    SET rsn = ?, wom_id = ?
                    WHERE guild_id = ?
                    AND discord_id = ?
                    """,
                    (
                        current_rsn,
                        current_wom_id,
                        guild.id,
                        member.id
                    )
                )

        # ----------------------------------------------------
        # ALT ACCOUNTS
        # ----------------------------------------------------

        (
            verified_alts,
            missing_alts
        ) = self.sync_alt_links_in_database(
            cursor,
            guild.id,
            member.id,
            wom_by_id,
            wom_by_username
        )

        # Only a positively verified primary WOM membership authorizes
        # rewriting the nickname. WOM sometimes temporarily loses accounts
        # after a rename; a missing roster record must never strip a valid
        # primary or newly renamed linked alt.
        nickname_alts = []
        primary_wom_verified = membership is not None
        if not tenure_only and primary_wom_verified and current_rsn:
            nickname_alts = nickname_alts_with_wom_safety(
                cursor,
                guild.id,
                member.id,
                member.nick,
                verified_alts,
                in_clan_names={
                    key.casefold(): entry["player"]["username"]
                    for key, entry in wom_by_username.items()
                },
            )
            desired_nickname = build_wom_server_nickname(
                current_rsn,
                nickname_alts,
                member.nick,
            )
            # Apply verified linked primary + alt names immediately, including
            # additions and exact WOM capitalization. Only a currently
            # displayed linked alt missing from WOM needs the 24-hour guard.
            removal_needs_confirmation = nickname_removal_needs_confirmation(
                member.nick,
                desired_nickname,
                missing_alts,
            )
            if member.nick == desired_nickname:
                clear_nickname_resync_notice(cursor, guild.id, member.id)
                nickname_change_confirmed(
                    cursor, guild.id, member.id, desired_nickname,
                    desired_nickname,
                )
            elif (member.id == guild.owner_id
                  or (guild.me is not None and guild.me.top_role <= member.top_role)):
                # Discord protects owners and equal/higher roles, including Council.
                # Leave the nickname alone without attempting an impossible edit or DM.
                clear_nickname_resync_notice(cursor, guild.id, member.id)
                logger.debug("WOM nickname sync skipped for hierarchy-protected member %s", member.id)
            elif (
                not removal_needs_confirmation
                or nickname_change_confirmed(
                    cursor,
                    guild.id,
                    member.id,
                    member.nick,
                    desired_nickname,
                )
            ):
                cursor.connection.commit()
                try:
                    await member.edit(
                        nick=desired_nickname,
                        reason=(
                            "Novus WOM verified linked primary/alt nickname sync"
                            if not removal_needs_confirmation
                            else "Novus WOM missing-alt removal confirmed for 24 hours"
                        ),
                    )
                    nickname_updated_from_wom = True
                    clear_nickname_resync_notice(cursor, guild.id, member.id)
                    logger.info(
                        "Novus linked WOM nickname updated guild=%s discord=%s nick=%r",
                        guild.id, member.id, desired_nickname,
                    )
                    nickname_change_confirmed(
                        cursor, guild.id, member.id, desired_nickname,
                        desired_nickname,
                    )
                except discord.Forbidden:
                    nickname_update_failed = True
                    logger.warning(
                        "Could not update WOM nickname for %s (%s): "
                        "missing Manage Nicknames permission or role hierarchy.",
                        member, member.id,
                    )
                except Exception:
                    nickname_update_failed = True
                    logger.exception(
                        "Could not update WOM nickname for %s (%s)",
                        member, member.id,
                    )
            if (
                nickname_update_failed
                and not removal_needs_confirmation
                and not missing_alts
                and nickname_rsn_key(member.nick) != nickname_rsn_key(desired_nickname)
                and wom_id is not None
                and current_wom_id == wom_id
            ):
                cursor.connection.commit()
                try:
                    await notify_unresolved_nickname(cursor, guild, member, desired_nickname)
                except Exception:
                    logger.exception("Could not process RSN reminder for %s", member.id)
        elif not tenure_only:
            # A missing primary WOM record makes every proposed rename
            # untrustworthy. Discard pending changes and start fresh when
            # the primary can be verified again.
            nickname_change_confirmed(
                cursor, guild.id, member.id, member.nick, member.nick,
            )

        account_tenures = (
            self.get_linked_account_tenures(
                cursor,
                guild.id,
                group_data.get("id"),
                member.id,
                memberships
            )
        )

        if not account_tenures:
            # A WOM roster miss is NOT proof of clan departure. A renamed
            # account, stale WOM snapshot or outdated saved ID/RSN can all
            # look absent. Never revoke Discord membership or earned tenure
            # from an unverified negative lookup.
            clear_staff_role_removal_candidates(cursor, guild.id, member.id)
            return {
                "status": "membership_unverified",
                "rsn": current_rsn,
                "wom_role": current_wom_role,
                "verified_alts": verified_alts,
                "missing_alts": missing_alts,
            }

        # ----------------------------------------------------
        # DISCORD ROLE CONFIG
        # ----------------------------------------------------

        cursor.execute(
            """
            SELECT wom_role, discord_role_id
            FROM role_mappings
            WHERE guild_id = ?
            """,
            (guild.id,)
        )

        configured_map = {
            wom_role.lower(): guild.get_role(
                discord_role_id
            )
            for wom_role, discord_role_id
            in cursor.fetchall()
            if guild.get_role(
                discord_role_id
            )
        }

        tenure_role_by_id = {
            role.id: wom_role
            for wom_role, role
            in configured_map.items()
            if is_mapped_tenure_role(guild,wom_role,role)
        }

        staff_roles = {
            guild.get_role(
                role_id
            )
            for role_id
            in NOVUS_STAFF_WOM_ROLES.values()
            if guild.get_role(
                role_id
            )
        }

        member_roles = set(
            member.roles
        )

        tenure_roles_to_add = []
        tenure_roles_to_remove = []
        staff_roles_to_add = []
        staff_roles_to_remove = []

        # ----------------------------------------------------
        # STAFF ROLE SYNC - PRIMARY ACCOUNT ONLY
        # ----------------------------------------------------

        # Grant a staff role only when WOM confirms the linked primary.
        # Council is never automatically removed. Moderator/Trial Moderator
        # removals require two matching, positively verified WOM observations
        # at least 24 hours apart. Unverifiable checks restart the grace period.
        staff_target_role = None

        if (
            not tenure_only
            and membership is not None
            and current_wom_role in NOVUS_STAFF_WOM_ROLES
        ):
            staff_role_id = NOVUS_STAFF_WOM_ROLES[current_wom_role]
            staff_target_role = guild.get_role(staff_role_id)

            if staff_target_role is None:
                clear_staff_role_removal_candidates(cursor, guild.id, member.id)
                return {
                    "status": "staff_role_missing",
                    "rsn": current_rsn,
                    "wom_role": current_wom_role,
                    "role_id": staff_role_id,
                    "verified_alts": verified_alts,
                    "missing_alts": missing_alts,
                }

            if staff_target_role not in member_roles:
                staff_roles_to_add.append(staff_target_role)

        verified_linked_wom_roles = {
            (account.get("wom_role") or "").strip().casefold()
            for account in account_tenures
        }
        for protected_wom_role in (() if tenure_only else ("explorer", "gamer")):
            protected_role_id = NOVUS_STAFF_WOM_ROLES[protected_wom_role]
            protected_discord_role = guild.get_role(protected_role_id)
            if protected_discord_role is None:
                staff_role_removal_confirmed(
                    cursor, guild.id, member.id, protected_role_id, None
                )
                continue

            verified_absence = (
                membership is not None
                and bool(current_wom_role.strip())
                and not missing_alts
                and "" not in verified_linked_wom_roles
                and protected_wom_role not in verified_linked_wom_roles
            )
            if (
                protected_discord_role not in member_roles
                or not verified_absence
            ):
                staff_role_removal_confirmed(
                    cursor, guild.id, member.id, protected_role_id, None
                )
                continue

            if staff_role_removal_confirmed(
                cursor, guild.id, member.id, protected_role_id,
                current_wom_role,
            ):
                staff_roles_to_remove.append(protected_discord_role)

        # All specialty/status roles coexist with the tenure role.
        # The Member role is never included in this role-change list.

        # ----------------------------------------------------
        # TENURE SYNC - HIGHEST LINKED ACCOUNT, VERIFIED RESETS ONLY
        # ----------------------------------------------------

        basis = (
            self.get_highest_discord_tenure_basis(
                account_tenures
            )
        )

        expected_rank = (
            basis.get(
                "expected_rank"
            )
            if basis
            else None
        )

        expected_role = (
            configured_map.get(expected_rank)
            if expected_rank
            and configured_map.get(expected_rank) is not None
            and configured_map[expected_rank].id in tenure_role_by_id
            else None
        )

        current_discord_tenure_rank = None
        tenure_status = "no_tenure_account"

        discord_tenure_ranks = [
            tenure_role_by_id[
                role.id
            ]
            for role in member.roles
            if role.id in tenure_role_by_id
        ]

        if discord_tenure_ranks:
            current_discord_tenure_rank = max(
                discord_tenure_ranks,
                key=lambda rank:
                    TENURE_RANK_ORDER[
                        rank
                    ]
            )

        if expected_rank is not None:
            if expected_role is None:
                tenure_status = "not_mapped"
            else:
                expected_level = (
                    TENURE_RANK_ORDER[
                        expected_rank
                    ]
                )

                current_level = (
                    TENURE_RANK_ORDER[
                        current_discord_tenure_rank
                    ]
                    if current_discord_tenure_rank
                    else -1
                )

                if current_level < expected_level:
                    if expected_role not in member_roles:
                        tenure_roles_to_add.append(
                            expected_role
                        )

                    for role in member.roles:
                        mapped_rank = (
                            tenure_role_by_id.get(
                                role.id
                            )
                        )

                        if (
                            mapped_rank is not None
                            and TENURE_RANK_ORDER[
                                mapped_rank
                            ] < expected_level
                        ):
                            tenure_roles_to_remove.append(
                                role
                            )

                    tenure_status = "promoted"

                elif (
                    current_level > expected_level
                    and membership is not None
                    and not missing_alts
                    and any(account.get("reset_at") for account in account_tenures)
                    and all(
                        account.get("expected_rank")
                        or account.get("wom_role") in NOVUS_TRIAL_WOM_RANKS
                        for account in account_tenures
                    )
                ):
                    if expected_role not in member_roles:
                        tenure_roles_to_add.append(expected_role)
                    tenure_roles_to_remove.extend(
                        role for role in member.roles
                        if role.id in tenure_role_by_id and role.id != expected_role.id
                    )
                    tenure_status = "reset_rank"
                else:
                    # Retain the higher role when a reset was not verified.
                    retained_level = max(
                        current_level,
                        expected_level
                    )

                    for role in member.roles:
                        mapped_rank = (
                            tenure_role_by_id.get(
                                role.id
                            )
                        )

                        if (
                            mapped_rank is not None
                            and TENURE_RANK_ORDER[
                                mapped_rank
                            ] < retained_level
                        ):
                            tenure_roles_to_remove.append(
                                role
                            )

                    if tenure_roles_to_remove:
                        tenure_status = (
                            "duplicate_cleanup"
                        )
                    elif current_level > expected_level:
                        tenure_status = (
                            "retained_rank"
                        )
                    else:
                        tenure_status = (
                            "current"
                        )

        # ----------------------------------------------------
        # PER-ACCOUNT IN-GAME TENURE MISMATCHES
        # ----------------------------------------------------

        wom_tenure_mismatches = []

        for account in account_tenures:
            wom_role = account.get(
                "wom_role"
            )
            account_expected = account.get(
                "expected_rank"
            )

            if (
                wom_role in TENURE_RANK_ORDER
                and account_expected
                    in TENURE_RANK_ORDER
                and TENURE_RANK_ORDER[
                    wom_role
                ] < TENURE_RANK_ORDER[
                    account_expected
                ]
            ):
                wom_tenure_mismatches.append(
                    account
                )

        wom_tenure_mismatch = bool(
            wom_tenure_mismatches
        )

        wom_tenure_direction = (
            "behind"
            if wom_tenure_mismatch
            else None
        )

        # The CP system is the sole tenure-role writer after the explicit handoff.
        # This does not disable staff sync, nickname sync, or tenure history.
        if not legacy_tenure_writes(guild.id):
            tenure_roles_to_add.clear()
            tenure_roles_to_remove.clear()
            tenure_status = "cp_owned"
            expected_rank = None
            expected_role = None
            wom_tenure_mismatch = False
            wom_tenure_mismatches = []
            wom_tenure_direction = None

        roles_to_add = list(
            dict.fromkeys(
                tenure_roles_to_add
                + staff_roles_to_add
            )
        )

        roles_to_remove = list(
            dict.fromkeys(
                tenure_roles_to_remove
                + staff_roles_to_remove
            )
        )

        # ----------------------------------------------------
        # APPLY DISCORD CHANGES
        # ----------------------------------------------------

        cursor.connection.commit()
        try:
            if roles_to_add:
                await member.add_roles(
                    *roles_to_add,
                    reason=(
                        "Novus role synchronization"
                    )
                )

            if roles_to_remove:
                await member.remove_roles(
                    *roles_to_remove,
                    reason=(
                        "Novus role synchronization (staff removals verified "
                        "against WOM for 24 hours)"
                    )
                )
                for protected_role in staff_roles_to_remove:
                    staff_role_removal_confirmed(
                        cursor, guild.id, member.id, protected_role.id, None
                    )

        except discord.Forbidden:
            return {
                "status": "forbidden",
                "rsn": current_rsn,
                "wom_role": current_wom_role,
                "expected_tenure_rank": expected_rank,
            }

        except Exception as e:
            logger.error(
                f"Role update failed for "
                f"{member} ({member.id}): {e}"
            )

            return {
                "status": "error",
                "rsn": current_rsn,
                "wom_role": current_wom_role,
                "expected_tenure_rank": expected_rank,
            }

        return {
            "status": "success",
            "rsn": current_rsn,
            "wom_role": current_wom_role,
            "joined_at": (
                basis.get("joined_at") if basis
                else get_membership_joined_at(membership) if membership else None
            ),
            "tenure_basis_reset": basis.get("reset_at") if basis else None,
            "effective_joined_at": (
                basis.get(
                    "effective_joined_at"
                )
                if basis
                else None
            ),
            "prior_tenure_days": (
                basis.get(
                    "prior_service",
                    datetime.timedelta(0)
                ).total_seconds() / 86400
                if basis
                else 0
            ),
            "expected_tenure_rank": expected_rank,
            "expected_tenure_role": expected_role,
            "current_discord_tenure_rank": (
                current_discord_tenure_rank
            ),
            "tenure_status": tenure_status,
            "tenure_basis_rsn": (
                basis.get(
                    "rsn"
                )
                if basis
                else None
            ),
            "tenure_basis_type": (
                basis.get(
                    "account_type"
                )
                if basis
                else None
            ),
            "account_tenures": account_tenures,
            "wom_tenure_mismatch": (
                wom_tenure_mismatch
            ),
            "wom_tenure_mismatches": (
                wom_tenure_mismatches
            ),
            "wom_tenure_direction": (
                wom_tenure_direction
            ),
            "staff_target_role": staff_target_role,
            "tenure_roles_added": tenure_roles_to_add,
            "tenure_roles_removed": tenure_roles_to_remove,
            "staff_roles_added": staff_roles_to_add,
            "staff_roles_removed": staff_roles_to_remove,
            "roles_added": roles_to_add,
            "roles_removed": roles_to_remove,
            "verified_alts": verified_alts,
            "missing_alts": missing_alts,
            "nickname_alts": nickname_alts,
            "primary_wom_verified": primary_wom_verified,
            "user_dm_on": user_dm_on,
            "primary_rsn_changed": primary_rsn_changed,
            "previous_primary_rsn": previous_primary_rsn,
            "nickname_updated_from_wom": nickname_updated_from_wom,
            "nickname_update_failed": nickname_update_failed,
        }

    # ========================================================
    # /TENUREHISTORY
    # ========================================================

    @app_commands.command(
        name="tenurehistory",
        description="Inspect WOM join/leave events and credited tenure for a Novus member."
    )
    @app_commands.describe(member="Active Novus member to inspect.")
    async def tenurehistory(
        self,
        interaction: discord.Interaction,
        member: discord.Member
    ):
        if not has_novus_command_permission(interaction.user):
            await notice(interaction, False, 
                "Only Novus staff can inspect historical tenure.",
                ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        guild = interaction.guild
        if guild is None or not has_novus_member_role(member):
            await notice(interaction, True, 
                "Select an active Discord Novus Member.",
                ephemeral=True
            )
            return

        conn = sqlite3.connect("wom_multi.db")
        try:
            c = conn.cursor()
            c.execute(
                "SELECT group_id FROM guild_configs WHERE guild_id = ?",
                (guild.id,)
            )
            row = c.fetchone()
            group_id = row[0] if row else None
            c.execute(
                "SELECT rsn, wom_id FROM links WHERE guild_id = ? AND discord_id = ?",
                (guild.id, member.id)
            )
            link = c.fetchone()
            if not group_id or not link:
                await notice(interaction, True, 
                    "This member must have a linked primary RSN and a configured WOM group.",
                    ephemeral=True
                )
                return

            group_data, api_status = await self.get_wom_group(group_id)
            if not isinstance(group_data, dict):
                await notice(interaction, True, 
                    "WOM group data is unavailable; no tenure records were changed.",
                    ephemeral=True
                )
                return

            memberships = group_data.get("memberships", [])
            if not is_active_novus_member_link(
                member, link[0], link[1], memberships
            ):
                await notice(interaction, True, 
                    "This account is not a current Novus WOM member.",
                    ephemeral=True
                )
                return

            membership = find_primary_wom_membership(
                link[0], link[1], memberships
            )
            player_id = membership["player"]["id"]
            joined_at = get_membership_joined_at(membership)
            membership_created = parse_wom_datetime(
                membership.get("createdAt")
            )

            # Import available historical events before showing the evidence.
            await self.prepare_tenure_history(c, guild, group_data)
            diagnostic = get_tenure_diagnostics(
                c, guild.id, group_id, player_id, joined_at
            )
            conn.commit()
        finally:
            conn.close()

        documented = diagnostic["wom_previous_days"]
        manual = diagnostic["manual_previous_days"]
        credited = diagnostic["credited_previous_days"]
        event_lines = [
            f"- `{kind}` {stamp[:10]}"
            for kind, stamp in diagnostic["events"][-12:]
        ]
        if not event_lines:
            event_lines = ["No WOM group join/leave activity saved for this RSN."]

        join_text = joined_at.date().isoformat() if joined_at else "Unavailable"
        created_text = (
            membership_created.date().isoformat()
            if membership_created else "Unavailable"
        )
        history_status = (
            "Complete for recorded WOM group activity"
            if diagnostic["backfill_complete"]
            else "Historical import still incomplete or unavailable"
        )
        last_checked = diagnostic["history_last_checked"] or "Not successfully imported"

        response = (
            f"**Novus Tenure History: {member.mention}**\n"
            f"RSN: `{membership['player']['username']}`\n"
            f"Current in-game join date: `{join_text}`\n"
            f"Added to WOM group: `{created_text}` "
            "(not necessarily an in-game join date)\n"
            f"Previous WOM service recovered: **{documented:.1f} days**\n"
            f"Manual previous service recorded: **{manual:.1f} days**\n"
            f"Previous service actually credited: **{credited:.1f} days**\n"
            f"Prior WOM joined/left pairs: **{diagnostic['matched_previous_periods']}**\n"
            f"Previously observed closed stints: "
            f"**{diagnostic['closed_observed_stints']}**\n"
            f"WOM activity imported through offset: "
            f"**{diagnostic['history_offset']}**\n"
            f"Import status: **{history_status}**\n"
            f"Last import: `{last_checked[:19]}`\n\n"
            "**Saved WOM group events (last 12)**\n"
            + "\n".join(event_lines)
        )
        if diagnostic["reset_at"]:
            response += (
                f"\n\n**Tenure reset:** `{diagnostic['reset_at'].astimezone(ZoneInfo('America/New_York')).date()}`. "
                "Service before the reset is excluded; later qualifying service is retained."
            )
        elif joined_at and documented == 0 and manual == 0:
            response += (
                "\n\n**Why prior tenure is missing:** No completed "
                "previous Novus membership period has been reconstructed. "
                "An earlier WOM-group creation date alone does not prove "
                "continuous in-game clan membership."
            )
        if len(response) > 1900:
            response = response[:1850] + "\n...additional details omitted."

        await notice(interaction, True, response, ephemeral=True)

    # ========================================================
    # /TENURE
    # ========================================================

    @app_commands.command(
        name="tenure",
        description="Check a Novus member's linked account ranks and tenure."
    )
    @app_commands.describe(
        member="Novus Discord member to inspect."
    )
    async def tenure(
        self,
        interaction: discord.Interaction,
        member: discord.Member
    ):
        if not has_novus_command_permission(
            interaction.user
        ):
            await notice(interaction, False, 
                "You must be a Founder, Council member, Moderator, or Trial Moderator to use this command.",
                ephemeral=True
            )
            return

        await interaction.response.defer(
            ephemeral=True,
            thinking=True
        )

        guild = interaction.guild

        if guild is None:
            await notice(interaction, True, 
                "This command can only be used inside the Novus server.",
                ephemeral=True
            )
            return

        conn = sqlite3.connect(
            "wom_multi.db"
        )

        try:
            c = conn.cursor()
            c.execute(
                """
                SELECT group_id
                FROM guild_configs
                WHERE guild_id = ?
                """,
                (guild.id,)
            )
            row = c.fetchone()

            if not row or not row[0]:
                await notice(interaction, True, 
                    "No Wise Old Man group is configured.",
                    ephemeral=True
                )
                return

            group_data, api_status = await self.get_wom_group(
                row[0]
            )

            if not isinstance(
                group_data,
                dict
            ):
                await notice(interaction, True, 
                    "Could not retrieve the Novus WOM group.",
                    ephemeral=True
                )
                return

            await self.prepare_tenure_history(
                c,
                guild,
                group_data
            )

            accounts = self.get_linked_account_tenures(
                c,
                guild.id,
                group_data.get("id"),
                member.id,
                group_data.get(
                    "memberships",
                    []
                )
            )

            if not accounts:
                await notice(interaction, True, 
                    "No linked account for that member is currently in the Novus WOM clan.",
                    ephemeral=True
                )
                return

            c.execute(
                """
                SELECT wom_role, discord_role_id
                FROM role_mappings
                WHERE guild_id = ?
                """,
                (guild.id,)
            )

            tenure_rank_by_role_id = {
                discord_role_id: wom_role.lower()
                for wom_role, discord_role_id
                in c.fetchall()
                if wom_role.lower()
                    in NOVUS_TENURE_ROLES
            }

            discord_tenure_ranks = [
                tenure_rank_by_role_id[
                    role.id
                ]
                for role in member.roles
                if role.id
                    in tenure_rank_by_role_id
            ]

            current_discord_rank = (
                max(
                    discord_tenure_ranks,
                    key=lambda rank:
                        TENURE_RANK_ORDER[
                            rank
                        ]
                )
                if discord_tenure_ranks
                else None
            )

            basis = (
                self.get_highest_discord_tenure_basis(
                    accounts
                )
            )

            lines = [
                f"Novus Tenure - {member.display_name}"
            ]

            for account in accounts:
                label = (
                    "Primary"
                    if account[
                        "account_type"
                    ] == "primary"
                    else "Alt"
                )

                joined = (
                    str(
                        account[
                            "joined_at"
                        ].date()
                    )
                    if account.get(
                        "joined_at"
                    )
                    else "unknown"
                )

                prior_days = int(
                    account.get(
                        "prior_service",
                        datetime.timedelta(0)
                    ).total_seconds()
                    / 86400
                )

                expected = account.get(
                    "expected_rank"
                )
                wom_role = (
                    account.get(
                        "wom_role"
                    )
                    or "unknown"
                )

                account_lines = [
                    "",
                    f"{label}: {account['rsn']}",
                    (
                        f"WOM rank: {wom_role} | "
                        f"current stint: {joined} | "
                        f"previous service: {prior_days}d"
                    ),
                ]

                if expected:
                    account_lines.append(
                        f"Tenure-qualified rank: {expected}"
                    )

                    next_rank = account.get(
                        "next_rank"
                    )
                    next_date = account.get(
                        "next_eligible_at"
                    )

                    if (
                        next_rank
                        and next_date
                    ):
                        account_lines.append(
                            f"Next milestone: {next_rank} on {next_date.date()}"
                        )

                    if (
                        wom_role
                            in TENURE_RANK_ORDER
                        and TENURE_RANK_ORDER[
                            wom_role
                        ] < TENURE_RANK_ORDER[
                            expected
                        ]
                    ):
                        due_date = account.get(
                            "eligible_at"
                        )
                        due_text = (
                            f"In-game promotion due: "
                            f"{wom_role} -> {expected}"
                        )
                        if due_date:
                            due_text += (
                                f" on {due_date.date()}"
                            )
                        account_lines.append(
                            due_text
                        )

                lines.extend(
                    account_lines
                )

            lines.extend(
                [
                    "",
                    (
                        "Discord tenure: "
                        f"{current_discord_rank or 'none'}"
                    ),
                ]
            )

            if basis:
                lines.append(
                    (
                        "Discord tenure basis: "
                        f"{basis['rsn']} "
                        f"({basis['account_type']}) -> "
                        f"{basis['expected_rank']}"
                    )
                )

                if (
                    current_discord_rank
                    and TENURE_RANK_ORDER[
                        current_discord_rank
                    ] > TENURE_RANK_ORDER[
                        basis["expected_rank"]
                    ]
                ):
                    lines.append(
                        "Higher existing Discord tenure retained; automatic downgrades are disabled."
                    )

            response = "\n".join(
                lines
            )

            if len(response) > 1950:
                response = (
                    response[:1900]
                    + "\n\n...additional account details omitted."
                )

            conn.commit()

            await notice(interaction, True, 
                response,
                ephemeral=True
            )

        finally:
            conn.close()

    # ========================================================
    # /TENURECREDIT
    # ========================================================

    @app_commands.command(
        name="tenurecredit",
        description="Correct legacy tenure credit for stints before the reset policy."
    )
    @app_commands.describe(
        member="Returning Novus member to credit.",
        previous_days="Total verified previous Novus days, excluding this stint. 0 clears."
    )
    async def tenurecredit(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        previous_days: app_commands.Range[int, 0, 3650]
    ):
        if not any(
            (role.id in TENURE_CREDIT_ROLE_IDS or role.id == 1532829195657285843)
            for role in interaction.user.roles
        ):
            await notice(interaction, False, 
                "Only Novus Founder, Council or Moderators can set historical tenure.",
                ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        guild = interaction.guild
        if guild is None or not has_novus_member_role(member):
            await notice(interaction, True, 
                "This requires an active Discord Novus Member.",
                ephemeral=True
            )
            return

        conn = sqlite3.connect("wom_multi.db")
        try:
            c = conn.cursor()
            c.execute(
                "SELECT group_id FROM guild_configs WHERE guild_id = ?",
                (guild.id,)
            )
            config = c.fetchone()
            group_id = config[0] if config else None
            c.execute(
                "SELECT rsn, wom_id FROM links WHERE guild_id = ? AND discord_id = ?",
                (guild.id, member.id)
            )
            link = c.fetchone()

            if not group_id or not link:
                await notice(interaction, True, 
                    "This member must have a linked primary RSN and a configured WOM group.",
                    ephemeral=True
                )
                return

            group_data, status = await self.get_wom_group(group_id)
            if not isinstance(group_data, dict):
                await notice(interaction, True, 
                    "WOM is unavailable. No historical credit was changed.",
                    ephemeral=True
                )
                return

            memberships = group_data.get("memberships", [])
            if not is_active_novus_member_link(
                member, link[0], link[1], memberships
            ):
                await notice(interaction, True, 
                    "The linked primary account is not in the current Novus WOM group.",
                    ephemeral=True
                )
                return

            current_membership = find_primary_wom_membership(
                link[0], link[1], memberships
            )
            player_id = current_membership["player"]["id"]
            joined_at = get_membership_joined_at(current_membership)
            if joined_at is None:
                await notice(interaction, True, 
                    "WOM has no current clan join date. No credit was changed.",
                    ephemeral=True
                )
                return

            # Update our group events before computing the automatic credit.
            await self.prepare_tenure_history(c, guild, group_data)
            if previous_days and get_tenure_reset(c, guild.id, group_id, player_id):
                conn.commit()
                await notice(interaction, True, 
                    "This account has a confirmed tenure reset. Earlier stints cannot be credited.",
                    ephemeral=True,
                )
                return
            recorded = prior_tenure(
                c, guild.id, group_id, player_id, joined_at
            )
            set_manual_previous_tenure(
                c, guild.id, group_id, player_id, previous_days
            )
            effective, previous = cumulative_effective_join(
                c, guild.id, group_id, player_id, joined_at
            )
            conn.commit()

            message = (
                f"Historical service updated for {member.mention} "
                f"(`{current_membership['player']['username']}`).\n"
                f"Manual previous service: **{previous_days} days**\n"
                f"Recorded WOM previous service: **{recorded.days} days**\n"
                f"Previous service credited: "
                f"**{previous.total_seconds() / 86400:.1f} days**\n"
                "The current stint is counted separately. "
                "Use `/syncuser` to recalculate their rank now."
            )
            await notice(interaction, True, message, ephemeral=True)
        finally:
            conn.close()

    # ========================================================
    # /SYNCUSER
    # ========================================================

    @app_commands.command(
        name="syncuser",
        description="Immediately sync one linked Novus member."
    )
    @app_commands.describe(
        member="The Discord member to sync."
    )
    async def syncuser(
        self,
        interaction: discord.Interaction,
        member: discord.Member
    ):
        if not has_novus_command_permission(
            interaction.user
        ):
            await notice(interaction, False, 
                "You must be a Founder, Council member, Moderator, or Trial Moderator to use this command.",
                ephemeral=True
            )
            return

        await interaction.response.defer(
            ephemeral=True,
            thinking=True
        )

        guild = interaction.guild

        if guild is None:
            await notice(interaction, True, 
                "This command can only be used inside the Novus server.",
                ephemeral=True
            )
            return

        conn = sqlite3.connect(
            "wom_multi.db"
        )
        c = conn.cursor()

        c.execute(
            """
            SELECT group_id
            FROM guild_configs
            WHERE guild_id = ?
            """,
            (guild.id,)
        )

        config = c.fetchone()

        if not config or not config[0]:
            conn.close()
            await notice(interaction, True, 
                "No Wise Old Man group is configured.",
                ephemeral=True
            )
            return

        group_data, api_status = await self.get_wom_group(
            config[0]
        )

        if not has_verifiable_wom_roster(group_data):
            clear_staff_role_removal_candidates(c, guild.id, member.id)
            conn.commit()
            conn.close()

            message = (
                f"Wise Old Man returned API error `{api_status}`."
                if api_status
                else "The Wise Old Man API request failed."
            )

            await notice(interaction, True, 
                message,
                ephemeral=True
            )
            return

        await self.prepare_tenure_history(c, guild, group_data)

        result = await self.sync_one_member(
            guild,
            member,
            group_data,
            c
        )

        conn.commit()
        conn.close()

        status = result["status"]

        if status == "non_clan_ignored":
            await notice(interaction, True, 
                f"{member.mention} has Clan Friend and is excluded "
                "from clan rank sync. Saved account links are kept.",
                ephemeral=True
            )
            return

        if status == "not_linked":
            await notice(interaction, True, 
                f"{member.mention} is not linked yet. Use `/linkuser` first.",
                ephemeral=True
            )
            return

        if status == "inactive_cp_owned":
            await notice(interaction, True, f"{member.mention} has no active linked RSN. CP owns tenure roles; no legacy role changes were made.", ephemeral=True)
            return

        if status == "inactive_member_cleaned":
            removed_roles = result.get(
                "roles_removed",
                []
            )
            removed_text = (
                ", ".join(
                    f"`{role_name}`"
                    for role_name in removed_roles
                )
                if removed_roles
                else "no removable membership roles were present"
            )
            await notice(interaction, True, 
                f"{member.mention} has no linked RSN currently active in Novus. "
                f"Removed: {removed_text}. Saved account links and tenure history "
                "were preserved for audit.",
                ephemeral=True
            )
            return

        if status in (
            "inactive_cleanup_forbidden",
            "inactive_cleanup_error"
        ):
            await notice(interaction, True, 
                f"{member.mention} has no active linked RSN, but I could not "
                "remove the Member/tenure roles. Check the bot's Manage Roles "
                "permission and role hierarchy.",
                ephemeral=True
            )
            return

        if status == "not_current_member":
            await notice(interaction, True, 
                f"{member.mention} is not an active Novus member. "
                "The Discord Member role and at least one linked RSN in the "
                "current Novus WOM group are required.",
                ephemeral=True
            )
            return

        if status == "staff_role_missing":
            await notice(interaction, True, 
                f"Found `{result['rsn']}` as WOM rank "
                f"`{result['wom_role']}`, but the matching "
                f"Novus staff role could not be found.",
                ephemeral=True
            )
            return

        if status == "forbidden":
            await notice(interaction, True, 
                "I could not update that member's roles. Check the Novus Sync "
                "role hierarchy and Manage Roles permission.",
                ephemeral=True
            )
            return

        if status == "error":
            await notice(interaction, True, 
                "Something went wrong while updating that member's roles.",
                ephemeral=True
            )
            return

        added = result.get(
            "roles_added",
            []
        )
        removed = result.get(
            "roles_removed",
            []
        )

        heading = (
            "Novus Sync Complete"
            if added or removed
            else "Already synchronized"
        )

        current_tenure = result.get(
            "current_discord_tenure_rank"
        )
        expected_tenure = result.get(
            "expected_tenure_rank"
        )
        tenure_status = result.get(
            "tenure_status"
        )

        response = (
            f"**{heading}**\n\n"
            f"Member: {member.mention}\n"
            f"Primary RSN: `{result['rsn']}`\n"
            f"WOM Rank: `{result['wom_role']}`"
        )

        joined_at = result.get(
            "joined_at"
        )

        if joined_at:
            response += (
                f"\nCurrent Clan Join Date: `{joined_at.date()}`"
            )
            prior_days = result.get("prior_tenure_days", 0)
            if prior_days > 0:
                response += (
                    f"\nPrevious Novus Service Credited: "
                    f"**{prior_days:.1f} days**"
                )
            effective = result.get("effective_joined_at") or joined_at
            days = max(0, (datetime.datetime.now(datetime.timezone.utc) - effective).days)
            response += f"\nDocumented Clan Tenure: **{days} days**"
            if result.get("tenure_basis_reset"):
                response += " (current stint only)"


        if expected_tenure:
            response += (
                f"\nExpected Tenure Rank: `{expected_tenure}`"
            )

            basis_rsn = result.get(
                "tenure_basis_rsn"
            )
            basis_type = result.get(
                "tenure_basis_type"
            )
            if basis_rsn:
                response += (
                    f"\nDiscord Tenure Basis: `{basis_rsn}` "
                    f"({basis_type})"
                )

        response += (
            f"\nDiscord Tenure Before Sync: "
            f"`{current_tenure or 'none'}`"
        )

        tenure_messages = {
            "cp_owned": "CP ranking owns tenure roles. No legacy rank changes were made.",
            "promoted": "Promoted upward based on tenure.",
            "reset_rank": "Adjusted the Discord tenure role after a confirmed rejoin.",
            "current": "Tenure rank is correct.",
            "duplicate_cleanup": "Removed duplicate lower tenure role(s).",
            "retained_rank": "Existing tenure rank retained. Historical Novus service may be missing from WOM records; no demotion was made.",
            "missing_join_date": "WOM join date is missing. No tenure change was made.",
            "not_mapped": "Expected tenure rank is not mapped to a Discord role. No tenure change was made.",
        }

        if tenure_status in tenure_messages:
            response += (
                f"\nTenure Check: **{tenure_messages[tenure_status]}**"
            )

        if result.get("wom_tenure_mismatch"):
            response += "\nWOM Tenure Mismatch:"
            for account in result.get(
                "wom_tenure_mismatches",
                []
            ):
                response += (
                    f"\n- `{account['rsn']}` ({account['account_type']}): "
                    f"`{account['wom_role']}` -> expected "
                    f"`{account['expected_rank']}`"
                )

        added_text = (
            ", ".join(role.mention for role in added)
            if added
            else "None"
        )
        removed_text = (
            ", ".join(role.mention for role in removed)
            if removed
            else "None"
        )

        response += (
            f"\nAdded: {added_text}\n"
            f"Removed: {removed_text}"
        )

        verified_alts = result.get(
            "verified_alts",
            []
        )
        if verified_alts:
            response += (
                "\n\nVerified alts: "
                + ", ".join(
                    f"`{alt}`"
                    for alt in verified_alts
                )
            )

        await notice(interaction, True, 
            response[:1950],
            ephemeral=True
        )

    # ========================================================
    # /AUDIT
    # ========================================================

    @app_commands.command(
        name="audit",
        description="Show actionable Novus tenure, promotion, and link issues."
    )
    async def audit(
        self,
        interaction: discord.Interaction
    ):
        if not has_novus_command_permission(
            interaction.user
        ):
            await notice(interaction, False, 
                "You must be a Founder, Council member, Moderator, or Trial Moderator to use this command.",
                ephemeral=True
            )
            return

        await interaction.response.defer(
            ephemeral=True,
            thinking=True
        )

        guild = interaction.guild

        if guild is None:
            await notice(interaction, True, 
                "This command can only be used inside the Novus server.",
                ephemeral=True
            )
            return

        conn = sqlite3.connect(
            "wom_multi.db"
        )

        try:
            c = conn.cursor()
            c.execute(
                """
                SELECT group_id
                FROM guild_configs
                WHERE guild_id = ?
                """,
                (guild.id,)
            )
            row = c.fetchone()

            if not row or not row[0]:
                await notice(interaction, True, 
                    "No Wise Old Man group is configured.",
                    ephemeral=True
                )
                return

            group_data, api_status = await self.get_wom_group(
                row[0]
            )

            if api_status != 200 or not has_verifiable_wom_roster(group_data, row[0]):
                await notice(interaction, True,
                    "Could not verify a complete Novus WOM roster. Please retry /audit.",
                    ephemeral=True
                )
                return

            await self.prepare_tenure_history(
                c,
                guild,
                group_data
            )

            memberships = group_data.get(
                "memberships",
                []
            )

            promotion_audit = (
                self.get_promotion_audit_entries(
                    c,
                    guild,
                    group_data
                )
            )

            c.execute(
                """
                SELECT wom_role, discord_role_id
                FROM role_mappings
                WHERE guild_id = ?
                """,
                (guild.id,)
            )

            tenure_rank_by_role_id = {
                discord_role_id: wom_role.lower()
                for wom_role, discord_role_id
                in c.fetchall()
                if wom_role.lower()
                    in NOVUS_TENURE_ROLES
            }

            c.execute(
                """
                SELECT discord_id, rsn, wom_id
                FROM links
                WHERE guild_id = ?
                """,
                (guild.id,)
            )

            primary_links = c.fetchall()

            discord_mismatches = []
            inactive_links = []
            linked_ids = set()
            linked_names = set()
            linked_discord_members = 0

            for (
                discord_id,
                rsn,
                wom_id
            ) in primary_links:
                if wom_id is not None:
                    linked_ids.add(
                        wom_id
                    )

                if rsn:
                    linked_names.add(
                        rsn.casefold()
                    )

                member = guild.get_member(
                    discord_id
                )

                if (
                    member is None
                    or has_non_clan_role(
                        member
                    )
                    or not has_novus_member_role(
                        member
                    )
                ):
                    continue

                linked_discord_members += 1

                accounts = (
                    self.get_linked_account_tenures(
                        c,
                        guild.id,
                        group_data.get("id"),
                        discord_id,
                        memberships
                    )
                )

                if not accounts:
                    inactive_links.append(
                        (
                            f"- {member.mention}: "
                            "no linked RSN is currently in Novus"
                        )
                    )
                    continue

                basis = (
                    self.get_highest_discord_tenure_basis(
                        accounts
                    )
                )

                if basis:
                    current_ranks = [
                        tenure_rank_by_role_id[
                            role.id
                        ]
                        for role in member.roles
                        if role.id
                            in tenure_rank_by_role_id
                    ]

                    current_rank = (
                        max(
                            current_ranks,
                            key=lambda rank:
                                TENURE_RANK_ORDER[
                                    rank
                                ]
                        )
                        if current_ranks
                        else None
                    )

                    current_level = (
                        TENURE_RANK_ORDER[
                            current_rank
                        ]
                        if current_rank
                        else -1
                    )

                    expected_level = (
                        TENURE_RANK_ORDER[
                            basis[
                                "expected_rank"
                            ]
                        ]
                    )

                    if (
                        current_level
                        < expected_level
                    ):
                        discord_mismatches.append(
                            (
                                f"- {member.mention}: "
                                f"{current_rank or 'none'} -> "
                                f"{basis['expected_rank']} "
                                f"(basis {basis['rsn']})"
                            )
                        )

            c.execute(
                """
                SELECT rsn, wom_id
                FROM alt_links
                WHERE guild_id = ?
                """,
                (guild.id,)
            )

            alt_links = c.fetchall()

            for (
                alt_rsn,
                alt_wom_id
            ) in alt_links:
                if alt_wom_id is not None:
                    linked_ids.add(
                        alt_wom_id
                    )

                if alt_rsn:
                    linked_names.add(
                        alt_rsn.casefold()
                    )

            unmatched = []

            for membership in memberships:
                player = membership.get(
                    "player",
                    {}
                )

                wom_role = (
                    membership.get(
                        "role",
                        ""
                    ).lower()
                )

                if (
                    wom_role
                    in NOVUS_TRIAL_WOM_RANKS
                ):
                    continue

                player_id = player.get(
                    "id"
                )
                rsn = player.get(
                    "username"
                )

                if (
                    player_id in linked_ids
                    or (
                        rsn
                        and rsn.casefold()
                            in linked_names
                    )
                ):
                    continue

                if rsn:
                    unmatched.append(
                        (
                            f"- {rsn} "
                            f"({wom_role or 'unknown rank'})"
                        )
                    )

            due_today = (
                promotion_audit[
                    "due_today"
                ]
            )
            overdue = (
                promotion_audit[
                    "overdue"
                ]
            )

            response = (
                "**Novus Audit**\n"
                f"WOM accounts: {len(memberships)} | "
                f"Linked Discord members: {linked_discord_members} | "
                f"Saved alts: {len(alt_links)}\n"
                f"Due today: {len(due_today)} | "
                f"Overdue: {len(overdue)} | "
                f"Discord tenure mismatches: {len(discord_mismatches)} | "
                f"Unlinked full clan accounts: {len(unmatched)}"
            )

            sections = []

            if due_today:
                sections.append(
                    "**Due Today**\n"
                    + "\n".join(
                        (
                            f"{promotion_entry_label(entry)}"
                        )
                        for entry
                        in due_today
                    )
                )

            if overdue:
                sections.append(
                    "**Overdue Promotions**\n"
                    + "\n".join(
                        (
                            f"{promotion_entry_label(entry)} "
                            f"({entry['overdue_days']}d overdue)"
                        )
                        for entry
                        in overdue
                    )
                )

            if discord_mismatches:
                sections.append(
                    "**Discord Tenure Needs Sync**\n"
                    + "\n".join(
                        discord_mismatches
                    )
                )

            if unmatched:
                sections.append(
                    "**Unlinked Full Clan Accounts**\n"
                    + "\n".join(
                        unmatched
                    )
                )

            if inactive_links:
                sections.append(
                    (
                        "**Linked Discord Members With "
                        "No Active Linked RSN**\n"
                    )
                    + "\n".join(
                        inactive_links
                    )
                )

            missing_join = (
                promotion_audit[
                    "missing_join_dates"
                ]
            )

            if missing_join:
                sections.append(
                    "**Missing WOM Join Date**\n"
                    + "\n".join(
                        (
                            f"- {entry['member'].mention} "
                            f"({entry['rsn']} "
                            f"{entry['account_type']})"
                        )
                        for entry
                        in missing_join
                    )
                )

            if not sections:
                sections.append(
                    "No actionable tenure, promotion, or linking issues found."
                )

            response += (
                "\n\n"
                + "\n\n".join(
                    sections
                )
            )

            if len(response) > 1950:
                response = (
                    response[:1900]
                    + "\n\n...additional audit details omitted."
                )

            conn.commit()

            await notice(interaction, True, 
                response,
                ephemeral=True
            )

        finally:
            conn.close()

    # Shared reconciliation for /autolink.
    async def run_full_sync(self, interaction):
        if not has_novus_command_permission(
            interaction.user
        ):
            await notice(interaction, False, 
                "You must be a Founder, Council member, Moderator, or Trial Moderator to use this command.",
                ephemeral=True
            )
            return

        await interaction.response.defer(
            ephemeral=True,
            thinking=True
        )

        guild = interaction.guild

        if guild is None:
            await notice(interaction, True, 
                "This command can only be used inside the Novus server.",
                ephemeral=True
            )
            return

        # Both staff entry points share one in-flight reconciliation per guild.
        lock=self._manual_reconciliation_locks.setdefault(guild.id,asyncio.Lock())
        if lock.locked():
            await notice(interaction,True,"Novus reconciliation is already running.",ephemeral=True)
            return
        async with lock:
            await self._run_full_sync(interaction,guild)

    async def _run_full_sync(self,interaction,guild):
        conn = sqlite3.connect(
            "wom_multi.db"
        )
        c = conn.cursor()

        c.execute(
            """
            SELECT group_id
            FROM guild_configs
            WHERE guild_id = ?
            """,
            (guild.id,)
        )

        config = c.fetchone()

        if not config or not config[0]:
            conn.close()
            await notice(interaction, True, 
                "No Wise Old Man group is configured.",
                ephemeral=True
            )
            return

        group_data, api_status = await self.get_wom_group(
            config[0]
        )

        if not has_verifiable_wom_roster(group_data, config[0]):
            clear_staff_role_removal_candidates(c, guild.id)
            conn.commit()
            conn.close()
            await notice(interaction, True, 
                "Could not retrieve the Novus WOM group.",
                ephemeral=True
            )
            return

        # Link first from the exact same complete roster used by role/name sync.
        # No SQLite transaction is kept open during Auto-Link's own writes.
        conn.close()
        config_cog=self.bot.get_cog("ConfigCog")
        try:
            if config_cog is None:
                raise ValueError("Auto-Link unavailable")
            if not guild.chunked:
                await guild.chunk()
            if not guild.chunked:
                raise ValueError("Discord membership cache incomplete")
            autolink_result=await config_cog.run_autolink_for_guild(guild,group_data)
            if autolink_result.get("error"):
                raise ValueError("Auto-Link incomplete")
        except Exception:
            logger.exception("Manual reconciliation withheld: Auto-Link incomplete")
            await notice(interaction,True,"Auto-Link could not complete. Role and nickname synchronization was not run.",ephemeral=True)
            return
        conn=sqlite3.connect("wom_multi.db")
        c=conn.cursor()
        await self.prepare_tenure_history(c, guild, group_data)

        c.execute(
            """
            SELECT discord_id, rsn, wom_id
            FROM links
            WHERE guild_id = ?
            """,
            (guild.id,)
        )

        linked_primaries = c.fetchall()
        memberships = group_data.get("memberships", [])

        checked = 0
        changed = 0
        nickname_updates = 0
        automatic_promotions = []
        wom_name_updates = []
        inactive_member_cleanups = []
        inactive_trial_cleanups = []
        wom_mismatches = []
        missing_join_dates = []
        mapping_issues = []
        skipped_members = []
        failed_members = []

        trial_cleanup_result = (
            await self.cleanup_inactive_trial_roles(
                c,
                guild,
                group_data
            )
        )
        inactive_trial_cleanups.extend(
            trial_cleanup_result.get(
                "cleaned",
                []
            )
        )
        failed_members.extend(
            trial_cleanup_result.get(
                "failed",
                []
            )
        )
        trial_reviews=trial_cleanup_result.get("review",[])
        changed += len(
            inactive_trial_cleanups
        )
        for discord_id, rsn, wom_id in linked_primaries:
            conn.commit()
            member = guild.get_member(discord_id)

            if member is not None and has_non_clan_role(member):
                clear_staff_role_removal_candidates(c, guild.id, discord_id)
                continue

            if (
                member is None
                or not has_novus_member_role(
                    member
                )
            ):
                clear_staff_role_removal_candidates(c, guild.id, discord_id)
                continue

            result = await self.sync_one_member(
                guild,
                member,
                group_data,
                c
            )

            if result["status"] in (
                "non_clan_ignored",
                "not_current_member"
            ):
                continue

            checked += 1

            if result["status"] == "inactive_cp_owned":
                inactive_member_cleanups.append(f"- {member.mention}: no active linked RSN; CP rank reconciliation pending")
                continue

            if result["status"] == "inactive_member_cleaned":
                changed += 1
                removed_roles = result.get(
                    "roles_removed",
                    []
                )
                removed_text = (
                    ", ".join(
                        f"`{role_name}`"
                        for role_name in removed_roles
                    )
                    if removed_roles
                    else "no roles"
                )
                inactive_member_cleanups.append(
                    f"- {member.mention}: removed {removed_text}; "
                    "saved RSN links retained"
                )
                continue

            if result["status"] != "success":
                issue_line = format_sync_issue(
                    member,
                    result
                )

                if classify_sync_issue(result) == "failed":
                    failed_members.append(issue_line)
                else:
                    skipped_members.append(issue_line)
                continue

            if (
                result["roles_added"]
                or result["roles_removed"]
                or result.get(
                    "nickname_updated_from_wom"
                )
            ):
                changed += 1

            nickname_updates += bool(result.get("nickname_updated_from_wom"))
            if result.get(
                "primary_rsn_changed"
            ):
                rename_status = (
                    "Discord nickname updated"
                    if result.get(
                        "nickname_updated_from_wom"
                    )
                    else (
                        "Discord nickname update failed"
                        if result.get(
                            "nickname_update_failed"
                        )
                        else "saved RSN updated"
                    )
                )
                wom_name_updates.append(
                    f"- {member.mention}: "
                    f"`{result.get('previous_primary_rsn') or 'unknown'}` "
                    f"-> `{result['rsn']}` ({rename_status})"
                )

            if result.get("tenure_status") == "promoted":
                automatic_promotions.append(
                    f"- {member.mention}: "
                    f"`{result.get('current_discord_tenure_rank') or 'none'}` "
                    f"→ `{result['expected_tenure_rank']}`"
                )

            elif result.get("tenure_status") == "missing_join_date":
                missing_join_dates.append(
                    f"- {member.mention} (`{result['rsn']}`)"
                )

            elif result.get("tenure_status") == "not_mapped":
                mapping_issues.append(
                    f"- {member.mention} (`{result['rsn']}`): expected "
                    f"`{result.get('expected_tenure_rank')}`"
                )

            if result.get("wom_tenure_mismatch"):
                for account in result.get(
                    "wom_tenure_mismatches",
                    []
                ):
                    wom_mismatches.append((
                        member.id, account.get("player_id"),
                        f"- {member.mention}: "
                        f"`{account['wom_role']}` → "
                        f"`{account['expected_rank']}`"
                    ))

        promotion_audit = (
            self.get_promotion_audit_entries(
                c,
                guild,
                group_data,
                upcoming_days=1
            )
        )
        upcoming_promotions = promotion_audit.get("upcoming", [])
        due_today_promotions = (
            promotion_audit[
                "due_today"
            ]
        )
        overdue_promotions = (
            promotion_audit[
                "overdue"
            ]
        )

        promotion_accounts = {(entry["member"].id, entry.get("player_id"))
                              for entry in due_today_promotions + overdue_promotions}
        wom_mismatches = [line for did, wid, line in wom_mismatches
                          if (did, wid) not in promotion_accounts]

        link_audit = self.get_link_audit_entries(
            c,
            guild,
            group_data
        )
        unlinked_full_wom_accounts = (
            link_audit[
                "unlinked_full_wom_accounts"
            ]
        )
        linked_members_without_active_rsn = (
            link_audit[
                "linked_members_without_active_rsn"
            ]
        )

        skipped_members = deduplicate_skipped_link_issues(
            skipped_members, linked_members_without_active_rsn)
        issue_day = datetime.datetime.now(ZoneInfo("America/New_York")).date()
        weekly_state = weekly_sync_issues(c, guild.id, "manual", {
            "WOM Tenure Mismatches": wom_mismatches,
            "Linked Members With No Active RSN": linked_members_without_active_rsn,
            "Skipped": skipped_members,
        }, issue_day)
        weekly_due = weekly_state[1]
        wom_mismatches = weekly_due["WOM Tenure Mismatches"]
        linked_members_without_active_rsn = weekly_due["Linked Members With No Active RSN"]
        skipped_members = weekly_due["Skipped"]

        now = datetime.datetime.now().isoformat()

        c.execute(
            """
            UPDATE guild_configs
            SET last_sync = ?
            WHERE guild_id = ?
            """,
            (
                now,
                guild.id
            )
        )

        conn.commit()
        conn.close()

        # Reuse the same validated roster for trial-member nicknames; no second WOM request.
        if guild.id == NOVUS_GUILD_ID:
            try:
                async with self._nickname_pass_lock:
                    trial_names=await self.run_hourly_nickname_pass(group_data=group_data,trials_only=True)
                nickname_updates += (trial_names or {}).get("updated",0)
            except Exception:
                logger.exception("Manual trial nickname pass failed")
                failed_members.append("- Trial nickname pass could not finish; scheduled retry remains active.")
        clan_members = len(
            group_data.get("memberships", [])
        )

        # Keep the coverage and actual changes visible; nonzero details
        # appear in the sections below instead of repeating their counts.
        response = (
            "**Novus Sync Complete**\n\n"
            f"Clan accounts: **{clan_members}** | Linked members checked: **{checked}**\n"
            f"Members changed: **{changed}** | Nicknames updated: **{nickname_updates}**"
            f"\nAuto-Link: **{len(autolink_result['linked_members'])}** new | **{len(autolink_result['repaired_members'])}** repaired | **{len(autolink_result['alt_links_added'])}** alts"
        )
        logger.info(
            "Manual sync guild=%s clan_accounts=%s checked=%s changed=%s "
            "discord_promotions=%s inactive_members=%s inactive_trials=%s "
            "name_updates=%s due_today=%s overdue=%s reported_mismatches=%s "
            "missing_join_dates=%s mapping_issues=%s skipped=%s failures=%s "
            "unlinked_full_accounts=%s linked_without_active_rsn=%s",
            guild.id, clan_members, checked, changed, len(automatic_promotions),
            len(inactive_member_cleanups), len(inactive_trial_cleanups),
            len(wom_name_updates), len(due_today_promotions),
            len(overdue_promotions), len(wom_mismatches), len(missing_join_dates),
            len(mapping_issues), len(skipped_members), len(failed_members),
            len(unlinked_full_wom_accounts), len(linked_members_without_active_rsn),
        )

        sections = []
        if autolink_result.get("unmatched_members"):
            reviews=autolink_result["unmatched_members"]
            details=autolink_result.get("unmatched_discord_details",{})
            rows=[f"- {member.mention}: {details.get(member.id,(None,'Needs review'))[1]}" for member in reviews[:10]]
            if len(reviews)>10: rows.append(f"...and {len(reviews)-10} more.")
            sections.append("**Unmatched Discord Members**\n"+"\n".join(rows))

        if inactive_member_cleanups:
            sections.append(
                "**Inactive Members Cleaned**\n"
                + "\n".join(
                    inactive_member_cleanups
                )
            )

        if inactive_trial_cleanups:
            sections.append(
                "**Inactive Trials Cleaned**\n"
                + "\n".join(
                    inactive_trial_cleanups
                )
            )

        if trial_reviews:
            sections.append("**Trial Membership Review**\n"+"\n".join(trial_reviews))

        if wom_name_updates:
            sections.append(
                "**WOM Primary Name Updates**\n"
                + "\n".join(
                    wom_name_updates
                )
            )

        if automatic_promotions:
            sections.append(
                "**Automatic Discord Tenure Promotions**\n"
                + "\n".join(manual_tenure_promotion_line(line, guild) for line in automatic_promotions)
            )

        if due_today_promotions:
            sections.append(
                "**In-Game Promotions Due Today**\n"
                + "\n".join(
                    (
                        f"{promotion_entry_label(entry)}"
                    )
                    for entry
                    in due_today_promotions
                )
            )

        if overdue_promotions:
            sections.append(
                "**Overdue In-Game Promotions**\n"
                + "\n".join(
                    (
                        f"{promotion_entry_label(entry)} "
                        f"({entry['overdue_days']}d overdue)"
                    )
                    for entry
                    in overdue_promotions
                )
            )

        if upcoming_promotions:
            sections.append(
                "**Upcoming In-Game Promotions**\n"
                + "\n".join(
                    upcoming_promotion_label(entry)
                    for entry in upcoming_promotions
                )
            )

        if wom_mismatches:
            sections.append(
                "**WOM Tenure Mismatches**\n"
                + "\n".join(wom_mismatches)
            )

        if unlinked_full_wom_accounts:
            sections.append(
                "**Unlinked Full Clan Accounts**\n"
                + "\n".join(
                    unlinked_full_wom_accounts
                )
            )

        if linked_members_without_active_rsn:
            sections.append(
                "**Linked Members With No Active RSN**\n"
                + "\n".join(
                    linked_members_without_active_rsn
                )
            )

        if missing_join_dates:
            sections.append(
                "**Missing WOM Join Date**\n"
                + "\n".join(missing_join_dates)
            )

        if mapping_issues:
            sections.append(
                "**Tenure Mapping Issues**\n"
                + "\n".join(mapping_issues)
            )

        if skipped_members:
            sections.append(
                "**Skipped**\n"
                + "\n".join(skipped_members)
            )

        if failed_members:
            sections.append(
                "**Failed**\n"
                + "\n".join(failed_members)
            )

        if sections:
            response += "\n\n" + "\n\n".join(sections)
        else:
            response += "\nNo reportable follow-up items."

        if trial_cleanup_result.get("review"):
            response+="\n\n**Trial Membership Review**\n"+"\n".join(trial_cleanup_result["review"])
        if len(response) > 1950:
            response = (
                response[:1900]
                + "\n\n...additional sync details omitted."
            )

        await notice(interaction, True, 
            response,
            ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
        )
        try:
            acknowledge_weekly_sync_issues(weekly_state, response.splitlines(), issue_day)
        except sqlite3.Error:
            logger.exception("Could not save manual sync warning reminders")

    # ========================================================
    # /PROMOTIONS
    # ========================================================

    @app_commands.command(
        name="promotions",
        description="Show primary/alt tenure promotions due, overdue, or in the next 7 days."
    )
    async def promotions(
        self,
        interaction: discord.Interaction
    ):
        if not has_novus_command_permission(
            interaction.user
        ):
            await notice(interaction, False, 
                "You must be a Founder, Council member, Moderator, or Trial Moderator to use this command.",
                ephemeral=True
            )
            return

        await interaction.response.defer(
            ephemeral=True,
            thinking=True
        )

        guild = interaction.guild

        if guild is None:
            await notice(interaction, True, 
                "This command can only be used inside the Novus server.",
                ephemeral=True
            )
            return

        conn = sqlite3.connect(
            "wom_multi.db"
        )

        try:
            c = conn.cursor()
            c.execute(
                """
                SELECT group_id
                FROM guild_configs
                WHERE guild_id = ?
                """,
                (guild.id,)
            )
            config = c.fetchone()

            if not config or not config[0]:
                await notice(interaction, True, 
                    "No Wise Old Man group is configured.",
                    ephemeral=True
                )
                return

            group_data, api_status = await self.get_wom_group(
                config[0]
            )

            if not isinstance(
                group_data,
                dict
            ):
                await notice(interaction, True, 
                    "Could not retrieve the Novus WOM group.",
                    ephemeral=True
                )
                return

            await self.prepare_tenure_history(
                c,
                guild,
                group_data
            )

            audit = (
                self.get_promotion_audit_entries(
                    c,
                    guild,
                    group_data,
                    upcoming_days=7
                )
            )

            due_today = audit[
                "due_today"
            ]
            overdue = audit[
                "overdue"
            ]
            upcoming = audit[
                "upcoming"
            ]

            response = (
                "**Novus Promotion Audit**\n"
                "Active linked in-clan accounts checked: "
                f"{audit['active_accounts']}\n"
                f"Due today: {len(due_today)} | "
                f"Overdue: {len(overdue)} | "
                f"Coming up (7d): {len(upcoming)}"
            )

            sections = []

            if due_today:
                sections.append(
                    "**Due Today**\n"
                    + "\n".join(
                        (
                            f"{promotion_entry_label(entry)} today"
                        )
                        for entry
                        in due_today
                    )
                )

            if overdue:
                sections.append(
                    "**Overdue**\n"
                    + "\n".join(
                        (
                            f"{promotion_entry_label(entry)} "
                            f"({entry['overdue_days']}d overdue)"
                        )
                        for entry
                        in overdue
                    )
                )

            if upcoming:
                sections.append(
                    "**Coming Up (Next 7 Days)**\n"
                    + "\n".join(
                        (
                            upcoming_promotion_label(entry)
                        )
                        for entry
                        in upcoming
                    )
                )

            missing_join = audit[
                "missing_join_dates"
            ]

            if missing_join:
                sections.append(
                    "**Missing WOM Join Date**\n"
                    + "\n".join(
                        (
                            f"- {entry['member'].mention} "
                            f"({entry['rsn']} "
                            f"{entry['account_type']})"
                        )
                        for entry
                        in missing_join
                    )
                )

            if not sections:
                sections.append(
                    "No linked primary or alt account has an actionable tenure promotion right now."
                )

            response += (
                "\n\n"
                + "\n\n".join(
                    sections
                )
            )

            if len(response) > 1950:
                response = (
                    response[:1900]
                    + "\n\n...additional promotion details omitted."
                )

            conn.commit()

            await notice(interaction, True, 
                response,
                ephemeral=True
            )

        finally:
            conn.close()

    async def cleanup_inactive_trial_roles(self,cursor,guild,group_data):
        """Report WOM/Discord trial mismatches; never approve or revoke membership here."""
        result={"cleaned":[],"failed":[],"review":[],"role_missing":False}
        if not has_verifiable_wom_roster(group_data):
            return result
        trial_role=next((r for r in guild.roles if r.id==CANONICAL_ROLE_IDS["trial member"]),None)
        if trial_role is None:
            result["role_missing"]=True
            return result
        roster={m["player"]["id"]:m for m in group_data["memberships"]}
        linked=dict(cursor.execute("SELECT discord_id,wom_id FROM links WHERE guild_id=?",(guild.id,)).fetchall())
        for member in list(trial_role.members):
            if getattr(member,"bot",False) or has_non_clan_role(member):
                continue
            match=roster.get(linked.get(member.id))
            rank=str((match or {}).get("role") or "").strip().casefold()
            has_member=any(r.id==CANONICAL_ROLE_IDS["member"] for r in member.roles)
            if has_member:
                result["review"].append(f"🟡 {member.mention}: Member and Trial Member both present. Confirm approval and reconcile roles.")
            elif rank in NOVUS_TENURE_ROLES:
                result["review"].append(f"🟡 {member.mention}: WOM {rank.title()} • Discord Trial Member. Confirm completed application before /approve.")
        return result

    # ========================================================
    # /TRIALS
    # ========================================================

    @app_commands.command(
        name="trials",
        description="Show current Trial Members and their pathway-specific deadlines."
    )
    async def trials_command(
        self,
        interaction: discord.Interaction
    ):
        if not has_novus_command_permission(
            interaction.user
        ):
            await notice(interaction, False, 
                "You must be a Founder, Council member, Moderator, or Trial Moderator to use this command.",
                ephemeral=True
            )
            return

        await interaction.response.defer(
            ephemeral=True,
            thinking=True
        )

        guild = interaction.guild

        if guild is None:
            await notice(interaction, True, 
                "This command can only be used inside the Novus server.",
                ephemeral=True
            )
            return

        conn = sqlite3.connect(
            "wom_multi.db"
        )
        c = conn.cursor()

        c.execute(
            """
            SELECT group_id
            FROM guild_configs
            WHERE guild_id = ?
            """,
            (guild.id,)
        )

        config = c.fetchone()

        if not config or not config[0]:
            conn.close()
            await notice(interaction, True, 
                "No Wise Old Man group is configured.",
                ephemeral=True
            )
            return

        group_data, api_status = await self.get_wom_group(
            config[0]
        )

        if group_data is None:
            conn.close()
            await notice(interaction, True, 
                "Could not retrieve the Novus WOM group.",
                ephemeral=True
            )
            return

        trial_cleanup_result = (
            await self.cleanup_inactive_trial_roles(
                c,
                guild,
                group_data
            )
        )
        conn.commit()

        c.execute(
            """
            SELECT discord_id, rsn, wom_id
            FROM links
            WHERE guild_id = ?
            """,
            (guild.id,)
        )

        link_rows = clan_sync_link_rows(guild, c.fetchall())
        conn.close()

        discord_by_wom_id = {
            wom_id: discord_id
            for discord_id, _, wom_id in link_rows
            if wom_id is not None
        }
        discord_by_rsn = {
            rsn.lower(): discord_id
            for discord_id, rsn, _ in link_rows
            if rsn
        }

        now = datetime.datetime.now(
            datetime.timezone.utc
        )
        trials = []

        for membership in group_data.get(
            "memberships",
            []
        ):
            wom_role = (
                membership.get(
                    "role",
                    ""
                ).lower()
            )

            if wom_role not in NOVUS_TRIAL_WOM_RANKS:
                continue

            player = membership.get(
                "player",
                {}
            )
            rsn = player.get(
                "username",
                "Unknown"
            )
            wom_id = player.get(
                "id"
            )
            joined_at = get_membership_joined_at(
                membership
            )

            discord_id = discord_by_wom_id.get(
                wom_id
            )

            if discord_id is None:
                discord_id = discord_by_rsn.get(
                    rsn.lower()
                )

            member = (
                guild.get_member(discord_id)
                if discord_id is not None
                else None
            )

            if member is not None and has_non_clan_role(member):
                continue

            trial_cog = self.bot.get_cog("TrialKCEligibilityCog")
            pathway, started, trial_end = (await trial_cog.trial_timing(guild, member)
                if trial_cog and member else (None, None, None))
            days_remaining = ((trial_end.date() - now.astimezone(ZoneInfo("America/New_York")).date()).days
                              if trial_end else None)

            trials.append(
                {
                    "member": member,
                    "rsn": rsn,
                    "joined": started,
                    "pathway": pathway,
                    "ends": trial_end,
                    "days_remaining": days_remaining,
                }
            )

        trials.sort(
            key=lambda entry: (
                entry["ends"] is None,
                entry["ends"] or datetime.datetime.max.replace(
                    tzinfo=datetime.timezone.utc
                ),
                entry["rsn"].lower()
            )
        )

        if not trials:
            response = (
                "**Novus Trial Members**\n\n"
                "No current Trial Members found in WOM."
            )

            if trial_cleanup_result.get(
                "cleaned"
            ):
                response += (
                    "\n\n**Stale Trial Roles Removed**\n"
                    + "\n".join(
                        trial_cleanup_result[
                            "cleaned"
                        ]
                    )
                )

            if trial_cleanup_result.get(
                "failed"
            ):
                response += (
                    "\n\n**Trial Cleanup Failed**\n"
                    + "\n".join(
                        trial_cleanup_result[
                            "failed"
                        ]
                    )
                )

            if trial_cleanup_result.get("review"):
                response+="\n\n**Trial Membership Review**\n"+"\n".join(trial_cleanup_result["review"])
            await notice(interaction, True, 
                response[:1950],
                ephemeral=True
            )
            return

        lines = []

        for entry in trials:
            identity = (
                f"{entry['member'].mention} (`{entry['rsn']}`)"
                if entry["member"]
                else f"`{entry['rsn']}`"
            )

            if entry["ends"] is None:
                lines.append(
                    f"{identity}\nTrial pathway or role assignment date unverified - staff review needed."
                )
                continue

            days_remaining = entry["days_remaining"]

            if days_remaining > 0:
                status_text = (
                    f"**{days_remaining} day(s) remaining**"
                )
            elif days_remaining == 0:
                status_text = "**Trial ends today**"
            else:
                status_text = (
                    f"**Overdue by {abs(days_remaining)} day(s)**"
                )

            pathway_label = {"kc": "KC Progression", "rpp": "Raid Prep Program", "raidtrial": "Raid Trial"}.get(entry["pathway"], entry["pathway"])
            lines.append(
                f"{identity}\n"
                f"Pathway: {pathway_label} | Started: `{entry['joined'].astimezone(ZoneInfo('America/New_York')).date()}` | "
                f"Ends: `{entry['ends'].date()}` | {status_text}"
            )

        response = (
            f"**Novus Trial Members**\n\n"
            f"Current trials: **{len(trials)}**\n\n"
            + "\n\n".join(lines)
        )

        if trial_cleanup_result.get(
            "cleaned"
        ):
            response += (
                "\n\n**Stale Trial Roles Removed**\n"
                + "\n".join(
                    trial_cleanup_result[
                        "cleaned"
                    ]
                )
            )

        if trial_cleanup_result.get(
            "failed"
        ):
            response += (
                "\n\n**Trial Cleanup Failed**\n"
                + "\n".join(
                    trial_cleanup_result[
                        "failed"
                    ]
                )
            )

        if len(response) > 1950:
            response = (
                response[:1900]
                + "\n\n...additional trial members omitted."
            )

        await notice(interaction, True, 
            response,
            ephemeral=True
        )

    # ========================================================
    # SERVER-WIDE AUTOMATIC SYNC
    # ========================================================

    async def sync_guild(
        self,
        guild,
        group_id,
        log_channel_id,
        nickname_enforcement,
        dm_notifications_on,
        *,
        report_label="Novus Sync",
        reset_names=(),
        report_message_id=None,
        scheduled_day=None,
    ):
        log_channel = (
            self.bot.get_channel(
                log_channel_id
            )
            if log_channel_id
            else None
        )

        if guild.id == NOVUS_GUILD_ID and log_channel_id == NOVUS_MOD_CHAT_CHANNEL_ID:
            # Start RuneProfile before touching WOM sync or creating the report.
            # Retry on incomplete passes; do not post partial reports.
            day = datetime.datetime.now(ZoneInfo("America/New_York")).date().isoformat()
            while datetime.datetime.now(ZoneInfo("America/New_York")).date().isoformat() == day:
                rp = self.bot.get_cog("RuneProfileCog")
                try:
                    if rp and await rp.ensure_daily_audit(guild, day):
                        break
                except Exception:
                    logger.exception("RuneProfile pre-sync audit failed")
                logger.info("Novus staff sync deferred pending completed RuneProfile audit")
                await alert_staff("Daily RuneProfile audit incomplete",RuntimeError("Audit incomplete"))
                await asyncio.sleep(900)
            else:
                return

        group_data, api_status = await self.get_wom_group(
            group_id
        )

        if not has_verifiable_wom_roster(group_data):
            conn = sqlite3.connect("wom_multi.db")
            try:
                clear_staff_role_removal_candidates(conn.cursor(), guild.id)
                conn.commit()
            finally:
                conn.close()
            if log_channel and not reset_names and not scheduled_day:
                try:
                    await log_channel.send(
                        "WOM sync failed because the Wise Old Man API could not be reached."
                    )
                except discord.Forbidden:
                    pass
            return

        # Noon workflow links accounts first, then reconciles membership.
        autolink_result = None
        config_cog = self.bot.get_cog(
            "ConfigCog"
        )

        if (
            config_cog is not None
            and hasattr(
                config_cog,
                "run_autolink_for_guild"
            )
        ):
            try:
                autolink_result = (
                    await config_cog.run_autolink_for_guild(
                        guild,
                        group_data
                    )
                )
            except Exception:
                logger.exception(
                    "Scheduled autolink failed for guild %s",
                    guild.id
                )

        if (reset_names or (guild.id == NOVUS_GUILD_ID and log_channel_id == NOVUS_MOD_CHAT_CHANNEL_ID)) and (autolink_result is None or autolink_result.get("error")):
            logger.warning("Sync report withheld: Auto-Link did not complete")
            await alert_staff("Auto-Link incomplete",RuntimeError("Auto-Link incomplete"))
            return

        conn = sqlite3.connect(
            "wom_multi.db"
        )
        c = conn.cursor()

        await self.prepare_tenure_history(c, guild, group_data)

        trial_cleanup_result = (
            await self.cleanup_inactive_trial_roles(
                c,
                guild,
                group_data
            )
        )

        c.execute(
            """
            SELECT discord_id, rsn, wom_id
            FROM links
            WHERE guild_id = ?
            """,
            (guild.id,)
        )

        links = c.fetchall()
        memberships = group_data.get("memberships", [])
        active_links_checked = 0
        eligible_links = []

        automatic_promotions = []
        reset_rank_updates = []
        account_updates = {}
        missing_memberships = set()
        report_missing_tenure = (
            guild.id == NOVUS_GUILD_ID and log_channel_id == NOVUS_MOD_CHAT_CHANNEL_ID
            and log_channel is not None
        )
        report_role_changes = {}
        inactive_member_cleanups = []
        inactive_trial_cleanups = list(
            trial_cleanup_result.get(
                "cleaned",
                []
            )
        )
        trial_reviews=trial_cleanup_result.get("review",[])
        staff_updates = []
        duplicate_cleanups = []
        missing_join_dates = []
        tenure_mapping_issues = []
        skipped_members = []
        failed_members = list(
            trial_cleanup_result.get(
                "failed",
                []
            )
        )
        removed_users_count = 0
        removed_user_names = []

        if autolink_result:
            for member, rsn in autolink_result.get(
                "linked_members",
                []
            ):
                account_updates.setdefault(member.id, []).append(
                    f"linked `{rsn}`"
                )

            for (
                member,
                old_rsn,
                new_rsn
            ) in autolink_result.get(
                "repaired_members",
                []
            ):
                account_updates.setdefault(member.id, []).append(
                    f"repaired `{old_rsn or 'unknown'}` → `{new_rsn}`"
                )

            for member, alt_rsn in autolink_result.get(
                "alt_links_added",
                []
            ):
                account_updates.setdefault(member.id, []).append(
                    f"linked alt `{alt_rsn}`"
                )

        for discord_id, stored_rsn, stored_wom_id in links:
            # Release the previous member’s completed writes before Discord I/O.
            conn.commit()
            member = guild.get_member(
                discord_id
            )

            if member is not None and has_non_clan_role(member):
                clear_staff_role_removal_candidates(c, guild.id, discord_id)
                continue

            if not member:
                c.execute(
                    """
                    DELETE FROM links
                    WHERE guild_id = ?
                    AND discord_id = ?
                    """,
                    (
                        guild.id,
                        discord_id
                    )
                )

                c.execute(
                    """
                    DELETE FROM alt_links
                    WHERE guild_id = ?
                    AND discord_id = ?
                    """,
                    (
                        guild.id,
                        discord_id
                    )
                )

                clear_staff_role_removal_candidates(c, guild.id, discord_id)
                removed_users_count += 1
                removed_user_names.append(daily_profile_link(discord_id, stored_rsn or f"Discord ID {discord_id}"))
                continue

            if not has_novus_member_role(
                member
            ):
                clear_staff_role_removal_candidates(c, guild.id, discord_id)
                continue

            result = await self.sync_one_member(
                guild,
                member,
                group_data,
                c
            )

            if result["status"] in (
                "non_clan_ignored",
                "not_current_member"
            ):
                continue

            active_links_checked += 1

            if report_missing_tenure and result["status"] == "success":
                report_role_changes[member.id] = (
                    result.get("roles_added", ()), result.get("roles_removed", ()),
                )

            if result["status"] == "inactive_cp_owned":
                inactive_member_cleanups.append(f"- {member.mention}: no active linked RSN; CP rank reconciliation pending")
                continue

            if result["status"] == "inactive_member_cleaned":
                removed_roles = result.get(
                    "roles_removed",
                    []
                )
                removed_text = (
                    ", ".join(
                        f"`{role_name}`"
                        for role_name in removed_roles
                    )
                    if removed_roles
                    else "no roles"
                )
                inactive_member_cleanups.append(
                    f"- {member.mention}: removed {removed_text}; "
                    "saved RSN links retained"
                )
                continue

            eligible_links.append(
                (
                    discord_id,
                    stored_rsn,
                    stored_wom_id
                )
            )

            if result["status"] == "membership_unverified":
                # The link audit reports this once with a clearer next step.
                missing_memberships.add(discord_id)
                continue

            if result["status"] != "success":
                issue_line = format_sync_issue(
                    member,
                    result
                )

                if classify_sync_issue(result) == "failed":
                    failed_members.append(issue_line)
                else:
                    skipped_members.append(issue_line)
                continue

            if result.get(
                "primary_rsn_changed"
            ):
                rename_status = (
                    "Discord nickname updated"
                    if result.get(
                        "nickname_updated_from_wom"
                    )
                    else (
                        "Discord nickname update failed"
                        if result.get(
                            "nickname_update_failed"
                        )
                        else "saved RSN updated"
                    )
                )
                account_updates.setdefault(member.id, []).append(
                    f"`{result.get('previous_primary_rsn') or 'unknown'}` "
                    f"→ `{result['rsn']}` ({rename_status})"
                )

            tenure_status = result.get(
                "tenure_status"
            )

            if tenure_status == "promoted":
                automatic_promotions.append(
                    f"- {member.mention}: "
                    f"`{result.get('current_discord_tenure_rank') or 'none'}` "
                    f"→ `{result['expected_tenure_rank']}`"
                )

            elif tenure_status == "reset_rank":
                reset_rank_updates.append(
                    f"- {member.mention}: "
                    f"`{result['current_discord_tenure_rank']}` → `{result['expected_tenure_rank']}`"
                )

            elif tenure_status == "duplicate_cleanup":
                duplicate_cleanups.append(
                    f"- {member.mention} (`{result['rsn']}`): kept "
                    f"`{result['expected_tenure_rank']}` and removed lower duplicate(s)"
                )

            elif tenure_status == "missing_join_date":
                missing_join_dates.append(
                    f"- {member.mention} (`{result['rsn']}`)"
                )

            elif tenure_status == "not_mapped":
                tenure_mapping_issues.append(
                    f"- {member.mention} (`{result['rsn']}`): expected "
                    f"`{result.get('expected_tenure_rank')}`"
                )

            if (
                result.get("staff_roles_added")
                or result.get("staff_roles_removed")
            ):
                old_roles = (
                    ", ".join(
                        role.mention
                        for role in result.get(
                            "staff_roles_removed",
                            []
                        )
                    )
                    or "none"
                )
                new_roles = (
                    ", ".join(
                        role.mention
                        for role in result.get(
                            "staff_roles_added",
                            []
                        )
                    )
                    or "none"
                )

                staff_updates.append(
                    f"- {member.mention} (`{result['rsn']}`): "
                    f"{old_roles} -> {new_roles}"
                )

            if (
                dm_notifications_on
                and result.get("user_dm_on")
                and (
                    result.get("roles_added")
                    or result.get("roles_removed")
                )
            ):
                conn.commit()
                try:
                    await member.send(
                        "Your Novus roles have been updated."
                    )
                except discord.Forbidden:
                    pass
                except Exception as e:
                    logger.error(
                        f"Could not DM {member.id}: {e}"
                    )

            # Nicknames are already reconciled in sync_one_member, including
            # /autolink, with a rename-safe grace period. Do not re-enforce
            # against raw WOM roster results here or bypass that safeguard.

        conn.commit()
        promotion_audit = (
            self.get_promotion_audit_entries(
                c,
                guild,
                group_data,
                upcoming_days=1
            )
        )
        upcoming_promotions = promotion_audit.get("upcoming", [])
        due_today_promotions = (
            promotion_audit[
                "due_today"
            ]
        )
        overdue_promotions = (
            promotion_audit[
                "overdue"
            ]
        )
        link_audit = self.get_link_audit_entries(
            c,
            guild,
            group_data
        )
        unlinked_full_wom_accounts = (
            link_audit[
                "unlinked_full_wom_accounts"
            ]
        )
        linked_members_without_active_rsn = [line for line in link_audit["linked_members_without_active_rsn"]
            if not any(re.match(r"^[-•] <@!?" + str(mid) + r">", line) for mid in NOVUS_TENURE_REPORT_EXEMPT_IDS)]
        known_missing_lines = set(linked_members_without_active_rsn)
        for discord_id in sorted(missing_memberships - NOVUS_TENURE_REPORT_EXEMPT_IDS):
            line = f"- <@{discord_id}>: no linked RSN is currently active in Novus"
            if line not in known_missing_lines:
                linked_members_without_active_rsn.append(line)
                known_missing_lines.add(line)
        missing_tenure_ids = []
        missing_tenure_report_key = f"member_without_tenure_report_v1:{guild.id}"
        missing_tenure_report_dates = {}
        missing_tenure_details = set()
        today = datetime.datetime.now(ZoneInfo("America/New_York")).date()
        if report_missing_tenure:
            c.execute(
                "SELECT wom_role, discord_role_id FROM role_mappings WHERE guild_id = ?",
                (guild.id,),
            )
            mapped_tenure_ids = set()
            for rank, role_id in c.fetchall():
                role = guild.get_role(role_id)
                if (
                    rank and is_mapped_tenure_role(guild,rank.strip().casefold(),role)
                ):
                    mapped_tenure_ids.add(role.id)
            flagged = member_ids_without_tenure(guild.members, mapped_tenure_ids, report_role_changes)
            row = c.execute(
                "SELECT value FROM bot_stats WHERE key = ?", (missing_tenure_report_key,),
            ).fetchone()
            try:
                saved = json.loads(row[0]) if row else {}
            except (TypeError, ValueError):
                saved = {}
                logger.warning("Could not read missing tenure report history for guild %s", guild.id)
            missing_tenure_ids, missing_tenure_report_dates = missing_tenure_report_due(
                flagged, saved if isinstance(saved, dict) else {}, today,
            )
            # Show the same missing-roster issue only once for these members,
            # and honor the weekly reminder even when they have a saved RSN.
            roster_line_to_id = {
                f"- <@{member_id}>: no linked RSN is currently active in Novus": member_id
                for member_id in flagged
            }
            missing_tenure_details = {
                roster_line_to_id[line] for line in linked_members_without_active_rsn
                if line in roster_line_to_id
            }
            linked_members_without_active_rsn = [
                line for line in linked_members_without_active_rsn if line not in roster_line_to_id
            ]
        # Keep weekly diagnostics separate from daily actionable promotions/failures.
        # The missing-tenure section already owns combined no-RSN warnings.
        skipped_members = deduplicate_skipped_link_issues(skipped_members, linked_members_without_active_rsn)
        weekly_state = weekly_sync_issues(c, guild.id, "staff", {
            "Linked Members With No Active RSN": linked_members_without_active_rsn,
            "Skipped": skipped_members,
        }, today)
        weekly_due = weekly_state[1]
        linked_members_without_active_rsn = weekly_due["Linked Members With No Active RSN"]
        skipped_members = weekly_due["Skipped"]
        missing_join_dates = list(dict.fromkeys(
            missing_join_dates + [
                f"- {entry['member'].mention} (`{entry['rsn']}`)"
                for entry in promotion_audit["missing_join_dates"]
            ]
        ))

        now = datetime.datetime.now().isoformat()

        c.execute(
            """
            UPDATE guild_configs
            SET last_sync = ?
            WHERE guild_id = ?
            """,
            (
                now,
                guild.id
            )
        )

        actual_role_changes = (
            reset_rank_updates
            or automatic_promotions
            or inactive_member_cleanups
            or inactive_trial_cleanups
            or staff_updates
            or duplicate_cleanups
        )

        if actual_role_changes:
            c.execute(
                """
                UPDATE guild_configs
                SET last_change_timestamp = ?
                WHERE guild_id = ?
                """,
                (
                    now,
                    guild.id
                )
            )

        conn.commit()
        conn.close()

        ca_lines, ca_status = [], None
        if guild.id == NOVUS_GUILD_ID and log_channel_id == NOVUS_MOD_CHAT_CHANNEL_ID:
            rp = self.bot.get_cog("RuneProfileCog")
            try:
                if rp:
                    ca_result = rp.promotion_report(guild, group_data.get("memberships", []))
                    ca_lines, ca_status = ca_result[:2]
                if not ca_status or "tenure minimum applied" not in ca_status:
                    logger.warning("Novus staff report withheld: CA report incomplete (%s)",ca_status)
                    return
            except Exception:
                logger.exception("RuneProfile noon promotion section failed; staff report withheld")
                return

        actionable_items = any((
            ca_lines,
            automatic_promotions,
            reset_rank_updates,
            reset_names,
            account_updates,
            inactive_member_cleanups,
            inactive_trial_cleanups,
            trial_reviews,
            due_today_promotions,
            overdue_promotions,
            staff_updates,
            duplicate_cleanups,
            missing_join_dates,
            tenure_mapping_issues,
            skipped_members,
            failed_members,
            unlinked_full_wom_accounts,
            linked_members_without_active_rsn,
            missing_tenure_ids,
            removed_users_count,
        ))

        # The noon staff report posts every day. If there are no exceptions
        # or automatic changes, it explicitly reports that no action is needed.
        if log_channel:
            embed = discord.Embed(
                title=("Daily Audit (Incomplete)" if failed_members else "Daily Audit") if scheduled_day else f"Sync Complete for {guild.name}",
                color=discord.Color(0x00A8E1),
                timestamp=datetime.datetime.now()
            )

            embed.description = (
                f"**Active Novus members checked:** {active_links_checked:,}\n"
                f"**WOM clan accounts:** {len(group_data.get('memberships', [])):,}"
            )

            embed.set_footer(text="Novus Sync - Staff Sync")
            if scheduled_day:
                embed.set_footer(text=scheduled_day)
                embed.timestamp = None
                if failed_members:
                    embed.description += "\n-# Incomplete: retrying failed checks; this report will be updated."

            if reset_names:
                embed.add_field(
                    name="Tenure Reset to 0 Days",
                    value=", ".join(f"`{name}`" for name in reset_names)
                    + "\nTenure resets after a verified departure and fresh in-game rejoin; name changes preserve tenure.",
                    inline=False,
                )

            if account_updates:
                embed.add_field(
                    name=f"Account Link and Name Updates ({len(account_updates)})",
                    value="\n".join(
                        f"- <@{discord_id}>: " + " · ".join(dict.fromkeys(updates))
                        for discord_id, updates in account_updates.items()
                    )[:1024],
                    inline=False,
                )

            if inactive_member_cleanups:
                embed.add_field(
                    name=(
                        "Inactive Members Cleaned "
                        f"({len(inactive_member_cleanups)})"
                    ),
                    value="\n".join(
                        inactive_member_cleanups
                    )[:1024],
                    inline=False
                )

            if inactive_trial_cleanups:
                embed.add_field(
                    name=(
                        "Inactive Trials Cleaned "
                        f"({len(inactive_trial_cleanups)})"
                    ),
                    value="\n".join(
                        inactive_trial_cleanups
                    )[:1024],
                    inline=False
                )

            if trial_reviews:
                embed.add_field(name=f"Trial Membership Review ({len(trial_reviews)})",
                                value="\n".join(trial_reviews)[:1024],inline=False)

            if automatic_promotions:
                embed.add_field(
                    name=(
                        "Automatic Discord Tenure Promotions "
                        f"({len(automatic_promotions)})"
                    ),
                    value="\n".join(
                        automatic_promotions
                    )[:1024],
                    inline=False
                )

            if due_today_promotions:
                embed.add_field(
                    name=(
                        "In-Game Promotions Due Today "
                        f"({len(due_today_promotions)})"
                    ),
                    value="\n".join(
                        (
                            f"{promotion_entry_label(entry, clickable=bool(scheduled_day))}"
                        )
                        for entry
                        in due_today_promotions
                    )[:1024],
                    inline=False
                )

            if overdue_promotions:
                embed.add_field(
                    name=(
                        "Overdue In-Game Promotions "
                        f"({len(overdue_promotions)})"
                    ),
                    value="\n".join(
                        (
                            f"{promotion_entry_label(entry, clickable=bool(scheduled_day))} "
                            f"({entry['overdue_days']}d overdue)"
                        )
                        for entry
                        in overdue_promotions
                    )[:1024],
                    inline=False
                )

            if upcoming_promotions:
                rows = [upcoming_promotion_label(entry, clickable=bool(scheduled_day)) for entry in upcoming_promotions]
                visible = []
                for row in rows:
                    if len("\n".join(visible + [row])) > 980:
                        break
                    visible.append(row)
                if len(visible) < len(rows):
                    visible.append(f"… {len(rows)-len(visible)} more upcoming promotions.")
                embed.add_field(name=f"Upcoming In-Game Promotions ({len(rows)})",
                                value="\n".join(visible), inline=False)

            if reset_rank_updates:
                embed.add_field(
                    name=f"Discord Tenure Roles Adjusted After Reset ({len(reset_rank_updates)})",
                    value="\n".join(reset_rank_updates)[:1024],
                    inline=False,
                )

            if unlinked_full_wom_accounts:
                embed.add_field(
                    name=(
                        "Unlinked Full Clan Accounts "
                        f"({len(unlinked_full_wom_accounts)})"
                    ),
                    value="\n".join(
                        unlinked_full_wom_accounts
                    )[:1024],
                    inline=False
                )

            missing_tenure_field_index = None
            if missing_tenure_ids:
                missing_tenure_field_index = len(embed.fields)
                lines = []
                used = 0
                for member_id in missing_tenure_ids:
                    detail = " (no active linked RSN)" if member_id in missing_tenure_details else ""
                    line = f"- <@{member_id}>{detail}"
                    if used + len(line) + 1 > 1022:
                        lines.append("…")
                        break
                    lines.append(line)
                    used += len(line) + 1
                embed.add_field(
                    name=f"Member Role Without Tenure ({len(missing_tenure_ids)})",
                    value="\n".join(lines),
                    inline=False,
                )

            if linked_members_without_active_rsn:
                embed.add_field(
                    name=(
                        "Linked Members With No Active RSN "
                        f"({len(linked_members_without_active_rsn)})"
                    ),
                    value="\n".join(
                        linked_members_without_active_rsn
                    )[:1024],
                    inline=False
                )

            if missing_join_dates:
                embed.add_field(
                    name=f"Missing WOM Join Date ({len(missing_join_dates)})",
                    value="\n".join(missing_join_dates)[:1024],
                    inline=False
                )

            if tenure_mapping_issues:
                embed.add_field(
                    name=f"Tenure Mapping Issues ({len(tenure_mapping_issues)})",
                    value="\n".join(tenure_mapping_issues)[:1024],
                    inline=False
                )

            if duplicate_cleanups:
                embed.add_field(
                    name=f"Duplicate Tenure Roles Cleaned ({len(duplicate_cleanups)})",
                    value="\n".join(duplicate_cleanups)[:1024],
                    inline=False
                )

            if staff_updates:
                embed.add_field(
                    name=f"Staff Role Updates ({len(staff_updates)})",
                    value="\n".join(staff_updates)[:1024],
                    inline=False
                )

            if removed_users_count:
                embed.add_field(
                    name=f"Users Removed ({removed_users_count})",
                    value="\n".join(f"- {name}" for name in removed_user_names)[:1024],
                    inline=False
                )

            if skipped_members:
                embed.add_field(
                    name=f"Skipped ({len(skipped_members)})",
                    value="\n".join(skipped_members)[:1024],
                    inline=False
                )

            if failed_members:
                embed.add_field(
                    name=f"Failed ({len(failed_members)})",
                    value="\n".join(failed_members)[:1024],
                    inline=False
                )

            if not actionable_items:
                embed.add_field(
                    name="No Action Needed",
                    value=(
                        "No promotions, linking issues, "
                        "role mismatches, or sync failures need staff attention today."
                    ),
                    inline=False
                )

            if ca_status is not None:
                # Keep CA grants and in-game actions distinct; do not silently
                # truncate the original 13 grants at nine members.
                for heading,items in (("Automatic Discord CA Promotions",ca_lines),):
                    if not items:
                        continue
                    chunks=[]
                    current=[]
                    for line in items:
                        if len("\n".join(current+[line]))>1000 and current:
                            chunks.append("\n".join(current))
                            current=[]
                        current.append(line)
                    if current:
                        chunks.append("\n".join(current))
                    for index,value in enumerate(chunks):
                        name=f"{heading} ({len(items)})" if index==0 else f"{heading} (continued)"
                        embed.add_field(name=name,value=value,inline=False)
                if not ca_lines and "tenure minimum applied" not in ca_status:
                    embed.add_field(name="Combat Achievement Audit",value=ca_status,inline=False)

            # Discord caps the sum of embed text at 6,000 characters.
            # Preserve all headings/counts and keep each visible excerpt whole.
            if len(embed) > 6000:
                fields = list(embed.fields)
                heading_size = len(embed) - sum(len(field.value) for field in fields)
                budget = max(1, (5950 - heading_size) // len(fields))
                for index, field in enumerate(fields):
                    if len(field.value) > budget:
                        short = field.value[:max(0, budget - 1)].rsplit("\n", 1)[0]
                        embed.set_field_at(index, name=field.name, value=short + "…", inline=False)
            try:
                if report_message_id:
                    existing = await log_channel.fetch_message(report_message_id)
                    if existing.author.id != self.bot.user.id or not existing.embeds:
                        logger.warning("Novus report replacement target could not be verified")
                        return
                    if not scheduled_day:
                        embed.timestamp = existing.embeds[0].timestamp or existing.created_at
                    if scheduled_day:
                        # Preserve confirmed changes from earlier attempts, not stale failures.
                        prefixes = ("Account Link and Name Updates (", "Inactive Members Cleaned (",
                                    "Inactive Trials Cleaned (", "Automatic Discord Tenure Promotions (",
                                    "Discord Tenure Roles Adjusted After Reset (", "Duplicate Tenure Roles Cleaned (",
                                    "Staff Role Updates (", "Automatic Discord CA Promotions (", "Users Removed (")
                        for field in canonical_daily_audit_embed(existing.embeds[0]).fields:
                            prefix = next((p for p in prefixes if field.name.startswith(p)), None)
                            if not prefix:
                                continue
                            index = next((i for i,f in enumerate(embed.fields) if f.name.startswith(prefix)), None)
                            if index is None:
                                value = field.value
                                if field.name.startswith(AUTO_PROMOTION_HEADINGS):
                                    value = "\n".join(raw_automatic_promotion_line(field.name, line) for line in value.splitlines())
                                embed.add_field(name=field.name,value=value,inline=False)
                            else:
                                old_value, new_value = field.value, embed.fields[index].value
                                if field.name.startswith(AUTO_PROMOTION_HEADINGS):
                                    old_value = "\n".join(raw_automatic_promotion_line(field.name, line) for line in old_value.splitlines())
                                # For legacy plain-name reports, deduplicate against the
                                # corresponding new mention without stripping the mention itself.
                                if prefix == "Account Link and Name Updates (":
                                    old_value = plain_daily_rsn_labels(old_value)
                                    new_value = plain_daily_rsn_labels(new_value)
                                lines = list(dict.fromkeys(old_value.splitlines()+new_value.splitlines()))
                                if prefix in ("Automatic Discord Tenure Promotions (", "Automatic Discord CA Promotions ("):
                                    fresh_lines = new_value.splitlines()
                                    fresh_labels = {render_promotion_names(line, guild) for line in fresh_lines}
                                    lines = [line for line in lines if line in fresh_lines or line not in fresh_labels]
                                embed.set_field_at(index,name=f"{prefix}{len(lines)})",value="\n".join(lines)[:1024],inline=False)
                        if any(f.name != "No Action Needed" for f in embed.fields):
                            for i in reversed(range(len(embed.fields))):
                                if embed.fields[i].name == "No Action Needed":
                                    embed.remove_field(i)
                        if len(embed)>6000 or len(embed.fields)>25:
                            raise RuntimeError("Merged staff report exceeds Discord limits")
                    display = daily_audit_display_embed(embed, guild, scheduled_day) if scheduled_day else mobile_staff_promotion_embed(embed, guild)
                    sent_message = await existing.edit(embed=display, allowed_mentions=discord.AllowedMentions.none())
                else:
                    display = daily_audit_display_embed(embed, guild, scheduled_day) if scheduled_day else mobile_staff_promotion_embed(embed, guild)
                    sent_message = await log_channel.send(embed=display, allowed_mentions=discord.AllowedMentions.none())
                self._last_staff_report_message_ids[guild.id] = (
                    sent_message.id
                )
                logger.info(
                    "Sent Novus staff sync report to channel=%s message=%s",
                    log_channel_id, sent_message.id,
                )
                if scheduled_day:
                    self._mark_one_time_delivery(f"daily_sync_message:{guild.id}:{scheduled_day}", sent_message.id)
                    if failed_members:
                        return None
                try:
                    visible_lines = [line for field in embed.fields
                                     if field.name.startswith(("Linked Members With No Active RSN", "Skipped ("))
                                     for line in field.value.splitlines()]
                    acknowledge_weekly_sync_issues(weekly_state, visible_lines, today)
                except sqlite3.Error:
                    logger.exception("Could not save staff sync warning reminders")
                if ca_status is not None and rp and hasattr(rp,"mark_reported_awards"):
                    for field in embed.fields:
                        if field.name.startswith("Automatic Discord CA Promotions ("):
                            try:
                                rp.mark_reported_awards(field.value)
                            except Exception:
                                logger.exception("Could not save CA award report acknowledgement")
                if missing_tenure_field_index is not None:
                    # Only start the cooldown for mentions actually shown.
                    value = embed.fields[missing_tenure_field_index].value
                    shown = re.findall(r"(?m)^- <@(\d+)>(?: \(no active linked RSN\))?…?$", value)
                    if shown:
                        missing_tenure_report_dates.update(
                            (member_id, today.isoformat()) for member_id in shown
                        )
                        try:
                            report_db = sqlite3.connect("wom_multi.db")
                            try:
                                with report_db:
                                    report_db.execute(
                                        "INSERT OR REPLACE INTO bot_stats (key, value) VALUES (?, ?)",
                                        (missing_tenure_report_key, json.dumps(missing_tenure_report_dates)),
                                    )
                            finally:
                                report_db.close()
                        except sqlite3.Error:
                            logger.exception("Could not save missing tenure report dates")
            except discord.Forbidden:
                logger.warning(
                    "Could not send Novus staff report to channel %s",
                    log_channel_id,
                )
            except discord.HTTPException:
                logger.exception(
                    "Failed posting Novus staff report to channel %s",
                    log_channel_id,
                )

        if scheduled_day and (not log_channel or not self._last_staff_report_message_ids.get(guild.id)):
            return None
        logger.info(
            f"Synced roles for guild {guild.name} ({guild.id}). "
            f"{len(links)} linked members checked."
        )

        return (
            len(automatic_promotions) + len(reset_rank_updates) + len(inactive_member_cleanups) + len(inactive_trial_cleanups) + len(staff_updates) + len(duplicate_cleanups),
            len(skipped_members) + len(failed_members),
            active_links_checked
        )

    # ========================================================
    # AUTOMATIC HISTORICAL TENURE BACKFILL
    # ========================================================

    @tasks.loop(time=[datetime.time(hour=h, minute=m, tzinfo=ZoneInfo("America/New_York"))
                      for h in range(24) for m in (0, 15, 30, 45)])
    async def nickname_only_loop(self):
        """Run once per midnight/noon Eastern slot; recover missed runs on restart."""
        async with self._nickname_pass_lock:
            try:
                local = datetime.datetime.now(ZoneInfo("America/New_York"))
                slot = f"{local.date().isoformat()}:{0 if local.hour < 12 else 12:02d}"
                key = f"nickname_schedule_last_slot:{NOVUS_GUILD_ID}"
                with closing(sqlite3.connect("wom_multi.db")) as conn:
                    row = conn.execute("SELECT value FROM bot_stats WHERE key=?", (key,)).fetchone()
                if row and row[0] == slot:
                    return
                outcomes = await self.run_hourly_nickname_pass()
                if outcomes is None or any(outcomes.get(k, 0) for k in
                        ("discord_error", "discord_denied", "nickname_permission_missing")):
                    logger.warning("Novus nickname slot incomplete; retry scheduled slot=%s", slot)
                    return
                self._mark_one_time_delivery(key, slot)
                logger.info("Novus nickname slot verified complete slot=%s", slot)
            except Exception:
                logger.exception("Scheduled Novus nickname-only pass failed; retry scheduled")

    @nickname_only_loop.before_loop
    async def before_nickname_only_loop(self):
        await self.bot.wait_until_ready()
        await self.nickname_only_loop()

    async def _run_requested_nickname_catchup(self):
        """Run until all eligible, verifiable nicknames pass a clean readback."""
        await self.bot.wait_until_ready()
        key = f"nickname_catchup_20261220_clan_alt_cleanup_v3:{NOVUS_GUILD_ID}"
        with closing(sqlite3.connect("wom_multi.db")) as conn:
            if self._one_time_delivery_sent(conn.cursor(), key):
                return
        while not self.bot.is_closed():
            try:
                async with self._nickname_pass_lock:
                    outcomes = await self.run_hourly_nickname_pass()
                if outcomes is not None and not any(outcomes.get(k, 0) for k in
                        ("updated", "discord_error", "discord_denied", "nickname_permission_missing")):
                    self._mark_one_time_delivery(key, datetime.datetime.now(datetime.timezone.utc).isoformat())
                    logger.info("Novus nickname catch-up verified complete outcomes=%s; 12-hour schedule active", outcomes)
                    return
            except Exception:
                logger.exception("Novus nickname catch-up pass failed; retrying")
            await asyncio.sleep(60)

    async def run_hourly_nickname_pass(self, *, group_data=None, trials_only=False):
        guild = self.bot.get_guild(NOVUS_GUILD_ID)
        if guild is None:
            return
        with sqlite3.connect("wom_multi.db") as conn:
            config = conn.execute("SELECT group_id FROM guild_configs WHERE guild_id=?", (guild.id,)).fetchone()
            links = conn.execute("SELECT discord_id,rsn,wom_id FROM links WHERE guild_id=?", (guild.id,)).fetchall()
            alts = {}
            for did, rsn, pid in conn.execute(
                "SELECT discord_id,rsn,wom_id FROM alt_links WHERE guild_id=? ORDER BY rowid", (guild.id,)):
                alts.setdefault(did, []).append((rsn, pid))
        if not config or not config[0]:
            return
        if not links:
            return {}
        if group_data is None:
            group, status = await self.get_wom_group(config[0])
        else:
            group,status=group_data,200
        if not has_verifiable_wom_roster(group) or group.get("id") != config[0]:
            logger.warning("Hourly nickname pass skipped: WOM roster unavailable (%s)", status)
            return
        memberships = group["memberships"]
        council_role = guild.get_role(COUNCIL_ROLE_ID)
        if council_role is None:
            return
        if not guild.chunked:
            await guild.chunk()
        if not guild.chunked:
            return
        linked_ids = {pid for _,_,pid in links if type(pid) is int}
        linked_ids.update(pid for rows in alts.values() for _,pid in rows if type(pid) is int)
        if not trials_only:
            await self.refresh_clan_chat_spelling(guild, memberships, linked_ids)
        counts = {}
        for did, rsn, pid in links:
            member = guild.get_member(did)
            if member is None:
                continue
            if trials_only and (has_novus_member_role(member) or not any(
                    getattr(role,"name","").strip().casefold()=="trial member" for role in member.roles)):
                continue
            # Resolve all spelling preferences before Discord I/O; no DB write
            # transaction is held across member.edit().
            spellings = {}
            with sqlite3.connect("wom_multi.db") as conn:
                for name, player_id in [(rsn, pid), *alts.get(did, ())]:
                    entry = find_primary_wom_membership(name, player_id, memberships)
                    if entry is not None:
                        player = entry["player"]
                        spellings[player.get("id")] = resolve_rsn_spelling(
                            conn.cursor(), guild.id, did, player, name)
            def removal_check(current, proposed, member_id=did):
                with closing(sqlite3.connect("wom_multi.db")) as conn, conn:
                    return nickname_change_confirmed(conn.cursor(), guild.id, member_id, current, proposed)
            outcome = await self._sync_nickname_only(
                member, council_role, rsn, pid, memberships, alts.get(did, ()),
                spellings=spellings, respect_actual_hierarchy=True, removal_check=removal_check)
            counts[outcome] = counts.get(outcome, 0) + 1
        logger.info("Hourly Novus nickname-only pass guild=%s links=%s outcomes=%s",
                    guild.id, len(links), counts)
        return counts

    async def _audit_sully_spelling(self):
        """One-account, read-only provenance check requested by Council."""
        await self.bot.wait_until_ready()
        guild = self.bot.get_guild(NOVUS_GUILD_ID)
        if guild is None:
            return
        marker = "itssully-spelling-audit-20261203-v1"
        with closing(sqlite3.connect("wom_multi.db")) as conn:
            if self._one_time_delivery_sent(conn.cursor(), marker):
                return
            rows = conn.execute(
                "SELECT discord_id,rsn,wom_id FROM links WHERE guild_id=? AND lower(rsn)=? "
                "UNION SELECT discord_id,rsn,wom_id FROM alt_links WHERE guild_id=? AND lower(rsn)=?",
                (guild.id,"itssully",guild.id,"itssully")).fetchall()
            if len(rows)!=1 or rows[0][2] is None:
                logger.info("ItsSully provenance audit: unique verified link unavailable (matches=%s)",len(rows))
                return
            did,rsn,pid=rows[0]
            submitted=[]
            observed=[]
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name='rsn_spelling'").fetchone():
                submitted=conn.execute(
                    "SELECT spelling,player_id FROM rsn_spelling WHERE guild_id=? AND discord_id=? AND name_key=?",
                    (guild.id,did,"itssully")).fetchall()
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name='rsn_chat_spelling_v2'").fetchone():
                observed=conn.execute(
                    "SELECT spelling,seen_at FROM rsn_chat_spelling_v2 WHERE guild_id=? AND player_id=? AND name_key=?",
                    (guild.id,pid,"itssully")).fetchall()
        member=guild.get_member(did)
        if member is None:
            try:
                member=await guild.fetch_member(did)
            except discord.HTTPException:
                pass
        # Report only the matched account's capitalization, not chat contents.
        logger.info("ItsSully provenance audit: saved_link=%r submitted_rsn=%r stored_chat=%r discord_nickname=%r",
                    rsn,submitted,observed,getattr(member,"nick",None))
        channel=guild.get_channel(CLAN_CHAT_CHANNEL_ID)
        if channel is None:
            logger.warning("ItsSully provenance audit: chat channel unavailable")
            return
        try:
            hooks=[h.id for h in await channel.webhooks() if h.name==WEBHOOK_NAME]
            if len(hooks)!=1:
                logger.warning("ItsSully provenance audit: webhook not uniquely verified")
                return
            matches={}
            scanned=0
            async for msg in channel.history(limit=2000,oldest_first=False,
                    after=datetime.datetime.now(datetime.timezone.utc)-datetime.timedelta(days=7)):
                scanned+=1
                if not trusted_message(msg,hooks[0]):
                    continue
                for spelling in extract_senders(msg.content):
                    if sanitize_rsn(spelling).casefold()=="itssully":
                        matches.setdefault(spelling,(msg.id,msg.created_at.isoformat()))
                if len(matches)>=4:
                    break
            logger.info("ItsSully provenance audit: trusted_chat_matches=%r scanned=%s",matches,scanned)
            self._mark_one_time_delivery(marker,datetime.datetime.now(datetime.timezone.utc).isoformat())
        except discord.HTTPException:
            logger.exception("ItsSully provenance audit: chat history unavailable")

    async def refresh_clan_chat_spelling(self, guild, memberships, linked_ids):
        """Read bounded webhook history; persist names only, never chat content."""
        channel = guild.get_channel(CLAN_CHAT_CHANNEL_ID)
        if channel is None:
            logger.warning("Novus clan-chat spelling channel unavailable")
            return
        by_name = linked_roster_names(memberships, linked_ids)
        if not by_name:
            return
        # Trust only the channel's actual registered incoming webhook.
        # A display-name match alone is not enough for ordinary Discord users.
        try:
            webhooks = await channel.webhooks()
            matches = [hook.id for hook in webhooks if hook.name == WEBHOOK_NAME]
            if len(matches) != 1:
                logger.warning("Novus clan-chat webhook not uniquely identified: matches=%s",len(matches))
                return
            webhook_id = matches[0]
            cutoff = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=48)
            observations = {}
            async for message in channel.history(limit=500, after=cutoff, oldest_first=False):
                if not trusted_message(message, webhook_id):
                    continue
                for spelling in extract_senders(message.content):
                    name = sanitize_rsn(spelling).casefold()
                    if name in by_name:
                        observations.setdefault(name,(spelling,message.created_at.isoformat()))
        except discord.HTTPException:
            logger.warning("Novus clan-chat spelling skipped: webhook/history permissions unavailable")
            return
        changed = 0
        with sqlite3.connect("wom_multi.db") as conn:
            for name,(spelling,stamp) in observations.items():
                changed += save_chat_spelling(conn.cursor(),guild.id,by_name[name],spelling,stamp)
        logger.info("Novus clan-chat spelling webhook=%s matched=%s saved=%s",
                    webhook_id,len(observations),changed)

    @tasks.loop(hours=1)
    async def history_backfill_loop(self):
        """Recover older WOM membership periods without staff commands.

        Save WOM history and reconcile newly verified rejoin resets each hour.
        Ordinary promotions and reports retain their existing daily schedule.
        """
        await self.bot.wait_until_ready()

        for guild in self.bot.guilds:
            try:
                with closing(sqlite3.connect("wom_multi.db")) as conn:
                    row = conn.execute(
                        "SELECT group_id FROM guild_configs WHERE guild_id = ?",
                        (guild.id,)
                    ).fetchone()
                    group_id = row[0] if row else None
            except sqlite3.Error:
                logger.exception("Tenure history configuration unavailable; will retry guild=%s", guild.id)
                continue

            if not group_id:
                continue

            group_data, api_status = await self.get_wom_group(group_id)
            if not isinstance(group_data, dict):
                logger.warning(
                    "Skipped tenure history refresh for guild %s: WOM status %s",
                    guild.id, api_status
                )
                continue

            try:
                with closing(sqlite3.connect("wom_multi.db")) as conn, conn:
                    await self.prepare_tenure_history(conn.cursor(), guild, group_data)
                    if guild.id==NOVUS_GUILD_ID and group_id==25802:
                        await self.reconcile_pending_rejoin_roles(conn.cursor(), guild, group_data)
            except Exception:
                logger.exception(
                    "Historical tenure refresh failed for guild %s; will retry", guild.id
                )

            # Space API requests when multiple guilds use this bot.
            await asyncio.sleep(3)

    # ========================================================
    # DAILY SYNC LOOP
    # ========================================================

    async def _append_requested_primary_rsn_audit(self, guild, group_id, day):
        """Read-only primary RSN diagnostic; edit only the requested Nov 30 report."""
        if guild.id != NOVUS_GUILD_ID or group_id != 25802 or day != "2026-11-30":
            return
        if datetime.datetime.now(ZoneInfo("America/New_York")).date().isoformat() != day:
            return
        key = f"requested_primary_rsn_noon_report_compact_20261130:{guild.id}"
        with closing(sqlite3.connect("wom_multi.db")) as conn:
            if self._one_time_delivery_sent(conn.cursor(), key):
                return
            links = conn.execute(
                "SELECT discord_id,rsn,wom_id FROM links WHERE guild_id=?",
                (guild.id,),
            ).fetchall()
        channel = guild.get_channel(NOVUS_MOD_CHAT_CHANNEL_ID)
        if not isinstance(channel, discord.TextChannel) or channel.id != NOVUS_MOD_CHAT_CHANNEL_ID:
            return
        message = await channel.fetch_message(1577010550171373681)
        if (message.author.id != self.bot.user.id or len(message.embeds) != 1
                or message.created_at.astimezone(ZoneInfo("America/New_York")).date().isoformat() != day):
            return
        original = message.embeds[0]
        if (original.footer.text not in ("Novus Sync","Novus Sync - Staff Sync") or not original.title.startswith("Sync Complete")
                or f"Daily audit • {day}" not in (original.description or "")):
            return
        group, status = await self.get_wom_group(group_id)
        if status != 200 or not has_verifiable_wom_roster(group) or group.get("id") != group_id:
            return
        if not guild.chunked:
            await guild.chunk()
        if not guild.chunked or not guild.me or not guild.me.guild_permissions.manage_nicknames:
            return
        from novus_roles import ROLE_IDS
        memberships = group["memberships"]
        unmatched, excluded_friends, protected = [], [], []
        for did, rsn, pid in links:
            member = guild.get_member(did)
            if member is None or member.bot or member.id == guild.owner_id:
                continue
            role_ids = {role.id for role in member.roles if role.id != guild.id}
            if role_ids.intersection({ROLE_IDS["council"], ROLE_IDS["founder"]}):
                continue
            primary = find_primary_wom_membership(rsn, pid, memberships)
            if primary is not None:
                with closing(sqlite3.connect("wom_multi.db")) as conn:
                    spelling = resolve_rsn_spelling(conn.cursor(), guild.id, did, primary["player"], rsn)
                if spelling or wom_display_rsn(primary["player"], rsn):
                    continue
            if ROLE_IDS["clan friend"] in role_ids:
                category = "Clan Friend"
            elif ROLE_IDS["trial member"] in role_ids:
                category = "Trial Member"
            elif ROLE_IDS["member"] in role_ids:
                category = "Member"
            elif not role_ids:
                category = "No roles"
            elif any(role.name.casefold() == "guest" for role in member.roles):
                category = "Guest"
            elif ROLE_IDS["verified"] in role_ids:
                category = "Verified / no clan role"
            else:
                category = "No clan role"
            line = f"<@{did}>"
            if has_non_clan_role(member):
                excluded_friends.append((category, line))
            elif guild.me.top_role <= member.top_role:
                protected.append((category, line))
            else:
                unmatched.append((category, line))
        heading = "Primary RSN Not Confirmed in Clan Roster"
        embed = original.copy()
        for index in reversed(range(len(embed.fields))):
            if embed.fields[index].name.startswith(heading):
                embed.remove_field(index)
        grouped = {}
        for category, mention in unmatched + excluded_friends + protected:
            grouped.setdefault(category, set()).add(mention)
        entries = []
        for category in ("Member", "Trial Member", "Guest", "Verified / no clan role",
                         "No roles", "No clan role", "Clan Friend"):
            if category in grouped:
                mentions = sorted(grouped[category])
                entries.append(f"**{category} ({len(mentions)})**")
                line = ""
                for mention in mentions:
                    if line and len(line + ", " + mention) > 900:
                        entries.append(line)
                        line = mention
                    else:
                        line = f"{line}, {mention}" if line else mention
                if line:
                    entries.append(line)
        if not entries:
            entries = ["No unmatched linked primary RSNs in the requested categories."]
        chunks, current = [], []
        for line in entries:
            if current and len("\n".join(current + [line])) > 1000:
                chunks.append("\n".join(current))
                current = []
            current.append(line)
        if current:
            chunks.append("\n".join(current))
        for index, value in enumerate(chunks):
            name = f"{heading} ({sum(len(v) for v in grouped.values())})" if index == 0 else f"{heading} (continued)"
            embed.add_field(name=name, value=value, inline=False)
        if len(embed) > 6000 or len(embed.fields) > 25:
            logger.warning("Requested primary RSN report edit exceeds Discord embed limits")
            return
        if embed.to_dict() != original.to_dict():
            await message.edit(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        def normalized(fields):
            return [(f.name.strip(), re.sub(r"\s+", " ", f.value.replace("<@!", "<@")).strip())
                    for f in fields if f.name.startswith(heading)]
        expected = normalized(embed.fields)
        actual = []
        for _ in range(4):
            confirmed = await channel.fetch_message(message.id)
            actual = normalized(confirmed.embeds[0].fields) if confirmed.embeds else []
            if actual == expected:
                break
            await asyncio.sleep(2)
        if actual != expected:
            logger.warning("Requested primary RSN report edit readback mismatch expected=%r actual=%r", expected, actual)
            return
        self._mark_one_time_delivery(key, message.id)
        logger.info("Requested primary RSN audit verified message=%s unmatched=%s excluded_friends=%s protected=%s entries=%s",
                    message.id, len(unmatched), len(excluded_friends), len(protected), entries)

    async def _revise_dec5_daily_audit(self, guild, group_id, day, message_id):
        """One-time edit of the already delivered report; no role sync or repost."""
        if guild.id != NOVUS_GUILD_ID or group_id != 25802 or day != "2026-12-05" or not message_id:
            return
        key = f"daily_audit_layout_revision:{guild.id}:{day}"
        with closing(sqlite3.connect("wom_multi.db")) as conn:
            if self._one_time_delivery_sent(conn.cursor(), key):
                return
        channel = guild.get_channel(NOVUS_MOD_CHAT_CHANNEL_ID)
        if not isinstance(channel, discord.TextChannel) or channel.permissions_for(guild.default_role).view_channel:
            return
        message = await channel.fetch_message(int(message_id))
        if message.author.id != self.bot.user.id or len(message.embeds) != 1 or not is_daily_audit_embed(message.embeds[0], day, complete=True):
            logger.warning("Daily audit revision: original message identity unverified")
            return
        if not guild.chunked:
            await guild.chunk(cache=True)
        if not guild.chunked:
            return
        audit = None
        group, status = await self.get_wom_group(group_id)
        if status == 200 and group:
            # Read current account evidence only. Roll back any incidental
            # bookkeeping from the audit helper; never change Discord roles.
            with closing(sqlite3.connect("wom_multi.db")) as conn:
                try:
                    audit = self.get_promotion_audit_entries(conn.cursor(), guild, group, upcoming_days=0)
                finally:
                    conn.rollback()
        original = message.embeds[0]
        revised = restore_daily_promotion_mentions(original, guild, audit)
        revised.title = "Daily Audit"
        revised.description = (original.description or "").replace(f"\n-# Daily audit • {day}", "")
        revised.set_footer(text=day)
        revised.timestamp = None
        if len(revised) > 6000:
            return
        if revised.to_dict() != original.to_dict():
            await message.edit(embed=revised, allowed_mentions=discord.AllowedMentions.none())
        confirmed = await channel.fetch_message(message.id)
        if confirmed.author.id != self.bot.user.id or len(confirmed.embeds) != 1 or not is_daily_audit_embed(confirmed.embeds[0], day, complete=True):
            raise RuntimeError("Daily audit revision readback failed")
        expected = [(f.name, f.value) for f in revised.fields]
        actual = [(f.name, f.value) for f in confirmed.embeds[0].fields]
        if expected != actual:
            raise RuntimeError("Daily audit promotion field readback failed")
        self._mark_one_time_delivery(key, message.id)
        logger.info("Daily audit layout and promotion mentions revised and verified message=%s fields=%s", message.id, actual)

    async def revise_current_audit_labels(self, guild, day, message_id):
        """Edit the verified existing report only; never rerun roles or repost."""
        if guild.id != NOVUS_GUILD_ID or not message_id:
            return
        key = f"daily_audit_mobile_layout_v8:{guild.id}:{day}"
        with closing(sqlite3.connect("wom_multi.db")) as conn:
            if self._one_time_delivery_sent(conn.cursor(), key):
                return
        channel = guild.get_channel(NOVUS_MOD_CHAT_CHANNEL_ID)
        if not isinstance(channel, discord.TextChannel) or channel.permissions_for(guild.default_role).view_channel:
            return
        message = await channel.fetch_message(int(message_id))
        if message.author.id != self.bot.user.id or len(message.embeds) != 1 or not is_daily_audit_embed(message.embeds[0], day, complete=True):
            return
        original = message.embeds[0]
        original_payload = deepcopy(original.to_dict())
        canonical = canonical_daily_audit_embed(original)
        revised = daily_audit_display_embed(remove_exempt_tenure_rows(canonical), guild, day)
        if len(revised) > 6000:
            return
        from discord.http import Route
        expected = [(f.name, f.value) for f in revised.fields]
        # Use the Discord API directly to bypass any message-edit renderer hooks.
        if revised.to_dict() != original_payload:
            saved = await self.bot.http.request(
                Route("PATCH", "/channels/{channel_id}/messages/{message_id}", channel_id=channel.id, message_id=message.id),
                json={"embeds": [revised.to_dict()], "allowed_mentions": {"parse": []}},
            )
            logger.info("Daily audit PATCH returned message=%s field_count=%s", saved.get("id"), len(saved.get("embeds", [{}])[0].get("fields", [])) if saved.get("embeds") else 0)
        confirmed = await channel.fetch_message(message.id)
        actual = [(f.name, f.value) for f in confirmed.embeds[0].fields] if len(confirmed.embeds) == 1 else []
        if confirmed.author.id != self.bot.user.id or actual != expected:
            logger.warning("Daily audit name box readback mismatch message=%s expected=%r actual=%r", message.id, expected, actual)
            raise RuntimeError("Daily audit name box readback failed")
        if day == "2026-12-12":
            obsolete = "Please sync the Novus clan with Wise Old Man so the latest in-game ranks and join dates are available."
            async for prior in channel.history(limit=100, before=message):
                if prior.created_at.astimezone(ZoneInfo("America/New_York")).date().isoformat() != day:
                    break
                if prior.author.id == self.bot.user.id and prior.content.strip() == obsolete and not prior.embeds and not prior.attachments:
                    await prior.delete()
                    logger.info("Removed obsolete WOM reminder message=%s", prior.id)
        self._mark_one_time_delivery(key, message.id)
        logger.info("Daily audit inline name boxes and tenure exemptions verified message=%s", message.id)

    async def revise_historical_rank_icons(self, guild):
        if guild.id != NOVUS_GUILD_ID:
            return
        channel = guild.get_channel(NOVUS_MOD_CHAT_CHANNEL_ID)
        if not isinstance(channel, discord.TextChannel) or channel.permissions_for(guild.default_role).view_channel:
            return
        ranks = r"(squire|duellist|inquisitor|expert|knight|paladin|challenger|vanguard|paragon|master|grandmaster)"
        pattern = re.compile(r"(?<![\w>])" + ranks + r"\s*→\s*" + ranks + r"(?!\w)", re.I)
        async for message in channel.history(limit=500):
            if message.author.id != self.bot.user.id or len(message.embeds) != 1:
                continue
            original = message.embeds[0]
            if original.title != "Daily Audit":
                continue
            revised = original.copy()
            for index, field in enumerate(original.fields):
                if not field.name.startswith(("Automatic Discord Tenure Promotions", "In-Game Promotions Due Today", "Overdue In-Game Promotions", "Automatic Discord CA Promotions")):
                    continue
                value = pattern.sub(lambda m: promotion_rank_label(guild, m.group(1)) + " → " + promotion_rank_label(guild, m.group(2)), field.value)
                if len(value) <= 1024:
                    revised.set_field_at(index, name=field.name, value=value, inline=field.inline)
            if revised.to_dict() != original.to_dict() and len(revised) <= 6000:
                await message.edit(embed=revised, allowed_mentions=discord.AllowedMentions.none())
                logger.info("Historical audit rank icons updated message=%s", message.id)

    @tasks.loop(minutes=15)
    async def sync_roles_loop(self):
        """Daily noon report, retried until confirmed; never duplicate a report."""
        await self.bot.wait_until_ready()
        if not getattr(self, "_historical_rank_icons_done", False):
            try:
                guild = self.bot.get_guild(NOVUS_GUILD_ID)
                if guild is not None:
                    await self.revise_historical_rank_icons(guild)
                    self._historical_rank_icons_done = True
            except discord.HTTPException:
                logger.exception("Historical audit rank icon revision deferred")
        local = datetime.datetime.now(ZoneInfo("America/New_York"))
        if local.hour < 12:
            return
        day = local.date().isoformat()
        try:
            with closing(sqlite3.connect("wom_multi.db")) as conn:
                configs = conn.execute("""SELECT guild_id, group_id, log_channel_id,
                    nickname_enforcement, dm_notifications_on FROM guild_configs
                    WHERE group_id IS NOT NULL""").fetchall()
        except sqlite3.Error:
            logger.exception("Daily staff sync configuration unavailable; will retry day=%s", day)
            return
        for guild_id, group_id, log_channel_id, nickname_enforcement, dm_notifications_on in configs:
            guild = self.bot.get_guild(guild_id)
            if not guild:
                continue
            key = f"daily_sync_complete:{guild_id}:{day}"
            msg_key = f"daily_sync_message:{guild_id}:{day}"
            try:
                with closing(sqlite3.connect("wom_multi.db")) as conn:
                    completed_row = conn.execute("SELECT value FROM bot_stats WHERE key=?", (key,)).fetchone()
                    completed = completed_row[0] if completed_row else None
                    row = conn.execute("SELECT value FROM bot_stats WHERE key=?", (msg_key,)).fetchone()
                if completed:
                    if guild_id == NOVUS_GUILD_ID:
                        await self.revise_current_audit_labels(guild, day, row[0] if row else completed)
                    if guild_id == NOVUS_GUILD_ID and day == "2026-12-05" and row:
                        await self._revise_dec5_daily_audit(guild, group_id, day, row[0])
                    if guild_id == NOVUS_GUILD_ID and day == "2026-11-30":
                        await self._append_requested_primary_rsn_audit(guild, group_id, day)
                    continue
                message_id = int(row[0]) if row else None
                channel = guild.get_channel(NOVUS_MOD_CHAT_CHANNEL_ID)
                if not channel:
                    continue
                if message_id is None:
                    async for message in channel.history(limit=100):
                        if message.author.id == self.bot.user.id and any(
                            is_daily_audit_embed(e, day)
                            for e in message.embeds):
                            message_id = message.id
                            break
                self._last_staff_report_message_ids.pop(guild_id, None)
                result = await self.sync_guild(
                    guild, group_id, NOVUS_MOD_CHAT_CHANNEL_ID,
                    nickname_enforcement, dm_notifications_on,
                    report_message_id=message_id, scheduled_day=day)
                if result is None:
                    logger.warning("Daily staff sync pending; retry scheduled day=%s", day)
                    continue
                confirmed_id = self._last_staff_report_message_ids.get(guild_id)
                if not confirmed_id:
                    continue
                confirmed = await channel.fetch_message(confirmed_id)
                if (confirmed.author.id != self.bot.user.id or not confirmed.embeds
                        or not is_daily_audit_embed(confirmed.embeds[0], day, complete=True)):
                    raise RuntimeError("Daily staff report readback mismatch")
                with closing(sqlite3.connect("wom_multi.db")) as conn, conn:
                    conn.execute("INSERT OR REPLACE INTO bot_stats VALUES (?,?)", (key, str(confirmed_id)))
                    conn.execute("INSERT OR REPLACE INTO bot_stats VALUES (?,?)",
                                 ("last_global_sync", datetime.datetime.now().isoformat()))
                logger.info("Daily staff sync verified complete day=%s message=%s", day, confirmed_id)
            except Exception:
                logger.exception("Daily staff sync incomplete; will retry day=%s", day)

    # ========================================================
    # STATS
    # ========================================================

    @tasks.loop(minutes=5)
    async def update_stats(self):
        await self.bot.wait_until_ready()

        server_count = len(
            self.bot.guilds
        )

        conn = sqlite3.connect(
            "wom_multi.db"
        )
        c = conn.cursor()

        c.execute(
            """
            INSERT OR REPLACE INTO bot_stats
            (key, value)
            VALUES (?, ?)
            """,
            (
                "server_count",
                str(server_count)
            )
        )

        conn.commit()
        conn.close()

        logger.info(
            f"Updated server count "
            f"to {server_count}"
        )

    # ========================================================
    # INACTIVE GUILD CLEANUP
    # ========================================================

    @tasks.loop(hours=24)
    async def cleanup_inactive_guilds(self):
        await self.bot.wait_until_ready()

        logger.info(
            "Running daily cleanup "
            "of inactive guilds."
        )

        conn = sqlite3.connect(
            "wom_multi.db"
        )
        c = conn.cursor()

        c.execute(
            """
            SELECT guild_id, inactive_since
            FROM guild_configs
            """
        )

        all_guilds = c.fetchall()

        guilds_to_delete = []

        for (
            guild_id,
            inactive_since_str
        ) in all_guilds:

            guild = self.bot.get_guild(
                guild_id
            )

            if guild:
                if inactive_since_str:
                    c.execute(
                        """
                        UPDATE guild_configs
                        SET inactive_since = NULL
                        WHERE guild_id = ?
                        """,
                        (guild_id,)
                    )
            else:
                if not inactive_since_str:
                    now_str = (
                        datetime.datetime.now()
                        .isoformat()
                    )

                    c.execute(
                        """
                        UPDATE guild_configs
                        SET inactive_since = ?
                        WHERE guild_id = ?
                        """,
                        (
                            now_str,
                            guild_id
                        )
                    )

                else:
                    inactive_since = (
                        datetime.datetime.fromisoformat(
                            inactive_since_str
                        )
                    )

                    if (
                        datetime.datetime.now()
                        - inactive_since
                        > datetime.timedelta(
                            days=30
                        )
                    ):
                        guilds_to_delete.append(
                            guild_id
                        )

        for guild_id in guilds_to_delete:
            c.execute(
                """
                DELETE FROM guild_configs
                WHERE guild_id = ?
                """,
                (guild_id,)
            )

            c.execute(
                """
                DELETE FROM links
                WHERE guild_id = ?
                """,
                (guild_id,)
            )

            c.execute(
                """
                DELETE FROM alt_links
                WHERE guild_id = ?
                """,
                (guild_id,)
            )

            c.execute(
                """
                DELETE FROM role_mappings
                WHERE guild_id = ?
                """,
                (guild_id,)
            )

            logger.info(
                f"Deleted data for inactive "
                f"guild {guild_id} after "
                f"30-day grace period."
            )

        conn.commit()
        conn.close()

        logger.info(
            "Daily cleanup finished."
        )

    # ========================================================
    # WOM SYNC REMINDERS
    # ========================================================

    @tasks.loop(hours=24)
    async def check_reminders(self):
        await self.bot.wait_until_ready()

        logger.info(
            "Running daily reminder check."
        )

        conn = sqlite3.connect(
            "wom_multi.db"
        )
        c = conn.cursor()

        c.execute(
            """
            SELECT
                guild_id,
                log_channel_id,
                last_change_timestamp,
                reminder_interval_days
            FROM guild_configs
            WHERE group_id IS NOT NULL
            AND reminder_interval_days > 0
            AND inactive_since IS NULL
            AND guild_id != ?
            """,
            (NOVUS_GUILD_ID,)
        )

        # last_change_timestamp measures Discord role changes, not WOM clan
        # synchronization freshness. Novus uses its verified daily roster audit
        # instead of this legacy inactivity reminder.
        guilds_to_check = c.fetchall()

        now = datetime.datetime.now()

        for (
            guild_id,
            log_channel_id,
            last_change_str,
            reminder_days
        ) in guilds_to_check:

            if not log_channel_id:
                continue

            guild = self.bot.get_guild(
                guild_id
            )

            if not guild:
                continue

            if not last_change_str:
                c.execute(
                    """
                    UPDATE guild_configs
                    SET last_change_timestamp = ?
                    WHERE guild_id = ?
                    """,
                    (
                        now.isoformat(),
                        guild_id
                    )
                )

                continue

            last_change_time = (
                datetime.datetime.fromisoformat(
                    last_change_str
                )
            )

            if (
                now - last_change_time
            ).days >= reminder_days:

                log_channel = (
                    self.bot.get_channel(
                        log_channel_id
                    )
                )

                if log_channel:
                    try:
                        await log_channel.send(
                            "Please sync the Novus clan "
                            "with Wise Old Man so the "
                            "latest in-game ranks and "
                            "join dates are available."
                        )

                        c.execute(
                            """
                            UPDATE guild_configs
                            SET last_change_timestamp = ?
                            WHERE guild_id = ?
                            """,
                            (
                                now.isoformat(),
                                guild_id
                            )
                        )

                    except discord.Forbidden:
                        logger.warning(
                            f"Could not send reminder "
                            f"to channel "
                            f"{log_channel_id}."
                        )

                    except Exception as e:
                        logger.error(
                            f"Reminder failed for "
                            f"guild {guild_id}: {e}"
                        )

        conn.commit()
        conn.close()

        logger.info(
            "Daily reminder check finished."
        )

    # ========================================================
    # DATABASE BACKUP
    # ========================================================

    @tasks.loop(hours=24)
    async def backup_database(self):
        await self.bot.wait_until_ready()

        db_file = "wom_multi.db"
        backup_dir = "backups"

        os.makedirs(
            backup_dir,
            exist_ok=True
        )

        timestamp = (
            datetime.datetime.now()
            .strftime("%Y-%m-%d")
        )

        backup_file = os.path.join(
            backup_dir,
            f"wom_multi_{timestamp}.db"
        )

        try:
            def snapshot():
                temporary = backup_file + ".tmp"
                try:
                    with closing(sqlite3.connect(db_file,timeout=15)) as source:
                        with closing(sqlite3.connect(temporary,timeout=15)) as dest:
                            source.backup(dest,pages=128,sleep=.1)
                            if dest.execute("PRAGMA quick_check").fetchone()[0]!="ok":
                                raise sqlite3.DatabaseError("Backup integrity check failed")
                    os.replace(temporary,backup_file)
                finally:
                    if os.path.exists(temporary):
                        os.unlink(temporary)
            await asyncio.to_thread(snapshot)

            logger.info(
                f"Successfully backed up "
                f"database to {backup_file}"
            )

        except Exception:
            logger.exception("Failed to back up database")


    @tasks.loop(minutes=15)
    async def scheduler_health_loop(self):
        await self.bot.wait_until_ready()
        from novus_scheduler_health import check_schedulers
        names = ("sync_roles_loop", "history_backfill_loop", "nickname_only_loop",
                 "cleanup_inactive_guilds", "backup_database", "update_stats", "check_reminders")
        states = check_schedulers(self, names, {"sync_roles_loop", "nickname_only_loop"},
                                  self._scheduler_recovery_attempts)
        if states != getattr(self, "_last_scheduler_health", None):
            logger.info("Novus scheduler health states=%s", states)
            self._last_scheduler_health = states

    @sync_roles_loop.error
    async def report_noon_sync_failure(self, error):
        logger.error(
            "Scheduled noon role sync stopped after an unhandled error",
            exc_info=(type(error), error, error.__traceback__),
        )

    @history_backfill_loop.error
    async def report_history_backfill_failure(self, error):
        logger.error(
            "Scheduled WOM tenure-history backfill stopped after an unhandled error",
            exc_info=(type(error), error, error.__traceback__),
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(
        TasksCog(bot)
    )
