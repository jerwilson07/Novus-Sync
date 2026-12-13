"""Structured, redacted runtime logs shared by the Novus Discord bots."""
import asyncio
import json
import logging
import os
import re
import sys

import discord
from discord import app_commands


_URL_QUERY = re.compile(r"""(https?://[^\s"'<>?]+)\?[^\s"'<>]*""")
_SECRET_NAMES = ("DISCORD_TOKEN", "DISCORD_BOT_TOKEN", "WOM_API_KEY", "DATABASE_URL")
_TASKS = set()
_ALERT_COOLDOWN = {}
_ALERT_WINDOW = 3600


def _redact(value):
    value = _URL_QUERY.sub(r"\1?[redacted]", value)
    for name in _SECRET_NAMES:
        secret = os.getenv(name)
        if secret:
            value = value.replace(secret, "[redacted]")
    return value


class RailwayFormatter(logging.Formatter):
    def __init__(self, service):
        super().__init__()
        self.service = service

    def format(self, record):
        level = ("error" if record.levelno >= logging.ERROR else
                 "warn" if record.levelno >= logging.WARNING else
                 "info" if record.levelno >= logging.INFO else "debug")
        message = record.getMessage()
        if record.exc_info:
            message += "\n" + self.formatException(record.exc_info)
        return json.dumps({
            "level": level,
            "message": _redact(message),
            "service": self.service,
            "logger": record.name,
        }, ensure_ascii=False)


