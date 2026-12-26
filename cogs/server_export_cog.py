"""Council-only private inventory of Novus server configuration and permissions."""
import asyncio
import io
import json
import os
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path
from datetime import datetime, timezone

import discord
from discord import app_commands
from discord.ext import commands

from novus_roles import ROLE_IDS, STAFF_IDS
from novus_safe_reload import export_lock
from event_mentions import EVENTS_ROLE_ID

GUILD_ID = 1532817291048124466
AUDIT_CHANNEL_IDS = {"general_chat": 1532817292205883514, "general_tickets": 1532957347507601419,
                     "event_planning": 1532825814679289996, "events": 1541481139204784208,
                     "assign_roles": 1532961221698129990}
AUDIT_PERMISSIONS = ("view_channel", "send_messages", "embed_links", "read_message_history",
                     "manage_channels", "manage_roles", "mention_everyone", "send_polls",
                     "create_events", "manage_events", "add_reactions", "manage_messages")
COUNCIL_IDS = frozenset((ROLE_IDS["founder"], ROLE_IDS["council"]))


def authorized(guild_id, role_ids):
    return guild_id == GUILD_ID and bool(COUNCIL_IDS.intersection(role_ids))


def snowflake(value):
    return str(value) if value is not None else None


def enabled_permissions(permissions):
    return sorted(name for name, enabled in permissions if enabled)


def role_record(role):
    tags = role.tags
    return {
        "id": str(role.id), "name": role.name, "position": role.position,
        "color": str(role.color), "managed": role.managed,
        "mentionable": role.mentionable, "hoist": role.hoist,
        "permissions": enabled_permissions(role.permissions),
        "permission_bits": str(role.permissions.value),
        "bot_id": snowflake(getattr(tags, "bot_id", None)),
    }


def channel_record(channel):
    # Role and member overrides are configuration; never include message content.
    overwrites = []
    for target, overwrite in channel.overwrites.items():
        if not (isinstance(target, discord.Role) or getattr(target, "type", None) is discord.Role):
            continue
        allow, deny = overwrite.pair()
        overwrites.append({
            "role_id": str(target.id),
            "allow": enabled_permissions(allow),
            "deny": enabled_permissions(deny),
        })
    return {
        "id": str(channel.id), "name": channel.name, "type": str(channel.type),
        "category_id": snowflake(getattr(channel, "category_id", None)),
        "position": channel.position,
        "role_overwrites": sorted(overwrites, key=lambda item: item["role_id"]),
    }


def build_export(guild, requester, bot_member, channels=None):
    # Only configuration visible to both the requester and the bot.
    channels = [
        c for c in (guild.channels if channels is None else channels)
        if c.permissions_for(requester).view_channel
        and c.permissions_for(bot_member).view_channel
    ]
    bot_role_ids = {r.id for r in bot_member.roles}
    return {
        "schema_version": 3,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "guild": {"id": str(guild.id), "name": guild.name},
        "scope": "Council-only configuration, including explicit channel permission overwrites. No member directory, messages, threads, or topics.",
        "roles": [role_record(r) for r in reversed(guild.roles)],
        "channels": [channel_record(c) for c in channels],
        "emojis": [
            {"id": str(e.id), "name": e.name, "animated": e.animated,
             "available": e.available, "markup": f"<{'a' if e.animated else ''}:{e.name}:{e.id}>",
             "allowed_role_ids": [str(r.id) for r in e.roles]}
            for e in guild.emojis
        ],
        "stickers": [{"id": str(s.id), "name": s.name, "format": str(s.format)}
                     for s in guild.stickers],
        "sync_bot": {
            "id": str(bot_member.id), "role_ids": sorted(str(i) for i in bot_role_ids),
            "permissions": enabled_permissions(bot_member.guild_permissions),
            "top_role_id": str(bot_member.top_role.id),
        },
    }


