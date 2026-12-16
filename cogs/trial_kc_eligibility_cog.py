"""Trial pathway classification and RPP progress; KC eligibility appears in the consolidated trial report."""
import asyncio
import datetime as dt
import json
import time
import logging
import os
import sqlite3
from contextlib import closing
from urllib.parse import quote
from zoneinfo import ZoneInfo

import discord
from novus_artwork import novus_icon_url
from discord import app_commands
from discord.ext import commands, tasks

from novus_roles import ROLE_IDS, TRIAL_HUB_ID, MOD_CHAT_ID, canonical_role_names
from common import WOM_API_KEY, sanitize_rsn, find_primary_wom_membership
from rpp_progress import (RPP_KC, rpp_progress, RPP_ALL_CA_KEY, RPP_REVIEW_KEY,
                          current_completion_notice_keys)
from novus_logging import check, notice, STATUS_X, STATUS_WARNING
from cogs.application_cog import GUILD, CATEGORY, TEST_CHANNEL, RAIDS, EXTRAS, APPLICATION_OPTIONS, DETAILS_TITLES, extract, primary_name, is_staff, trial_vouch_records, applicant_ca_context
from cogs.vouches_cog import is_trial, get_vouches
from trial_policy import kc_qualification, trial_deadline, RPP_GUIDANCE, KC_GUIDANCE, RAID_TRIAL_DAYS, PATHWAY_NAMES, REQUIRED_VOUCHES, TRIAL_HUB_URL, pathway_guidance

logger = logging.getLogger("WOMBot")
HUB = TRIAL_HUB_ID
ET = ZoneInfo("America/New_York")

# Only the known full-membership roles are removed, never staff or unrelated roles.
FULL_MEMBERSHIP_ROLE_IDS = frozenset(ROLE_IDS[name] for name in (
    "member", "squire", "duellist", "inquisitor", "expert", "knight", "paladin",
    "challenger", "vanguard", "paragon", "master", "grandmaster", "infernal", "raid elder", "clan friend",
))

def trial_pathway_advice(payload):
    """Reuse applicant heuristics without modifying the staff-selected pathway."""
    if not payload:
        return "WOM snapshot unavailable.", f"{STATUS_WARNING} Insufficient data for a recommendation."
    values = payload.get("values", {})
    total, qualified = kc_qualification(values)
    observed = [values.get(k) for _, k in RAIDS if type(values.get(k)) is int and values[k] >= 0]
    raid_text = (f"{total:,}" if len(observed) == len(RAIDS) else f"At least {total:,}") if observed else "Unverified"
    ca, guide = applicant_ca_context(values, payload.get("runeprofile"))
    ca_line = ca.splitlines()[0]
    summary = f"**Raid KC:** {raid_text}\n{ca_line}"
    if qualified:
        return summary, f"{check()} Direct-entry KC requirements met ({qualified}). Review full membership eligibility."
    return summary, guide.splitlines()[0]

def rpp_pathway_notice(member_id,deadline):
    return (f"<@{member_id}> {check()} **Trial Pathway Updated**\n"
            "You've been switched to the **Raid Prep Program (RPP)**. Existing KC and completed CAs carry over.\n\n"
            f"**New deadline:** <t:{int(deadline.timestamp())}:D>\n\n"
            + "\n".join((RPP_GUIDANCE+" • "+KC_GUIDANCE).split(" • "))
            + "\n-# Enable `RuneProfile` and open Combat Achievements and Collection Log in-game to sync.")

def db():
    return sqlite3.connect("wom_multi.db", timeout=5)