def configure_logging(service):
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(RailwayFormatter(service))
    level = os.getenv("LOG_LEVEL", "INFO").upper()
    logging.basicConfig(
        level=getattr(logging, level, logging.INFO) if level in
        {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"} else logging.INFO,
        handlers=[handler],
    )


def report_interaction_error(interaction, error, action):
    logger = logging.getLogger("novus.interactions")
    args = (action, interaction.id, interaction.guild_id, interaction.channel_id)
    context = "%s failed | interaction_id=%s guild_id=%s channel_id=%s"
    if isinstance(error, (app_commands.CheckFailure, app_commands.TransformerError)):
        logger.debug(context + " | reason=%s", *args, type(error).__name__)
        return
    if isinstance(error, (app_commands.CommandNotFound, app_commands.CommandSignatureMismatch)):
        logger.warning(context + " | reason=%s", *args, type(error).__name__)
        return
    cause = getattr(error, "original", error)
    logger.error(context, *args, exc_info=(type(cause), cause, cause.__traceback__))


async def alert_staff(action, error):
    """Runtime errors are recorded in Railway logs, not Discord mod-chat."""
    return

async def handle_interaction_error(interaction,error,action):
    report_interaction_error(interaction,error,action)
    if isinstance(error,(app_commands.CheckFailure,app_commands.TransformerError,
                         app_commands.CommandNotFound,app_commands.CommandSignatureMismatch)):
        return
    # A failure might occur after saving. Never advise an unconditional retry.
    message="Something went wrong. Your action may have been saved; check its status before retrying."
    try:
        if not interaction.response.is_done():
            if not await try_notice_modal(interaction, message):
                await interaction.response.send_message(message,ephemeral=True)
        elif interaction.response.type == discord.InteractionResponseType.deferred_channel_message:
            await interaction.edit_original_response(content=message,view=None)
        else:
            await interaction.followup.send(message,ephemeral=True)
    except (discord.HTTPException,TypeError):
        logging.getLogger("novus.interactions").warning("Could not deliver interaction error response")

class LoggedCommandTree(app_commands.CommandTree):
    async def on_error(self, interaction, error):
        command = interaction.command
        await handle_interaction_error(interaction, error, getattr(command, "qualified_name", "slash command"))


class _ViewLogging:
    async def on_error(self, interaction, error, item):
        await handle_interaction_error(interaction, error, f"{type(self).__name__}.{type(item).__name__}")


class LoggedView(_ViewLogging, discord.ui.View):
    pass


class LoggedModal(discord.ui.Modal):
    async def on_error(self, interaction, error):
        await handle_interaction_error(interaction, error, type(self).__name__)


def start_logged_task(coro, *, name):
    task = asyncio.create_task(coro, name=name)
    _TASKS.add(task)

    def done(completed):
        _TASKS.discard(completed)
        if completed.cancelled():
            return
        error = completed.exception()
        if error is not None:
            logging.getLogger("novus.tasks").error(
                "Background task failed | task=%s", completed.get_name(),
                exc_info=(type(error), error, error.__traceback__),
            )

    task.add_done_callback(done)
    return task


# Shared Novus UI policy. Use the pinned Novus animated status emoji.
_UI_CLIENT = None
_NOVUS_GUILD = 1532817291048124466

def bind_novus_ui(client):
    global _UI_CLIENT
    _UI_CLIENT = client

NOVUS_CHECK = "<a:neoncheck:1575270636455076010>"
STATUS_X = "❌"
STATUS_INCOMPLETE = "✖️"
STATUS_ATTENTION = "🟡"
STATUS_PENDING = "⏳"
STATUS_WARNING = STATUS_ATTENTION  # compatibility for existing attention callers
_LEGACY_CHECKS = ("✅", "✔️", "✔", "✓", ":white_check_mark:", ":heavy_check_mark:", "<:Check:1154902522008445078>", ":Check:")

def replace_status_marks(value):
    for mark in _LEGACY_CHECKS:
        value = value.replace(mark, NOVUS_CHECK)
    # Keep neutral and rejection symbols distinct; never infer a red X\'s meaning.
    value = value.replace(":heavy_multiplication_x:", STATUS_INCOMPLETE)
    value = value.replace(":x:", STATUS_X)
    return value.replace("⚠️", STATUS_ATTENTION).replace("⚠", STATUS_ATTENTION).replace(":warning:", STATUS_ATTENTION).replace(":yellow_circle:", STATUS_ATTENTION).replace(":hourglass_flowing_sand:", STATUS_PENDING)

def check():
    return NOVUS_CHECK

async def _dismiss_private(message):
    await asyncio.sleep(10)
    try:
        if message.flags.ephemeral:
            await message.delete()
    except discord.HTTPException:
        pass

class NovusNoticeModal(LoggedModal):
    """Read-only notice; no information is collected."""
    def __init__(self, content):
        super().__init__(title="✦ NOVUS | Notice", timeout=180)
        self.add_item(discord.ui.TextDisplay(content=content))

    async def on_submit(self, interaction):
        # A modal submission cannot open another modal.
        await interaction.response.defer()


# Founder, Council, Moderator and Trial Moderator roles in Novus.
_NOTICE_STAFF_IDS = frozenset((1532829195657285843, 1532830356875513906,
                              1532830960062693396, 1533587986204069908))


def _brief_staff_command_notice(interaction, content):
    """Keep routine staff slash-command feedback unobtrusive."""
    if (getattr(interaction, "guild_id", None) != _NOVUS_GUILD
            or getattr(interaction, "type", None) != discord.InteractionType.application_command
            or not isinstance(content, str) or not 0 < len(content) <= 300):
        return False
    member = getattr(interaction, "user", None)
    member_id = getattr(member, "id", None)
    return member_id is not None and (getattr(getattr(interaction, "guild", None), "owner_id", None) == member_id
            or any(role.id in _NOTICE_STAFF_IDS for role in getattr(member, "roles", ())))


async def try_notice_modal(interaction, content):
    """Use a modal for eligible initial responses; preserve normal delivery otherwise."""
    if (_brief_staff_command_notice(interaction, content)
            or getattr(interaction, "type", None) not in (discord.InteractionType.application_command,
                                        discord.InteractionType.component)
            or interaction.response.is_done()
            or not hasattr(discord.ui, "TextDisplay")
            or not isinstance(content, str) or not 0 < len(content) <= 4000
            or re.search(r"https?://|attachment://", content)):
        return False
    try:
        await interaction.response.send_modal(NovusNoticeModal(content))
        return True
    except (discord.HTTPException, TypeError, ValueError):
        # Do not lose important feedback if a client/API rejects the modal.
        logging.getLogger("novus.interactions").debug("Notice modal unavailable")
        return False


def _notice_modal_content(args, kwargs):
    # Preserve attachments, interactive views, explicit message lifetimes and
    # return-value-sensitive webhook calls instead of converting them.
    if len(args) > 1 or set(kwargs) - {"ephemeral", "content", "embed", "embeds", "allowed_mentions"}:
        return None
    content = args[0] if args else kwargs.get("content")
    embeds = kwargs.get("embeds") or ([kwargs["embed"]] if kwargs.get("embed") else [])
    if content is not None and not isinstance(content, str):
        return None
    parts = [content] if content else []
    for embed in embeds:
        data = embed.to_dict()
        if any(data.get(key) for key in ("url", "image", "thumbnail", "video", "provider", "author", "timestamp")):
            return None
        if data.get("title"):
            parts.append("**" + data["title"] + "**")
        if data.get("description"):
            parts.append(data["description"])
        for field in data.get("fields", []):
            parts.append("**" + field["name"] + "**\n" + field["value"])
        if data.get("footer", {}).get("icon_url"):
            return None
        if data.get("footer", {}).get("text"):
            parts.append("-# " + data["footer"]["text"])
    return "\n\n".join(parts)


async def notice(interaction, followup, *args, **kwargs):
    """Prefer initial private notice modals; preserve evidence and required followups."""
    if kwargs.get("view") is None:
        kwargs.pop("view",None)
    if not followup and kwargs.get("ephemeral") is True:
        modal_content = _notice_modal_content(args, kwargs)
        if modal_content and await try_notice_modal(interaction, modal_content):
            return
    content = args[0] if args else kwargs.get("content")
    transient = (
        kwargs.get("ephemeral") is True
        and isinstance(content, str) and 0 < len(content) <= 300
        and not re.search(r"https?://|attachment://", content)
        and not any(kwargs.get(k) for k in ("embed", "embeds", "view", "file", "files", "attachments", "poll"))
        and not kwargs.get("wait") and "delete_after" not in kwargs
    )
    if followup:
        if transient:
            kwargs["wait"] = True
        message = await interaction.followup.send(*args, **kwargs)
        if transient and message is not None and getattr(getattr(message, "flags", None), "ephemeral", False):
            start_logged_task(_dismiss_private(message), name="novus-private-dismiss")
        return message
    if transient:
        kwargs["delete_after"] = 10
    return await interaction.response.send_message(*args, **kwargs)


def branded_title(value):
    """Normalize only recognized Novus headings, never body text or identifiers."""
    if not isinstance(value, str):
        return value
    replacements = {
        "NOVUS TOP 10 OVERALL": "NOVUS OVERALL TOP 10",
        "NOVUS TOP 10 RAIDS": "NOVUS RAIDS TOP 10",
        "Novus Top 10 Overall": "NOVUS OVERALL TOP 10",
        "Novus Top 10 Raids": "NOVUS RAIDS TOP 10",
    }
    known = (
        "Novus Apex", "Novus Sync", "Novus Raider", "Novus PvM Diary",
        "Novus Applicant Eligibility", "Novus Application Details",
        "Novus Trial Vouches", "Novus Membership Application",
        "Novus Account Verification", "NOVUS OVERALL TOP 10",
        "NOVUS RAIDS TOP 10", "NOVUS STAFF APPLICATIONS OPEN",
        "NOVUS PB BOARD IS LIVE",
    )
    base = value.removeprefix("✦ ").removeprefix("⚔️ ")
    base = replacements.get(base, base)
    if base in known or base.startswith(("Monthly Novus Report | ", "NOVUS | ")):
        return "✦ " + base
    return value


def branded_headings(content):
    return re.sub(r"(?m)^(#{1,6} )([^\\n]+)$",
                  lambda m: m.group(1) + branded_title(m.group(2)), content)


def status_component_fields(value):
    """Update visual status text and emoji only; preserve persistent IDs, URLs and evidence."""
    if isinstance(value,list):
        return [status_component_fields(v) for v in value]
    if not isinstance(value,dict):
        return value
    out=dict(value)
    if value.get("type")==10 and isinstance(value.get("content"),str):
        out["content"]=branded_headings(replace_status_marks(value["content"]))
    for key in ("components","accessory","options"):
        if key in value:
            out[key]=status_component_fields(value[key])
    emoji=value.get("emoji")
    if isinstance(emoji,dict):
        name=emoji.get("name")
        if (emoji.get("id") in (None,"1154902522008445078",1154902522008445078)
                and name in (*_LEGACY_CHECKS,"Check")):
            out["emoji"]={"id":"1575270636455076010","name":"neoncheck","animated":True}
        elif emoji.get("id") is None and name in ("⚠️","⚠"):
            out["emoji"]={"id":None,"name":STATUS_ATTENTION}
    return out


def status_history_parts(parts):
    def fields(value):
        if isinstance(value,str):
            return replace_status_marks(value)
        if isinstance(value,list):
            return [fields(v) for v in value]
        if isinstance(value,dict):
            return {k:fields(v) if k not in ("url","icon_url","proxy_url") else v for k,v in value.items()}
        return value
    out={"content":branded_headings(replace_status_marks(parts["content"])),
         "embeds":fields(parts["embeds"]),
         "components":status_component_fields(parts["components"])}
    for embed in out["embeds"]:
        if "title" in embed:
            embed["title"]=branded_title(embed["title"])
    return out


async def migrate_existing_checks(client):
    """Reconcile existing bot-owned messages, including Components V2, in place."""
    await asyncio.sleep(60)
    guild=client.get_guild(_NOVUS_GUILD)
    if guild is None or client.user is None:
        return
    import sqlite3
    from discord.http import Route
    state_path=os.path.join(os.getenv("NOVUS_DATA_DIR") or ("/data" if os.path.isdir("/data") and os.access("/data",os.W_OK) else "."),"novus-ui-migrations.sqlite3")
    key=f"status-history-v7-components:{client.user.id}:{guild.id}"
    with sqlite3.connect(state_path) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS migrations (key TEXT PRIMARY KEY)")
        if conn.execute("SELECT 1 FROM migrations WHERE key=?",(key,)).fetchone():
            return
    log=logging.getLogger("novus.ui")
    try:
        emojis=await guild.fetch_emojis()
        if not any(e.id==1575270636455076010 and e.available for e in emojis):
            log.warning("Status history migration withheld: canonical emoji unavailable")
            return
    except discord.HTTPException:
        log.warning("Status history migration withheld: emoji inventory unavailable")
        return
    counts=dict(channels=0,messages=0,edited=0,unreadable=0,errors=0,evidence_skipped=0)
    def parts(message):
        return {"content":message.content,"embeds":[e.to_dict() for e in message.embeds],
                "components":[c.to_dict() for c in message.components]}
    channels={c.id:c for c in list(guild.text_channels)+list(guild.threads)}
    try:
        for thread in await guild.active_threads():
            channels[thread.id]=thread
    except discord.HTTPException:
        counts["errors"]+=1
    for channel in channels.values():
        if guild.me is None:
            counts["errors"]+=1
            break
        perms=channel.permissions_for(guild.me)
        if not perms.view_channel or not perms.read_message_history or getattr(channel,"archived",False):
            counts["unreadable"]+=1
            continue
        counts["channels"]+=1
        try:
            async for message in channel.history(limit=None):
                if message.author.id!=client.user.id or message.flags.ephemeral:
                    continue
                counts["messages"]+=1
                original=parts(message)
                if status_history_parts(original)==original:
                    continue
                try:
                    latest=await channel.fetch_message(message.id)
                    if latest.author.id!=client.user.id or latest.flags.ephemeral:
                        continue
                    original=parts(latest)
                    revised=status_history_parts(original)
                    edits={k:v for k,v in revised.items() if v!=original[k]}
                    if "embeds" in edits and any(e.get("image",{}).get("url") for e in original["embeds"]) and not latest.attachments:
                        edits.pop("embeds")
                        counts["evidence_skipped"]+=1
                    if getattr(latest.flags,"is_components_v2",False):
                        edits.pop("content",None)
                        edits.pop("embeds",None)
                    if not edits:
                        continue
                    edits["allowed_mentions"]={"parse":[]}
                    # Never replace views via a generic renderer or resend attachments.
                    # Only changed visual fields are PATCHed; custom IDs are retained.
                    await client.http.request(Route("PATCH","/channels/{channel_id}/messages/{message_id}",channel_id=channel.id,message_id=latest.id),json=edits)
                    confirmed=await channel.fetch_message(latest.id)
                    saved=parts(confirmed)
                    normalized=status_history_parts(saved)
                    if any(saved[k]!=normalized[k] for k in edits if k!="allowed_mentions"):
                        counts["errors"]+=1
                        log.warning("Status history readback mismatch message=%s",latest.id)
                    else:
                        counts["edited"]+=1
                    await asyncio.sleep(1.0)
                except discord.NotFound:
                    continue
                except discord.HTTPException:
                    counts["errors"]+=1
                    log.exception("Status history edit failed message=%s",message.id)
        except discord.Forbidden:
            counts["unreadable"]+=1
        except Exception:
            counts["errors"]+=1
            log.exception("Status history scan failed channel=%s",channel.id)
        await asyncio.sleep(0.3)
    log.info("Novus status history migration complete %s",counts)
    if not counts["errors"]:
        with sqlite3.connect(state_path) as conn:
            conn.execute("INSERT OR IGNORE INTO migrations VALUES (?)",(key,))

def start_check_migration(client):
    if getattr(client,"_check_history_started",False):
        return
    client._check_history_started=True
    start_logged_task(migrate_existing_checks(client),name="novus-check-history")
    start_logged_task(migrate_replaced_tfa_emoji(client),name="novus-tfa-emoji-history")
    start_logged_task(migrate_replaced_cox_emoji(client),name="novus-cox-emoji-history")
    start_logged_task(migrate_retired_trial_commands(client),name="novus-trial-guide-history")


# Exact replacement only: never change another emoji or user-authored posts.
_TFA_OLD_ID = "1571026951001342044"
_TFA_NEW_ID = "1577916989454811240"

def _replace_tfa_text(value):
    return value.replace(f"<:tfa:{_TFA_OLD_ID}>", f"<:tfa:{_TFA_NEW_ID}>").replace(
        f"/emojis/{_TFA_OLD_ID}.", f"/emojis/{_TFA_NEW_ID}.")

def _replace_tfa_fields(value):
    if isinstance(value, str):
        return _replace_tfa_text(value)
    if isinstance(value, list):
        return [_replace_tfa_fields(v) for v in value]
    if isinstance(value, dict):
        result = {k:_replace_tfa_fields(v) for k,v in value.items()}
        if str(value.get("id")) == _TFA_OLD_ID and value.get("name") == "tfa":
            result["id"] = _TFA_NEW_ID
        return result
    return value

async def migrate_replaced_tfa_emoji(client):
    """Edit only the bot's own old TFA emoji references, preserving controls."""
    import sqlite3
    from datetime import timedelta
    from discord.http import Route
    guild = client.get_guild(_NOVUS_GUILD)
    if guild is None or client.user is None:
        return
    log = logging.getLogger("novus.ui")
    emojis = await guild.fetch_emojis()
    if not any(str(e.id) == _TFA_NEW_ID and e.name == "tfa" and e.available for e in emojis):
        log.warning("TFA emoji replacement skipped: new server emoji unavailable")
        return
    state_path = os.path.join(os.getenv("NOVUS_DATA_DIR") or ("/data" if os.path.isdir("/data") and os.access("/data", os.W_OK) else "."), "novus-ui-migrations.sqlite3")
    key = f"tfa-emoji:{_TFA_NEW_ID}:{client.user.id}:{guild.id}"
    with sqlite3.connect(state_path) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS migrations (key TEXT PRIMARY KEY)")
        if conn.execute("SELECT 1 FROM migrations WHERE key=?", (key,)).fetchone():
            return
    channels = {c.id:c for c in list(guild.text_channels) + list(guild.threads)}
    try:
        for thread in await guild.active_threads():
            channels[thread.id] = thread
    except discord.HTTPException:
        pass
    counts = dict(edited=0,errors=0,unreadable=0,channels=0)
    after = discord.utils.snowflake_time(int(_TFA_OLD_ID)) - timedelta(minutes=1)
    # Most recently active channels first, newest messages first within each.
    for channel in sorted(channels.values(), key=lambda c:getattr(c,"last_message_id",None) or c.id, reverse=True):
        if guild.me is None:
            counts["errors"] += 1
            break
        perms = channel.permissions_for(guild.me)
        if not perms.view_channel or not perms.read_message_history:
            counts["unreadable"] += 1
            continue
        counts["channels"] += 1
        try:
            async for message in channel.history(limit=None,after=after,oldest_first=False):
                if message.author.id != client.user.id or message.flags.ephemeral:
                    continue
                # Refetch only candidate messages to avoid overwriting a concurrent update.
                parts = {"content":message.content,
                         "embeds":[e.to_dict() for e in message.embeds],
                         "components":[c.to_dict() for c in message.components]}
                if _replace_tfa_fields(parts) == parts:
                    continue
                try:
                    latest = await channel.fetch_message(message.id)
                    original = {"content":latest.content,
                                "embeds":[e.to_dict() for e in latest.embeds],
                                "components":[c.to_dict() for c in latest.components]}
                    revised = _replace_tfa_fields(original)
                    edits = {k:v for k,v in revised.items() if v != original[k]}
                    if not edits:
                        continue
                    edits["allowed_mentions"] = {"parse":[]}
                    # Raw PATCH leaves registered interaction callbacks and attachments alone.
                    saved = await client.http.request(Route("PATCH","/channels/{channel_id}/messages/{message_id}",channel_id=channel.id,message_id=message.id),json=edits)
                    if any(_TFA_OLD_ID in json.dumps(saved.get(k, "")) for k in edits if k != "allowed_mentions"):
                        counts["errors"] += 1
                        log.warning("TFA emoji replacement readback mismatch message=%s",message.id)
                    else:
                        counts["edited"] += 1
                        log.info("Verified TFA emoji replacement channel=%s message=%s",channel.id,message.id)
                    await asyncio.sleep(1.4)
                except discord.NotFound:
                    continue
                except discord.HTTPException:
                    counts["errors"] += 1
                    log.exception("TFA emoji edit failed message=%s",message.id)
        except discord.Forbidden:
            counts["unreadable"] += 1
        except Exception:
            counts["errors"] += 1
            log.exception("TFA emoji history scan failed channel=%s",channel.id)
        await asyncio.sleep(0.3)
    log.info("TFA emoji migration complete %s",counts)
    if not counts["errors"]:
        with sqlite3.connect(state_path) as conn:
            conn.execute("INSERT OR IGNORE INTO migrations VALUES (?)",(key,))


# Verified against Novus server export 2026-12-13.
_COX_OLD_ID = "1579020583470104626"
_COX_NEW_ID = "1581514640800620696"

def _replace_cox_fields(value):
    if isinstance(value, str):
        return value.replace(f"<:cox:{_COX_OLD_ID}>", f"<:cox:{_COX_NEW_ID}>").replace(f"/emojis/{_COX_OLD_ID}.", f"/emojis/{_COX_NEW_ID}.")
    if isinstance(value, list):
        return [_replace_cox_fields(v) for v in value]
    if isinstance(value, dict):
        result = {k:_replace_cox_fields(v) for k,v in value.items()}
        if str(value.get("id")) == _COX_OLD_ID and value.get("name") == "cox":
            result["id"] = _COX_NEW_ID
        return result
    return value

async def migrate_replaced_cox_emoji(client):
    """Edit only the bot's own old CoX emoji references, preserving controls."""
    import sqlite3
    from datetime import timedelta
    from discord.http import Route
    guild = client.get_guild(_NOVUS_GUILD)
    if guild is None or client.user is None:
        return
    log = logging.getLogger("novus.ui")
    emojis = await guild.fetch_emojis()
    if not any(str(e.id) == _COX_NEW_ID and e.name == "cox" and e.available for e in emojis):
        log.warning("CoX emoji replacement skipped: new server emoji unavailable")
        return
    state_path = os.path.join(os.getenv("NOVUS_DATA_DIR") or ("/data" if os.path.isdir("/data") and os.access("/data", os.W_OK) else "."), "novus-ui-migrations.sqlite3")
    key = f"cox-emoji:{_COX_NEW_ID}:{client.user.id}:{guild.id}"
    with sqlite3.connect(state_path) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS migrations (key TEXT PRIMARY KEY)")
        if conn.execute("SELECT 1 FROM migrations WHERE key=?", (key,)).fetchone():
            return
    channels = {c.id:c for c in list(guild.text_channels) + list(guild.threads)}
    try:
        for thread in await guild.active_threads():
            channels[thread.id] = thread
    except discord.HTTPException:
        pass
    counts = dict(edited=0,errors=0,unreadable=0,channels=0)
    after = discord.utils.snowflake_time(int(_COX_OLD_ID)) - timedelta(minutes=1)
    # Most recently active channels first, newest messages first within each.
    for channel in sorted(channels.values(), key=lambda c:getattr(c,"last_message_id",None) or c.id, reverse=True):
        if guild.me is None:
            counts["errors"] += 1
            break
        perms = channel.permissions_for(guild.me)
        if not perms.view_channel or not perms.read_message_history:
            counts["unreadable"] += 1
            continue
        counts["channels"] += 1
        try:
            async for message in channel.history(limit=None,after=after,oldest_first=False):
                if message.author.id != client.user.id or message.flags.ephemeral:
                    continue
                # Refetch only candidate messages to avoid overwriting a concurrent update.
                parts = {"content":message.content,
                         "embeds":[e.to_dict() for e in message.embeds],
                         "components":[c.to_dict() for c in message.components]}
                if _replace_cox_fields(parts) == parts:
                    continue
                try:
                    latest = await channel.fetch_message(message.id)
                    original = {"content":latest.content,
                                "embeds":[e.to_dict() for e in latest.embeds],
                                "components":[c.to_dict() for c in latest.components]}
                    revised = _replace_cox_fields(original)
                    edits = {k:v for k,v in revised.items() if v != original[k]}
                    if not edits:
                        continue
                    edits["allowed_mentions"] = {"parse":[]}
                    # Raw PATCH leaves registered interaction callbacks and attachments alone.
                    saved = await client.http.request(Route("PATCH","/channels/{channel_id}/messages/{message_id}",channel_id=channel.id,message_id=message.id),json=edits)
                    if any(_COX_OLD_ID in json.dumps(saved.get(k, "")) for k in edits if k != "allowed_mentions"):
                        counts["errors"] += 1
                        log.warning("CoX emoji replacement readback mismatch message=%s",message.id)
                    else:
                        counts["edited"] += 1
                        log.info("Verified CoX emoji replacement channel=%s message=%s",channel.id,message.id)
                    await asyncio.sleep(1.4)
                except discord.NotFound:
                    continue
                except discord.HTTPException:
                    counts["errors"] += 1
                    log.exception("CoX emoji edit failed message=%s",message.id)
        except discord.Forbidden:
            counts["unreadable"] += 1
        except Exception:
            counts["errors"] += 1
            log.exception("CoX emoji history scan failed channel=%s",channel.id)
        await asyncio.sleep(0.3)
    log.info("CoX emoji migration complete %s",counts)
    if not counts["errors"]:
        with sqlite3.connect(state_path) as conn:
            conn.execute("INSERT OR IGNORE INTO migrations VALUES (?)",(key,))


_TRIAL_OLD_COMMAND = re.compile(r"!(?:rpp|raidtrial)\b", re.IGNORECASE)

def _replace_trial_fields(value):
    if isinstance(value, str):
        value = value.replace("For anyone completing **`!raidtrial`**:", "For applicants on the **Raid Trial** pathway (see `!trial`):")
        value = value.replace("For applicants undergoing `!raidtrial`:", "For applicants on the **Raid Trial** pathway (see `!trial`):")
        value = value.replace("staff should confirm `!raidtrial` eligibility.", "staff should confirm Raid Trial eligibility.")
        value = value.replace("`!rpp` • RPP guide\n`!raidtrial` • Raid Trial guide", "`!trial` • All trial pathways")
        return _TRIAL_OLD_COMMAND.sub("!trial", value)
    if isinstance(value, list):
        return [_replace_trial_fields(v) for v in value]
    if isinstance(value, dict):
        return {k: _replace_trial_fields(v) if k not in ("custom_id", "url", "proxy_url", "icon_url") else v for k,v in value.items()}
    return value

async def migrate_retired_trial_commands(client):
    """Refresh retired trial guide commands in bot-owned messages, preserving controls."""
    import sqlite3
    from discord.http import Route
    guild = client.get_guild(_NOVUS_GUILD)
    if guild is None or client.user is None:
        return
    log = logging.getLogger("novus.ui")
    state_path = os.path.join(os.getenv("NOVUS_DATA_DIR") or ("/data" if os.path.isdir("/data") and os.access("/data", os.W_OK) else "."), "novus-ui-migrations.sqlite3")
    key = f"trial-guide-command-v1:{client.user.id}:{guild.id}"
    with sqlite3.connect(state_path) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS migrations (key TEXT PRIMARY KEY)")
        if conn.execute("SELECT 1 FROM migrations WHERE key=?", (key,)).fetchone():
            return
    channels = {c.id:c for c in list(guild.text_channels) + list(guild.threads)}
    try:
        for thread in await guild.active_threads():
            channels[thread.id] = thread
    except discord.HTTPException:
        pass
    counts = dict(edited=0,errors=0,unreadable=0,channels=0)
    # Most recently active channels first, newest messages first within each.
    for channel in sorted(channels.values(), key=lambda c:getattr(c,"last_message_id",None) or c.id, reverse=True):
        if guild.me is None:
            counts["errors"] += 1
            break
        perms = channel.permissions_for(guild.me)
        if not perms.view_channel or not perms.read_message_history:
            counts["unreadable"] += 1
            continue
        counts["channels"] += 1
        try:
            async for message in channel.history(limit=None,oldest_first=False):
                if message.author.id != client.user.id or message.flags.ephemeral:
                    continue
                # Refetch only candidate messages to avoid overwriting a concurrent update.
                parts = {"content":message.content,
                         "embeds":[e.to_dict() for e in message.embeds],
                         "components":[c.to_dict() for c in message.components]}
                if _replace_trial_fields(parts) == parts:
                    continue
                try:
                    latest = await channel.fetch_message(message.id)
                    original = {"content":latest.content,
                                "embeds":[e.to_dict() for e in latest.embeds],
                                "components":[c.to_dict() for c in latest.components]}
                    revised = _replace_trial_fields(original)
                    edits = {k:v for k,v in revised.items() if v != original[k]}
                    if not edits:
                        continue
                    edits["allowed_mentions"] = {"parse":[]}
                    # Raw PATCH leaves registered interaction callbacks and attachments alone.
                    saved = await client.http.request(Route("PATCH","/channels/{channel_id}/messages/{message_id}",channel_id=channel.id,message_id=message.id),json=edits)
                    if any(_replace_trial_fields(saved.get(k, "")) != saved.get(k, "") for k in edits if k != "allowed_mentions"):
                        counts["errors"] += 1
                        log.warning("Trial guide command replacement readback mismatch message=%s",message.id)
                    else:
                        counts["edited"] += 1
                        log.info("Verified Trial guide command replacement channel=%s message=%s",channel.id,message.id)
                    await asyncio.sleep(1.4)
                except discord.NotFound:
                    continue
                except discord.HTTPException:
                    counts["errors"] += 1
                    log.exception("Trial guide command edit failed message=%s",message.id)
        except discord.Forbidden:
            counts["unreadable"] += 1
        except Exception:
            counts["errors"] += 1
            log.exception("Trial guide command history scan failed channel=%s",channel.id)
        await asyncio.sleep(0.3)
    log.info("Trial guide command migration complete %s",counts)
    if not counts["errors"]:
        with sqlite3.connect(state_path) as conn:
            conn.execute("INSERT OR IGNORE INTO migrations VALUES (?)",(key,))