def read_link_snapshot(db_path, guild_id):
    """Read both tables from one consistent, read-only SQLite snapshot."""
    uri = Path(db_path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=10)) as conn:
        conn.execute("BEGIN")
        result = {}
        for table, key in (("links", "primary"), ("alt_links", "alternates")):
            for did, rsn, wom_id in conn.execute(
                f"SELECT discord_id,rsn,wom_id FROM {table} WHERE guild_id=?", (guild_id,)
            ):
                item = result.setdefault(int(did), {"primary": [], "alternates": []})
                item[key].append({"rsn": rsn, "wom_id": snowflake(wom_id)})
        for item in result.values():
            for key in ("primary", "alternates"):
                item[key].sort(key=lambda row: (str(row["rsn"]).casefold(), row["wom_id"] or ""))
        return result


def roster_inventory(members, links):
    rows = []
    seen = set()
    for member in members:
        if member.id in seen:
            raise ValueError("Duplicate member in fetched roster")
        seen.add(member.id)
        role_ids = {r.id for r in member.roles}
        full = ROLE_IDS["member"] in role_ids
        trial = ROLE_IDS["trial member"] in role_ids
        if member.bot or not (full or trial):
            continue
        linked = links.get(member.id, {"primary": [], "alternates": []})
        rows.append({
            "discord_id": str(member.id), "display_name": member.display_name,
            "nickname": member.nick,
            "member": full, "trial_member": trial,
            "events_role": EVENTS_ROLE_ID in role_ids,
            "roles": [{"id": str(r.id), "name": r.name} for r in member.roles],
            "linked_primary": linked["primary"], "linked_alternates": linked["alternates"],
        })
    rows.sort(key=lambda row: (row["display_name"].casefold(), row["discord_id"]))
    def coverage(group):
        assigned = sum(row["events_role"] for row in group)
        return {"total": len(group), "with_events": assigned, "without_events": len(group)-assigned}
    return {
        "source": "Fresh Discord member enumeration; Sync local link records (not live WOM verification)",
        "fetched_guild_members": len(seen),
        "events_role_id": str(EVENTS_ROLE_ID),
        "events_coverage": {"all_eligible": coverage(rows),
                            "member": coverage([r for r in rows if r["member"]]),
                            "trial_member": coverage([r for r in rows if r["trial_member"]])},
        "members": rows,
    }


async def add_roster_inventory(data, guild, db_path):
    if guild.id != GUILD_ID:
        raise ValueError("Unexpected guild")
    if any(guild.get_role(rid) is None for rid in (ROLE_IDS["member"], ROLE_IDS["trial member"], EVENTS_ROLE_ID)):
        raise ValueError("Canonical membership or Events role unavailable")
    members = [member async for member in guild.fetch_members(limit=None)]
    # Refuse a partial inventory rather than claiming everyone was counted.
    if guild.member_count is None or len(members) != guild.member_count:
        raise ValueError("Member enumeration count differs from guild count; retry")
    links = await asyncio.to_thread(read_link_snapshot, db_path, guild.id)
    data["member_roster"] = roster_inventory(members, links)
    data["schema_version"] = 4
    data["scope"] = ("Council-only configuration and eligible Member/Trial Member roster, "
                     "including assigned roles and Sync-linked RSNs. No messages, threads or topics.")
    # Reuse the same complete member enumeration; fetch authoritative role
    # catalogue once. A failed recovery inventory never implies zero holdings.
    from rank_recovery_snapshot import build_snapshot, verify_snapshot
    try:
        roles = await guild.fetch_roles()
        if guild.member_count != len(members):
            raise ValueError("Roster changed while capturing roles")
        snapshot = build_snapshot(guild.id, guild.member_count, members, roles)
        verify_snapshot(snapshot)
        data["rank_recovery_snapshot"] = snapshot
    except (discord.HTTPException, ValueError):
        data["rank_recovery_snapshot"] = None
    return data