def initialize():
    with closing(db()) as conn, conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS trial_kc_pathways (
            episode_id INTEGER PRIMARY KEY, pathway TEXT NOT NULL, staff_id INTEGER NOT NULL)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS trial_kc_notifications (
            episode_id INTEGER PRIMARY KEY, message_id INTEGER NOT NULL)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS trial_kc_start_dates (
            episode_id INTEGER PRIMARY KEY, started_at TEXT NOT NULL, staff_id INTEGER NOT NULL)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS trial_raid_command_events (
            message_id INTEGER PRIMARY KEY, channel_id INTEGER NOT NULL,
            discord_id INTEGER NOT NULL, staff_id INTEGER NOT NULL,
            sent_at TEXT NOT NULL, episode_id INTEGER)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS trial_rpp_notices (
            episode_id INTEGER NOT NULL, event_key TEXT NOT NULL, message_id INTEGER NOT NULL,
            PRIMARY KEY(episode_id,event_key))""")
        conn.execute("""CREATE TABLE IF NOT EXISTS trial_rpp_daily_checks (
            episode_id INTEGER NOT NULL, day TEXT NOT NULL,
            PRIMARY KEY(episode_id,day))""")
        conn.execute("""CREATE TABLE IF NOT EXISTS trial_rpp_snapshots (
            episode_id INTEGER PRIMARY KEY, checked_at TEXT NOT NULL, payload TEXT NOT NULL)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS trial_kc_weeks (
            week TEXT PRIMARY KEY, checked_at TEXT NOT NULL)""")

def rpp_benchmark_icon(kc, minimum, upper):
    """Status of KC benchmark only; CA evidence remains separate."""
    if type(kc) is not int or kc < 0:
        return STATUS_WARNING
    if kc >= upper:
        return check()
    if kc < minimum:
        return STATUS_X
    return STATUS_WARNING

def rpp_display_fields(values, progress, parsed, *, profile_missing=False, show_ca_total=True):
    """One presentation standard for personal and staff RPP progress embeds."""
    known=[values.get(key) for _,key in RAIDS]
    valid=[kc for kc in known if type(kc) is int and kc>=0]
    total=f"{sum(valid):,}" if valid else "Unverified"
    if valid and len(valid)!=len(known):
        total+=" confirmed (partial)"
    fmt=lambda kc:f"{kc:,}" if type(kc) is int and kc>=0 else "?"
    boss_lines=[]
    for boss in progress["kc"]:
        low,high=boss["minimum"],boss["upper"]
        target=str(low) if low==high else f"{low}–{high}"
        boss_lines.append(f"{rpp_benchmark_icon(boss['kc'],low,high)} {boss['name']}: {fmt(boss['kc'])}/{target}")
    if parsed:
        tier,points=parsed
        profile=f"{tier} Tier CA - {points:,} points" if tier else f"CA tier not reached - {points:,} points"
    else:
        profile=f"{STATUS_WARNING} Profile not found. Sync RuneProfile." if profile_missing else f"{STATUS_WARNING} CA data unverified. Sync RuneProfile."
    verified=all(t["status"] in ("complete","incomplete") for t in progress["ca"])
    completed=progress["ca_completed"]
    ca_total=progress["ca_total"]
    ca_text=f"{completed}/{ca_total}" if verified else f"{completed}/{ca_total} confirmed (partial)"
    ca_lines=[f"{check() if t['status']=='complete' else STATUS_X if t['status']=='incomplete' else STATUS_WARNING} {t['name']}" for t in progress["ca"]]
    return [
        (f"Raid KC - {total}","\n".join(f"{name}: {fmt(values.get(key))}" for name,key in RAIDS),True),
        ("RPP Boss Progress","\n".join(boss_lines),True),
        ("RuneProfile",f"{profile}\nRequired CAs: **{ca_text}**" if show_ca_total else profile,False),
        ("Required CA Tasks","\n".join(ca_lines),False),
    ]

def add_rpp_display_fields(embed, values, progress, parsed, *, profile_missing=False, show_ca_total=True):
    for name,value,inline in rpp_display_fields(values,progress,parsed,profile_missing=profile_missing,show_ca_total=show_ca_total):
        embed.add_field(name=name,value=value,inline=inline)

def episode(member_id):
    with closing(db()) as conn:
        conn.row_factory = sqlite3.Row
        return conn.execute("""SELECT * FROM trial_analytics_episodes
            WHERE guild_id=? AND discord_id=? AND ended_at IS NULL""", (GUILD, member_id)).fetchone()

def saved_pathway(episode_id):
    with closing(db()) as conn:
        row = conn.execute("SELECT pathway FROM trial_kc_pathways WHERE episode_id=?", (episode_id,)).fetchone()
    return row[0] if row else None

class TrialKCEligibilityCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        initialize()
        from trial_lifecycle import init as init_lifecycle
        init_lifecycle()
        self._audit_cache = None
        self._preview_done = False
        self.pathway_maintenance.start()
        self.rpp_daily.start()

    def cog_unload(self):
        self.pathway_maintenance.cancel()
        self.rpp_daily.cancel()

    @app_commands.command(name="rpp", description="Check your personal Raid Prep Program progress")
    @app_commands.checks.cooldown(1, 60.0, key=lambda i: (i.guild_id, i.user.id))
    async def rpp(self, interaction: discord.Interaction):
        if interaction.guild_id != GUILD or not isinstance(interaction.user,discord.Member):
            await interaction.response.send_message("Use this command in the Novus Discord server.",ephemeral=True)
            return
        member=interaction.user
        if not is_trial(member):
            await interaction.response.send_message("This command is reserved for current Trial Members.",ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True,thinking=True)
        try:
            payload=await self.wom_payload(member)
            if not payload or not payload.get("name"):
                await interaction.followup.send(f"{STATUS_WARNING} Your WOM account or snapshot could not be verified. Check your RSN and update your profile on Wise Old Man, then try again.",ephemeral=True)
                return
            # Same shared, rate-limited RuneProfile endpoint and RPP task matching
            # as the daily RPP progress checks; no role or pathway modifications.
            rp=self.bot.get_cog("RuneProfileCog")
            task_data=None
            if rp:
                try:
                    task_data=await rp.task_data(payload["name"])
                except Exception:
                    logger.exception("Personal RPP CA lookup unavailable member=%s",member.id)
            progress=rpp_progress(payload.get("values"),task_data)
            values=payload.get("values",{})
            pathway,start,deadline=await self.trial_timing(interaction.guild,member) if is_trial(member) else (None,None,None)
            description=member.mention
            if pathway=="rpp":
                description+="\n**Pathway:** Raid Prep Program"
                description+=f"\n**Deadline:** <t:{int(deadline.timestamp())}:D>" if deadline else "\n**Deadline:** Awaiting verification"
            else:
                description+="\nPersonal RPP checklist"
            all_kc=all(t["status"]=="baseline_met" for t in progress["kc"])
            all_ca=progress["ca_completed"]==progress["ca_total"]
            embed=discord.Embed(title="Novus RPP | Your Progress",description=description,
                color=discord.Color.green() if all_kc and all_ca else discord.Color(0x00A8E1),timestamp=dt.datetime.now(dt.timezone.utc))
            from cogs.runeprofile_cog import parse_tasks
            add_rpp_display_fields(embed,values,progress,parse_tasks(task_data),show_ca_total=False)
            embed.set_thumbnail(url=novus_icon_url(interaction.guild))
            if any(t["status"] not in ("complete","incomplete") for t in progress["ca"]):
                embed.add_field(name="RuneLite Setup",value="Install and enable `RuneProfile`. Open Combat Achievements and Collection Log in-game to sync.",inline=False)
            else:
                embed.set_footer(text="Update WOM after tasks; open Combat Achievements and Collection Log to sync RuneProfile.")
            from cogs.trial_progress_cog import LINK
            view=discord.ui.View(timeout=None)
            view.add_item(discord.ui.Button(label="Trial Member Hub",url=TRIAL_HUB_URL))
            view.add_item(discord.ui.Button(label="Apply for Full Membership",url=LINK))
            await interaction.followup.send(embed=embed,view=view,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
        except Exception:
            logger.exception("Personal RPP check failed member=%s",member.id)
            await interaction.followup.send(f"{STATUS_WARNING} Your progress could not be checked right now. Please try again later.",ephemeral=True)

    @rpp.error
    async def rpp_error(self,interaction: discord.Interaction,error: app_commands.AppCommandError):
        if isinstance(error,app_commands.CommandOnCooldown):
            await interaction.response.send_message(f"Try again in {max(1,int(error.retry_after)+1)} seconds. This protects WOM and RuneProfile from repeated requests.",ephemeral=True)
        else:
            logger.error("RPP command error: %s",error)
            if not interaction.response.is_done():
                await interaction.response.send_message("The RPP check could not be completed.",ephemeral=True)

    async def log_trial_assignment(self, guild, actor, member, pathway, deadline, *, converted=False, previous_pathway=None):
        """A short, non-pinging staff audit record, separate from private advice."""
        channel = guild.get_channel(MOD_CHAT_ID)
        if not isinstance(channel, discord.TextChannel) or channel.permissions_for(guild.default_role).view_channel:
            logger.warning("Trial assignment log channel unavailable or not private")
            return False
        try:
            title = "Trial Membership Assigned" if converted or not previous_pathway else "Trial Pathway Updated"
            embed = discord.Embed(title=f"{check()} {title}",
                color=discord.Color.green(),timestamp=dt.datetime.now(dt.timezone.utc))
            lines = [member.mention, f"**Pathway:** {PATHWAY_NAMES[pathway]}"]
            if deadline:
                lines.append(f"**Deadline:** <t:{int(deadline.timestamp())}:D>")
            else:
                lines.append("**Deadline:** Unverified")
            lines.append(f"**Assigned by:** {actor.mention}")
            if converted:
                lines.append("Member → Trial Member")
            elif previous_pathway and previous_pathway != pathway:
                lines.append(f"Previous pathway: {PATHWAY_NAMES.get(previous_pathway, previous_pathway)}")
            embed.description = "\n\n".join(lines)
            embed.remove_footer()
            embed.set_thumbnail(url=novus_icon_url(guild))
            await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
            return True
        except Exception:
            logger.exception("Could not log trial assignment member=%s",member.id)
            return False

    async def wom_trial_start(self, member):
        """Use the linked primary's current Novus in-game join date, never an alt."""
        analytics = self.bot.get_cog("TrialAnalyticsCog")
        sync = self.bot.get_cog("TasksCog")
        if not analytics or not sync:
            return None
        rsn, wid = analytics.account(member)
        if not rsn and wid is None:
            return None
        try:
            group, status = await sync.get_wom_group(25802)
            if status != 200 or not group or group.get("id") != 25802:
                return None
            membership = find_primary_wom_membership(rsn, wid, group.get("memberships"))
            if not membership:
                return None
            from cogs.tasks_cog import get_membership_joined_at
            started = get_membership_joined_at(membership)
            if started is None or started.tzinfo is None or started > dt.datetime.now(dt.timezone.utc):
                return None
            return started.astimezone(ET)
        except Exception:
            logger.exception("Trial WOM join date unavailable member=%s", member.id)
            return None

    @app_commands.command(name="trialpathway", description="Assign a trial pathway or correct an incorrectly approved member")
    @app_commands.choices(pathway=[
        app_commands.Choice(name="KC Progression", value="kc"),
        app_commands.Choice(name="Raid Prep Program", value="rpp"),
        app_commands.Choice(name=f"{PATHWAY_NAMES['raidtrial']} ({REQUIRED_VOUCHES} vouches)", value="raidtrial"),
    ])
    @app_commands.describe(start_date="Optional manual override (YYYY-MM-DD, Eastern); defaults to WOM clan join date",
                           confirm_conversion="True to replace full membership roles with Trial Member")
    async def trialpathway(self, interaction: discord.Interaction, member: discord.Member, pathway: app_commands.Choice[str], start_date: str = "", confirm_conversion: bool = False):
        if interaction.guild_id != GUILD or not is_staff(interaction.user):
            return await notice(interaction, False, "Only Novus staff may assign trial pathways.", ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        guild = interaction.guild
        verify = self.bot.get_cog("VerifyCog")
        analytics = self.bot.get_cog("TrialAnalyticsCog")
        if not verify or not analytics:
            return await notice(interaction, True, "Trial tracking is unavailable; no roles changed.", ephemeral=True)
        converted = False
        changed_roles = False
        start_source = None
        previous_pathway = None
        try:
            async with verify.lock(member):
                actor = await guild.fetch_member(interaction.user.id)
                member = await guild.fetch_member(member.id)
                names = canonical_role_names(member)
                if not is_staff(actor) or member.bot or is_staff(member) or member.id == guild.owner_id:
                    raise ValueError("Select a non-staff Novus member or Trial Member.")
                converted = "member" in names
                if not converted and not is_trial(member):
                    raise ValueError("Select a full Member or current Trial Member.")
                if converted and not confirm_conversion:
                    raise ValueError("This is a full Member. Set confirm_conversion to True to confirm the membership correction.")
                if converted and "verified" not in names:
                    raise ValueError("The member must be Verified before conversion. No roles changed.")
                started = None
                if start_date:
                    try:
                        started = dt.datetime.combine(dt.date.fromisoformat(start_date), dt.time(), tzinfo=ET)
                        if started > dt.datetime.now(ET):
                            raise ValueError
                    except (TypeError, ValueError, AttributeError):
                        raise ValueError("Use a verified start date (YYYY-MM-DD) that is not in the future.")
                    start_source = "Staff override"
                else:
                    started = await self.wom_trial_start(member)
                    if started is not None:
                        start_source = "WOM clan join"
                from cogs.trial_analytics_cog import begin
                async with analytics.lock(member.id):
                    row = episode(member.id)
                    if row:
                        previous_pathway = saved_pathway(row["episode_id"])
                    if converted:
                        if row and not is_trial(member):
                            raise ValueError("An earlier trial is still being reconciled. No roles changed; retry once tracking is current.")
                        trial_role = guild.get_role(ROLE_IDS["trial member"])
                        removed = [r for r in member.roles if r.id in FULL_MEMBERSHIP_ROLE_IDS]
                        if (not trial_role or not guild.me or not guild.me.guild_permissions.manage_roles
                                or member.top_role >= guild.me.top_role or trial_role.managed
                                or trial_role >= guild.me.top_role
                                or any(r.managed or r >= guild.me.top_role for r in removed)):
                            raise ValueError("The bot cannot safely change this member's roles. No roles changed.")
                        # One role update, retaining unrelated roles, verification and RSN/tenure records.
                        retained = [r for r in member.roles if not r.is_default() and r.id not in FULL_MEMBERSHIP_ROLE_IDS]
                        if trial_role not in retained:
                            retained.append(trial_role)
                        await member.edit(roles=retained, reason=f"Novus trial membership correction by {actor.id}: {pathway.value}")
                        changed_roles = True
                        member = await guild.fetch_member(member.id)
                        if not is_trial(member) or any(r.id in FULL_MEMBERSHIP_ROLE_IDS for r in member.roles) or ROLE_IDS["verified"] not in {r.id for r in member.roles}:
                            raise RuntimeError("Trial role correction could not be confirmed")
                        if not row:
                            rsn, wid = analytics.account(member)
                            row = begin(member.id, rsn, wid, "role_event")
                    if row is None:
                        raise ValueError("Trial tracking has not initialized for this member yet. Try again shortly.")
                    if converted and started is None and "trial member" not in names:
                        started = dt.datetime.fromisoformat(row["started_at"])
                        start_source = "Trial role assignment (WOM date unavailable)"
                    elif started is None:
                        start_source = "Existing trial timing (WOM date unavailable)"
                    with closing(db()) as conn, conn:
                        if started:
                            conn.execute("INSERT OR REPLACE INTO trial_kc_start_dates VALUES (?,?,?)",
                                         (row["episode_id"], started.isoformat(), actor.id))
                        conn.execute("INSERT OR REPLACE INTO trial_kc_pathways VALUES (?,?,?)",
                                     (row["episode_id"], pathway.value, actor.id))
            from trial_lifecycle import mark_dirty
            mark_dirty()
            logger.info("Trial pathway saved member=%s actor=%s pathway=%s converted=%s episode=%s",member.id,actor.id,pathway.value,converted,row["episode_id"])
        except ValueError as exc:
            return await notice(interaction, True, str(exc), ephemeral=True)
        except Exception:
            logger.exception("Trial pathway assignment failed member=%s roles_changed=%s",member.id,changed_roles)
            return await notice(interaction, True, "Could not finish the assignment. Check the member's roles and retry if needed; the pathway was not confirmed.", ephemeral=True)

        # The selected pathway is already saved. External lookup failures or
        # recommendations never change it, grant full membership, or block it.
        embed = discord.Embed(title="Novus | Trial Pathway Assigned",
            description=f"{check()} {member.mention}\n**Pathway:** {pathway.name}",
            color=discord.Color.green())
        if converted:
            embed.description += "\nFull membership roles replaced with Trial Member."
        deadline = None
        try:
            _, confirmed_start, deadline = await self.trial_timing(guild,member)
            if confirmed_start:
                embed.description += f"\n**Start:** <t:{int(confirmed_start.timestamp())}:D> ({start_source})"
            else:
                embed.description += f"\n{STATUS_WARNING} Start date unverified; WOM clan join date unavailable."
            if deadline:
                embed.description += f"\n**Deadline:** <t:{int(deadline.timestamp())}:D>"
        except Exception:
            logger.exception("Trial deadline readback unavailable member=%s",member.id)
        logged = await self.log_trial_assignment(guild,actor,member,pathway.value,deadline,
                                                 converted=converted,previous_pathway=previous_pathway)
        if not logged:
            embed.description += f"\n{STATUS_WARNING} Staff log could not be posted."
        try:
            payload = await self.wom_payload(member)
            app = self.bot.get_cog("ApplicationCog")
            if payload and app:
                payload = await app.application_ca_evidence(payload["name"],payload,include_qualified=True)
            summary, advice = trial_pathway_advice(payload)
            embed.add_field(name="PvM Assessment", value=summary, inline=False)
            embed.add_field(name="Pathway Recommendation", value=advice, inline=False)
        except Exception:
            logger.exception("Trial pathway advisory lookup failed member=%s",member.id)
            embed.add_field(name="Pathway Recommendation", value=f"{STATUS_WARNING} PvM data unavailable. Your selected pathway remains assigned.",inline=False)
        embed.set_footer(text="Staff selection retained • Recommendations are advisory only")
        await interaction.followup.send(embed=embed,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    # Historical command events remain readable; !trial is informational only.
    async def command_pathway(self, guild, member, row):
        started = await self.verified_start(guild,member,row)
        if started is None:
            return None
        with closing(db()) as conn:
            events = conn.execute("""SELECT message_id, staff_id, sent_at
                FROM trial_raid_command_events
                WHERE discord_id=? AND (episode_id IS NULL OR episode_id=?)
                ORDER BY sent_at DESC""",(member.id,row["episode_id"])).fetchall()
            previous = conn.execute("""SELECT MAX(ended_at) FROM trial_analytics_episodes
                WHERE guild_id=? AND discord_id=? AND episode_id<?""",
                (GUILD,member.id,row["episode_id"])).fetchone()[0]
        cutoff = started - dt.timedelta(days=RAID_TRIAL_DAYS)
        if previous:
            cutoff = max(cutoff,dt.datetime.fromisoformat(previous))
        for mid, staff_id, sent_at in events:
            stamp = dt.datetime.fromisoformat(sent_at)
            if stamp < cutoff or stamp > dt.datetime.now(dt.timezone.utc):
                continue
            with closing(db()) as conn, conn:
                conn.execute("UPDATE trial_raid_command_events SET episode_id=? WHERE message_id=? AND (episode_id IS NULL OR episode_id=?)",
                             (row["episode_id"],mid,row["episode_id"]))
                conn.execute("INSERT OR IGNORE INTO trial_kc_pathways VALUES (?,?,?)",
                             (row["episode_id"],"raidtrial",staff_id))
            return saved_pathway(row["episode_id"])
        return None

    async def pathway(self, guild, member, row):
        override = saved_pathway(row["episode_id"])
        if override:
            return override
        command = await self.command_pathway(guild,member,row)
        if command:
            return command
        # Only use a current, submitted application or explicit staff classification.
        # Never treat the shared Trial Member role as proof of the pathway.
        with closing(db()) as conn:
            submissions = conn.execute("""SELECT s.channel_id,s.response_id,s.submitted_at
                FROM application_form_submissions s
                LEFT JOIN application_final_approvals a ON a.channel_id=s.channel_id AND a.message_id=s.report_id
                WHERE s.applicant_id=? AND s.channel_id!=? AND a.channel_id IS NULL
                ORDER BY s.submitted_at DESC LIMIT 1""", (member.id,TEST_CHANNEL)).fetchall()
            previous = conn.execute("""SELECT 1 FROM trial_analytics_episodes WHERE guild_id=? AND discord_id=? AND episode_id<? LIMIT 1""",
                                    (GUILD,member.id,row["episode_id"])).fetchone()
        if not submissions:
            return None
        cid, mid, submitted = submissions[0]
        if previous and submitted < row["started_at"]:
            return None
        channel = guild.get_channel(cid)
        if not isinstance(channel, discord.TextChannel) or channel.category_id != CATEGORY:
            return None
        try:
            msg = await channel.fetch_message(mid)
        except discord.HTTPException:
            return None
        if msg.author.id != self.bot.user.id or not msg.embeds or msg.embeds[0].title not in DETAILS_TITLES:
            return None
        selected = next((f.value for f in msg.embeds[0].fields if f.name == "Membership Pathway"), None)
        if selected == APPLICATION_OPTIONS["raidtrial"]:
            return "raidtrial"
        if selected in {APPLICATION_OPTIONS[k] for k in ("standard","alternative","rpp","unsure")}:
            # Existing current-trial vouches are a reason to withhold an
            # automatic KC notice unless staff explicitly classifies the trial.
            vouches, _ = trial_vouch_records(member.id)
            return ("rpp" if selected == APPLICATION_OPTIONS["rpp"] else "kc") if not vouches else None
        return None

    async def classify_known_raid_trial(self, guild):
        # Staff identified this current trial by RSN. Bind only once to a
        # unique verified link and active episode, never to future trials.
        with closing(db()) as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS trial_kc_seeded (key TEXT PRIMARY KEY)")
            if conn.execute("SELECT 1 FROM trial_kc_seeded WHERE key='drysimulatr-20261126'").fetchone():
                return
            links = conn.execute("SELECT discord_id,rsn,wom_id FROM links WHERE guild_id=?", (GUILD,)).fetchall()
        matches = [(did,wid) for did,rsn,wid in links if wid and primary_name(rsn) and sanitize_rsn(primary_name(rsn)).casefold()=="drysimulatr"]
        if len(matches)!=1:
            logger.info("Drysimulatr Raid Trial classification pending unique linked RSN")
            return
        member = guild.get_member(matches[0][0])
        row = episode(member.id) if member and is_trial(member) else None
        if not row:
            return
        with closing(db()) as conn, conn:
            conn.execute("INSERT OR IGNORE INTO trial_kc_pathways VALUES (?,?,?)",(row["episode_id"],"raidtrial",0))
            conn.execute("INSERT OR IGNORE INTO trial_kc_seeded VALUES ('drysimulatr-20261126')")
        logger.info("Drysimulatr Raid Trial classified discord=%s episode=%s",member.id,row["episode_id"])

    async def apply_yngasmaster_pathway_change(self, guild):
        """One staff-approved switch for the current RPP episode, not future trials."""
        key = "yngasmaster-kc-20261126"
        with closing(db()) as conn:
            if conn.execute("SELECT 1 FROM trial_kc_seeded WHERE key=?", (key,)).fetchone():
                return
            links = conn.execute("SELECT discord_id,rsn,wom_id FROM links WHERE guild_id=?", (GUILD,)).fetchall()
        matches = [(did,wid) for did,rsn,wid in links if wid and primary_name(rsn) and sanitize_rsn(primary_name(rsn)).casefold()=="yngasmaster"]
        if len(matches) != 1:
            logger.warning("Yngasmaster pathway change pending unique verified link")
            return
        member = guild.get_member(matches[0][0])
        row = episode(member.id) if member and is_trial(member) else None
        if not row:
            return
        start = await self.verified_start(guild, member, row)
        # Match the exact currently reviewed trial, including its original
        # role assignment. Do not apply this decision to a later episode.
        if not start or start.astimezone(ET).date() != dt.date(2026,11,10):
            logger.warning("Yngasmaster pathway change pending verified original trial start")
            return
        with closing(db()) as conn, conn:
            current = conn.execute("SELECT pathway FROM trial_kc_pathways WHERE episode_id=?", (row["episode_id"],)).fetchone()
            if not current or current[0] not in ("rpp","kc"):
                logger.warning("Yngasmaster pathway change skipped: current staff classification differs")
                return
            conn.execute("UPDATE trial_kc_pathways SET pathway='kc' WHERE episode_id=? AND pathway='rpp'", (row["episode_id"],))
            conn.execute("INSERT OR IGNORE INTO trial_kc_seeded VALUES (?)", (key,))
        logger.info("Yngasmaster pathway change verified episode=%s pathway=kc deadline=%s", row["episode_id"],trial_deadline(start,"kc").isoformat())

    async def revise_sirgrotesque_benchmark_icons(self,guild,message_id):
        """Update icons and CA tier wording on the existing audited snapshot."""
        import re
        from novus_roles import MOD_CHAT_ID
        from trial_lifecycle import mark_dirty
        key="sirgrotesque-rpp-raid-heading-20261201-v3"
        with closing(db()) as c,c:
            c.execute("CREATE TABLE IF NOT EXISTS trial_display_revisions (key TEXT PRIMARY KEY, message_id INTEGER NOT NULL)")
            if c.execute("SELECT 1 FROM trial_display_revisions WHERE key=?",(key,)).fetchone():
                return
        channel=guild.get_channel(MOD_CHAT_ID)
        if not isinstance(channel,discord.TextChannel) or channel.permissions_for(guild.default_role).view_channel:
            return
        msg=await channel.fetch_message(message_id)
        if msg.author.id!=self.bot.user.id or not msg.embeds:
            return
        embed=msg.embeds[0].copy()
        if embed.title!="Novus RPP • Pathway Updated" or embed.footer.text!="Novus Sync - Trial Management":
            return
        expected={}
        changed=False
        for i,field in enumerate(embed.fields):
            name=field.name
            value=field.value
            if field.name=="Raid KC":
                lines=value.splitlines()
                match=re.fullmatch(r"\*\*([\d,]+|Unverified) total\*\*",lines[0]) if lines else None
                if match and len(lines)>1:
                    total=match.group(1)
                    if total!="Unverified":
                        total=f"{int(total.replace(',','')):,}"
                        if any(line.endswith(": ?") for line in lines[1:]):
                            total+=" confirmed (partial)"
                    name=f"Raid KC - {total}"
                    value="\n".join(lines[1:])
            elif field.name=="RPP Boss Progress":
                lines=[]
                for line in value.splitlines():
                    m=re.fullmatch(r"([^:\n]+): (\d+|\?)/(\d+)(?:[–-](\d+))?",line)
                    if m:
                        boss_name,kc,minimum,upper=m.groups()
                        icon=rpp_benchmark_icon(None if kc=="?" else int(kc),int(minimum),int(upper or minimum))
                        line=f"{icon} {line}"
                    lines.append(line)
                value="\n".join(lines)
            elif field.name=="RuneProfile":
                lines=value.splitlines()
                if lines:
                    match=re.search(r"Profile (?:found|synced) • (Easy|Medium|Hard|Elite|Master|Grandmaster|No tier) • ([\d,]+) CA points$",lines[0])
                    if match:
                        tier,points=match.groups()
                        points=f"{int(points.replace(',','')):,}"
                        lines[0]=f"{tier} Tier CA - {points} points" if tier!="No tier" else f"CA tier not reached - {points} points"
                        value="\n".join(lines)
            else:
                continue
            expected[i]=(name,value)
            if name!=field.name or value!=field.value:
                embed.set_field_at(i,name=name,value=value,inline=field.inline)
                changed=True
        if not expected:
            return
        if changed:
            await msg.edit(embed=embed,allowed_mentions=discord.AllowedMentions.none())
        confirmed=await channel.fetch_message(message_id)
        if not confirmed.embeds or any(i>=len(confirmed.embeds[0].fields) or (confirmed.embeds[0].fields[i].name,confirmed.embeds[0].fields[i].value)!=pair for i,pair in expected.items()):
            raise RuntimeError("RPP display revision readback mismatch")
        with closing(db()) as c,c:
            c.execute("INSERT OR IGNORE INTO trial_display_revisions VALUES (?,?)",(key,message_id))
        mark_dirty()
        logger.info("RPP tier wording and icons revised in place message=%s",message_id)

    async def revise_rpp_pathway_notice(self,guild,done,hub_notice):
        """Edit the recorded transition notice, never resend an old announcement."""
        if not done or not hub_notice:
            return
        key="sirgrotesque-rpp-command-references-v3"
        with closing(db()) as c,c:
            c.execute("CREATE TABLE IF NOT EXISTS trial_display_revisions (key TEXT PRIMARY KEY, message_id INTEGER NOT NULL)")
            if c.execute("SELECT 1 FROM trial_display_revisions WHERE key=?",(key,)).fetchone():
                return
            owner=c.execute("SELECT discord_id FROM trial_analytics_episodes WHERE episode_id=? AND guild_id=?",(done[1],GUILD)).fetchone()
        if not owner or done[3]!="rpp":
            return
        did=owner[0]
        hub=guild.get_channel(HUB)
        if not isinstance(hub,discord.TextChannel) or hub.id!=HUB or hub.guild.id!=GUILD:
            return
        deadline=dt.datetime.fromisoformat(done[5])
        msg=await hub.fetch_message(hub_notice[0])
        if (msg.author.id!=self.bot.user.id or not msg.content.startswith(f"<@{did}> ")
                or "**Trial Pathway Updated**" not in msg.content or "Raid Prep Program (RPP)" not in msg.content
                or f"<t:{int(deadline.timestamp())}:D>" not in msg.content):
            return
        content=rpp_pathway_notice(did,deadline)
        if msg.content!=content:
            await msg.edit(content=content,allowed_mentions=discord.AllowedMentions.none())
        confirmed=await hub.fetch_message(msg.id)
        if confirmed.author.id!=self.bot.user.id or confirmed.content!=content:
            return
        with closing(db()) as c,c:
            c.execute("INSERT OR IGNORE INTO trial_display_revisions VALUES (?,?)",(key,msg.id))
        logger.info("RPP pathway notice command references verified message=%s",msg.id)

    async def apply_sirgrotesque_rpp_change(self,guild):
        """Council-requested Dec 1 transition; only the verified Nov 14 trial."""
        from trial_lifecycle import init as init_lifecycle, mark_dirty, stamp
        from novus_roles import MOD_CHAT_ID
        from novus_logging import STATUS_WARNING
        key="sirgrotesque-rpp-20261201"
        init_lifecycle()
        with closing(db()) as c,c:
            c.execute("CREATE TABLE IF NOT EXISTS trial_pathway_transitions (key TEXT PRIMARY KEY, episode_id INTEGER NOT NULL, old_pathway TEXT, new_pathway TEXT, changed_at TEXT, deadline TEXT, dm_status TEXT, report_id INTEGER)")
            done=c.execute("SELECT * FROM trial_pathway_transitions WHERE key=?",(key,)).fetchone()
        with closing(db()) as c,c:
            c.execute("CREATE TABLE IF NOT EXISTS trial_pathway_hub_notices (key TEXT PRIMARY KEY, message_id INTEGER NOT NULL)")
            hub_notice=c.execute("SELECT message_id FROM trial_pathway_hub_notices WHERE key=?",(key,)).fetchone()
        if done and done[7]:
            await self.revise_sirgrotesque_benchmark_icons(guild,done[7])
        if done and hub_notice:
            await self.revise_rpp_pathway_notice(guild,done,hub_notice)
        if done and done[6] and done[7] and hub_notice:
            return
        if not guild.chunked:
            await guild.chunk(cache=True)
        if not guild.chunked:
            return
        members=[m for m in guild.members if not m.bot and is_trial(m) and m.display_name.casefold()=="sirgrotesque"]
        if len(members)!=1:
            return
        member=await guild.fetch_member(members[0].id)
        row=episode(member.id) if is_trial(member) else None
        if not row:
            return
        start=await self.verified_start(guild,member,row)
        if not start or start.astimezone(ET).date()!=dt.date(2026,11,14):
            logger.warning("SirGrotesque transition withheld: original trial start not verified")
            return
        eid=row["episode_id"]
        if done and done[1]!=eid:
            return
        # Verify the exact WOM identity before changing the trial.
        payload=await self.wom_payload(member)
        if not payload or sanitize_rsn(str(payload.get("name",""))).casefold()!="sirgrotesque":
            return
        now=dt.datetime.now(dt.timezone.utc)
        if not done:
            if now.astimezone(ET).date()!=dt.date(2026,12,1):
                return
            old=await self.pathway(guild,member,row)
            if old!="kc":
                logger.warning("SirGrotesque transition withheld: pathway=%s",old)
                return
            local=now.astimezone(ET)
            deadline=trial_deadline(local,"rpp")
            base=trial_deadline(start,"rpp")
            with closing(db()) as c,c:
                active=c.execute("SELECT 1 FROM trial_analytics_episodes WHERE episode_id=? AND discord_id=? AND ended_at IS NULL",(eid,member.id)).fetchone()
                current=c.execute("SELECT pathway FROM trial_kc_pathways WHERE episode_id=?",(eid,)).fetchone()
                if not active or (current and current[0]!="kc"):
                    return
                # Retain the original staff classification attribution; the
                # transition ledger separately records this authorized change.
                if not current:
                    owner=os.getenv("BOT_OWNER_ID","")
                    if not owner.isdecimal():
                        return
                    c.execute("INSERT INTO trial_kc_pathways VALUES (?,?,?)",(eid,"rpp",int(owner)))
                else:
                    c.execute("UPDATE trial_kc_pathways SET pathway='rpp' WHERE episode_id=? AND pathway='kc'",(eid,))
                c.execute("INSERT OR REPLACE INTO trial_deadline_extensions VALUES (?,?,?)",(eid,stamp(base),stamp(deadline)))
                c.execute("INSERT INTO trial_pathway_transitions VALUES (?,?,?,?,?,?,NULL,NULL)",(key,eid,old,"rpp",stamp(now),stamp(deadline)))
                c.execute("UPDATE trial_report_refresh SET pending=1,version=version+1 WHERE id=1")
            logger.info("SirGrotesque RPP transition applied episode=%s deadline=%s",eid,deadline.isoformat())
        with closing(db()) as c:
            done=c.execute("SELECT * FROM trial_pathway_transitions WHERE key=?",(key,)).fetchone()
        if not done or await self.pathway(guild,member,row)!="rpp":
            return
        deadline=dt.datetime.fromisoformat(done[5])
        # Confirm the transition is active and refresh the consolidated report
        # before delivering the one-time, member-specific hub announcement.
        if not hub_notice:
            progress_cog=self.bot.get_cog("TrialProgressCog")
            hub=guild.get_channel(HUB)
            if progress_cog and isinstance(hub,discord.TextChannel) and hub.id==HUB and hub.guild.id==GUILD:
                mark_dirty()
                if await progress_cog.publish(force=True):
                    content=rpp_pathway_notice(member.id,deadline)
                    notice_msg=None
                    async for candidate in hub.history(limit=100,after=dt.datetime.fromisoformat(done[4])-dt.timedelta(seconds=1)):
                        if (candidate.author.id==self.bot.user.id and candidate.content.startswith(member.mention+" ") and "**Trial Pathway Updated**" in candidate.content and "Raid Prep Program (RPP)" in candidate.content and f"<t:{int(deadline.timestamp())}:D>" in candidate.content):
                            notice_msg=candidate
                            if candidate.content!=content:
                                await candidate.edit(content=content,allowed_mentions=discord.AllowedMentions.none())
                            break
                    if notice_msg is None:
                        notice_msg=await hub.send(content,allowed_mentions=discord.AllowedMentions(users=[member],roles=False,everyone=False,replied_user=False))
                    confirmed=await hub.fetch_message(notice_msg.id)
                    if confirmed.author.id==self.bot.user.id and confirmed.content==content:
                        with closing(db()) as c,c:
                            c.execute("INSERT OR IGNORE INTO trial_pathway_hub_notices VALUES (?,?)",(key,notice_msg.id))
                        logger.info("SirGrotesque RPP hub notice confirmed message=%s episode=%s",notice_msg.id,eid)
        if not done[6]:
            text=f"**Novus Trial Pathway Updated**\nStaff have moved you to the Raid Prep Program (RPP), giving you a more structured route to full membership. Your new deadline is <t:{int(deadline.timestamp())}:D>. Existing progress counts. `!trial` Requirements • `/rpp` My progress • `!reqs` Membership requirements. Contact staff for mentor guidance."
            try:
                dm=await member.create_dm()
                sent=False
                async for message in dm.history(limit=50,after=dt.datetime.fromisoformat(done[4])-dt.timedelta(seconds=1)):
                    if message.author.id==self.bot.user.id and message.content==text:
                        sent=True
                        break
                if not sent:
                    await dm.send(text,allowed_mentions=discord.AllowedMentions.none())
                status="sent"
            except discord.Forbidden:
                status="blocked"
            with closing(db()) as c,c:
                c.execute("UPDATE trial_pathway_transitions SET dm_status=? WHERE key=?",(status,key))
        if done[7]:
            return
        rp=self.bot.get_cog("RuneProfileCog")
        if not rp:
            return
        summary,profile_status=await rp.request(payload["name"])
        if profile_status not in (200,404):
            return
        tasks_payload=None
        if profile_status==200:
            if not isinstance(summary,dict) or sanitize_rsn(str(summary.get("username",""))).casefold()!="sirgrotesque":
                return
            tasks_payload,task_status=await rp.request(payload["name"],"/combat-achievements/tasks")
            if task_status not in (200,404):
                return
            if task_status!=200:
                tasks_payload=None
        progress=rpp_progress(payload.get("values"),tasks_payload)
        values=payload.get("values",{})
        from cogs.runeprofile_cog import parse_tasks
        parsed=parse_tasks(tasks_payload)
        channel=guild.get_channel(MOD_CHAT_ID)
        if not isinstance(channel,discord.TextChannel) or channel.permissions_for(guild.default_role).view_channel:
            return
        embed=discord.Embed(title="Novus RPP • Pathway Updated",description=f"{member.mention}\nKC Progression → Raid Prep Program\n**Deadline:** <t:{int(deadline.timestamp())}:D>",color=discord.Color.green(),timestamp=now)
        add_rpp_display_fields(embed,values,progress,parsed,profile_missing=profile_status==404)
        embed.add_field(name="WOM Snapshot",value=str(payload.get("snapshot") or "Unverified"),inline=False)
        with closing(db()) as c:
            dm_status=c.execute("SELECT dm_status FROM trial_pathway_transitions WHERE key=?",(key,)).fetchone()[0]
        if dm_status=="blocked":
            embed.add_field(name="DM",value=f"{STATUS_WARNING} Member has DMs disabled.",inline=False)
        embed.set_footer(text="Novus Sync - Trial Management")
        embed.set_thumbnail(url=novus_icon_url(guild))
        msg=None
        async for candidate in channel.history(limit=100,after=dt.datetime.fromisoformat(done[4])-dt.timedelta(seconds=1)):
            if candidate.author.id==self.bot.user.id and candidate.embeds and candidate.embeds[0].title==embed.title and candidate.embeds[0].description==embed.description:
                msg=candidate
                break
        if msg is None:
            msg=await channel.send(embed=embed,allowed_mentions=discord.AllowedMentions.none())
        with closing(db()) as c,c:
            c.execute("UPDATE trial_pathway_transitions SET report_id=? WHERE key=?",(msg.id,key))
        mark_dirty()
        logger.info("SirGrotesque RPP verified report=%s raid_kc=%s profile=%s CAs=%s/%s",msg.id,kc_qualification(values)[0],profile_status,progress["ca_completed"],progress["ca_total"])

    async def verified_start(self, guild, member, row):
        with closing(db()) as conn:
            saved = conn.execute("SELECT started_at FROM trial_kc_start_dates WHERE episode_id=?", (row["episode_id"],)).fetchone()
        if saved:
            return dt.datetime.fromisoformat(saved[0])
        if row["entry_source"] == "role_event":
            return dt.datetime.fromisoformat(row["started_at"])
        # Existing trials may have been discovered late. A real Discord
        # role-add audit entry is required; observation is not assignment.
        if guild.me is None or not guild.me.guild_permissions.view_audit_log:
            return None
        if self._audit_cache is None or time.monotonic()-self._audit_cache[0]>300:
            grants = {}
            try:
                async for event in guild.audit_logs(limit=500, action=discord.AuditLogAction.member_role_update,
                        after=dt.datetime.now(dt.timezone.utc)-dt.timedelta(days=45)):
                    target = getattr(event.target,"id",None)
                    added = getattr(event.after,"roles",())
                    if target and any(r.id == ROLE_IDS["trial member"] for r in added):
                        grants.setdefault(target,event.created_at)
            except discord.HTTPException:
                return None
            self._audit_cache = (time.monotonic(),grants)
        started = self._audit_cache[1].get(member.id)
        if started and member.joined_at and started >= member.joined_at:
            return started
        return None

    async def trial_timing(self, guild, member):
        if member is None or not is_trial(member):
            return None, None, None
        row = episode(member.id)
        if not row:
            return None, None, None
        pathway = await self.pathway(guild,member,row)
        start = await self.verified_start(guild,member,row)
        from trial_lifecycle import effective_deadline
        return pathway, start, effective_deadline(row['episode_id'], trial_deadline(start,pathway))

    async def wom_payload(self, member):
        # Trial eligibility is read-only and does not require in-game clan
        # membership. Prefer stable linked/episode WOM identity; otherwise
        # require a verified RSN or the current staff-confirmed exact RSN.
        row = episode(member.id)
        with closing(db()) as conn:
            saved = conn.execute("SELECT rsn,wom_id FROM links WHERE guild_id=? AND discord_id=?",
                                 (GUILD,member.id)).fetchone()
            cached = conn.execute("SELECT rsn FROM application_kc_cache WHERE guild_id=? AND discord_id=?",
                                  (GUILD,member.id)).fetchone()
        rsn = primary_name(saved[0]) if saved and saved[0] else None
        expected = saved[1] if saved else None
        if row and row["wom_id"] is not None:
            if expected is not None and expected != row["wom_id"]:
                return None
            expected = row["wom_id"]
            rsn = rsn or primary_name(row["rsn"])
        if not rsn and any(r.id == ROLE_IDS["verified"] for r in member.roles):
            rsn = primary_name(cached[0]) if cached else None
            rsn = rsn or primary_name(member.nick)
        # Staff confirmed this specific current trial's exact in-game name.
        # This is not a membership link and grants no roles or clan access.
        if not rsn and member.display_name.casefold()=="sirgrotesque" and row and is_trial(member):
            start = await self.verified_start(member.guild,member,row)
            if start and start.astimezone(ET).date()==dt.date(2026,11,14):
                rsn = "sirgrotesque"
        if not rsn:
            return None
        headers = {"User-Agent":"NovusRoleSync/1.0"}
        if WOM_API_KEY:
            headers["x-api-key"] = WOM_API_KEY
        url = "https://api.wiseoldman.net/v2/players/" + quote(rsn,safe="")
        async with self.bot.http_session.get(url, headers=headers, timeout=20) as response:
            if response.status != 200:
                logger.info("Trial WOM profile unavailable rsn=%s HTTP=%s",rsn,response.status)
                return None
            data = await response.json()
        if expected is not None and data.get("id") != expected:
            return None
        if not any(isinstance(n,str) and sanitize_rsn(n).casefold()==sanitize_rsn(rsn).casefold()
                   for n in (data.get("username"),data.get("displayName"))):
            return None
        if not data.get("latestSnapshot"):
            return None
        result = extract(data)
        bosses = (data['latestSnapshot'].get('data') or {}).get('bosses') or {}
        for _,key,_,_ in RPP_KC:
            kc = (bosses.get(key) or {}).get('kills')
            result['values'][key] = kc if type(kc) is int and kc >= 0 else None
        return result

    async def rpp_member_progress(self, payload):
        """Use the WOM-verified account name and shared rate-limited API client."""
        payload = payload or {}
        rp = self.bot.get_cog("RuneProfileCog")
        name = payload.get("name")
        tasks = await rp.task_data(name) if rp and name else None
        return rpp_progress(payload.get("values"), tasks)

    @tasks.loop(minutes=30)
    async def rpp_daily(self):
        """One daily RPP lookup per active episode, milestone-only notices."""
        guild = self.bot.get_guild(GUILD)
        rp = self.bot.get_cog("RuneProfileCog")
        if not guild or not rp or not guild.me:
            return
        hub = guild.get_channel(HUB)
        if not isinstance(hub,discord.TextChannel) or hub.id!=HUB or hub.guild.id!=GUILD:
            return
        perms = hub.permissions_for(guild.me)
        if not (perms.view_channel and perms.send_messages and perms.embed_links and perms.read_message_history):
            return
        roles = [r for r in guild.roles if r.id == ROLE_IDS["trial member"]]
        if len(roles)!=1:
            return
        day=dt.datetime.now(ET).date().isoformat()
        for member in list(roles[0].members):
            if member.bot or not is_trial(member):
                continue
            try:
                row=episode(member.id)
                if not row or await self.pathway(guild,member,row)!="rpp":
                    continue
                eid=row["episode_id"]
                with closing(db()) as conn:
                    if conn.execute("SELECT 1 FROM trial_rpp_daily_checks WHERE episode_id=? AND day=?",(eid,day)).fetchone():
                        continue
                    seen={r[0] for r in conn.execute("SELECT event_key FROM trial_rpp_notices WHERE episode_id=?",(eid,))}
                # Recover a prior send if Discord accepted it before the DB write.
                prefix=f"Novus RPP • episode {eid} • "
                async for msg in hub.history(limit=100):
                    if msg.author.id!=self.bot.user.id or not msg.embeds:
                        continue
                    footer=msg.embeds[0].footer.text or ""
                    if not footer.startswith(prefix):
                        continue
                    keys=current_completion_notice_keys(footer[len(prefix):].split(","),msg.embeds[0].description)
                    with closing(db()) as conn,conn:
                        conn.executemany("INSERT OR IGNORE INTO trial_rpp_notices VALUES (?,?,?)",[(eid,k,msg.id) for k in keys if k])
                    seen.update(keys)
                payload=await self.wom_payload(member)
                if not payload or not payload.get("name"):
                    continue
                progress=await self.rpp_member_progress(payload)
                with closing(db()) as conn,conn:
                    conn.execute("INSERT OR REPLACE INTO trial_rpp_snapshots VALUES (?,?,?)",
                        (eid,dt.datetime.now(dt.timezone.utc).isoformat(),json.dumps(progress)))
                completed=[t for t in progress["ca"] if t["status"]=="complete"]
                milestones=[("ca"+str(t["id"]),t["name"]) for t in completed]
                all_ca=len(completed)==progress["ca_total"]
                all_kc=all(t["status"]=="baseline_met" for t in progress["kc"])
                if all_ca:
                    milestones.append((RPP_ALL_CA_KEY,"All required Combat Achievements complete"))
                if all_ca and all_kc:
                    milestones.append((RPP_REVIEW_KEY,"Automated CA and KC benchmarks met"))
                new=[(k,n) for k,n in milestones if k not in seen]
                if new and os.getenv("NOVUS_RUNEPROFILE_NOTICES_ENABLED","").lower()=="true":
                    live=await guild.fetch_member(member.id)
                    current=episode(member.id)
                    if not is_trial(live) or not current or current["episode_id"]!=eid or await self.pathway(guild,live,current)!="rpp":
                        continue
                    pathway,start,deadline=await self.trial_timing(guild,live)
                    if pathway!="rpp":
                        continue
                    lines=[f"{check()} {name}" for _,name in new]
                    if deadline:
                        lines.append(f"Trial deadline: <t:{int(deadline.timestamp())}:D>")
                    lines.append(("All automated benchmarks met. Staff review is required." if all_ca and all_kc else "Complete the remaining KC and CA requirements.")+"\n"+RPP_GUIDANCE)
                    title="Novus RPP | Progress Update"
                    if any(k==RPP_REVIEW_KEY for k,_ in new):
                        title="Novus RPP | Ready for Staff Review"
                    embed=discord.Embed(title=title,description=f"{live.mention} • **{len(completed)}/{progress['ca_total']} required CAs**\n\n"+"\n".join(lines),color=discord.Color.green())
                    if any(k==RPP_REVIEW_KEY for k,_ in new):
                        from trial_cp_notice import add_trial_cp_notice,set_notice_status,PENDING_STATES
                        cp_status=await add_trial_cp_notice(embed,self.bot,guild,live,eid,include_lifetime=False)
                        set_notice_status(embed,cp_status,prefix="Novus RPP")
                        if cp_status in PENDING_STATES:
                            embed.description=embed.description.replace("All automated benchmarks met. Staff review is required.","All automated benchmarks met. Complete the remaining CP requirement.")
                    embed.set_footer(text=prefix+",".join(k for k,_ in new))
                    msg=await hub.send(content=live.mention,embed=embed,allowed_mentions=discord.AllowedMentions(users=[live],roles=False,everyone=False,replied_user=False))
                    with closing(db()) as conn,conn:
                        conn.executemany("INSERT OR IGNORE INTO trial_rpp_notices VALUES (?,?,?)",[(eid,k,msg.id) for k,_ in new])
                    logger.info("RPP progress notice episode=%s milestones=%s",eid,[k for k,_ in new])
                # Missing CA sync is not a failed requirement; recheck tomorrow.
                with closing(db()) as conn,conn:
                    conn.execute("INSERT OR IGNORE INTO trial_rpp_daily_checks VALUES (?,?)",(eid,day))
            except Exception:
                logger.exception("RPP progress check failed discord=%s",member.id)

    @rpp_daily.before_loop
    async def before_rpp_daily(self):
        await self.bot.wait_until_ready()
        await asyncio.sleep(75)

    async def preview_sirgrotesque_rpp(self,guild):
        """One-time requested read-only comparison; never changes the trial pathway."""
        rp=self.bot.get_cog("RuneProfileCog")
        if not rp:
            return
        key=f"novus_sirgrotesque_rpp_preview_20261126:{GUILD}"
        sync=self.bot.get_cog("TasksCog")
        if not sync:
            return
        with closing(db()) as conn:
            if sync._one_time_delivery_sent(conn.cursor(),key):
                return
        members=[m for m in guild.members if m.display_name.casefold()=="sirgrotesque" and is_trial(m)]
        if len(members)!=1:
            return
        payload=await self.wom_payload(members[0])
        if not payload or not payload.get("name") or sanitize_rsn(payload["name"]).casefold()!="sirgrotesque":
            return
        name=payload["name"]
        summary,status=await rp.request(name)
        result={"profile_status":status,"name":name,"wom_snapshot":payload.get("snapshot")}
        tasks_payload=None
        if status==200 and isinstance(summary,dict) and sanitize_rsn(str(summary.get("username",""))).casefold()=="sirgrotesque":
            from cogs.runeprofile_cog import parse_tasks
            raw,task_status=await rp.request(name,"/combat-achievements/tasks")
            result["task_status"]=task_status
            result["profile_updated_at"]=summary.get("updatedAt")
            parsed=parse_tasks(raw) if task_status==200 else None
            if parsed:
                result["tier"],result["points"]=parsed
                tasks_payload=raw
                result["completed_tasks"]=sum(1 for t in raw["data"] if isinstance(t,dict) and t.get("completed") is True and t.get("exempt") is False)
        result["rpp"]=rpp_progress(payload.get("values"),tasks_payload)
        logger.info("NOVUS_SIRGROTESQUE_RPP_REVIEW %s",json.dumps(result,ensure_ascii=False))
        if status==404 or (status==200 and result.get("task_status")==200):
            sync._mark_one_time_delivery(key,1)

    async def preview_progress(self, guild):
        """Read-only staff-requested preview. No Discord messages or role changes."""
        trial_roles = [r for r in guild.roles if r.id == ROLE_IDS["trial member"]]
        if len(trial_roles) != 1:
            logger.warning("Trial progress preview: trial role unavailable")
            return
        entries = []
        for member in list(trial_roles[0].members):
            if member.bot or not is_trial(member):
                continue
            entry = {"name":member.display_name}
            try:
                row = episode(member.id)
                pathway, start, deadline = await self.trial_timing(guild,member)
                entry.update(pathway=pathway, start=start.isoformat() if start else None,
                             deadline=deadline.isoformat() if deadline else None)
                if deadline:
                    entry["days_remaining"] = (deadline.date()-dt.datetime.now(ET).date()).days
                if pathway == "raidtrial":
                    entry["vouches"] = len(get_vouches(GUILD,member.id,(row["episode_id"],start,deadline))) if row and start and deadline else None
                    entry["vouches_legacy"] = not bool(row and start and deadline)
                elif pathway in ("kc","rpp"):
                    payload = await self.wom_payload(member)
                    if payload:
                        values = payload["values"]
                        total, qualification = kc_qualification(values)
                        entry.update(raid_kc=total, qualification=qualification, snapshot=payload.get("snapshot"),
                                     inferno=values.get("tzkal_zuk"), colosseum=values.get("sol_heredit"),
                                     raid_values={key:values.get(key) for _,key in RAIDS})
                    else:
                        entry["wom_unavailable"] = True
                if pathway=="rpp":
                    entry["rpp_progress"]=await self.rpp_member_progress(payload)
            except Exception:
                logger.exception("Trial progress preview failed member=%s",member.id)
                entry["error"] = True
            entries.append(entry)
        logger.info("NOVUS_TRIAL_PROGRESS_PREVIEW %s",json.dumps(entries,ensure_ascii=False))

    @tasks.loop(minutes=30)
    async def pathway_maintenance(self):
        await self.bot.wait_until_ready()
        guild = self.bot.get_guild(GUILD)
        if not guild:
            return
        channel = guild.get_channel(HUB)
        if not isinstance(channel,discord.TextChannel) or channel.id!=HUB or channel.guild.id!=GUILD or guild.me is None:
            return
        permissions = channel.permissions_for(guild.me)
        if not (permissions.view_channel and permissions.send_messages and permissions.embed_links and permissions.read_message_history):
            logger.warning("Trial KC eligibility: missing hub permissions")
            return
        await self.classify_known_raid_trial(guild)
        await self.apply_yngasmaster_pathway_change(guild)
        try:
            await self.apply_sirgrotesque_rpp_change(guild)
        except Exception:
            logger.exception("SirGrotesque RPP transition or report delivery failed")
        if not self._preview_done and dt.datetime.now(ET).date() == dt.date(2026,11,26):
            self._preview_done = True
            await self.preview_progress(guild)
        if dt.datetime.now(ET).date() == dt.date(2026,11,26):
            try:
                await self.preview_sirgrotesque_rpp(guild)
            except Exception:
                logger.exception("SirGrotesque RPP read-only preview failed")
        # The scheduled progress report remains unchanged. A completed pathway
        # now also gets one actionable staff review alert per trial episode.
        app=self.bot.get_cog("ApplicationCog")
        vouches=self.bot.get_cog("VouchesCog")
        role=guild.get_role(ROLE_IDS["trial member"])
        if app and vouches and role:
            for member in list(role.members):
                if member.bot or not is_trial(member):continue
                try:
                    row=episode(member.id)
                    if not row:continue
                    pathway=await self.pathway(guild,member,row)
                    from trial_cp_notice import notice_enabled
                    if pathway not in ("kc","rpp") and not (notice_enabled() and pathway=="raidtrial"):continue
                    evidence=await app.graduation_evidence(guild,member)
                    if pathway in ("kc","rpp"):
                        await vouches.notify_pathway_ready(guild,member,evidence)
                    if notice_enabled():
                        await vouches.refresh_completion_notice(guild,member,evidence)
                        if pathway=="rpp" and evidence and evidence.get("graduation") is True:
                            await self.refresh_rpp_cp_notice(guild,channel,member,row["episode_id"])
                except Exception:
                    logger.exception("Trial pathway completion review check failed member=%s",member.id)
        await self.revise_staff_schedule(guild)

    async def refresh_rpp_cp_notice(self,guild,hub,member,eid):
        from trial_cp_notice import add_trial_cp_notice,set_notice_status,PENDING_STATES,notice_content_key
        with closing(db()) as conn:
            row=conn.execute("SELECT message_id FROM trial_rpp_notices WHERE episode_id=? AND event_key=?",(eid,RPP_REVIEW_KEY)).fetchone()
        if not row:
            return
        try:
            message=await hub.fetch_message(row[0])
        except discord.NotFound:
            return
        if message.author.id!=self.bot.user.id or not message.embeds:
            return
        old=message.embeds[0]
        if old.title not in ("Novus RPP | Ready for Staff Review","Novus RPP | Pathway Requirements Met") or not (old.description or "").startswith(member.mention+" •"):
            return
        embed=old.copy()
        state=await add_trial_cp_notice(embed,self.bot,guild,member,eid,include_lifetime=False)
        set_notice_status(embed,state,prefix="Novus RPP")
        pending="All automated benchmarks met. Complete the remaining CP requirement."
        ready="All automated benchmarks met. Staff review is required."
        embed.description=embed.description.replace(ready,pending) if state in PENDING_STATES else embed.description.replace(pending,ready)
        if notice_content_key(embed)!=notice_content_key(old):
            await message.edit(embed=embed,allowed_mentions=discord.AllowedMentions.none())

    async def revise_staff_schedule(self,guild):
        """Update the verified November 26 staff recap once, without pinging."""
        if getattr(self,"_staff_schedule_revised",False):
            return
        channel=guild.get_channel(1532835276567613531)
        if not isinstance(channel,discord.TextChannel) or channel.id!=1532835276567613531 or channel.guild.id!=GUILD or not guild.me:
            return
        if channel.permissions_for(guild.default_role).view_channel:
            return
        try:
            msg=await channel.fetch_message(1575584490414276622)
            if msg.author.id!=self.bot.user.id or not msg.content.startswith("## ✦ Novus Updates • November 26"):
                return
            old_time="every Monday and Thursday at 5 PM ET"
            new_time="every Sunday and Thursday at 2 PM ET"
            old_notice="Eligible KC trials receive a separate eligibility notice; full membership still requires staff approval."
            new_notice="KC eligibility is included in the trial progress report; full membership still requires staff approval."
            content=msg.content.replace(old_time,new_time).replace(old_notice,new_notice)
            if new_time not in content or new_notice not in content:
                return
            if content!=msg.content:
                await msg.edit(content=content,allowed_mentions=discord.AllowedMentions.none())
            self._staff_schedule_revised=True
            logger.info("Trial progress staff schedule recap verified message=%s",msg.id)
        except discord.NotFound:
            self._staff_schedule_revised=True
            logger.warning("Original trial progress staff recap no longer available; no replacement posted")
        except Exception:
            logger.exception("Trial progress staff schedule recap edit failed")

    @pathway_maintenance.before_loop
    async def wait_ready(self):
        await self.bot.wait_until_ready()
        await asyncio.sleep(45)

async def setup(bot):
    await bot.add_cog(TrialKCEligibilityCog(bot))