def permission_summary(permissions):
    return {name: bool(getattr(permissions, name, False)) for name in AUDIT_PERMISSIONS}


async def fetch_export_channels(guild):
    """Retain supported channels even if Discord introduces an unknown type."""
    try:
        return await guild.fetch_channels(), {}
    except discord.InvalidData:
        # The public API converts the entire response at once. Reuse its
        # channel factory on the fresh raw inventory, not stale cached channels.
        from discord.channel import _guild_channel_factory
        raw = await guild._state.http.get_all_guild_channels(guild.id)
        channels = []
        unsupported = Counter()
        seen = set()
        for item in raw:
            ident = int(item["id"])
            if ident in seen:
                raise ValueError("Duplicate channel in fresh inventory")
            seen.add(ident)
            factory, _ = _guild_channel_factory(item["type"])
            if factory is None:
                # Do not export private names, IDs or permissions whose
                # visibility cannot be checked by the library.
                unsupported[str(item["type"])] += 1
                continue
            channels.append(factory(guild=guild, state=guild._state, data=item))
        return channels, dict(unsupported)


async def build_permission_audit(guild, requester, bot_member):
    """Fresh channel inventory, explicitly accounting for unsupported types."""
    channels, unsupported = await fetch_export_channels(guild)
    data = build_export(guild, requester, bot_member, channels)
    records = {record["id"]: record for record in data["channels"]}
    targets = {key: [c for c in channels if c.id == cid]
               for key, cid in AUDIT_CHANNEL_IDS.items()}
    audit_ids = {c.id for matches in targets.values() if len(matches) == 1 for c in matches}
    staff_ids = STAFF_IDS | {ROLE_IDS["event coordinator"]}
    resolved = {}
    for channel in channels:
        record = records.get(str(channel.id))
        if record is None:
            continue
        record["bot_effective_permissions"] = permission_summary(channel.permissions_for(bot_member))
        record["bot_effective_permission_bits"] = str(channel.permissions_for(bot_member).value)
        record["role_effective_permissions"] = [
            {"role_id": str(role.id), "name": role.name, "managed": role.managed,
             "administrator": role.permissions.administrator,
             "permission_bits": str(channel.permissions_for(role).value),
             **permission_summary(channel.permissions_for(role))}
            for role in guild.roles
        ]
        record["member_overwrites"] = []
        for target, overwrite in channel.overwrites.items():
            target_type = getattr(target, "type", None)
            if isinstance(target, discord.Role) or target_type is discord.Role:
                continue
            allow, deny = overwrite.pair()
            member = target if isinstance(target, discord.Member) else None
            if member is None and target_type is discord.Member:
                member = guild.get_member(target.id)
                # Resolve explicit uncached targets on release-critical channels only.
                # Avoid a server-wide member enumeration or many per-member requests.
                if member is None and channel.id in audit_ids:
                    if target.id not in resolved:
                        try:
                            resolved[target.id] = await guild.fetch_member(target.id)
                        except discord.HTTPException:
                            resolved[target.id] = None
                    member = resolved[target.id]
            record["member_overwrites"].append({
                "target_id": str(target.id),
                "target_type": "member" if member is not None or target_type is discord.Member else "unresolved",
                "allow": enabled_permissions(allow), "deny": enabled_permissions(deny),
                "is_sync_bot": target.id == bot_member.id,
                "is_event_staff": (any(role.id in staff_ids for role in member.roles) if member is not None else None),
                "effective_permissions": (permission_summary(channel.permissions_for(member)) if member is not None else None),
                "effective_permission_bits": (str(channel.permissions_for(member).value) if member is not None else None),
            })
        record["member_overwrites"].sort(key=lambda item: item["target_id"])
    data["event_workflow_channels"] = {
        key: ({"status": "missing_or_ambiguous", "match_count": len(matches)}
              if len(matches) != 1 else
              {"status": "ok" if str(matches[0].id) in records else "not_visible",
               "channel_id": str(matches[0].id)})
        for key, matches in targets.items()
    }
    data["channel_inventory"] = {
        "fetched": len(channels) + sum(unsupported.values()), "exported": len(records),
        "not_visible_to_both": len(channels) - len(records),
        "unsupported_channel_types": unsupported,
        "unsupported_count": sum(unsupported.values()),
    }
    return data


class ServerExportCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="serverexport", description="Privately export Novus configuration and member roster for Council.")
    @app_commands.guild_only()
    @app_commands.checks.cooldown(1, 60.0, key=lambda i: (i.guild_id, i.user.id))
    async def serverexport(self, interaction: discord.Interaction):
        lock = export_lock(self.bot)
        if lock.locked():
            return await interaction.response.send_message("An export or maintenance reload is running; retry shortly.", ephemeral=True)
        async with lock:
            await self._serverexport(interaction)

    async def _serverexport(self, interaction: discord.Interaction):
        guild = interaction.guild
        member = interaction.user
        if (guild is None or not isinstance(member, discord.Member)
                or not authorized(guild.id, (r.id for r in member.roles))):
            await interaction.response.send_message("Only Novus Founder or Council may export configuration.", ephemeral=True)
            return
        if guild.me is None:
            await interaction.response.send_message("Bot configuration is not available. Try again later.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        # Recheck the requester against the live guild before returning any private configuration.
        member = await guild.fetch_member(member.id)
        if not authorized(guild.id, (r.id for r in member.roles)):
            await interaction.followup.send("Founder or Council authorization is no longer present.", ephemeral=True)
            return
        bot_member = await guild.fetch_member(self.bot.user.id)
        data = await build_permission_audit(guild, member, bot_member)
        db_path = Path(os.getenv("NOVUS_DATA_DIR") or Path(__file__).resolve().parents[1]) / "wom_multi.db"
        await add_roster_inventory(data, guild, db_path)
        # Authorization may change during the full member fetch.
        member = await guild.fetch_member(member.id)
        if not authorized(guild.id, (r.id for r in member.roles)):
            await interaction.followup.send("Founder or Council authorization is no longer present.", ephemeral=True)
            return
        coverage = data["member_roster"]["events_coverage"]["all_eligible"]
        filename = "novus-server-config.json"
        summary = (
            f"**Novus configuration export**\n"
            f"{len(data['roles'])} roles • {len(data['channels'])} visible channels • "
            f"{len(data['emojis'])} emojis • {len(data['stickers'])} stickers\n"
            f"Events role: {coverage['with_events']}/{coverage['total']} Members and Trials\n"
            "Council only. Includes member roles, linked RSNs and explicit permission overrides; keep private."
        )
        if data.get("rank_recovery_snapshot") is None:
            summary += "\nRank recovery snapshot unavailable; retry before a rank migration."
        omitted = data["channel_inventory"]["unsupported_count"]
        if omitted:
            summary += f"\n{omitted} unsupported channel(s) omitted; member roster unaffected."
        payload = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
        if len(payload) > guild.filesize_limit:
            # Do not silently truncate or send private data elsewhere.
            await interaction.followup.send("Complete configuration exceeds this server’s attachment limit; no partial export was sent.", ephemeral=True)
            return
        with io.BytesIO(payload) as buffer:
            attachment = discord.File(buffer, filename=filename)
            try:
                await interaction.followup.send(
                    summary,
                    file=attachment, ephemeral=True,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            finally:
                attachment.close()

    @serverexport.error
    async def serverexport_error(self, interaction: discord.Interaction, error):
        if isinstance(error, app_commands.CommandOnCooldown):
            message = "Please wait a minute between configuration exports."
        else:
            message = "Configuration export failed. Contact Council if the issue persists."
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)


async def setup(bot):
    await bot.add_cog(ServerExportCog(bot))
