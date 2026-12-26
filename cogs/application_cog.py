"""Novus applicant KC screening and staff gear review, separate from approval and tenure."""
import asyncio
import copy
import os
import datetime
from zoneinfo import ZoneInfo
import json
import io
import zipfile
import hashlib
import logging
import re
import sqlite3
import time
from contextlib import closing
from urllib.parse import quote, unquote, urlsplit

import discord
from novus_logging import check, notice, LoggedView, STATUS_X, STATUS_WARNING
from cogs.ticket_access_cog import MEE6_ID, ticket_open_state, ticket_controls, ticket_control_label
from cogs.ticket_introduction import metadata, slug, ticket_name
from discord.ext import commands, tasks

from native_ticket_policy import native_ticket_marker, CYAN, MEMBERSHIP_COMPLETE_PROMPT, format_membership_requirements, format_membership_trial_pathways
from novus_emojis import EMOJIS
from novus_brand_palette import CHAMPAGNE
from trial_ticket_topic import trial_ticket_identity
from novus_artwork import novus_icon_url
from novus_channels import TRANSCRIPT_CHANNEL, WELCOME_CHANNELS, AREA51_CHANNEL, COX_GUIDE_CHANNEL
from novus_roles import ROLE_IDS, canonical_role_names, GUILD_ID, APPLICATION_CATEGORY_ID, STAFF_IDS, MOD_CHAT_ID, TRIAL_HUB_ID
from common import WOM_API_KEY, sanitize_rsn
from rpp_progress import RPP_KC, rpp_progress, rpp_complete
from cogs.vouches_cog import get_vouches, add_vouch_feedback, is_trial, active_vouch_window
from trial_policy import kc_qualification, RAIDS, EXTRAS, STANDARD_RAID_KC, ALTERNATE_RAID_KC, REQUIRED_VOUCHES, RAID_TRIAL_DAYS, TRIAL_MONTHS, PATHWAY_NAMES, TRIAL_REQUIREMENTS, KC_GUIDANCE, RPP_GUIDANCE, STAFF_RAID_GUIDANCE, applicant_guidance, pathway_guidance

logger = logging.getLogger("WOMBot")
GUILD = GUILD_ID
CATEGORY = APPLICATION_CATEGORY_ID
TEST_CHANNEL = 1575015372502081546
NATIVE_TICKET_BACKFILL = 1577846685076422768
STAFF = STAFF_IDS
TRIAL_REFERENCE = (
    ("Doom of Mokhaiotl", "doom_of_mokhaiotl"),
    ("Phosani's Nightmare", "phosanis_nightmare"),
)
REPORT_TITLE = "✦ Novus Applicant Eligibility"
PUBLIC_REPORT_TITLE = "NOVUS | Membership Application"
LEGACY_PUBLIC_REPORT_TITLE = "✦ Novus Application"
PUBLIC_REPORT_FOOTER = "Novus Sync - Application Status"
REPORT_TITLES = (REPORT_TITLE, "Novus Applicant Eligibility", PUBLIC_REPORT_TITLE, LEGACY_PUBLIC_REPORT_TITLE)
DETAILS_TITLE = "✦ Novus Application Details"
DETAILS_TITLES = (DETAILS_TITLE, "Novus Application Details")

APPLICATION_INTRO = """## Thanks for applying to Novus!

Click **Complete Application** to provide your account type, membership option, gear screenshots and how you found us.

-# Your raid KC is retrieved automatically through Wise Old Man."""
APPLICATION_PENDING_TEXT = "Thanks for applying! Select **Complete Application** below to submit your details and gear screenshots."
APPLICATION_SUBMITTED = "**Reviewing application…**\n-# Your details and gear screenshots have been submitted for staff review."
PLUGIN_GUIDANCE = "**RuneLite setup:** Install `Wise Old Man` and `RuneProfile` from the Plugin Hub to keep your KC and Combat Achievements up to date."


def db():
    return sqlite3.connect("wom_multi.db")

def initialize():
    with closing(db()) as conn, conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS council_application_ca_baselines (
            channel_id INTEGER PRIMARY KEY, applicant_id INTEGER NOT NULL, rsn TEXT NOT NULL,
            captured_at TEXT NOT NULL, wom_snapshot TEXT, runeprofile_updated TEXT,
            ca_status TEXT NOT NULL, ca_tier TEXT, ca_points INTEGER, ca_tasks INTEGER,
            metrics_json TEXT NOT NULL)""")
        # Derive categories from existing frozen observations, never current stats.
        for channel_id, raw in conn.execute("SELECT channel_id,metrics_json FROM council_application_ca_baselines").fetchall():
            try:
                metrics=json.loads(raw)
                if isinstance(metrics,dict) and "cape_experience" not in metrics:
                    metrics["cape_experience"]=cape_experience(metrics.get("cape_kc") or {})
                    conn.execute("UPDATE council_application_ca_baselines SET metrics_json=? WHERE channel_id=?",(json.dumps(metrics),channel_id))
            except (ValueError,TypeError,AttributeError):
                logger.warning("Cape category backfill skipped invalid baseline channel=%s",channel_id)
        conn.execute("CREATE TABLE IF NOT EXISTS application_kc_cache (guild_id INTEGER, discord_id INTEGER, rsn TEXT, payload TEXT, PRIMARY KEY(guild_id, discord_id))")
        conn.execute("CREATE TABLE IF NOT EXISTS application_kc_reports (channel_id INTEGER PRIMARY KEY, applicant_id INTEGER, rsn TEXT NOT NULL, message_id INTEGER NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS application_private_eligibility (channel_id INTEGER NOT NULL, report_id INTEGER NOT NULL, embed_json TEXT NOT NULL, PRIMARY KEY(channel_id,report_id))")
        conn.execute("CREATE TABLE IF NOT EXISTS application_gear_reviews (channel_id INTEGER NOT NULL, message_id INTEGER NOT NULL, reviewer_id INTEGER NOT NULL, verified_at TEXT NOT NULL, PRIMARY KEY(channel_id, message_id))")
        conn.execute("""CREATE TABLE IF NOT EXISTS application_approval_journal (
            channel_id INTEGER NOT NULL, report_id INTEGER NOT NULL,
            applicant_id INTEGER NOT NULL, reviewer_id INTEGER NOT NULL,
            pathway TEXT NOT NULL, trial_episode_id INTEGER, rsn TEXT NOT NULL,
            created_at TEXT NOT NULL, PRIMARY KEY(channel_id,report_id))""")
        conn.execute("""CREATE TABLE IF NOT EXISTS application_approval_authorizations (
            channel_id INTEGER NOT NULL, report_id INTEGER NOT NULL,
            required_roles TEXT NOT NULL, forbidden_roles TEXT NOT NULL,
            already_member INTEGER NOT NULL, authorized_at TEXT NOT NULL,
            PRIMARY KEY(channel_id,report_id))""")
        conn.execute("CREATE TABLE IF NOT EXISTS application_final_approvals (channel_id INTEGER NOT NULL, message_id INTEGER NOT NULL, reviewer_id INTEGER NOT NULL, pathway TEXT NOT NULL, approved_at TEXT NOT NULL, PRIMARY KEY(channel_id, message_id))")
        conn.execute("CREATE TABLE IF NOT EXISTS application_trial_offers (channel_id INTEGER NOT NULL, report_id INTEGER NOT NULL, applicant_id INTEGER NOT NULL, staff_id INTEGER NOT NULL, pathway TEXT NOT NULL, requested_at TEXT NOT NULL, episode_id INTEGER, notice_id INTEGER, PRIMARY KEY(channel_id,report_id))")
        conn.execute("CREATE TABLE IF NOT EXISTS application_trial_approval_notices (episode_id INTEGER PRIMARY KEY, message_id INTEGER NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS application_trial_graduations (episode_id INTEGER PRIMARY KEY, applicant_id INTEGER NOT NULL, channel_id INTEGER NOT NULL, report_id INTEGER NOT NULL, pathway TEXT NOT NULL, approved_at TEXT NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS trial_graduation_hub_delivery (episode_id INTEGER PRIMARY KEY, applicant_id INTEGER NOT NULL, approved_at TEXT NOT NULL, message_id INTEGER)")
        conn.execute("CREATE TABLE IF NOT EXISTS application_message_tests (test_key TEXT PRIMARY KEY, message_id INTEGER NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS application_form_submissions (channel_id INTEGER NOT NULL, report_id INTEGER NOT NULL, applicant_id INTEGER NOT NULL, response_id INTEGER NOT NULL, submitted_at TEXT NOT NULL, PRIMARY KEY(channel_id, report_id))")
        conn.execute("CREATE TABLE IF NOT EXISTS application_form_prompts (channel_id INTEGER PRIMARY KEY, message_id INTEGER NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS application_verification_prompts (channel_id INTEGER PRIMARY KEY, message_id INTEGER NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS application_welcome_delivery (channel_id INTEGER NOT NULL, report_id INTEGER NOT NULL, welcome_id INTEGER, PRIMARY KEY(channel_id, report_id))")
        conn.execute("CREATE TABLE IF NOT EXISTS application_inactivity_reminders (channel_id INTEGER PRIMARY KEY, report_id INTEGER NOT NULL, message_id INTEGER NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS application_staff_notices (channel_id INTEGER NOT NULL, report_id INTEGER NOT NULL, message_id INTEGER NOT NULL, PRIMARY KEY(channel_id,report_id))")
        conn.execute("INSERT OR IGNORE INTO bot_stats (key,value) VALUES (?,?)",("application_staff_notices_enabled_at",datetime.datetime.now(datetime.timezone.utc).isoformat()))

def application_staff_notice_text(roles):
    mentions=" ".join(role.mention for role in roles)
    return f"**Application submitted** · {mentions}"


def legacy_application_staff_notice_texts(roles):
    mentions=" ".join(role.mention for role in roles)
    return {
        f"{check()} **Application Ready for Review**\n{mentions}",
        f"{mentions}\n**Reviewing application…**\n-# Application and gear screenshots are ready for review.",
        f"**Reviewing application…**\n{mentions}\n-# Application and gear screenshots are ready for review.",
    }


def form_submission(channel_id, report_id):
    with closing(db()) as conn:
        return conn.execute("SELECT applicant_id, response_id FROM application_form_submissions WHERE channel_id=? AND report_id=?", (channel_id, report_id)).fetchone()

def save_form_submission(channel_id, report_id, applicant_id, response_id):
    with closing(db()) as conn, conn:
        conn.execute("INSERT INTO application_form_submissions VALUES (?, ?, ?, ?, ?)", (channel_id, report_id, applicant_id, response_id, datetime.datetime.now(datetime.timezone.utc).isoformat()))

def move_form_submission(channel_id, report_id, old_response_id):
    with closing(db()) as conn, conn:
        cursor = conn.execute("UPDATE application_form_submissions SET response_id=? WHERE channel_id=? AND report_id=? AND response_id=?", (report_id, channel_id, report_id, old_response_id))
        if cursor.rowcount != 1:
            raise RuntimeError("Application submission changed during migration")


def get_form_prompt(channel_id):
    with closing(db()) as conn:
        row = conn.execute("SELECT message_id FROM application_form_prompts WHERE channel_id=?", (channel_id,)).fetchone()
    return row[0] if row else None

def save_form_prompt(channel_id, message_id):
    with closing(db()) as conn, conn:
        conn.execute("INSERT OR REPLACE INTO application_form_prompts VALUES (?, ?)", (channel_id, message_id))

def form_content(channel_id, report_id):
    # The application card is now the sole prompt; never duplicate its instructions.
    return None

def choose_application_owner(candidate_ids, saved_id=None, topic_id=None, trusted_opening=False):
    """Never infer the applicant from the identity of an invited participant."""
    ids=set(candidate_ids)
    if saved_id is not None:
        if topic_id is not None and topic_id!=saved_id:
            return None
        return saved_id if saved_id in ids else None
    if topic_id is not None:
        if topic_id not in ids:
            return None
        return topic_id if trusted_opening or len(ids)==1 else None
    return next(iter(ids)) if len(ids)==1 else None

async def application_ticket_opening(channel):
    """Use the original configured ticket bot's controls, not a later message."""
    async for message in channel.history(limit=30,oldest_first=True):
        age=(message.created_at-channel.created_at).total_seconds()
        if age>600:
            break
        if age<0 or message.author.id!=MEE6_ID or not message.author.bot:
            continue
        if {"close","delete"}<=ticket_controls(message).keys():
            return message
    return None

def get_report(channel_id):
    with closing(db()) as conn:
        return conn.execute("SELECT applicant_id, rsn, message_id FROM application_kc_reports WHERE channel_id=?", (channel_id,)).fetchone()

def save_report(channel_id, applicant_id, rsn, message_id):
    with closing(db()) as conn, conn:
        conn.execute("INSERT OR REPLACE INTO application_kc_reports VALUES (?, ?, ?, ?)", (channel_id, applicant_id, rsn, message_id))

def compact_eligibility(embed):
    """Display-only cleanup, consistently applied to saved and fresh reviews."""
    embed = embed.copy()
    footer = embed.footer.text or ""
    if footer == "Novus Sync - Eligibility Review":
        embed.remove_footer()
    elif footer.startswith("Novus Sync - Eligibility Review | WOM: "):
        embed.set_footer(text=footer.removeprefix("Novus Sync - Eligibility Review | "))
    if embed.description and any(line.startswith("**Applicant:** <@") for line in embed.description.splitlines()):
        embed.description = "\n".join(line for line in embed.description.splitlines() if not line.startswith("**RSN:** ")).strip()
    rpp_progress_lines = []
    for i in reversed(range(len(embed.fields))):
        field = embed.fields[i]
        if field.name == "Useful Commands":
            embed.remove_field(i)
        elif field.name in ("Combat Achievements", "Combat Achievements & RPP"):
            # RPP progress belongs with the recommendation, without a separate heading.
            for line in field.value.splitlines():
                if line.strip().startswith(("**RPP CAs:**", "**RPP KC:**")):
                    rpp_progress_lines.append(line.strip())
            embed.remove_field(i)
        elif field.name == "Pathway Assessment":
            lines = [line for line in field.value.splitlines()
                     if not line.strip().startswith(("**KC:**", "**RPP:**", "**Trial duration:**", "-# Suggestions require staff confirmation.", "Suggestions require staff confirmation."))]
            lines = [line for line in lines if not re.match(r"^\*\*Raid Trial:\*\* \d+ vouches\b", line.strip())]
            lines = [line.replace(" (no recorded raid KC)", "").replace(" (no recorded raid KC; review other experience)", "") for line in lines]
            lines = [line.split(" • ",1)[0].replace(" (staff discretion)", "") if "Raid Trial" in line and line.startswith(("**Consider:**", "**Suggested:**", "**Recommended:**", "**Recommendation:**")) else line for line in lines]
            lines = [re.sub(r"\bRaid Trial\b(?! vouches)", "Raid Trial vouches", line) if line.startswith(("**Consider:**", "**Suggested:**", "**Recommended:**", "**Recommendation:**")) else line for line in lines]
            if any(line.strip() for line in lines):
                embed.set_field_at(i,name=field.name,value="\n".join(lines).strip(),inline=field.inline)
            else:
                embed.remove_field(i)
    if rpp_progress_lines:
        index = next((i for i,f in enumerate(embed.fields) if f.name=="Pathway Assessment"), None)
        if index is None:
            embed.add_field(name="Pathway Assessment",value="\n".join(dict.fromkeys(rpp_progress_lines)),inline=False)
        else:
            field=embed.fields[index]
            lines=list(dict.fromkeys(field.value.splitlines()+rpp_progress_lines))
            embed.set_field_at(index,name=field.name,value="\n".join(lines),inline=field.inline)
    return embed

def public_status_key(embed):
    """Compare authored content, not Discord-generated CDN/proxy metadata."""
    return (embed.title, embed.description or "", tuple((f.name,f.value,f.inline) for f in embed.fields),
            embed.footer.text or "", embed.color.value if embed.color else None)


def public_report(embed):
    return embed.title in (PUBLIC_REPORT_TITLE, LEGACY_PUBLIC_REPORT_TITLE) or (embed.footer.text or "") == PUBLIC_REPORT_FOOTER

def store_private_eligibility(channel_id, report_id, embed):
    if public_report(embed):
        return
    with closing(db()) as conn, conn:
        conn.execute("INSERT OR REPLACE INTO application_private_eligibility VALUES (?,?,?)", (channel_id, report_id, json.dumps(compact_eligibility(embed).to_dict())))

def private_eligibility(message):
    if not public_report(message.embeds[0]):
        return compact_eligibility(message.embeds[0])
    with closing(db()) as conn:
        row = conn.execute("SELECT embed_json FROM application_private_eligibility WHERE channel_id=? AND report_id=?", (message.channel.id, message.id)).fetchone()
    if row:
        return compact_eligibility(discord.Embed.from_dict(json.loads(row[0])))
    return message.embeds[0].copy()

def application_membership_requirements(guild):
    copy = format_membership_requirements(guild).replace("200+ total raid KC", "200+ KC").replace("100+ total raid KC", "100+ KC")
    intro, separator, options = copy.partition("\n\n")
    return intro + separator + options.replace("\n\n", "\n") + "\n\u200b"


def applicant_status_embed(eligibility, *, submitted=False, approved=False):
    # Allowlist only applicant identity and neutral status; never expose scores,
    # recommendations, vouches, staff assessments, or internal timestamps.
    lines = (eligibility.description or "").splitlines()
    identity = [line for line in lines[:2] if line.startswith("**Applicant:** ")]
    status = next((f.value for f in eligibility.fields if f.name == "Application Status"), "")
    graduated = any(f.name == "Trial Member Graduation" for f in eligibility.fields) and "**Current role:** Trial Member" in (eligibility.description or "") and "**Total Raid KC:**" not in (eligibility.description or "")
    if approved or "approval** complete" in status or "approval complete**" in status:
        text = "Application approved. Welcome to Novus!"
    elif "**Trial membership granted**" in status or "**Current role:** Trial Member" in lines:
        public_trial_lines = [line for line in lines if line in {f"**Pathway:** {label}" for label in PATHWAY_NAMES.values()} or re.fullmatch(r"\*\*Deadline:\*\* (?:<t:\d+:D>|Unavailable)",line)]
        text = "\n".join([f"{check()} **Trial membership granted**", *public_trial_lines])
    elif submitted or graduated or "**Application submitted**" in status or "**Application resubmitted**" in status:
        text = "Thanks! Your application is ready for staff review."
    else:
        text = APPLICATION_PENDING_TEXT
    e = discord.Embed(title=PUBLIC_REPORT_TITLE, description="\n".join(identity) or None, color=discord.Color(CHAMPAGNE))
    e.add_field(name="Application Status", value=text, inline=False)
    if eligibility.thumbnail.url and text != APPLICATION_PENDING_TEXT:
        e.set_thumbnail(url=eligibility.thumbnail.url)
    return e

def redundant_native_application_intro(message, bot_id):
    """Match only the original bot-authored application introduction and archive control."""
    if message.author.id != bot_id or message.webhook_id or message.attachments or len(message.embeds) > 1:
        return False
    embed = message.embeds[0] if message.embeds else None
    controls = [item for row in message.components for item in row.children]
    return (
        (embed is None or (embed.title in ("NOVUS | 📝 Membership Application", "NOVUS | 📋 Membership Application")
                           and embed.description == "Complete your application below for staff review."
                           and not embed.fields and not embed.image.url and not embed.thumbnail.url))
        and len(controls) == 1
        and controls[0].custom_id == "novus:ticket:v1:archive"
        and not controls[0].disabled
    )


def is_trial_grant_notice(content, applicant_id):
    lines=content.splitlines()
    return bool(lines and lines[0] in (f"<@{applicant_id}>",f"<@!{applicant_id}>") and ("**trial membership granted**" in content.casefold() or "## trial membership granted" in content.casefold()))


def compact_trial_grant_notice(content, guild=None):
    """Trial welcome with the current pathway, deadline, setup and shared resources."""
    lines=content.splitlines()
    if not lines or not re.fullmatch(r"<@!?\d+>",lines[0]):
        return content
    pathway_line=next((line for line in lines if line.startswith("**Pathway:** ")),None)
    deadline_line=next((line for line in lines if line.startswith("**Deadline:** ")),None)
    if not pathway_line or not deadline_line:
        return content
    pathway=next((key for key,label in TRIAL_OFFER_PATHWAYS.items() if pathway_line==f"**Pathway:** {label}"),None)
    if pathway not in ("rpp","kc","raidtrial"):
        return content
    guidance={
        "rpp":f"Track your progress in <#{TRIAL_HUB_ID}> or use `/rpp`.",
        "kc":f"Track your progress in <#{TRIAL_HUB_ID}>.",
        "raidtrial":f"Track your progress in <#{TRIAL_HUB_ID}> or use `/vouches`.",
    }[pathway]
    setup="**RuneLite Setup:** Install `Wise Old Man` and `RuneProfile` from the Plugin Hub to track your KC and Combat Achievements."
    if pathway=="rpp":
        setup="**RuneLite Setup:** Install and enable `Wise Old Man` and `RuneProfile` from the Plugin Hub. Open Combat Achievements and Collection Log in-game to sync."
    base=f"{lines[0]}\n\n{check()} **Trial Membership Granted**\n\n{pathway_line}\n{deadline_line}\n\n{guidance}\n\n{setup}"
    if guild is None:
        return base
    return base+"\n\n"+welcome_text(guild,trial=True)


def gear_reviewer(channel_id, message_id):
    with closing(db()) as conn:
        row = conn.execute("SELECT reviewer_id FROM application_gear_reviews WHERE channel_id=? AND message_id=?", (channel_id, message_id)).fetchone()
    return row[0] if row else None

def set_gear_review(channel_id, message_id, reviewer_id):
    with closing(db()) as conn, conn:
        if reviewer_id is None:
            conn.execute("DELETE FROM application_gear_reviews WHERE channel_id=? AND message_id=?", (channel_id, message_id))
        else:
            conn.execute("INSERT OR REPLACE INTO application_gear_reviews VALUES (?, ?, ?, ?)", (channel_id, message_id, reviewer_id, datetime.datetime.now(datetime.timezone.utc).isoformat()))

def gear_status(reviewer_id):
    return f"{check()} **Gear requirement met** (verified by <@{reviewer_id}>)" if reviewer_id else "▫️ Gear verification pending"

def discord_gear_url(embed):
    for url in (embed.image.url, getattr(embed.image,"proxy_url",None)):
        if not url:
            continue
        parts=urlsplit(url)
        filename=unquote(parts.path.rsplit("/",1)[-1])
        if parts.scheme=="https" and parts.hostname in ("cdn.discordapp.com","media.discordapp.net") and parts.path.startswith("/attachments/") and re.fullmatch(r"gear-\d+-\d+\.[a-zA-Z0-9]{1,5}",filename):
            return url,filename
    return None,None


def restore_gear_image_references(embeds, attachments):
    """Keep uploaded images embedded after Discord converts attachment URLs to CDN URLs."""
    paths = {unquote(urlsplit(a.url).path): a.filename for a in attachments if a.url}
    filenames = {a.filename for a in attachments}
    restored = 0
    for embed in embeds:
        url = embed.image.url
        if not url:
            continue
        if url.startswith("attachment://"):
            if url[len("attachment://"):] in filenames:
                restored += 1
            continue
        filename = paths.get(unquote(urlsplit(url).path))
        if not filename:
            _, candidate = discord_gear_url(embed)
            if candidate and sum(a.filename==candidate for a in attachments)==1:
                filename=candidate
        if filename:
            embed.set_image(url=f"attachment://{filename}")
            restored += 1
    return restored


def application_submission_line(*embeds):
    for embed in embeds:
        for field in embed.fields:
            if field.name == "Application Status":
                for line in field.value.splitlines():
                    if "**Application resubmitted**" in line or "**Application submitted**" in line:
                        return line
    return f"{check()} **Application submitted**"


def space_application_embeds(eligibility, details):
    """Idempotent layout-only polish; keep data, colors and image references."""
    spacer="\n\u200b"
    # Compact legacy cape fields and use a visible red failure mark.
    eligibility.description=(eligibility.description or "").replace("✖️","❌")
    # Keep the original evidence and approval state while compacting old cards.
    # A successful WOM GET already supplies a dated snapshot; a failed POST
    # refresh is not a missing-data warning. Preserve genuinely unavailable data.
    for i in reversed(range(len(eligibility.fields))):
        field=eligibility.fields[i]
        if field.name=="Raid KC" and field.value.startswith("```"):
            # Render the monospace breakdown immediately below Total Raid KC.
            if field.value not in (eligibility.description or ""):
                eligibility.description=(eligibility.description or "").rstrip()+"\n"+field.value
            eligibility.remove_field(i)
        elif field.name=="\u200b" and re.fullmatch(r"\*\*Inferno:\*\* (?:[\d,]+ KC|N/A)\n\*\*Colosseum:\*\* (?:[\d,]+ KC|N/A)(?:\n[\u200b\u2800])?",field.value):
            solo=field.value.removesuffix("\n\u200b").removesuffix("\n\u2800")
            if solo not in (eligibility.description or ""):
                eligibility.description=(eligibility.description or "").rstrip()+"\n"+solo
            eligibility.remove_field(i)
        elif field.name=="Data Status":
            lines=[line for line in field.value.splitlines() if line.strip() and line.strip()!="Saved WOM snapshot • update unconfirmed."]
            dated=[line for line in lines if line.startswith("WOM: ")]
            if dated and dated[0] not in ("WOM: Unavailable","WOM: Unknown"):
                eligibility.set_footer(text=dated[0])
                lines=[line for line in lines if line not in dated]
            if lines:
                eligibility.set_field_at(i,name=field.name,value="\n".join(lines),inline=False)
            else:
                eligibility.remove_field(i)
        elif field.name=="Raid Trial Reference":
            # Zero clears contribute no positive evidence; unknown remains
            # distinguishable from zero in the underlying WOM snapshot.
            lines=[line for line in field.value.splitlines()
                   if re.fullmatch(r"\*\*[^*]+:\*\* [\d,]+ KC",line.strip())
                   and int(re.search(r"([\d,]+) KC$",line.strip()).group(1).replace(",",""))>0]
            if lines:
                eligibility.set_field_at(i,name=field.name,value="\n".join(lines),inline=False)
            else:
                eligibility.remove_field(i)
        elif field.name=="Pathway Assessment":
            # Only compact the old explicitly novice recommendation; never infer
            # a missing observation or reclassify an assigned Trial pathway.
            lines=field.value.splitlines()
            if "**Suggested:** RPP (no raid KC)" in field.value:
                lines=[line for line in lines if not line.startswith(("**Direct Entry:**","**KC:**","**KC / RPP Trial:**","**Raid Trial:**"))]
                lines=[line.replace("**Suggested:** RPP (no raid KC)","**Recommended:** Raid Prep Program (no recorded raid KC)") for line in lines]
            assigned=[line for line in lines if line.startswith("**Current pathway:**")]
            rec=[line for line in lines if line.startswith(("**Recommended:**","**Suggested:**","**Consider:**","**Recommendation:**"))]
            lines=assigned+rec+[line for line in lines if line not in assigned and line not in rec]
            eligibility.set_field_at(i,name=field.name,value="\n".join(lines),inline=False)
        elif field.name=="Trial Member Graduation":
            eligibility.set_field_at(i,name=field.name,value=field.value.replace("✖️","❌"),inline=False)
    for i, field in enumerate(eligibility.fields):
        if field.name=="Application Status":
            if i>0:
                prior=eligibility.fields[i-1]
                # Native embed spacing is sufficient between these fields.
                prior_value=prior.value.removesuffix(spacer).removesuffix("\n\u2800")
                if prior_value!=prior.value:
                    eligibility.set_field_at(i-1,name=prior.name,value=prior_value,inline=prior.inline)
            value=field.value.replace("✖️","❌").replace("**KC requirement met** (200+ raid KC)","**KC requirement met** • 200+ KC").replace("**KC requirement met** (100+ raid KC + Inferno/Colosseum)","**KC requirement met** • 100+ KC + Inferno/Colosseum")
            lines=value.splitlines()
            if not details and not any("**Application submitted**" in line or "**Application resubmitted**" in line or "Application pending" in line or "approval** complete" in line or "approval complete**" in line for line in lines):
                lines.insert(1,"▫️ Application pending")
            value="\n".join(lines)
            value=re.sub(r"\n(?:[\n\u200b\u2800]*)(?=\*\*Pathway:\*\*)","\n\u2800\n",value)
            eligibility.set_field_at(i,name=field.name,value=value,inline=False)
            break
    if details:
        detail=details[0]
        # Applicant identity is already displayed on the eligibility card.
        # Preserve any unrelated description text on older details cards.
        description=detail.description or ""
        lines=description.splitlines()
        if lines and lines[0].startswith("**Applicant:**"):
            detail.description="\n".join(lines[1:]).strip() or None
        detail.remove_footer()
        for i, field in enumerate(detail.fields):
            base=field.value.removesuffix(spacer).removesuffix("\n\u2800")
            if base!=field.value:
                detail.set_field_at(i,name=field.name,value=base,inline=field.inline)
    return [compact_eligibility(eligibility),*details]


def combined_application_embeds(eligibility, details, submission_line=None):
    eligibility = eligibility.copy()
    details = [e.copy() for e in details]
    if not details:
        return space_application_embeds(eligibility, [])
    if details[0].title not in DETAILS_TITLES:
        raise RuntimeError("Application details embed missing")
    line = submission_line or application_submission_line(eligibility, details[0])
    compact=any(f.name=="Trial Member Graduation" and any(x in f.value for x in ("**Raid Trial completed**","**KC requirement met**","**RPP benchmarks met**")) for f in eligibility.fields)
    for i, field in enumerate(eligibility.fields):
        if field.name == "Application Status":
            lines = [x for x in field.value.splitlines() if "**Application submitted**" not in x and "**Application resubmitted**" not in x and "Application pending" not in x]
            if not compact:lines.insert(1, line)
            eligibility.set_field_at(i, name=field.name, value="\n".join(lines), inline=False)
            break
    else:
        raise RuntimeError("Application status missing")
    for i in reversed(range(len(details[0].fields))):
        if details[0].fields[i].name == "Application Status":
            details[0].remove_field(i)
    return space_application_embeds(eligibility, details)


def details_status(submission_line, reviewer_id, approval=None, test=False):
    """Keep the submitted/resubmitted marker and reflect the persisted staff review."""
    approval_line = "▫️ Staff approval pending"
    if approval:
        approver_id, _ = approval
        approval_line = f"{check()} **{'Test approval' if test else 'Staff approval'} complete** (by <@{approver_id}>)"
    return f"{submission_line}\n{gear_status(reviewer_id)}\n{approval_line}"


PATHWAYS = {
    "standard": "200+ total raid KC",
    "alternative": "100+ raid KC + Inferno/Colosseum",
    "rpp": "Raid Prep Program completed",
    "raidtrial": "Raid Trial completed (3 member vouches)",
    "manual": "Manual staff approval (`/approve`)",
    "manual_trial": "Manual staff approval (`/approve`)",
}

TRIAL_OFFER_PATHWAYS = PATHWAY_NAMES

def trial_offer(channel_id,report_id):
    with closing(db()) as conn:
        return conn.execute("SELECT applicant_id,staff_id,pathway,requested_at,episode_id,notice_id FROM application_trial_offers WHERE channel_id=? AND report_id=?",(channel_id,report_id)).fetchone()

def final_approval(channel_id, message_id):
    with closing(db()) as conn:
        return conn.execute("SELECT reviewer_id, pathway FROM application_final_approvals WHERE channel_id=? AND message_id=?", (channel_id, message_id)).fetchone()

def record_approval_intent(channel_id, report_id, applicant_id, reviewer_id, pathway, trial_episode_id, rsn,
                          required_roles, forbidden_roles, already_member):
    """Called only after the fresh identity, role, pathway and NP authorization checks."""
    now=datetime.datetime.now(datetime.timezone.utc).isoformat()
    required=json.dumps(sorted(required_roles))
    forbidden=json.dumps(sorted(forbidden_roles))
    with closing(db()) as conn, conn:
        conn.execute("INSERT OR IGNORE INTO application_approval_journal VALUES (?,?,?,?,?,?,?,?)",
                     (channel_id,report_id,applicant_id,reviewer_id,pathway,trial_episode_id,rsn,now))
        saved=conn.execute("SELECT applicant_id,reviewer_id,pathway,trial_episode_id,rsn FROM application_approval_journal WHERE channel_id=? AND report_id=?",
                           (channel_id,report_id)).fetchone()
        if saved != (applicant_id,reviewer_id,pathway,trial_episode_id,rsn):
            raise ValueError("Existing approval intent differs; staff reconciliation required.")
        existing=conn.execute("SELECT required_roles,forbidden_roles,already_member FROM application_approval_authorizations WHERE channel_id=? AND report_id=?",
                              (channel_id,report_id)).fetchone()
        if existing and existing != (required,forbidden,int(already_member)):
            raise ValueError("Existing authorized role transition differs; staff reconciliation required.")
        conn.execute("INSERT OR IGNORE INTO application_approval_authorizations VALUES (?,?,?,?,?,?)",
                     (channel_id,report_id,required,forbidden,int(already_member),now))


def pending_authorized_approvals():
    with closing(db()) as conn:
        return conn.execute("""SELECT j.channel_id,j.report_id,j.applicant_id,j.reviewer_id,j.pathway,
            j.trial_episode_id,j.rsn,a.required_roles,a.forbidden_roles,a.already_member,a.authorized_at
            FROM application_approval_journal j JOIN application_approval_authorizations a
            ON j.channel_id=a.channel_id AND j.report_id=a.report_id""").fetchall()


def authorized_roles_confirmed(raw_required,raw_forbidden,role_ids,authorized_at,now):
    """An old or incomplete authorization must never silently finalize a ticket."""
    try:
        required=set(json.loads(raw_required))
        forbidden=set(json.loads(raw_forbidden))
        elapsed=now-datetime.datetime.fromisoformat(authorized_at)
        return (datetime.timedelta(0)<=elapsed<=datetime.timedelta(hours=24)
                and bool(required) and bool(forbidden) and not required & forbidden
                and required<=role_ids and not forbidden & role_ids)
    except (TypeError,ValueError):
        return False


def save_final_approval(channel_id, message_id, reviewer_id, pathway, *, trial_episode_id=None, applicant_id=None):
    with closing(db()) as conn, conn:
        conn.execute("INSERT INTO application_final_approvals VALUES (?, ?, ?, ?, ?)", (channel_id, message_id, reviewer_id, pathway, datetime.datetime.now(datetime.timezone.utc).isoformat()))
        conn.execute("INSERT OR IGNORE INTO application_welcome_delivery VALUES (?, ?, NULL)", (channel_id, message_id))
        if trial_episode_id is not None and applicant_id is not None:
            conn.execute("INSERT OR IGNORE INTO application_trial_graduations VALUES (?, ?, ?, ?, ?, ?)",
                         (trial_episode_id, applicant_id, channel_id, message_id, pathway, datetime.datetime.now(datetime.timezone.utc).isoformat()))
        if trial_episode_id is not None and applicant_id is not None:
            conn.execute("INSERT OR IGNORE INTO trial_graduation_hub_delivery (episode_id,applicant_id,approved_at) VALUES (?,?,?)",
                         (trial_episode_id,applicant_id,datetime.datetime.now(datetime.timezone.utc).isoformat()))
        # Clear the intent only in the same transaction as final approval and delivery.
        conn.execute("DELETE FROM application_approval_authorizations WHERE channel_id=? AND report_id=?",
                     (channel_id,message_id))
        conn.execute("DELETE FROM application_approval_journal WHERE channel_id=? AND report_id=?",
                     (channel_id,message_id))

def pending_deliveries():
    with closing(db()) as conn:
        return conn.execute("SELECT channel_id, report_id FROM application_welcome_delivery WHERE welcome_id IS NULL").fetchall()

def delivered_welcome(channel_id, report_id):
    with closing(db()) as conn:
        row = conn.execute("SELECT welcome_id FROM application_welcome_delivery WHERE channel_id=? AND report_id=?", (channel_id, report_id)).fetchone()
    return row[0] if row else None

def mark_welcome_delivered(channel_id, report_id, message_id):
    with closing(db()) as conn, conn:
        conn.execute("UPDATE application_welcome_delivery SET welcome_id=? WHERE channel_id=? AND report_id=?", (message_id, channel_id, report_id))

WELCOME_TEXT = """## Welcome to Novus!

**🌍 Home World:** 346

**Looking for PvM?** Find teammates and manage notifications in {create_lfg}.

**{raid_elder}Raid Academy:** Learn raids and improve your mechanics in {support_hub}.

**{paragon}PvM Diary:** Use `/diary` to track your PvM rank progress.

**{pb1}PB Leaderboard:** View records and submit PBs in {pb_leaderboard}.

**Raid Guides:** {cox_guide} • {tob_guide} • {toa_guide} • {tfa_guide}

See you on 346!"""


def tidy_welcome_resources(text):
    """Keep the welcome resources compact and raid links on separate lines."""
    replacements = (
        ("Find teammates and manage notifications in ", "Find teammates and set notifications in "),
        ("Learn raids and improve your mechanics in ", "Learn raids and improve mechanics in "),
        ("Use `/diary` to track your PvM rank progress.", "Track your PvM progress using `/diary`."),
        ("Track PvM rank progress with `/diary`.", "Track your PvM progress using `/diary`."),
    )
    for old, new in replacements:
        text = text.replace(old, new)
    # Remove only the historical welcome footer, not the Code of Conduct rule.
    for footer in ("PvM is split by default. FFA requires unanimous agreement before starting, with proof retained by the requester.",
                   "PvM is split by default. FFA requires unanimous agreement before starting; the requester must retain proof."):
        text = text.replace("\n\n-# " + footer, "")
    guides = [f"<#{COX_GUIDE_CHANNEL}>"] + [
        f"<#{WELCOME_CHANNELS[name]}>" for name in ("tob-guide", "toa-guide", "tfa-guide")
    ]
    # Handle the historical three-guide version as well as the current four.
    for legacy in (guides, guides[1:]):
        text = text.replace("**Raid Guides:** " + " • ".join(legacy),
                            "**Raid Guides**\n" + "\n".join(guides))
    text = re.sub(r"(?<!\n)\n(?=\*\*(?:<a?:[^>\n]+> )?(?:Raid Academy|PvM Diary|PB Leaderboard):)", "\n\n", text)
    return text


def full_member_welcome(guild,applicant_id,*,test=False,rank="Squire"):
    prefix="**Staff test - welcome preview (no roles changed)**" if test else f"<@{applicant_id}>"
    return (f"{prefix}\n\n{check()} **Full Membership Granted**\n\n"
            f"**Rank:** {rank}\n\n"+welcome_text(guild))


def graduation_welcome(applicant_id,pathway,*,rank="Squire"):
    completed="your Raid Trial" if pathway=="raidtrial" else "your trial membership requirements"
    message=("You've been approved for full Novus membership." if pathway=="manual_trial"
             else f"You've successfully completed {completed} and are now a full Novus member.")
    # Do not claim Duellist or NP retention before the separate ranking launch
    # transaction has actually verified those outcomes.
    return (f"## Congratulations, <@{applicant_id}>!\n\n"
            f"{message}\n\n"
            f"**Membership granted:** {rank}\n\n"
            "Welcome officially to Novus. See you on 346!")

def approval_welcome_embed(body, applicant_id, *, test=False):
    """Separate the notification mention from the champagne applicant card."""
    first, _, rest = body.partition("\n")
    content = first if test else f"<@{applicant_id}>"
    description = rest.strip()
    if first.startswith("## Congratulations,"):
        description = "## Congratulations!\n\n" + description
    else:
        description = re.sub(r"^[^\n]*\*\*((?:Trial|Full) Membership Granted)\*\*", r"## \1", description, count=1)
    description = description.replace("## Welcome to Novus!", "### Getting Started")
    description = description.replace("**🌍 Home World:** 346", "**🌍 Home World:** `346`")
    if description.startswith("## Full Membership Granted"):
        description = re.sub(r"\n{3,}(?=### Getting Started)", "\n\n", description)
        description = description.removesuffix("\n\nSee you on 346!").rstrip()
        description = description.replace("## Full Membership Granted", "## NOVUS | Membership Granted", 1)
    else:
        description = description.replace("See you on 346!", "See you on `346`!")
    for rank in ("Squire", "Duellist"):
        description = description.replace(f"**Membership granted:** {rank}", f"**Rank:** {rank}")
        description = description.replace(f"**Rank:** {rank}", f"**Rank:** {EMOJIS[rank.lower()]} {rank}")
    if description.startswith("## Trial Membership Granted"):
        description = description.replace("\n\nTrack your progress", "\n\n### Next Steps\nTrack your progress", 1)
    return content, discord.Embed(description=description, color=CHAMPAGNE)


def approval_welcome_matches(message, content, embed):
    return (message.content == content and len(message.embeds) == 1
            and message.embeds[0].description == embed.description
            and message.embeds[0].color == embed.color)


def approval_welcome_body(message):
    """Read both historical plain notices and current embed notices."""
    return message.content + "\n\n" + "\n".join(
        e.description or "" for e in getattr(message, "embeds", ()))


def is_full_welcome_delivery(message, applicant_id, report_id, *, graduating=False, test=False):
    reference=getattr(message,"reference",None)
    if reference and reference.message_id!=report_id:
        return False
    content=message.content
    body=approval_welcome_body(message)
    if test:
        identity=content.startswith("**Staff test - welcome preview (no roles changed)**")
    else:
        identity=content==f"<@{applicant_id}>" or content.startswith(f"<@{applicant_id}>\n")
        if graduating:
            identity=identity or content.startswith(f"## Congratulations, <@{applicant_id}>!")
    if not identity:
        return False
    if graduating:
        return "## Congratulations!" in body or content.startswith(f"## Congratulations, <@{applicant_id}>!")
    return any(marker in body for marker in ("## NOVUS | Membership Granted","## Full Membership Granted","## Welcome to Novus!")) and not is_trial_grant_notice(body,applicant_id)


def is_recorded_graduation(channel_id,report_id,applicant_id,pathway):
    if not applicant_id:return False
    with closing(db()) as conn:
        recorded=conn.execute("SELECT 1 FROM application_trial_graduations WHERE channel_id=? AND report_id=? AND applicant_id=?",(channel_id,report_id,applicant_id)).fetchone()
    return bool(recorded or pathway in ("raidtrial","manual_trial"))

def welcome_text(guild,*,trial=False):
    channel_names = (
        "create-lfg", "join-novus",
        "support-hub", "pb-leaderboard", "tob-guide", "toa-guide", "tfa-guide",
    )
    tokens = {"cox_guide": f"<#{COX_GUIDE_CHANNEL}>"}
    channel_ids = WELCOME_CHANNELS
    for name in channel_names:
        tokens[name.replace("-", "_")] = f"<#{channel_ids[name]}>"
    emoji_aliases = {
        "raid_elder": {"raidelder", "raid_elder"},
        "paragon": {"paragon"},
        "pb1": {"pb1", "novuspb1"},
    }
    for key, aliases in emoji_aliases.items():
        matches = [emoji for emoji in guild.emojis if emoji.name.casefold() in aliases and emoji.available]
        exact = [emoji for emoji in matches if emoji.name.casefold() == key]
        chosen = exact[0] if len(exact) == 1 else (matches[0] if len(matches) == 1 else None)
        tokens[key] = f"{chosen} " if chosen else ""
    from ranking_guide import welcome_rank_line
    text=tidy_welcome_resources(WELCOME_TEXT.format(**tokens))
    rank_line=welcome_rank_line(guild)
    if rank_line:
        text=text.replace("\n\nSee you on 346!", "\n\n"+rank_line+"\n\nSee you on 346!")
    return text


def is_staff(member):
    return any(role.id in STAFF for role in getattr(member, "roles", ()))

def normalize_referral(value):
    value=value.strip()
    return {"reddit":"Reddit","discord":"Discord","youtube":"YouTube","twitch":"Twitch","google":"Google","in-game":"In-game","friend":"Friend"}.get(value.casefold(),value)


def primary_name(nickname):
    value = re.split(r"[|/]", nickname or "")[0].strip()
    if not re.fullmatch(r"[A-Za-z0-9 _-]{1,12}", value) or not value.strip(" _-"):
        return None
    return sanitize_rsn(value)

def extract(data):
    snapshot = data.get("latestSnapshot") or {}
    bosses = (snapshot.get("data") or {}).get("bosses") or {}
    values = {}
    for _, key in RAIDS + EXTRAS + TRIAL_REFERENCE:
        metric = bosses.get(key) or {}
        kc = metric.get("kills")
        values[key] = kc if type(kc) is int and kc >= 0 else None
    for _, key, _, _ in RPP_KC:
        kc = (bosses.get(key) or {}).get("kills")
        values[key] = kc if type(kc) is int and kc >= 0 else None
    return {"values": values, "snapshot": snapshot.get("createdAt"), "name": data.get("displayName") or data.get("username")}

def trial_vouch_records(applicant_id):
    """Use /vouches records, excluding known previous trial attempts."""
    rows = get_vouches(GUILD, applicant_id)
    with closing(db()) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='trial_analytics_episodes'").fetchone():
            return rows, True
        episodes = conn.execute("SELECT started_at, entry_source, ended_at FROM trial_analytics_episodes WHERE guild_id=? AND discord_id=? ORDER BY episode_id DESC", (GUILD, applicant_id)).fetchall()
    if not episodes:
        return rows, True
    started, source, ended = episodes[0]
    if ended:
        return [], True
    if len(episodes) == 1 and source == "late_observation":
        return rows, True
    cutoff = datetime.datetime.fromisoformat(started)
    current = []
    for record in rows:
        try:
            stamp = datetime.datetime.fromisoformat(record[3].replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=datetime.timezone.utc)
            if stamp >= cutoff:
                current.append(record)
        except (TypeError, ValueError):
            continue
    return current, False


def cape_experience_tier(kc):
    """Provisional per-encounter experience category; never a membership criterion."""
    if type(kc) is not int or kc < 0:
        return "unverified"
    if kc == 0:
        return "no_recorded_clears"
    if kc == 1:
        return "beginner"
    if kc <= 4:
        return "intermediate"
    if kc <= 9:
        return "advanced"
    return "proficient"


def cape_experience(values):
    return {key: {"kc": values.get(key) if type(values.get(key)) is int and values[key] >= 0 else None,
                  "tier": cape_experience_tier(values.get(key))}
            for _, key in EXTRAS}


def application_research_baseline(payload):
    """Freeze only observed metrics, not raw API responses or guesses."""
    payload=payload or {}
    values=payload.get("values") or {}
    evidence=payload.get("runeprofile") or {}
    status=evidence.get("status","unverified")
    verified=status=="verified"
    progress=rpp_progress(values,evidence.get("tasks") if verified else None)
    raid_kc={key:values.get(key) for _,key in RAIDS}
    cape_kc={key:values.get(key) for _,key in EXTRAS}
    total=sum(v for v in raid_kc.values() if type(v) is int and v>=0)
    complete=all(type(v) is int and v>=0 for v in raid_kc.values())
    return {"wom_snapshot":payload.get("snapshot"),"runeprofile_updated":evidence.get("updated") if verified else None,
            "ca_status":status,"ca_tier":evidence.get("tier") if verified else None,
            "ca_points":evidence.get("points") if verified else None,
            "ca_tasks":evidence.get("completed_tasks") if verified else None,
            "metrics":{"raid_kc":raid_kc,"raid_total_observed":total if any(type(v) is int and v>=0 for v in raid_kc.values()) else None,
                       "raid_total_complete":complete,"cape_kc":cape_kc,"cape_experience":cape_experience(cape_kc),"rpp_kc":progress["kc"],
                       "rpp_ca":progress["ca"],"rpp_ca_completed":progress["ca_completed"] if verified else None}}

def save_application_research_baseline(channel_id,applicant_id,rsn,payload):
    if channel_id==TEST_CHANNEL or not applicant_id:
        return
    row=application_research_baseline(payload)
    with closing(db()) as conn,conn:
        conn.execute("""INSERT OR IGNORE INTO council_application_ca_baselines
            (channel_id,applicant_id,rsn,captured_at,wom_snapshot,runeprofile_updated,
             ca_status,ca_tier,ca_points,ca_tasks,metrics_json) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
             (channel_id,applicant_id,rsn,datetime.datetime.now(datetime.timezone.utc).isoformat(),
              row["wom_snapshot"],row["runeprofile_updated"],row["ca_status"],row["ca_tier"],
              row["ca_points"],row["ca_tasks"],json.dumps(row["metrics"])))

def applicant_ca_context(values, evidence):
    """Advisory only. CA points do not satisfy Novus membership thresholds."""
    evidence=evidence or {}
    status=evidence.get("status")
    progress=rpp_progress(values,evidence.get("tasks") if status=="verified" else None)
    met=sum(stage["status"]=="baseline_met" for stage in progress["kc"])
    ranges=sum(stage["status"]=="baseline_range_review" for stage in progress["kc"])
    known=sum(stage["status"]!="unverified" for stage in progress["kc"])
    if status=="verified":
        tier=evidence.get("tier") or "Below Easy"
        ca=f"**{tier} Tier CA - {evidence['points']:,} points**" if tier!="Below Easy" else f"**CA tier not reached - {evidence['points']:,} points**"
        ca+=f"\n**RPP CAs:** {progress['ca_completed']}/{progress['ca_total']} complete"
        unknown=sum(t["status"] not in ("complete","incomplete") for t in progress["ca"])
        if unknown:
            ca+=f" • {unknown} unverified"
        if evidence.get("updated"):
            ca+=f"\n-# RuneProfile: {evidence['updated']}"
    else:
        ca="**CA Tier:** Profile not found" if status=="not_found" else "**CA Tier:** Unverified"
        ca+="\n**RPP CAs:** Unverified"
    if not known:
        ca+=f"\n**RPP KC:** Unverified ({len(progress['kc'])} baselines)"
    else:
        ca+=f"\n**RPP KC:** {met}/{len(progress['kc'])} baselines met"
        if ranges:
            ca+=f" • {ranges} range review"
        if known<len(progress["kc"]):
            ca+=f" • {len(progress['kc'])-known} unverified"
    raid_known=all(type(values.get(k)) is int and values[k]>=0 for _,k in RAIDS)
    cape=any(type(values.get(k)) is int and values[k]>0 for _,k in EXTRAS)
    cape_known=cape or all(type(values.get(k)) is int and values[k]>=0 for _,k in EXTRAS)
    raid_total=sum(values.get(k) or 0 for _,k in RAIDS)
    target=ALTERNATE_RAID_KC if cape else STANDARD_RAID_KC
    remaining=max(0,target-raid_total)
    kc_remaining=sum(max(0,s["minimum"]-s["kc"]) for s in progress["kc"] if s["kc"] is not None)
    ca_remaining=progress["ca_total"]-progress["ca_completed"]
    observed_raid=any(type(values.get(k)) is int and values[k]>=0 for _,k in RAIDS)
    if raid_known and cape_known:
        comparison=f"**KC:** {remaining} raid KC remaining ({target} target)"
    elif observed_raid:
        comparison=f"**KC:** ≤ {remaining} raid KC to {target} (partial data)"
    else:
        comparison="**KC:** Unverified"
    rpp_kc=(f"{kc_remaining}{'+' if known<len(progress['kc']) else ''} baseline KC remaining" if known else "KC unverified")
    rpp_ca=f"{ca_remaining} CAs not confirmed" if status=="verified" else "CAs unverified"
    rpp_comparison=f"**RPP:** {rpp_kc} • {rpp_ca}"
    # Advisory heuristics only; never grant membership or waive requirements.
    # Unranked metrics may be missing even on experienced accounts.
    trial_bosses=[label for label,key in TRIAL_REFERENCE
                 if type(values.get(key)) is int and values[key]>0]
    advanced_ca=status=="verified" and evidence.get("tier") in ("Elite","Master","Grandmaster")
    cape_tiers=cape_experience(values)
    repeated_capes=[label for label,key in EXTRAS if cape_tiers[key]["tier"] in ("advanced","proficient")]
    novice=raid_known and raid_total==0 and not cape and not trial_bosses and not advanced_ca
    rpp_complete=status=="verified" and progress["ca_completed"]==progress["ca_total"] and met==len(progress["kc"])
    rpp_progressed=progress["ca_completed"]>=4 or met+ranges>=5
    if novice and not rpp_complete:
        guide="**Recommended:** Raid Prep Program (no recorded raid KC)"
    elif observed_raid and remaining<=20:
        guide="**Suggested:** KC pathway" if raid_known and cape_known else "**Consider:** KC pathway (verify missing KC)"
    elif rpp_complete:
        guide="**Suggested:** RPP (KC and CAs met)"
    elif rpp_progressed and known==len(progress["kc"]) and observed_raid and kc_remaining<remaining and (not advanced_ca or not (raid_total or trial_bosses or cape)):
        guide="**Consider:** RPP (existing progress)"
    elif (advanced_ca and (raid_total>0 or trial_bosses or cape)) or (raid_total>0 and trial_bosses) or repeated_capes:
        guide="**Consider:** Raid Trial (staff discretion)"
        if progress["ca_completed"]>=6 and met+ranges>=6:
            guide="**Consider:** RPP or Raid Trial (staff discretion)"
        if trial_bosses:
            guide+=" • "+", ".join(trial_bosses)
        elif advanced_ca:
            guide+=" • "+evidence["tier"]+" CA"
        if repeated_capes:
            guide+=" • repeated "+" / ".join(repeated_capes)+" clears"
    elif rpp_progressed:
        guide="**Consider:** RPP (existing progress)"
    elif raid_known and raid_total==0:
        guide="**Consider:** RPP (no recorded raid KC; review other experience)"
    elif observed_raid and raid_total>0 and known==len(progress["kc"]) and kc_remaining<remaining:
        guide="**Consider:** RPP"
    elif not (observed_raid or known or trial_bosses or cape or status=="verified"):
        guide="**Recommendation:** Insufficient data"
    else:
        guide="**Recommendation:** Staff review"
    # Show only relevant next-step comparisons, not every pathway by default.
    # Preserve staff discretion and do not convert missing data to failures.
    if "RPP" in guide or "Raid Prep Program" in guide:
        guide+="\n"+rpp_comparison
    if "KC pathway" in guide or "Staff review" in guide:
        guide+="\n"+comparison
    return ca,guide

def active_trial_card(card, trial):
    """Show the assigned trial, not a stale pre-trial recommendation."""
    if not trial or trial.get("pathway") not in PATHWAY_NAMES:
        return card
    card=card.copy()
    lines=(card.description or "").splitlines()
    lines=[line for line in lines if not line.startswith(("**Current role:**","**Pathway:**","**Deadline:**"))]
    insert_at=next((i+1 for i,line in enumerate(lines) if line.startswith("**Applicant:**")),0)
    deadline=trial.get("deadline")
    trial_lines=["**Current role:** Trial Member",f"**Pathway:** {PATHWAY_NAMES[trial['pathway']]}",
                 f"**Deadline:** <t:{int(deadline.timestamp())}:D>" if deadline else "**Deadline:** Unavailable"]
    lines[insert_at:insert_at]=trial_lines
    card.description="\n".join(lines)
    for i in reversed(range(len(card.fields))):
        field=card.fields[i]
        if field.name=="Mentor / Proof Review":
            card.remove_field(i)
        elif field.name=="Trial Member Graduation":
            pathway=trial["pathway"]
            if trial.get("summary"):
                value=trial["summary"]
            elif pathway=="kc":
                thresholds=[line for line in field.value.splitlines()
                            if line.startswith(("**200+ total raid KC:**","**100+ KC + Inferno/Colosseum:**"))]
                value=f"{check()} **KC Progression assigned**"
                if thresholds:
                    value+="\n"+"\n".join(thresholds)
                else:
                    value+="\nKC eligibility not yet verified."
            elif pathway=="raidtrial":
                count=trial.get("count")
                value=f"{check()} **Raid Trial assigned**\n"+(f"{count}/{REQUIRED_VOUCHES} unique vouches" if count is not None else "Vouch progress unverified")
            else:
                progress=trial.get("rpp_progress")
                value=f"{check()} **Raid Prep Program assigned**"
                if progress:
                    ca=progress["ca"]
                    kc=progress["kc"]
                    ca_done=sum(t["status"]=="complete" for t in ca)
                    kc_done=sum(t["status"]=="baseline_met" for t in kc)
                    ca_unknown=sum(t["status"] not in ("complete","incomplete") for t in ca)
                    kc_unknown=sum(t["status"]=="unverified" for t in kc)
                    value+=f"\n**KC:** {kc_done}/{len(kc)} benchmarks met"+(f" • {kc_unknown} unverified" if kc_unknown else "")
                    value+=f"\n**CAs:** {ca_done}/{len(ca)} complete"+(f" • {ca_unknown} unverified" if ca_unknown else "")
                else:
                    value+="\nKC and CA progress unverified."
            card.set_field_at(i,name=field.name,value=value,inline=False)
        elif field.name=="Pathway Assessment":
            progress=[line for line in field.value.splitlines() if line.startswith(("**RPP CAs:**","**RPP KC:**"))] if trial["pathway"]=="rpp" else []
            if progress:
                card.set_field_at(i,name="RPP Progress",value="\n".join(progress),inline=False)
            else:
                card.remove_field(i)
        elif field.name=="RPP Progress" and trial["pathway"]!="rpp":
            card.remove_field(i)
        elif field.name=="Raid Trial Reference":
            card.remove_field(i)
    return card


def graduation_ready(trial):
    return bool(trial and trial.get("graduation") and trial.get("approval_pathway") in ("raidtrial","standard","alternative","rpp"))

def private_graduation_channel(channel,member):
    if channel.guild.id!=GUILD or channel.category_id!=CATEGORY or channel.permissions_for(channel.guild.default_role).view_channel:
        return False
    if not channel.permissions_for(member).view_channel or not channel.permissions_for(member).send_messages:
        return False
    for role in channel.guild.roles:
        if role.id not in STAFF_IDS and not role.is_bot_managed() and not role.permissions.administrator and channel.permissions_for(role).view_channel:
            return False
    for target,ow in channel.overwrites.items():
        if ow.view_channel is True and not isinstance(target,discord.Role) and target.id!=member.id:
            if not isinstance(target,discord.Member) or not (target.bot or is_staff(target)):
                return False
    return True

def report_embed(rsn, payload, test=False, note=None, reviewer_id=None, trial=None, logo_url=None, applicant_id=None):
    if not test and graduation_ready(trial):
        embed=discord.Embed(title=REPORT_TITLE,description=f"**Applicant:** <@{applicant_id}>\n**Current role:** Trial Member",color=discord.Color.green())
        embed.add_field(name="Trial Member Graduation",value=trial["summary"],inline=False)
        from trial_cp_notice import PENDING_STATES,completion_status
        state=trial.get("cp_state")
        if trial.get("cp_display"):
            embed.add_field(name="Novus Points",value=trial["cp_display"],inline=False)
        embed.add_field(name="Application Status",value=completion_status(state) if state is not None else "▫️ Staff approval pending",inline=False)
        embed.color=discord.Color(CHAMPAGNE)
        if logo_url:embed.set_thumbnail(url=logo_url)
        return active_trial_card(embed, trial)
    has_payload = bool(payload)
    payload = payload or {}
    values = payload.get("values", {})
    total = sum(values.get(key) or 0 for _, key in RAIDS)
    incomplete = any(values.get(key) is None for _, key in RAIDS)
    special = any((values.get(key) or 0) >= 1 for _, key in EXTRAS)
    special_unknown = any(values.get(key) is None for _, key in EXTRAS)
    standard = total >= STANDARD_RAID_KC
    alternative = total >= ALTERNATE_RAID_KC and special
    target = ALTERNATE_RAID_KC if special and not standard else STANDARD_RAID_KC
    qualified = standard or alternative
    uncertain = not qualified and (incomplete or (total >= ALTERNATE_RAID_KC and special_unknown))
    total_indicator = f"{check()} " if qualified else (f"{STATUS_WARNING} " if uncertain else "❌ ")
    vouch_ready = trial is not None and trial["count"] is not None and trial["count"] >= REQUIRED_VOUCHES
    if not has_payload:
        result = f"{STATUS_WARNING} **RSN not found**" if note == "WOM profile not found." else f"{STATUS_WARNING} **Raid stats unavailable**"
        color = discord.Color.gold()
    elif standard or alternative:
        pathway = "200+ KC" if standard else "100+ KC + Inferno/Colosseum"
        result = f"{check()} **KC requirement met** • {pathway}"
        color = discord.Color.green()
    elif uncertain:
        result = f"{STATUS_WARNING} **KC assessment incomplete**"
        color = discord.Color.gold()
    else:
        result = "❌ **KC thresholds not met**"
        color = discord.Color.gold()

    if vouch_ready and not qualified and has_payload:
        result = f"{check()} **Raid Trial vouch requirement met**"
        color = discord.Color.green()
    elif trial is not None and not qualified:
        color = discord.Color.gold()

    def fmt(key):
        value = values.get(key)
        return f"{value:,}" if value is not None else "N/A"

    name = discord.utils.escape_markdown(payload.get("name") or rsn)
    raid_observed = any(values.get(key) is not None for _, key in RAIDS)
    total_label = f"{'≥ ' if incomplete else ''}{total:,} / {target:,} KC" if raid_observed else f"N/A / {target:,} KC"
    embed = discord.Embed(
        title=REPORT_TITLE,
        description=(f"**Applicant:** <@{applicant_id}>\n**RSN:** {name}" if applicant_id else f"**Applicant:** {name}") + ("\n**Current role:** Trial Member • Full membership application" if trial is not None else "") + f"\n\n**Total Raid KC:** {total_indicator}**{total_label}**",
        color=color,
    )
    if logo_url:
        embed.set_thumbnail(url=logo_url)
    # Monospace rows retain their alignment on both mobile and desktop.
    rows = "\n".join(f"{label:<11} {fmt(key):>7}" for label, key in RAIDS)
    embed.description += f"\n\x60\x60\x60\n{rows}\n\x60\x60\x60"
    solo_rows = "\n".join(
        f"**{label}:** {fmt(key)}" + (" KC" if values.get(key) is not None else "")
        for label, key in EXTRAS
    )
    embed.description += "\n"+solo_rows
    embed.add_field(
        name="Application Status",
        value=f"{result}\n{gear_status(reviewer_id)}\n▫️ Staff approval pending",
        inline=False,
    )
    if trial is not None:
        def pathway_status(passed, unknown=False):
            return f"{check()}" if passed else (f"{STATUS_WARNING} Pending verification" if unknown else "❌")
        count = trial["count"]
        vouches = "Not verified / assigned" if count is None else f"{(check()+' ') if vouch_ready else ''}{count}/{REQUIRED_VOUCHES} unique vouches"
        graduation = (
            f"**Raid Trial:** {vouches}\n"
            f"**200+ total raid KC:** {pathway_status(standard, incomplete)}\n"
            f"**100+ KC + Inferno/Colosseum:** {pathway_status(alternative, incomplete or special_unknown)}\n"
            "**Raid Prep Program:** KC and CA requirements"
        )
        if trial["legacy"]:
            graduation += "\n-# Existing vouch records: staff must confirm they apply to this trial."
        embed.add_field(name="Trial Member Graduation", value=graduation, inline=False)
    if not qualified and has_payload:
        ca_text,guide=applicant_ca_context(values,payload.get("runeprofile"))
        active_pathway=trial.get("pathway") if trial else None
        recommendation=guide.splitlines()[0]
        rpp_relevant=active_pathway=="rpp" or "RPP" in recommendation or "Raid Prep Program" in recommendation
        raid_trial_relevant=active_pathway=="raidtrial" or "Raid Trial" in recommendation
        if rpp_relevant:
            embed.add_field(name="Combat Achievements & RPP",value=ca_text,inline=False)
        else:
            # The detailed RPP checklist is only relevant to a possible or active RPP.
            ca_summary="\n".join(line for line in ca_text.splitlines() if not line.startswith(("**RPP CAs:**","**RPP KC:**")))
            embed.add_field(name="Combat Achievements",value=ca_summary,inline=False)
        assessment=guide
        if trial is None and raid_trial_relevant:
            assessment+=f"\n**Raid Trial:** {REQUIRED_VOUCHES} vouches"
        if active_pathway in PATHWAY_NAMES:
            assessment = f"**Current pathway:** {PATHWAY_NAMES[active_pathway]}\n"+assessment
        embed.add_field(name="Pathway Assessment",value=assessment,inline=False)
    if not qualified and trial is None and has_payload:
        trial_rows = "\n".join(
            f"**{label}:** {fmt(key)} KC"
            for label, key in TRIAL_REFERENCE if type(values.get(key)) is int and values[key]>0
        )
        if trial_rows:
            embed.add_field(name="Raid Trial Reference", value=trial_rows, inline=False)
    timestamp = payload.get("snapshot")
    if timestamp:
        try:
            timestamp = datetime.datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
            timestamp = timestamp.astimezone(ZoneInfo("America/New_York")).strftime("%b %d, %I:%M %p ET").replace(", 0", ", ")
        except (ValueError, AttributeError):
            timestamp = "Unknown"
    else:
        timestamp = "Unavailable"
    data_status = [f"WOM: {timestamp}"]
    if test:
        data_status.append("Staff test")
    if note and note!="Saved WOM snapshot • update unconfirmed.":
        data_status.append(note)
    if incomplete or special_unknown:
        data_status.append("N/A = unranked or unavailable.")
    if data_status:
        embed.add_field(name="Data Status", value="\n".join(data_status), inline=False)
    return active_trial_card(space_application_embeds(embed, [])[0], trial)

def report_has_no_raid_data(message):
    """Allow restyling unavailable reports without overwriting observed KC."""
    for embed in [private_eligibility(message)]:
        if embed.title not in REPORT_TITLES:
            continue
        blocks = [field.value for field in embed.fields if field.name == "Raid KC"]
        blocks.extend(re.findall(r"```\n(.*?)\n```", embed.description or "", flags=re.DOTALL))
        for block in blocks:
            rows = [line for line in block.splitlines() if line.strip() and not line.startswith("```")]
            if len(rows) == len(RAIDS):
                return all(line.rstrip().endswith("N/A") for line in rows)
    return False


APPLICATION_OPTIONS = {
    "standard": "200+ KC",
    "alternative": "100+ KC + Infernal Cape / Dizana's Quiver",
    "rpp": "Raid Prep Program",
    "raidtrial": "Raid Trial (staff discretion)",
    "unsure": "Unsure / just short of requirements",
}

class ApplicationModal(discord.ui.Modal, title="✦ Novus Membership Application"):
    def __init__(self, cog, report_id, actor_id):
        super().__init__(timeout=900)
        self.cog = cog
        self.report_id = report_id
        self.actor_id = actor_id
        self.account_type = discord.ui.Select(
            placeholder="Select account type",
            options=[discord.SelectOption(label="Main", value="Main"), discord.SelectOption(label="Ironman", value="Ironman")],
            required=True,
        )
        self.pathway = discord.ui.Select(
            placeholder="Select membership option",
            options=[discord.SelectOption(label=label, value=value) for value, label in APPLICATION_OPTIONS.items()],
            required=True,
        )
        self.referral = discord.ui.TextInput(placeholder="Friend, Reddit, Discord, in-game, etc.", max_length=200, required=True)
        self.gear = discord.ui.FileUpload(required=True, min_values=1, max_values=4)
        self.details = discord.ui.TextInput(style=discord.TextStyle.paragraph, max_length=500, required=False, placeholder="Anything else staff should know?")
        self.add_item(discord.ui.Label(text="Account Type", component=self.account_type))
        self.add_item(discord.ui.Label(text="Membership Pathway", component=self.pathway))
        self.add_item(discord.ui.Label(text="How did you find Novus?", component=self.referral))
        self.add_item(discord.ui.Label(text="Gear Screenshots", component=self.gear, description="Upload 1-4 images of your gear."))
        self.add_item(discord.ui.Label(text="Additional Information", component=self.details))

    async def on_submit(self, interaction):
        if interaction.user.id != self.actor_id:
            await notice(interaction, False, "This application form belongs to another user.", ephemeral=True)
            return
        await self.cog.submit_application(interaction, self.report_id, self.account_type.values[0], self.pathway.values[0], str(self.referral.value), self.gear.values, str(self.details.value or ""))

class ResubmitApplicationModal(discord.ui.Modal, title="Resubmit Application"):
    def __init__(self, cog, report_id, actor_id):
        super().__init__(timeout=900)
        self.cog, self.report_id, self.actor_id = cog, report_id, actor_id
        self.account_type = discord.ui.Select(placeholder="Keep existing account type", options=[discord.SelectOption(label=x, value=x) for x in ("Main", "Ironman")], required=False, min_values=0, max_values=1)
        self.pathway = discord.ui.Select(placeholder="Keep existing pathway", options=[discord.SelectOption(label=v, value=k) for k,v in APPLICATION_OPTIONS.items()], required=False, min_values=0, max_values=1)
        self.referral = discord.ui.TextInput(required=False, max_length=200, placeholder="Leave blank to keep existing answer")
        self.gear = discord.ui.FileUpload(required=False, min_values=0, max_values=4)
        self.details = discord.ui.TextInput(required=False, style=discord.TextStyle.paragraph, max_length=500, placeholder="Leave blank to keep existing answer")
        for label, component in (("Account Type", self.account_type), ("Membership Pathway", self.pathway), ("How did you find Novus?", self.referral), ("Replacement Gear Screenshots", self.gear), ("Additional Information", self.details)):
            self.add_item(discord.ui.Label(text=label, component=component))

    async def on_submit(self, interaction):
        if interaction.user.id != self.actor_id:
            return await notice(interaction, False, "This form belongs to another user.", ephemeral=True)
        await self.cog.resubmit_application(interaction, self.report_id, next(iter(self.account_type.values), None), next(iter(self.pathway.values), None), str(self.referral.value or "").strip(), self.gear.values, str(self.details.value or "").strip())


class ApplicationPromptView(discord.ui.View):
    def __init__(self, cog):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="Complete Application", style=discord.ButtonStyle.primary, custom_id="novus:application:prompt:v2")
    async def complete_application(self, interaction, button):
        await self.cog.open_application_form(interaction)

class ApplicationView(LoggedView):
    def __init__(self, cog, rsn=None, verified=False, approved=False, submitted=False, separate_prompt=False, trial=False, graduation=False, private_report_id=None, native_archive=False):
        super().__init__(timeout=300 if private_report_id else None)
        self.cog = cog
        self.private_report_id = private_report_id
        self.review_message = None
        self.remove_item(self.archive_ticket)
        self.remove_item(self.verify_gear if verified else self.undo_gear)
        if not verified and not submitted:
            self.verify_gear.disabled = True
        if not trial or approved:
            self.remove_item(self.view_vouches)
        if submitted or approved or separate_prompt:
            self.remove_item(self.complete_application)
        if not submitted or approved:
            self.remove_item(self.resubmit)
        if not submitted or approved or trial:
            self.remove_item(self.offer_trial)
        if not verified or not submitted or approved:
            self.remove_item(self.final_approve)
        elif trial:
            # No trial offer is available for a current trial; keep both staff actions together.
            self.final_approve.row = 1
            # Rebuild the item weights when moving a registered button.
            self.remove_item(self.final_approve)
            self.add_item(self.final_approve)
        if approved:
            self.remove_item(self.refresh)
            self.remove_item(self.undo_gear if verified else self.verify_gear)
        if graduation and not approved:
            allowed={"novus:application:approve:v1"}
            if graduation is True or graduation=="raidtrial":allowed.add("novus:application:vouches:v1")
            for item in list(self.children):
                if getattr(item,"custom_id",None) not in allowed:
                    self.remove_item(item)
            if self.final_approve not in self.children:
                self.final_approve.row=1
                self.add_item(self.final_approve)
        if private_report_id and approved:
            self.clear_items()
        if private_report_id and rsn and not graduation and not approved:
            self.add_item(discord.ui.Button(label="View WOM Profile", url="https://wiseoldman.net/players/" + quote(rsn, safe=""), row=0))
        if private_report_id:
            for item in list(self.children):
                if getattr(item,"custom_id",None) in ("novus:application:staff-review:v1","novus:application:form:v1","novus:application:resubmit:v1"):
                    self.remove_item(item)
        else:
            allowed={"novus:application:staff-review:v1","novus:application:form:v1","novus:application:resubmit:v1"}
            for item in list(self.children):
                if getattr(item,"custom_id",None) not in allowed:
                    self.remove_item(item)
            if submitted or approved or graduation or verified:
                if self.staff_review not in self.children:
                    self.add_item(self.staff_review)
            elif self.staff_review in self.children:
                self.remove_item(self.staff_review)
        if native_archive:
            self.enable_native_archive()

    def enable_native_archive(self):
        if self.private_report_id is None and self.archive_ticket not in self.children:
            self.add_item(self.archive_ticket)
        return self

    @discord.ui.button(label="Transcript & Delete", style=discord.ButtonStyle.danger, custom_id="novus:ticket:v1:archive", row=4)
    async def archive_ticket(self, interaction, button):
        adapter = self.cog.bot.get_cog("NativeTicketCog")
        if not adapter:
            return await notice(interaction, False, "Ticket archive is temporarily unavailable.", ephemeral=True)
        # The native adapter performs fresh staff, ticket, privacy and archive checks.
        await adapter.open_archive_confirmation(interaction)

    @discord.ui.button(label="Staff Review", style=discord.ButtonStyle.secondary, custom_id="novus:application:staff-review:v1", row=0)
    async def staff_review(self, interaction, button):
        await self.cog.open_staff_review(interaction)

    @discord.ui.button(label="Complete Application", style=discord.ButtonStyle.primary, custom_id="novus:application:form:v1", row=2)
    async def complete_application(self, interaction, button):
        await self.cog.open_application_form(interaction)

    @discord.ui.button(label="Revise Application", style=discord.ButtonStyle.secondary, custom_id="novus:application:resubmit:v1", row=0)
    async def resubmit(self, interaction, button):
        await self.cog.open_resubmit_form(interaction)

    @discord.ui.button(label="Refresh Stats", style=discord.ButtonStyle.primary, custom_id="novus:application:refresh:v1", row=0)
    async def refresh(self, interaction, button):
        await self.cog.refresh(interaction, report_id=self.private_report_id)

    @discord.ui.button(label="Verify Gear", style=discord.ButtonStyle.success, custom_id="novus:application:gear:verify:v1", row=1)
    async def verify_gear(self, interaction, button):
        await self.cog.review_gear(interaction, True, report_id=self.private_report_id)

    @discord.ui.button(label="Undo Gear Verification", style=discord.ButtonStyle.secondary, custom_id="novus:application:gear:undo:v1", row=1)
    async def undo_gear(self, interaction, button):
        await self.cog.review_gear(interaction, False, report_id=self.private_report_id)

    @discord.ui.button(label="View Vouches", style=discord.ButtonStyle.secondary, custom_id="novus:application:vouches:v1", row=3)
    async def view_vouches(self, interaction, button):
        await self.cog.show_trial_vouches(interaction, report_id=self.private_report_id)

    @discord.ui.button(label="Offer Trial Membership", style=discord.ButtonStyle.primary, custom_id="novus:application:trial:offer:v1", row=1)
    async def offer_trial(self, interaction, button):
        await self.cog.open_trial_offer(interaction, report_id=self.private_report_id, parent=self)

    @discord.ui.button(label="Approve Applicant", style=discord.ButtonStyle.success, custom_id="novus:application:approve:v1", row=2)
    async def final_approve(self, interaction, button):
        await self.cog.confirm_approval(interaction, report_id=self.private_report_id)

def application_button_layout(rows):
    """Compare visible row grouping, ordering and state, ignoring Discord component IDs."""
    return [tuple((c.get("custom_id"),c.get("url"),c.get("label"),bool(c.get("disabled",False)),c.get("style"))
                  for c in row.get("components",[])) for row in rows]


def native_review_ticket(channel):
    return (isinstance(channel,discord.TextChannel) and channel.guild.id==GUILD
            and channel.category_id==CATEGORY and channel.id!=TEST_CHANNEL
            and (channel.id==NATIVE_TICKET_BACKFILL or (trial_ticket_identity(channel.topic) or (None,))[0]=="application"))

class NativeTicketDeleteView(discord.ui.View):
    def __init__(self,cog):
        super().__init__(timeout=None)
        self.cog=cog

    @discord.ui.button(label="Delete Ticket",style=discord.ButtonStyle.danger,custom_id="novus:application:archive-delete:v1")
    async def delete_ticket(self,interaction,button):
        channel=interaction.channel
        if not native_review_ticket(channel) or not is_staff(interaction.user):
            return await notice(interaction,False,"Only staff may delete a Novus-created review ticket.",ephemeral=True)
        row=get_report(channel.id)
        if not row or not interaction.message or row[2]!=interaction.message.id or interaction.message.author.id!=self.cog.bot.user.id:
            return await notice(interaction,False,"Application report no longer matches this ticket.",ephemeral=True)
        await interaction.response.send_message("Archive this entire ticket to #transcripts and permanently delete the channel?",view=NativeTicketDeleteConfirm(self.cog,interaction.user.id,channel.id,row[2]),ephemeral=True)

class NativeTicketDeleteConfirm(discord.ui.View):
    def __init__(self,cog,actor_id,channel_id,report_id):
        super().__init__(timeout=60)
        self.cog,self.actor_id,self.channel_id,self.report_id=cog,actor_id,channel_id,report_id

    @discord.ui.button(label="Archive & Delete",style=discord.ButtonStyle.danger)
    async def confirm(self,interaction,button):
        if interaction.user.id!=self.actor_id or interaction.channel_id!=self.channel_id or not is_staff(interaction.user):
            return await notice(interaction,False,"Only the initiating staff member may confirm.",ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        try:
            await self.cog.archive_native_ticket(interaction,self.report_id)
        except Exception:
            logger.exception("Native ticket archive/delete failed channel=%s",self.channel_id)
            await notice(interaction,True,"Ticket deletion stopped or could not be confirmed. Check #transcripts and the ticket before retrying.",ephemeral=True)

    @discord.ui.button(label="Cancel",style=discord.ButtonStyle.secondary)
    async def cancel(self,interaction,button):
        if interaction.user.id!=self.actor_id:return await notice(interaction,False,"Only the initiating staff member may cancel.",ephemeral=True)
        await interaction.response.edit_message(content="Ticket deletion cancelled.",view=None)
        self.stop()

class TrialOfferChoice(LoggedView):
    def __init__(self,cog,actor_id,report_id,origin,parent=None):
        super().__init__(timeout=120)
        self.cog=cog
        self.actor_id=actor_id
        self.report_id=report_id
        self.origin=origin
        self.parent=parent

    @discord.ui.select(placeholder="Select trial pathway (grants Trial Member)",options=[
        discord.SelectOption(label=PATHWAY_NAMES["kc"],value="kc",description=f"{TRIAL_MONTHS} month to meet requirements"),
        discord.SelectOption(label=PATHWAY_NAMES["rpp"],value="rpp",description=f"{TRIAL_MONTHS} month to complete RPP"),
        discord.SelectOption(label=PATHWAY_NAMES["raidtrial"],value="raidtrial",description=f"{RAID_TRIAL_DAYS//7} weeks • {REQUIRED_VOUCHES} unique vouches"),
    ])
    async def choose(self,interaction,select):
        if interaction.user.id!=self.actor_id:
            return await notice(interaction,False,"Only the initiating staff member may confirm.",ephemeral=True)
        if await self.cog.complete_trial_offer(interaction,self.report_id,select.values[0]):
            if self.parent is not None:
                await self.cog.update_granted_staff_panel(interaction.channel,self.report_id,self.parent)
            try:
                await self.origin.delete_original_response()
            except discord.HTTPException:
                pass
            self.stop()

    async def on_timeout(self):
        try:
            await self.origin.delete_original_response()
        except discord.HTTPException:
            pass


class ApprovalChoice(discord.ui.View):
    def __init__(self, cog, actor_id, message_id, origin, graduation=False):
        super().__init__(timeout=120)
        self.cog = cog
        self.actor_id = actor_id
        self.message_id = message_id
        self.origin = origin
        if graduation:
            self.choose.options=[o for o in self.choose.options if o.value==graduation]
            if graduation=="rpp":self.choose.options[0].label="RPP KC and CAs completed"

    async def dismiss_prompt(self):
        try:
            await self.origin.delete_original_response()
        except discord.NotFound:
            pass
        except discord.HTTPException:
            logger.warning("Could not dismiss private application approval selector", exc_info=True)

    async def on_timeout(self):
        await self.dismiss_prompt()

    @discord.ui.select(placeholder="Confirm completed membership pathway", options=[
        discord.SelectOption(label="200+ raid KC", value="standard"),
        discord.SelectOption(label="100+ KC + Inferno/Colosseum", value="alternative"),
        discord.SelectOption(label="Raid Prep Program completed", value="rpp"),
        discord.SelectOption(label="Raid Trial completed (3 vouches)", value="raidtrial"),
    ])
    async def choose(self, interaction, select):
        if interaction.user.id != self.actor_id:
            await notice(interaction, False, "Only the initiating staff member may confirm.", ephemeral=True)
            return
        await self.cog.complete_approval(interaction, self.message_id, select.values[0])
        if interaction.channel_id and final_approval(interaction.channel_id, self.message_id):
            await self.dismiss_prompt()
            self.stop()

class ApplicationCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.locks = {}
        self.cooldowns = {}
        self.staff_review_panels = {}
        self.welcome_layout_checked = set()
        self.test_checked = False
        self.details_reconciled = set()
        self.welcome_revision_checked = False
        self.ivyssa_welcome_checked = False
        self.graduation_hub_lock = asyncio.Lock()
        self.graduation_evidence_cache = {}
        self.layout_reconciled = set()
        self.trial_grant_copy_checked = False
        self.gear_display_reconciled = set()
        self.trial_welcome_verified = set()
        self.recovery_loop.start()

    def cog_unload(self):
        self.recovery_loop.cancel()

    async def fetch_stats(self, rsn, update=False):
        url = "https://api.wiseoldman.net/v2/players/" + quote(rsn, safe="")
        headers = {"User-Agent": "NovusRoleSync/1.0"}
        if WOM_API_KEY:
            headers["x-api-key"] = WOM_API_KEY
        async def request(method):
            async with self.bot.http_session.request(method, url, headers=headers, timeout=20) as response:
                if response.status != 200 and response.status != 201:
                    return None, response.status
                return await response.json(), response.status
        if update:
            try:
                data, status = await request("POST")
                if data and data.get("latestSnapshot"):
                    return extract(data), None
            except Exception:
                logger.warning("WOM update request failed for application")
        data, status = await request("GET")
        if not data and status == 404 and not update:
            data, status = await request("POST")
        if not data or not data.get("latestSnapshot"):
            if status == 404:
                return None, "WOM profile not found."
            if status in (200, 201):
                return None, "WOM snapshot unavailable."
            return None, f"WOM lookup failed (HTTP {status})."
        return extract(data), ("Saved WOM snapshot • update unconfirmed." if update else None)

    async def cache_verified(self, guild_id, discord_id, nickname):
        rsn = primary_name(nickname)
        if guild_id != GUILD or not rsn:
            return
        with closing(db()) as conn, conn:
            conn.execute("INSERT OR REPLACE INTO application_kc_cache VALUES (?, ?, ?, NULL)", (guild_id, discord_id, rsn))
        try:
            payload, _ = await self.fetch_stats(rsn)
            if payload:
                with closing(db()) as conn, conn:
                    conn.execute("UPDATE application_kc_cache SET payload=? WHERE guild_id=? AND discord_id=? AND rsn=?", (json.dumps(payload), guild_id, discord_id, rsn))
        except Exception:
            logger.exception("Application KC verification lookup failed")
        # /rsn explicitly invokes this after verification succeeds, even if the nickname did not change.
        await self.reconcile_member_applications(discord_id)

    @staticmethod
    def uses_native_ticket_marker(channel):
        return native_ticket_marker(getattr(channel,"topic",None))

    def applicant_card(self,channel,eligibility,*,submitted=False,approved=False):
        card=applicant_status_embed(eligibility,submitted=submitted,approved=approved)
        native = self.uses_native_ticket_marker(channel)
        card.set_thumbnail(url=None if native else novus_icon_url(getattr(channel, "guild", None)))
        if native:
            card.color=discord.Color(CHAMPAGNE)
        if submitted or approved:
            # Keep the meaningful approved/trial state, but remove the redundant
            # neutral submitted status; staff eligibility stays private and intact.
            if not approved:
                for i in reversed(range(len(card.fields))):
                    f=card.fields[i]
                    if f.name=="Application Status" and f.value=="Thanks! Your application is ready for staff review.":
                        card.remove_field(i)
                        card.description="\n\n".join(filter(None, [(card.description or "").rstrip(), f"{check()} **Ready for review**"]))
            return card
        if not self.uses_native_ticket_marker(channel):
            return card
        if not any(f.name=="Application Status" and f.value==APPLICATION_PENDING_TEXT for f in card.fields):
            return card
        for i,field in enumerate(card.fields):
            if field.name=="Application Status":
                card.set_field_at(i,name="Membership Requirements",value=application_membership_requirements(channel.guild),inline=False)
                break
        card.add_field(name="Trial Membership Pathways",value=format_membership_trial_pathways(),inline=False)
        card.description=(card.description or "")+"\n\n"+MEMBERSHIP_COMPLETE_PROMPT+"\n\u200b"
        image="https://raw.githubusercontent.com/jerwilson07/Novus-Sync/main/reqs.png"
        parsed=urlsplit(image)
        if parsed.scheme=="https" and parsed.hostname and not parsed.username and not parsed.password:
            card.set_image(url=image)
        return card

    def native_archive_view_for_report(self,report,rsn):
        """Reconstruct only known public application controls; preserve their exact layout."""
        rows = [r.to_dict() for r in report.components]
        controls = {c.get("custom_id") for row in rows for c in row.get("components",[])}
        public_ids = {"novus:application:form:v1","novus:application:staff-review:v1","novus:application:resubmit:v1"}
        if not controls.issubset(public_ids):
            return None
        form = "novus:application:form:v1" in controls
        review = "novus:application:staff-review:v1" in controls
        resubmit = "novus:application:resubmit:v1" in controls
        view = ApplicationView(self,rsn,verified=form and review,submitted=resubmit,
                               approved=review and not form and not resubmit,
                               separate_prompt=not form)
        actual=[item for row in application_button_layout(rows) for item in row]
        desired=[item for row in application_button_layout(view.to_components()) for item in row]
        if sorted(actual,key=lambda item: str(item[0])) != sorted(desired,key=lambda item: str(item[0])):
            return None
        return view.enable_native_archive()

    async def consolidate_native_application_intro(self,channel,report_id,applicant_id):
        """Move the native archive control to the verified application report before cleanup."""
        if not self.uses_native_ticket_marker(channel):
            return
        owner = await self.native_application_owner(channel)
        row = get_report(channel.id)
        if not owner or owner.id != applicant_id or not row or row[0] != applicant_id or row[2] != report_id:
            return
        report = await channel.fetch_message(report_id)
        if report.author.id != self.bot.user.id or report.webhook_id or not report.embeds or not public_report(report.embeds[0]):
            return
        matches = [m async for m in channel.history(limit=30,oldest_first=True)
                   if m.id != report_id and redundant_native_application_intro(m,self.bot.user.id)]
        if len(matches) != 1:
            return
        intro = await channel.fetch_message(matches[0].id)
        if not redundant_native_application_intro(intro,self.bot.user.id) or get_report(channel.id) != row:
            return
        archive_id = "novus:ticket:v1:archive"
        def archive_buttons(message):
            return [item for r in message.components for item in r.children
                    if getattr(item,"custom_id",None)==archive_id and not item.disabled]
        if not archive_buttons(report):
            view = self.native_archive_view_for_report(report,row[1])
            if view is None:
                logger.warning("Native application archive move withheld: unexpected controls channel=%s",channel.id)
                return
            await self.edit_preserving_gear(report,report.embeds,view=view)
        fresh = await channel.fetch_message(report_id)
        if fresh.author.id != self.bot.user.id or not fresh.embeds or not public_report(fresh.embeds[0]) or len(archive_buttons(fresh)) != 1 or get_report(channel.id) != row:
            raise RuntimeError("Native application archive move readback mismatch")
        # Only clean the exact old bot control once the replacement has been verified.
        intro = await channel.fetch_message(intro.id)
        if not redundant_native_application_intro(intro,self.bot.user.id):
            return
        if intro.content:
            await intro.edit(embeds=[],view=None,allowed_mentions=discord.AllowedMentions.none())
            verified = await channel.fetch_message(intro.id)
            if verified.embeds or verified.components or verified.content != intro.content:
                raise RuntimeError("Native application old control cleanup readback mismatch")
        elif not intro.pinned:
            await intro.delete()
            try:
                await channel.fetch_message(intro.id)
            except discord.NotFound:
                pass
            else:
                raise RuntimeError("Native application old control still present")
        else:
            return
        logger.info("Native application archive control consolidated channel=%s report=%s",channel.id,report_id)

    async def native_production_approval_allowed(self,channel,actor,report_id=None):
        # Non-native tickets continue through the existing legacy checks.
        if not self.uses_native_ticket_marker(channel):
            return True
        adapter=self.bot.get_cog("NativeTicketCog")
        if not adapter:
            return False
        owner=await adapter.production_ticket_owner(channel,"application")
        row=get_report(channel.id)
        if not owner or not row or row[0]!=owner.id or (report_id is not None and row[2]!=report_id):
            return False
        fresh_actor=await channel.guild.fetch_member(actor.id)
        return is_staff(fresh_actor) and fresh_actor.id!=owner.id and not fresh_actor.bot

    async def native_application_owner(self,channel):
        adapter=self.bot.get_cog("NativeTicketCog")
        if not adapter:
            return None
        return await adapter.verified_owner(channel,"application")

    async def application_is_open(self,channel,applicant_id):
        if self.uses_native_ticket_marker(channel):
            owner=await self.native_application_owner(channel)
            return bool(owner and owner.id==applicant_id)
        opening=await application_ticket_opening(channel)
        return bool(opening and ticket_open_state(opening))

    async def resolve_applicant(self, channel, *, return_unverified=False, allow_auto_verify=True):
        if channel.guild.id!=GUILD or channel.category_id!=CATEGORY or channel.permissions_for(channel.guild.default_role).view_channel:
            return None,None
        if self.uses_native_ticket_marker(channel):
            native_owner=await self.native_application_owner(channel)
            recorded=get_report(channel.id)
            if not native_owner or (recorded and recorded[0]!=native_owner.id):
                return None,None
            candidates=[native_owner]
            selected=native_owner.id
            # Native applicants use the explicit /rsn verification flow.
            # Do not infer account ownership from a nickname.
            allow_auto_verify=False
        else:
            candidates = []
            for target, overwrite in channel.overwrites.items():
                if overwrite.view_channel is not True:
                    continue
                if isinstance(target, discord.Member):
                    member = target
                elif isinstance(target, discord.Object) and getattr(target, "type", None) is discord.Member:
                    try:
                        member = await channel.guild.fetch_member(target.id)
                    except discord.HTTPException:
                        # Do not silently discard an unresolved member overwrite.
                        return None, None
                else:
                    continue
                if not member.bot:
                    candidates.append(member)
            recorded=get_report(channel.id)
            info=metadata(channel.topic)
            topic_id=info[2] if info else None
            original=None
            if len(candidates)>1 and not recorded:
                original=await application_ticket_opening(channel)
            selected=choose_application_owner(
                [m.id for m in candidates],
                saved_id=recorded[0] if recorded else None,
                topic_id=topic_id,
                trusted_opening=bool(original and ticket_open_state(original)),
            )
            if selected is None:
                return None,None
        try:
            member = await channel.guild.fetch_member(selected)
        except discord.HTTPException:
            return None, None
        perms=channel.permissions_for(member)
        if member.bot or not (perms.view_channel and perms.send_messages):
            return None,None
        if not any(r.id == ROLE_IDS["verified"] for r in member.roles):
            # Never broaden automatic RSN verification to ambiguous invitations.
            if not allow_auto_verify or len(candidates)!=1:
                return (member.id, None) if return_unverified else (None, None)
            rsn = await self.auto_verify_applicant(channel, member)
            return (member.id, rsn) if rsn or return_unverified else (None, None)
        with closing(db()) as conn:
            saved = conn.execute("SELECT rsn FROM links WHERE guild_id=? AND discord_id=?", (channel.guild.id, member.id)).fetchone()
        rsn = primary_name(saved[0] if saved and saved[0] else member.nick)
        if rsn and not (saved and saved[0]):
            with closing(db()) as conn:
                claimed = conn.execute("SELECT rsn FROM links WHERE guild_id=? AND discord_id!=? UNION ALL SELECT rsn FROM alt_links WHERE guild_id=? AND discord_id!=?", (GUILD,member.id,GUILD,member.id)).fetchall()
            if any(other[0] and sanitize_rsn(other[0]).casefold() == rsn.casefold() for other in claimed):
                return (member.id, None) if return_unverified else (None, None)
        return member.id, rsn

    async def ensure_verification_prompt(self, channel, applicant_id):
        if not applicant_id or get_report(channel.id):
            return
        if not await self.application_is_open(channel,applicant_id):
            return
        with closing(db()) as conn:
            row = conn.execute("SELECT message_id FROM application_verification_prompts WHERE channel_id=?", (channel.id,)).fetchone()
        if row:
            try:
                await channel.fetch_message(row[0])
                return
            except discord.NotFound:
                pass
            except discord.HTTPException:
                return
        # Recover a delivered prompt if the process stopped before saving.
        async for message in channel.history(limit=100):
            if message.author.id == self.bot.user.id and "RSN Verification Required" in message.content and message.content.startswith("## "):
                with closing(db()) as conn, conn:
                    conn.execute("INSERT OR REPLACE INTO application_verification_prompts VALUES (?,?)", (channel.id, message.id))
                return
        mention = "</rsn:1575000836361162773>"
        try:
            commands_list = await self.bot.tree.fetch_commands()
            command = next((c for c in commands_list if c.name == "rsn" and c.type == discord.AppCommandType.chat_input), None)
            if command:
                mention = f"</rsn:{command.id}>"
        except discord.HTTPException:
            logger.info("Application verification prompt using last confirmed RSN command ID")
        content = (
            f"## {STATUS_WARNING} RSN Verification Required\n"
            f"Please use {mention} to verify your RuneScape username. "
            "Your application eligibility report will automatically generate once verified."
        )
        message = await channel.send(content, allowed_mentions=discord.AllowedMentions.none())
        with closing(db()) as conn, conn:
            conn.execute("INSERT OR REPLACE INTO application_verification_prompts VALUES (?,?)", (channel.id, message.id))
        logger.info("Application RSN verification prompt posted channel=%s applicant=%s message=%s", channel.id, applicant_id, message.id)

    async def remove_verification_prompt(self, channel):
        with closing(db()) as conn:
            row = conn.execute("SELECT message_id FROM application_verification_prompts WHERE channel_id=?", (channel.id,)).fetchone()
        if not row:
            return
        try:
            message = await channel.fetch_message(row[0])
            if message.author.id == self.bot.user.id and "RSN Verification Required" in message.content and message.content.startswith("## "):
                await message.delete()
        except discord.NotFound:
            pass
        except discord.HTTPException:
            logger.warning("Application verification prompt cleanup deferred channel=%s", channel.id)
            return
        with closing(db()) as conn, conn:
            conn.execute("DELETE FROM application_verification_prompts WHERE channel_id=? AND message_id=?", (channel.id, row[0]))

    async def auto_verify_applicant(self, channel, member):
        # Only a genuine application ticket with one explicit human participant
        # can reach this fallback. A WOM match is a name check, not proof of ownership.
        opening = False
        async for message in channel.history(limit=20, oldest_first=True):
            if message.author.id != self.bot.user.id and (message.author.bot or message.webhook_id) and any(
                "application created" in ((e.title or "") + "\n" + (e.description or "")).casefold()
                for e in message.embeds
            ):
                opening = True
                break
        if not opening:
            return None
        name = member.display_name.strip()
        if not re.fullmatch(r"[A-Za-z0-9 _-]{1,12}", name) or not name.strip(" _-"):
            return None
        rsn = sanitize_rsn(name)
        key = rsn.casefold()
        verify = self.bot.get_cog("VerifyCog")
        verified = channel.guild.get_role(ROLE_IDS["verified"])
        if not verify or not verified:
            return None
        # Look up an existing exact profile; never auto-link a fuzzy or renamed match.
        url = "https://api.wiseoldman.net/v2/players/" + quote(rsn, safe="")
        headers = {"User-Agent": "NovusRoleSync/1.0"}
        if WOM_API_KEY:
            headers["x-api-key"] = WOM_API_KEY
        try:
            async with self.bot.http_session.get(url, headers=headers, timeout=20) as response:
                if response.status != 200:
                    return None
                data = await response.json()
            canonical = data.get("displayName") or data.get("username")
            if not isinstance(canonical, str) or not re.fullmatch(r"[A-Za-z0-9 _-]{1,12}", canonical) or sanitize_rsn(canonical).casefold() != key:
                return None
            async with verify.lock(member):
                member = await channel.guild.fetch_member(member.id)
                if verified in member.roles:
                    with closing(db()) as conn:
                        saved = conn.execute("SELECT rsn FROM links WHERE guild_id=? AND discord_id=?", (channel.guild.id, member.id)).fetchone()
                    return primary_name(saved[0] if saved and saved[0] else member.nick)
                if member.display_name.strip() != name:
                    return None
                with closing(db()) as conn:
                    claimed = conn.execute(
                        "SELECT rsn FROM links WHERE guild_id=? AND discord_id!=? "
                        "UNION ALL SELECT rsn FROM alt_links WHERE guild_id=? AND discord_id!=?",
                        (channel.guild.id, member.id, channel.guild.id, member.id),
                    ).fetchall()
                    own = conn.execute("SELECT rsn FROM links WHERE guild_id=? AND discord_id=?", (channel.guild.id, member.id)).fetchone()
                if any(row[0] and sanitize_rsn(row[0]).casefold() == key for row in claimed):
                    return None
                if own and own[0] and sanitize_rsn(own[0]).casefold() != key:
                    return None
                if member.nick != canonical:
                    await member.edit(nick=canonical, reason="Novus application exact WOM name match")
                await member.add_roles(verified, reason="Novus application exact WOM name match")
                logger.info("Application auto-verified member=%s channel=%s rsn=%s (name match only)", member.id, channel.id, canonical)
                return sanitize_rsn(canonical)
        except Exception:
            logger.exception("Application automatic name verification failed channel=%s member=%s", channel.id, member.id)
            return None

    async def graduation_evidence(self,guild,member,*,fresh=False):
        """Current assigned episode; RPP uses KC and CA evidence."""
        tc=self.bot.get_cog("TrialKCEligibilityCog")
        if not tc or not is_trial(member):return None
        from cogs.trial_kc_eligibility_cog import episode
        row=episode(member.id)
        pathway,start,deadline=await tc.trial_timing(guild,member)
        result={"count":None,"legacy":False,"pathway":pathway,"graduation":False,"deadline":deadline}
        now=datetime.datetime.now(datetime.timezone.utc)
        if not row or not start or not deadline or not start<=now<=deadline:return result
        if not any(r.id==ROLE_IDS["verified"] for r in member.roles):return result
        eid=row["episode_id"]
        result["episode_id"]=eid
        if pathway=="raidtrial":
            window=await active_vouch_window(self.bot,guild,member)
            if window and window[0]==eid:
                count=len(get_vouches(GUILD,member.id,window))
                result["count"]=count
                if count>=REQUIRED_VOUCHES:
                    result.update(approval_pathway="raidtrial",summary=f"{check()} **Raid Trial completed** • {count}/{REQUIRED_VOUCHES} unique vouches")
        elif pathway in ("kc","rpp"):
            key=(member.id,eid,pathway)
            cached=self.graduation_evidence_cache.get(key)
            if not fresh and cached and time.monotonic()-cached[0]<1800:
                return {**cached[1],"deadline":deadline}
            payload=await tc.wom_payload(member)
            if payload:
                if pathway=="kc":
                    total,qualification=kc_qualification(payload["values"])
                    if qualification:
                        result.update(approval_pathway="standard" if total>=STANDARD_RAID_KC else "alternative",summary=f"{check()} **KC requirement met** • {total:,} raid KC\n{qualification}")
                else:
                    progress=await tc.rpp_member_progress(payload)
                    ca=progress.get("ca") or []
                    kc=progress.get("kc") or []
                    result["rpp_progress"]=progress
                    if rpp_complete(progress):
                        result.update(approval_pathway="rpp",summary=f"{check()} **RPP benchmarks met**\n{len(ca)}/{len(ca)} required CAs • {len(kc)}/{len(kc)} KC benchmarks")
            current=episode(member.id)
            if not current or current["episode_id"]!=eid:return None
            result["graduation"]=bool(result.get("approval_pathway"))
            self.graduation_evidence_cache[key]=(time.monotonic(),dict(result))
        result["graduation"]=bool(result.get("approval_pathway"))
        return result

    async def trial_context(self, channel, applicant_id, *, fresh=False):
        if not applicant_id or channel.id==TEST_CHANNEL:return None
        try:
            member=await channel.guild.fetch_member(applicant_id)
        except discord.NotFound as exc:
            if exc.code==10007:  # Discord Unknown Member; owner may have left.
                return None
            raise
        if not is_trial(member):return None
        try:
            trial=await self.graduation_evidence(channel.guild,member,fresh=fresh)
            if trial is None:
                return {"count":None,"legacy":True,"pathway":None,"graduation":False}
            trial["graduation"]=trial["graduation"] and private_graduation_channel(channel,member)
            from trial_cp_notice import add_trial_cp_notice,notice_enabled
            if trial["graduation"] and notice_enabled():
                probe=discord.Embed()
                trial["cp_state"]=await add_trial_cp_notice(probe,self.bot,channel.guild,member,trial.get("episode_id"))
                if probe.fields:
                    trial["cp_display"]=probe.fields[0].value
            return trial
        except Exception:
            logger.exception("Trial eligibility lookup failed applicant=%s",applicant_id)
            return {"count":None,"legacy":True,"pathway":None,"graduation":False}

    def remember_staff_review(self, channel_id, report_id, view):
        # Ephemeral webhook tokens expire; keep only recently opened review panels.
        now = time.monotonic()
        for key, entries in list(self.staff_review_panels.items()):
            active = [(stamp, panel) for stamp, panel in entries if now-stamp < 780]
            if active:
                self.staff_review_panels[key] = active
            else:
                self.staff_review_panels.pop(key, None)
        self.staff_review_panels.setdefault((channel_id, report_id), []).append((now, view))

    def final_staff_card(self, card, channel, report_id):
        approval = final_approval(channel.id, report_id)
        if not approval or public_report(card):
            return card
        card = discord.Embed.from_dict(copy.deepcopy(card.to_dict()))
        reviewer_id, pathway = approval
        for i, field in enumerate(card.fields):
            if field.name != "Application Status":
                continue
            lines = [line for line in field.value.splitlines()
                     if "Staff approval pending" not in line
                     and "approval** complete" not in line
                     and "approval complete**" not in line
                     and not line.startswith("**Pathway:**")]
            lines = [line for line in lines if line.strip("\u200b\u2800 ")]
            lines.append(f"{check()} **{'Test approval' if channel.id == TEST_CHANNEL else 'Staff approval'} complete** (by <@{reviewer_id}>)")
            lines.append(f"**Pathway:** {PATHWAYS[pathway]}")
            card.set_field_at(i, name=field.name, value="\n".join(lines), inline=False)
            break
        card.set_thumbnail(url=novus_icon_url(getattr(channel, "guild", None)))
        if channel.id != TEST_CHANNEL:
            card.color = discord.Color.green()
        return card

    async def refresh_final_staff_panels(self, channel, report_id, card):
        if not final_approval(channel.id, report_id):
            return
        final = self.final_staff_card(card, channel, report_id)
        for stamp, panel in self.staff_review_panels.pop((channel.id, report_id), []):
            try:
                if time.monotonic()-stamp < 780 and panel.review_message is not None:
                    await panel.review_message.edit(embed=final, view=None, allowed_mentions=discord.AllowedMentions.none())
            except Exception:
                logger.warning("Expired or unavailable private staff review channel=%s report=%s", channel.id, report_id, exc_info=True)
            finally:
                panel.stop()

    async def open_staff_review(self, interaction):
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != GUILD or channel.category_id != CATEGORY or not is_staff(interaction.user):
            return await notice(interaction, False, "This panel is available to Novus staff only.", ephemeral=True)
        row = get_report(channel.id)
        if not row or not interaction.message or interaction.message.id != row[2]:
            return await notice(interaction, False, "This application is no longer active.", ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with self.locks.setdefault(channel.id, asyncio.Lock()):
            row = get_report(channel.id)
            if not row or row[2] != interaction.message.id:
                return await notice(interaction, True, "This application is no longer active.", ephemeral=True)
            applicant_id, rsn, report_id = row
            message = await channel.fetch_message(report_id)
            if message.author.id != self.bot.user.id or not message.embeds or message.embeds[0].title not in REPORT_TITLES:
                return await notice(interaction, True, "Application report unavailable.", ephemeral=True)
            card = private_eligibility(message)
            approved = bool(final_approval(channel.id, report_id))
            reviewer = gear_reviewer(channel.id, report_id)
            trial = await self.trial_context(channel, applicant_id) if not approved else None
            if public_report(card):
                payload, note = await self.get_payload(rsn, applicant_id, update=False)
                card = report_embed(rsn,payload,channel.id==TEST_CHANNEL,note,reviewer,trial=trial,logo_url=novus_icon_url(channel.guild),applicant_id=applicant_id)
                store_private_eligibility(channel.id, report_id, card)
            card=active_trial_card(card,trial)
            if self.uses_native_ticket_marker(channel):
                card=card.copy()
                card.set_thumbnail(url=novus_icon_url(getattr(channel, "guild", None)))
            if approved:
                card=self.final_staff_card(card, channel, report_id)
                await interaction.followup.send(embed=card,ephemeral=True,wait=True,allowed_mentions=discord.AllowedMentions.none())
                return
            view = ApplicationView(self, rsn, verified=bool(reviewer), approved=approved, submitted=bool(form_submission(channel.id,report_id)), separate_prompt=True, trial=bool(trial), graduation=trial["approval_pathway"] if graduation_ready(trial) else False, private_report_id=report_id)
            view.review_message=await interaction.followup.send(embed=card,view=view,ephemeral=True,wait=True,allowed_mentions=discord.AllowedMentions.none())
            self.remember_staff_review(channel.id, report_id, view)

    async def update_granted_staff_panel(self,channel,report_id,parent):
        # Edit only the private staff response that initiated this trial.
        try:
            if parent.review_message is None:
                return
            row=get_report(channel.id)
            if not row or row[2]!=report_id:
                return
            report=await channel.fetch_message(report_id)
            trial=await self.trial_context(channel,row[0])
            approved=bool(final_approval(channel.id,report_id))
            card=active_trial_card(private_eligibility(report),trial) if not approved else private_eligibility(report)
            view=ApplicationView(self,row[1],verified=bool(gear_reviewer(channel.id,report_id)),approved=approved,submitted=bool(form_submission(channel.id,report_id)),separate_prompt=True,trial=bool(trial),graduation=trial["approval_pathway"] if graduation_ready(trial) else False,private_report_id=report_id)
            view.review_message=await parent.review_message.edit(embed=card,view=view,allowed_mentions=discord.AllowedMentions.none())
            parent.stop()
            if not approved:
                self.remember_staff_review(channel.id, report_id, view)
            logger.info("Staff trial review panel refreshed channel=%s report=%s",channel.id,report_id)
        except Exception:
            logger.exception("Staff trial review panel could not be edited; reopen Staff Review channel=%s",channel.id)

    async def show_trial_vouches(self, interaction, *, report_id=None):
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != GUILD or channel.category_id != CATEGORY or not is_staff(interaction.user):
            await notice(interaction, False, "Only staff may view trial vouches.", ephemeral=True)
            return
        row = get_report(channel.id)
        if not row or not row[0] or not interaction.message or row[2] != (report_id or interaction.message.id):
            await notice(interaction, False, "This report is no longer active.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            member = await channel.guild.fetch_member(row[0])
            if not is_trial(member):
                await notice(interaction, True, "This applicant is not a current Trial Member.", ephemeral=True)
                return
            window=await active_vouch_window(self.bot,channel.guild,member)
            if not window:
                await notice(interaction,True,"No verified active Raid Trial. Check the assigned pathway.",ephemeral=True)
                return
            rows=get_vouches(GUILD,member.id,window)
            legacy=False
            embed = discord.Embed(title="✦ Novus Trial Vouches", description=f"**Trial Member:** {member.mention}", color=discord.Color.green() if len(rows)>=REQUIRED_VOUCHES else discord.Color(0x00A8E1))
            embed.add_field(name="Vouch Progress", value=f"**{len(rows)}/{REQUIRED_VOUCHES}** unique vouches", inline=False)
            add_vouch_feedback(embed, rows)
            embed.set_footer(text="Novus Sync - Trial Vouches")
            embed.set_thumbnail(url=novus_icon_url(channel.guild))
            if legacy:
                embed.add_field(name="Staff review", value="Existing vouch records may predate tracking. Confirm these apply to the current trial.", inline=False)
            if not private_graduation_channel(await self.bot.fetch_channel(channel.id),member):
                return await notice(interaction,True,"This ticket is not private to the applicant and staff; vouches were not posted.",ephemeral=True)
            await interaction.followup.send(embed=embed, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
        except Exception:
            logger.exception("Application vouch review failed")
            await notice(interaction, True, "Vouches could not be retrieved. Try /vouches or refresh later.", ephemeral=True)

    async def application_ca_evidence(self,rsn,payload,include_qualified=False):
        """Use the shared rate-limited client, never delay approval on missing CA data."""
        result=dict(payload)
        values=result.get("values",{})
        total=sum(values.get(k) or 0 for _,k in RAIDS)
        if not include_qualified and (total>=STANDARD_RAID_KC or (total>=ALTERNATE_RAID_KC and any((values.get(k) or 0)>0 for _,k in EXTRAS))):
            return result
        rp=self.bot.get_cog("RuneProfileCog")
        name=primary_name(result.get("name"))
        if not rp or not name or sanitize_rsn(name).casefold()!=sanitize_rsn(rsn).casefold():
            result["runeprofile"]={"status":"unverified"}
            return result
        async def lookup():
            profile,status=await rp.request(name)
            if status==404:
                return {"status":"not_found"}
            if status!=200 or not isinstance(profile,dict) or sanitize_rsn(str(profile.get("username",""))).casefold()!=sanitize_rsn(name).casefold():
                return {"status":"unverified"}
            raw=await rp.task_data(name)
            if not raw:
                return {"status":"unverified"}
            from cogs.runeprofile_cog import parse_tasks
            parsed=parse_tasks(raw)
            if not parsed:
                return {"status":"unverified"}
            tier,points=parsed
            updated=profile.get("updatedAt")
            if isinstance(updated,str):
                try:
                    updated=datetime.datetime.fromisoformat(updated.replace("Z","+00:00")).date().isoformat()
                except ValueError:
                    updated=None
            else:
                updated=None
            return {"status":"verified","tier":tier,"points":points,"updated":updated,
                    "completed_tasks":sum(1 for t in raw["data"] if isinstance(t,dict) and t.get("completed") is True and t.get("exempt") is False),
                    "tasks":raw}
        try:
            result["runeprofile"]=await asyncio.wait_for(lookup(),timeout=20)
        except Exception:
            logger.info("Application RuneProfile lookup unavailable for rsn=%s",name)
            result["runeprofile"]={"status":"unverified"}
        return result

    async def get_payload(self, rsn, applicant_id, update=False, include_ca=True, research_baseline=False):
        try:
            payload, note = await self.fetch_stats(rsn, update=update)
        except Exception:
            logger.exception("Application WOM lookup failed")
            payload, note = None, "WOM lookup unavailable."
        if payload:
            if applicant_id:
                with closing(db()) as conn, conn:
                    conn.execute("INSERT OR REPLACE INTO application_kc_cache VALUES (?, ?, ?, ?)", (GUILD, applicant_id, rsn, json.dumps(payload)))
            return (await self.application_ca_evidence(rsn,payload,include_qualified=research_baseline) if include_ca else payload), note
        if applicant_id and note != "WOM profile not found.":
            with closing(db()) as conn:
                cached = conn.execute("SELECT rsn, payload FROM application_kc_cache WHERE guild_id=? AND discord_id=?", (GUILD, applicant_id)).fetchone()
            if cached and cached[1] and sanitize_rsn(cached[0]).casefold() == sanitize_rsn(rsn).casefold():
                payload=json.loads(cached[1])
                return (await self.application_ca_evidence(rsn,payload,include_qualified=research_baseline) if include_ca else payload), "WOM lookup failed • cached snapshot; refresh before approval."
        return None, note

    async def ensure_form_prompt(self, channel, submitted=False):
        prompt_id = get_form_prompt(channel.id)
        if prompt_id:
            try:
                prompt = await channel.fetch_message(prompt_id)
                if prompt.author.id == self.bot.user.id:
                    return prompt
                raise RuntimeError("Saved application prompt is not owned by Novus Sync")
            except discord.NotFound:
                pass
        # Recover a standalone prompt if posting succeeded immediately before a restart.
        async for candidate in channel.history(limit=30):
            if candidate.author.id == self.bot.user.id and not candidate.embeds and candidate.content == APPLICATION_INTRO and any(
                getattr(child, "custom_id", None) == "novus:application:prompt:v2"
                for action_row in candidate.components for child in action_row.children
            ):
                save_form_prompt(channel.id, candidate.id)
                return candidate
        prompt = await channel.send(
            APPLICATION_SUBMITTED if submitted else APPLICATION_INTRO,
            view=None if submitted else ApplicationPromptView(self),
            allowed_mentions=discord.AllowedMentions.none(),
        )
        save_form_prompt(channel.id, prompt.id)
        return prompt

    async def remove_completed_form_prompt(self,channel,report_id):
        if not final_approval(channel.id,report_id):return
        prompt_id=get_form_prompt(channel.id)
        if not prompt_id:return
        try:
            prompt=await channel.fetch_message(prompt_id)
        except discord.NotFound:
            return
        if prompt.author.id!=self.bot.user.id:return
        if prompt_id==report_id:
            if prompt.embeds and prompt.embeds[0].title in REPORT_TITLES and prompt.content=="**Application complete.**":
                await prompt.edit(content=None,allowed_mentions=discord.AllowedMentions.none())
        elif not prompt.embeds and not prompt.attachments and prompt.content in ("**Application complete.**","**Trial requirements ready for staff review.**","**Raid Trial complete. Staff approval pending.**",APPLICATION_SUBMITTED,APPLICATION_INTRO):
            await prompt.delete()
        else:
            return
        with closing(db()) as conn,conn:
            conn.execute("DELETE FROM application_form_prompts WHERE channel_id=? AND message_id=?",(channel.id,prompt_id))
        logger.info("Redundant completed application prompt removed channel=%s prompt=%s",channel.id,prompt_id)

    async def fresh_gear_uploads(self, cards, attachments):
        """Replace retained Discord attachment records with original fresh files.

        Editing a message with retained embed attachments can expose the same
        images as a separate gallery. Never remove unmatched evidence.
        """
        images=[card for card in cards if card.image.url]
        names=[a.filename for a in attachments]
        if (not 1<=len(names)<=4 or len(set(names))!=len(names)
                or len(images)!=len(names)
                or restore_gear_image_references(images,attachments)!=len(names)
                or {card.image.url for card in images}!={f"attachment://{name}" for name in names}):
            raise RuntimeError("Cannot safely re-upload all application gear images")
        files=[]
        try:
            for attachment in attachments:
                files.append(await asyncio.wait_for(attachment.to_file(filename=attachment.filename),timeout=30))
            return files
        except BaseException:
            for file in files:
                file.close()
            raise

    async def edit_preserving_gear(self,message,cards,**kwargs):
        """Re-upload original evidence for cosmetic edits instead of retaining raw files."""
        cards=[card.copy() for card in cards]
        files=[]
        try:
            if getattr(message,"attachments",None):
                files=await self.fresh_gear_uploads(cards,message.attachments)
                kwargs["attachments"]=files
            elif len(cards)>1 and cards[1].title in DETAILS_TITLES and any(c.image.url for c in cards[1:]):
                # Some Discord readbacks omit the attachment list for embedded files.
                # Re-upload the verified CDN originals instead of relying on stale URLs.
                files=await self.download_gear_files(message.guild,cards[1:])
                for card,file in zip((c for c in cards[1:] if c.image.url),files):
                    card.set_image(url=f"attachment://{file.filename}")
                kwargs["attachments"]=files
            return await message.edit(embeds=cards,allowed_mentions=discord.AllowedMentions.none(),**kwargs)
        finally:
            for file in files:
                file.close()

    async def clean_submitted_ticket(self,channel,report_id):
        """Remove only our redundant submission prompts; retain evidence and live controls."""
        if not form_submission(channel.id,report_id):
            return
        report=await channel.fetch_message(report_id)
        if report.author.id!=self.bot.user.id or len(report.embeds)<2 or report.embeds[0].title not in REPORT_TITLES:
            return
        cards=[e.copy() for e in report.embeds]
        changed=False
        for card in cards:
            if card.footer.text in (PUBLIC_REPORT_FOOTER,"Novus Sync - Application","Novus Membership"):
                card.remove_footer();changed=True
        kwargs={}
        if report.content==APPLICATION_SUBMITTED:kwargs["content"]=None
        key=(channel.id,report_id)
        # A prior cosmetic edit may have converted attachment:// references
        # back to CDN URLs, making the same image appear above the embed.
        # Repair the current report once per process by re-uploading original
        # bytes with fresh attachment references; preserve interactive controls.
        repair=(key not in self.gear_display_reconciled and bool(report.attachments)
                and any(card.image.url for card in cards))
        if changed or kwargs or repair:
            if changed or repair:
                expected=[a.filename for a in report.attachments]
                await self.edit_preserving_gear(report,cards,**kwargs)
                if repair:
                    await self.confirm_combined_application(channel,report_id,expected)
                    logger.info("Application gear embedding verified channel=%s report=%s",channel.id,report_id)
            else:
                await self.edit_preserving_gear(report,cards,**kwargs)
        self.gear_display_reconciled.add(key)
        prompt_id=get_form_prompt(channel.id)
        if prompt_id and prompt_id!=report_id:
            try:
                prompt=await channel.fetch_message(prompt_id)
            except discord.NotFound:
                prompt=None
            if prompt is None or (prompt.author.id==self.bot.user.id and not prompt.embeds and not prompt.attachments and not prompt.components and prompt.content==APPLICATION_SUBMITTED):
                if prompt:await prompt.delete()
                with closing(db()) as conn,conn:
                    conn.execute("DELETE FROM application_form_prompts WHERE channel_id=? AND message_id=?",(channel.id,prompt_id))
    async def update_form_prompt(self, channel, content):
        prompt_id = get_form_prompt(channel.id)
        if prompt_id:
            try:
                prompt = await channel.fetch_message(prompt_id)
            except discord.NotFound:
                return
            if prompt.author.id == self.bot.user.id:
                await prompt.edit(content=content, view=None, allowed_mentions=discord.AllowedMentions.none())

    async def download_gear_files(self, guild, details):
        limit=min(getattr(guild,"filesize_limit",10*1024*1024),10*1024*1024)
        total_size=0
        files=[]
        try:
            for embed in details:
                if not embed.image.url:
                    continue
                url,filename=discord_gear_url(embed)
                if not url:
                    raise RuntimeError("Gear image has no trusted Discord attachment URL")
                async with self.bot.http_session.get(url,timeout=30,allow_redirects=False) as response:
                    if response.status!=200 or not response.headers.get("Content-Type","").startswith("image/"):
                        raise RuntimeError("Gear image download failed")
                    data=bytearray()
                    async for chunk in response.content.iter_chunked(65536):
                        data.extend(chunk)
                        if len(data)>limit:
                            raise RuntimeError("Gear image exceeds migration limit")
                    if not data:
                        raise RuntimeError("Gear image is empty")
                total_size+=len(data)
                if total_size>25*1024*1024:
                    raise RuntimeError("Gear images exceed migration limit")
                files.append(discord.File(io.BytesIO(data),filename=filename))
            if not 1<=len(files)<=4 or len({f.filename for f in files})!=len(files):
                raise RuntimeError("Invalid gear image count or duplicate filenames")
            return files
        except BaseException:
            for file in files:
                file.close()
            raise

    async def edit_application_report(self, message, eligibility, details=None, attachments=None, submission_line=None, **kwargs):
        temporary=[]
        try:
            if details is None:
                details = [e.copy() for e in message.embeds[1:]]
                if details:
                    restored = restore_gear_image_references(details, message.attachments)
                    if restored != sum(bool(e.image.url) for e in details):
                        if message.attachments:
                            raise RuntimeError("Cannot safely retain all application gear images")
                        temporary=await self.download_gear_files(message.guild,details)
                        image_embeds=[e for e in details if e.image.url]
                        for embed,file in zip(image_embeds,temporary):
                            embed.set_image(url=f"attachment://{file.filename}")
                        attachments=temporary
                    else:
                        attachments = list(message.attachments)
            if attachments and all(isinstance(a,discord.Attachment) for a in attachments):
                temporary=await self.fresh_gear_uploads(details or [],attachments)
                attachments=temporary
            if details:
                submission_line = submission_line or application_submission_line(*message.embeds, *details)
            embeds = combined_application_embeds(eligibility, details, submission_line)
            offer=trial_offer(message.channel.id,message.id)
            if offer and offer[4] is not None and not final_approval(message.channel.id,message.id):
                for i,field in enumerate(embeds[0].fields):
                    if field.name=="Application Status":
                        lines=[line for line in field.value.splitlines() if "**Trial membership granted**" not in line and not line.startswith("**Trial pathway:**")]
                        with closing(db()) as conn:
                            current=conn.execute("SELECT pathway FROM trial_kc_pathways WHERE episode_id=?",(offer[4],)).fetchone()
                        pathway=current[0] if current and current[0] in PATHWAY_NAMES else offer[2]
                        lines.extend([f"{check()} **Trial membership granted** (by <@{offer[1]}>)",f"**Trial pathway:** {TRIAL_OFFER_PATHWAYS[pathway]}"])
                        embeds[0].set_field_at(i,name=field.name,value="\n".join(lines),inline=False)
                        break
            if attachments is not None:
                kwargs["attachments"] = attachments
            view=kwargs.get("view")
            if isinstance(view,ApplicationView) and self.uses_native_ticket_marker(message.channel):
                view.enable_native_archive()
            elif view is not None and native_review_ticket(message.channel):
                self.add_native_delete_control(view)
            store_private_eligibility(message.channel.id,message.id,embeds[0])
            embeds[0] = self.applicant_card(message.channel,embeds[0], submitted=bool(details or form_submission(message.channel.id,message.id)), approved=bool(final_approval(message.channel.id,message.id)))
            if self.uses_native_ticket_marker(message.channel):
                for detail in embeds[1:]:
                    detail.color=discord.Color(CHAMPAGNE)
                    detail.set_thumbnail(url=None)
                    for i in reversed(range(len(detail.fields))):
                        if detail.fields[i].name=="Gear Screenshots":
                            detail.remove_field(i)
                        elif detail.fields[i].name=="Membership Pathway":
                            field=detail.fields[i]
                            value=field.value.replace("200+ total raid KC", "200+ KC").replace("100+ raid KC + Infernal Cape", "100+ KC + Infernal Cape")
                            if value!=field.value:
                                detail.set_field_at(i,name=field.name,value=value,inline=field.inline)
            return await message.edit(embeds=embeds, allowed_mentions=discord.AllowedMentions.none(), **kwargs)
        finally:
            for file in temporary:
                file.close()

    async def confirm_combined_application(self, channel, report_id, expected_filenames, source_paths=()):
        confirmed = await channel.fetch_message(report_id)
        if confirmed.author.id != self.bot.user.id or len(confirmed.embeds)<2 or confirmed.embeds[0].title not in REPORT_TITLES or confirmed.embeds[1].title not in DETAILS_TITLES:
            raise RuntimeError("Combined application readback mismatch")
        actual = sorted(a.filename for a in confirmed.attachments)
        details = [e.copy() for e in confirmed.embeds[1:]]
        expected=sorted(expected_filenames)
        if actual==expected and restore_gear_image_references(details,confirmed.attachments)==len(expected):
            return confirmed
        if actual:
            raise RuntimeError("Combined gear attachment readback mismatch")
        # Discord may omit attachment metadata when images are rendered inside embeds.
        # Verify the new message's independent CDN images before removing any legacy message.
        urls=[discord_gear_url(e) for e in details if e.image.url]
        if len(urls)!=len(expected) or any(not url for url,_ in urls) or sorted(name for _,name in urls)!=expected:
            raise RuntimeError("Combined embedded gear readback mismatch")
        if any(urlsplit(url).path in source_paths for url,_ in urls):
            raise RuntimeError("Combined gear still references original message attachment")
        verified=await self.download_gear_files(channel.guild,details)
        try:
            if sorted(file.filename for file in verified)!=expected:
                raise RuntimeError("Combined embedded gear download mismatch")
        finally:
            for file in verified:
                file.close()
        logger.info("Combined application embedded gear verified channel=%s report=%s images=%s",channel.id,report_id,len(expected))
        return confirmed

    async def separate_test_report(self, channel, row):
        # Only migrate the explicitly designated test ticket; preserve its saved reviews.
        if channel.id != TEST_CHANNEL or final_approval(channel.id, row[2]):
            return
        applicant_id, rsn, old_id = row
        old = await channel.fetch_message(old_id)
        if old.author.id != self.bot.user.id or not old.embeds or old.embeds[0].title not in REPORT_TITLES:
            return
        prompt_id = get_form_prompt(channel.id)
        if prompt_id and prompt_id < old_id and not old.content:
            return
        submitted = bool(form_submission(channel.id, old_id))
        if submitted or len(old.embeds)>1:
            return
        reviewer = gear_reviewer(channel.id, old_id)
        prompt = await self.ensure_form_prompt(channel, submitted)
        # The old report stays intact until the replacement and database migration succeed.
        eligibility = private_eligibility(old)
        replacement = await channel.send(embed=self.applicant_card(channel,eligibility,submitted=submitted), view=ApplicationView(self, rsn, verified=bool(reviewer), submitted=submitted, separate_prompt=True), allowed_mentions=discord.AllowedMentions.none())
        store_private_eligibility(channel.id,replacement.id,eligibility)
        try:
            with closing(db()) as conn, conn:
                conn.execute("UPDATE application_kc_reports SET message_id=? WHERE channel_id=? AND message_id=?", (replacement.id, channel.id, old_id))
                conn.execute("UPDATE application_gear_reviews SET message_id=? WHERE channel_id=? AND message_id=?", (replacement.id, channel.id, old_id))
                conn.execute("UPDATE application_form_submissions SET report_id=? WHERE channel_id=? AND report_id=?", (replacement.id, channel.id, old_id))
        except Exception:
            await replacement.delete()
            raise
        try:
            await old.delete()
        except discord.HTTPException:
            logger.warning("Replacement test report active; old report could not be removed")
        logger.info("Application prompt separated in test ticket channel=%s prompt=%s report=%s", channel.id, prompt.id, replacement.id)

    async def publish(self, channel):
        if channel.guild.id != GUILD or channel.category_id != CATEGORY:
            return
        lock = self.locks.setdefault(channel.id, asyncio.Lock())
        async with lock:
            if get_report(channel.id):
                await self.remove_verification_prompt(channel)
                return
            test = channel.id == TEST_CHANNEL
            if test:
                applicant_id, rsn = None, "Vecs"
            else:
                applicant_id, rsn = await self.resolve_applicant(channel, return_unverified=True)
            if not rsn:
                if applicant_id and not test:
                    await self.ensure_verification_prompt(channel, applicant_id)
                logger.info("Application report deferred channel=%s applicant=%s; owner or RSN unresolved", channel.id, applicant_id)
                return
            # Recover a bot-owned report if posting succeeded before the database write.
            async for msg in channel.history(limit=100):
                if msg.author.id != self.bot.user.id or not msg.embeds or msg.embeds[0].title not in REPORT_TITLES:
                    continue
                description = msg.embeds[0].description or ""
                expected = "**Applicant:** " + discord.utils.escape_markdown(rsn)
                identity_lines=description.splitlines()
                exact_owner=bool(applicant_id and identity_lines and identity_lines[0]==f"**Applicant:** <@{applicant_id}>" and all(line.casefold()==("**RSN:** "+discord.utils.escape_markdown(rsn)).casefold() for line in identity_lines if line.startswith("**RSN:** ")))
                if description.split("\n", 1)[0].casefold() != expected.casefold() and not exact_owner:
                    logger.warning("Unmapped application report has mismatched RSN in %s; manual review needed", channel.id)
                    return
                save_report(channel.id, applicant_id, rsn, msg.id)
                await self.remove_verification_prompt(channel)
                logger.info("Recovered application report channel=%s message=%s", channel.id, msg.id)
                return
            # Capture the applicant's status before any approval can change roles.
            if applicant_id and not test:
                try:
                    member = await channel.guild.fetch_member(applicant_id)
                    role_names = canonical_role_names(member)
                    origin = "existing" if "member" in role_names else ("trial" if "trial member" in role_names else "new")
                    with closing(db()) as conn, conn:
                        conn.execute("CREATE TABLE IF NOT EXISTS council_application_origins (channel_id INTEGER PRIMARY KEY, applicant_id INTEGER, origin TEXT NOT NULL, recorded_at TEXT NOT NULL)")
                        conn.execute("INSERT OR IGNORE INTO council_application_origins VALUES (?,?,?,?)", (channel.id, applicant_id, origin, datetime.datetime.now(datetime.timezone.utc).isoformat()))
                except Exception:
                    logger.exception("Council application origin not recorded; application continues")
            payload, note = await self.get_payload(rsn, applicant_id, update=True, research_baseline=bool(applicant_id and not test))
            if applicant_id and not test:
                try:
                    save_application_research_baseline(channel.id,applicant_id,rsn,payload)
                    logger.info("Council applicant CA baseline captured channel=%s status=%s",channel.id,((payload or {}).get("runeprofile") or {}).get("status","unverified"))
                except Exception:
                    logger.exception("Applicant CA research baseline could not be saved; application continues")
            trial = await self.trial_context(channel, applicant_id)
            eligibility = report_embed(rsn, payload, test, note, trial=trial, logo_url=novus_icon_url(channel.guild), applicant_id=applicant_id)
            message = await channel.send(embed=self.applicant_card(channel,eligibility), view=ApplicationView(self, rsn, separate_prompt=False, trial=trial is not None, graduation=trial.get("approval_pathway") if graduation_ready(trial) else False, native_archive=self.uses_native_ticket_marker(channel)), allowed_mentions=discord.AllowedMentions.none())
            store_private_eligibility(channel.id,message.id,eligibility)
            save_report(channel.id, applicant_id, rsn, message.id)
            await self.remove_verification_prompt(channel)
            await self.consolidate_native_application_intro(channel,message.id,applicant_id)
            logger.info("Application KC report published channel=%s message=%s rsn=%s total=%s", channel.id, message.id, rsn, sum(payload["values"].get(k) or 0 for _,k in RAIDS) if payload and any(payload["values"].get(k) is not None for _,k in RAIDS) else "unavailable")

    async def preview_approval_embeds(self):
        # Explicit staff request: Area 51 only. No real applicant or approval writes.
        channel = self.bot.get_channel(AREA51_CHANNEL)
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != GUILD:
            return
        if channel.permissions_for(channel.guild.default_role).view_channel:
            logger.warning("Approval preview withheld: Area 51 is not private")
            return
        marker = "**Staff preview: application approval embeds (no roles changed)**"
        deadline = int((datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=30)).timestamp())
        samples = (
            ("trial", compact_trial_grant_notice(
                f"<@0>\\n**Trial Membership Granted**\\n**Pathway:** {TRIAL_OFFER_PATHWAYS['rpp']}\\n**Deadline:** <t:{deadline}:D>".replace("\\n", "\n"), channel.guild)),
            ("full", full_member_welcome(channel.guild, 0)),
            ("graduation", graduation_welcome(0, "raidtrial")),
        )
        for name, body in samples:
            key = "area51-approval-embed-preview-20261214-" + name
            with closing(db()) as conn:
                if conn.execute("SELECT 1 FROM application_message_tests WHERE test_key=?", (key,)).fetchone():
                    continue
            label = marker + " | " + name
            _, card = approval_welcome_embed(body, 0)
            existing = None
            async for candidate in channel.history(limit=100):
                if candidate.author.id == self.bot.user.id and candidate.content == label:
                    existing = candidate
                    break
            if existing is None:
                existing = await channel.send(label, embed=card, allowed_mentions=discord.AllowedMentions.none())
            confirmed = await channel.fetch_message(existing.id)
            if confirmed.author.id != self.bot.user.id or confirmed.content != label or len(confirmed.embeds) != 1:
                raise RuntimeError("Area 51 approval preview readback failed")
            with closing(db()) as conn, conn:
                conn.execute("INSERT OR IGNORE INTO application_message_tests VALUES (?, ?)", (key, confirmed.id))
            logger.info("Area 51 approval preview verified kind=%s message=%s", name, confirmed.id)

    @commands.Cog.listener()
    async def on_ready(self):
        if os.environ.get("NOVUS_APPLICATION_PREVIEW_ENABLED")!="true":
            return
        try:
            await self.preview_approval_embeds()
        except Exception:
            logger.exception("Area 51 approval preview failed")
        if self.test_checked:
            return
        self.test_checked = True
        channel = self.bot.get_channel(TEST_CHANNEL)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(TEST_CHANNEL)
            except discord.HTTPException:
                logger.warning("Application test ticket unavailable")
                return
        try:
            if isinstance(channel, discord.TextChannel) and channel.guild.id == GUILD and channel.category_id == CATEGORY:
                row = get_report(channel.id)
                if row:
                    applicant_id, rsn, message_id = row
                    message = await channel.fetch_message(message_id)
                    if message.author.id == self.bot.user.id and any(e.title in REPORT_TITLES for e in message.embeds) and not final_approval(channel.id, message.id):
                        payload, note = await self.get_payload(rsn, applicant_id, update=False)
                        if payload or report_has_no_raid_data(message):
                            reviewer = gear_reviewer(channel.id, message.id)
                            await self.edit_application_report(message, report_embed(rsn, payload, True, note, reviewer, logo_url=novus_icon_url(channel.guild), applicant_id=applicant_id), content=form_content(channel.id, message.id), view=ApplicationView(self, rsn, verified=bool(reviewer), submitted=bool(form_submission(channel.id, message.id)), separate_prompt=bool(get_form_prompt(channel.id))))
                            logger.info("Restyled existing application test report channel=%s message=%s", channel.id, message.id)
                else:
                    await self.publish(channel)
        except Exception:
            logger.exception("Application test report failed")

    async def test_application_messages(self, channel):
        # One-time, explicitly requested rendering test; never invokes approval or changes roles.
        if channel.guild.id != GUILD or channel.category_id != CATEGORY or channel.id != TEST_CHANNEL:
            return
        key = "vecs-intro-welcome-20261125-v2"
        marker = "**Staff test - welcome message preview (no roles changed)**\n"
        with closing(db()) as conn:
            if conn.execute("SELECT 1 FROM application_message_tests WHERE test_key=?", (key,)).fetchone():
                return
        row = get_report(channel.id)
        if not row:
            raise RuntimeError("Test report not found")
        report = await channel.fetch_message(row[2])
        if report.author.id != self.bot.user.id or not any(e.title in REPORT_TITLES for e in report.embeds):
            raise RuntimeError("Test report ownership or title mismatch")
        if report.content != APPLICATION_INTRO:
            if final_approval(channel.id, report.id):
                intro_marker = "**Staff test - application introduction preview**\n"
                async for candidate in channel.history(limit=50):
                    if candidate.author.id == self.bot.user.id and candidate.content == intro_marker + APPLICATION_INTRO:
                        break
                else:
                    await channel.send(intro_marker + APPLICATION_INTRO, allowed_mentions=discord.AllowedMentions.none())
            else:
                await report.edit(content=APPLICATION_INTRO, allowed_mentions=discord.AllowedMentions.none())
                report = await channel.fetch_message(report.id)
                if report.content != APPLICATION_INTRO:
                    raise RuntimeError("Introduction content mismatch")
        logger.info("Application message test: intro verified channel=%s report=%s", channel.id, report.id)
        expected = marker + welcome_text(channel.guild)
        preview = None
        async for candidate in channel.history(limit=50):
            if candidate.author.id == self.bot.user.id and candidate.content.startswith(marker):
                preview = candidate
                if candidate.content != expected:
                    await candidate.edit(content=expected, allowed_mentions=discord.AllowedMentions.none())
                break
        if preview is None:
            preview = await channel.send(expected, allowed_mentions=discord.AllowedMentions.none())
        verified = await channel.fetch_message(preview.id)
        if verified.content != expected:
            raise RuntimeError("Welcome preview content mismatch")
        with closing(db()) as conn, conn:
            conn.execute("INSERT OR IGNORE INTO application_message_tests VALUES (?, ?)", (key, preview.id))
        logger.info("Application message test: welcome verified channel=%s message=%s; no roles changed", channel.id, preview.id)

    @commands.Cog.listener()
    async def on_member_update(self, before, after):
        if after.guild.id != GUILD or after.bot:
            return
        role_id = ROLE_IDS["verified"]
        if not any(r.id == role_id for r in after.roles):
            return
        if any(r.id == role_id for r in before.roles) and before.nick == after.nick:
            return
        await self.reconcile_member_applications(after.id)
        for channel in after.guild.text_channels:
            if channel.id == TEST_CHANNEL or channel.category_id != CATEGORY or get_report(channel.id):
                continue
            if channel.overwrites_for(after).view_channel is not True:
                continue
            try:
                await self.publish(await self.bot.fetch_channel(channel.id))
            except Exception:
                logger.exception("Application verification retry failed channel=%s", channel.id)

    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel):
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != GUILD or channel.category_id != CATEGORY:
            return
        await asyncio.sleep(10)
        try:
            fresh = await self.bot.fetch_channel(channel.id)
            await self.publish(fresh)
        except Exception:
            logger.exception("New application report failed for %s", channel.id)

    @commands.Cog.listener()
    async def on_guild_channel_update(self, before, after):
        if not isinstance(after, discord.TextChannel) or after.guild.id != GUILD or after.category_id != CATEGORY or get_report(after.id):
            return
        if before.category_id == after.category_id and before.overwrites == after.overwrites:
            return
        await asyncio.sleep(3)
        try:
            await self.publish(await self.bot.fetch_channel(after.id))
        except Exception:
            logger.exception("Application channel update retry failed channel=%s", after.id)

    @commands.Cog.listener()
    async def on_message(self, message):
        channel = message.channel
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != GUILD or channel.category_id != CATEGORY:
            return
        if message.author.id == self.bot.user.id or not (message.author.bot or message.webhook_id):
            return
        if not any("application created" in ((e.title or "") + "\n" + (e.description or "")).casefold() for e in message.embeds):
            return
        await asyncio.sleep(3)
        try:
            await self.publish(await self.bot.fetch_channel(channel.id))
        except Exception:
            logger.exception("Application opening-message report failed")

    def form_allowed(self, channel, actor, report_id):
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != GUILD or channel.category_id != CATEGORY:
            return False
        row = get_report(channel.id)
        return bool(row and row[2] == report_id and (row[0] == actor.id or (channel.id == TEST_CHANNEL and is_staff(actor))))

    async def open_application_form(self, interaction):
        channel = interaction.channel
        report_id = interaction.message.id if interaction.message else None
        if isinstance(channel, discord.TextChannel) and report_id == get_form_prompt(channel.id):
            row = get_report(channel.id)
            if not row:
                await notice(interaction, False, "Your eligibility report is being prepared. Try again shortly.", ephemeral=True)
                return
            report_id = row[2]
        if not self.form_allowed(channel, interaction.user, report_id):
            await notice(interaction, False, "Only the applicant may complete this form.", ephemeral=True)
            return
        if final_approval(channel.id, report_id) or form_submission(channel.id, report_id):
            await notice(interaction, False, "Application already completed. Post any additional details in this ticket.", ephemeral=True)
            return
        if gear_reviewer(channel.id, report_id):
            await notice(interaction, False, "Gear is already verified. Ask staff to undo verification before submitting new gear.", ephemeral=True)
            return
        await interaction.response.send_modal(ApplicationModal(self, report_id, interaction.user.id))

    async def open_resubmit_form(self, interaction):
        channel = interaction.channel
        report_id = interaction.message.id if interaction.message else None
        if not self.form_allowed(channel, interaction.user, report_id) or final_approval(channel.id, report_id) or not form_submission(channel.id, report_id):
            return await notice(interaction, False, "Only the applicant may revise an unapproved application.", ephemeral=True)
        await interaction.response.send_modal(ResubmitApplicationModal(self, report_id, interaction.user.id))

    async def resubmit_application(self, interaction, report_id, account_type, pathway, referral, attachments, details):
        channel = interaction.channel
        if not self.form_allowed(channel, interaction.user, report_id):
            return await notice(interaction, False, "This form is no longer available.", ephemeral=True)
        if (account_type and account_type not in ("Main", "Ironman")) or (pathway and pathway not in APPLICATION_OPTIONS):
            return await notice(interaction, False, "Invalid application selection.", ephemeral=True)
        if len(attachments) > 4 or any(not (a.content_type or "").startswith("image/") for a in attachments):
            return await notice(interaction, False, "Upload up to four image files.", ephemeral=True)
        limit = min(getattr(channel.guild, "filesize_limit", 10 * 1024 * 1024), 10 * 1024 * 1024)
        if any(a.size > limit for a in attachments) or sum(a.size for a in attachments) > 25 * 1024 * 1024:
            return await notice(interaction, False, "Screenshots are too large.", ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with self.locks.setdefault(channel.id, asyncio.Lock()):
            submission = form_submission(channel.id, report_id)
            if not self.form_allowed(channel, interaction.user, report_id) or not submission or final_approval(channel.id, report_id):
                return await notice(interaction, True, "This application is no longer editable.", ephemeral=True)
            files = []
            try:
                await self.sync_details_status(channel, report_id)
                report = await channel.fetch_message(report_id)
                if report.author.id != self.bot.user.id or len(report.embeds)<2 or report.embeds[0].title not in REPORT_TITLES or report.embeds[1].title not in DETAILS_TITLES:
                    return await notice(interaction, True, "Original application unavailable. Contact staff.", ephemeral=True)
                original = report
                embed = report.embeds[1].copy()
                embed.title = DETAILS_TITLE
                values = {f.name: f.value.removesuffix("\n\u200b").removesuffix("\n\u2800") for f in embed.fields}
                updates = {}
                if account_type: updates["Account Type"] = account_type
                if pathway: updates["Membership Pathway"] = APPLICATION_OPTIONS[pathway]
                if referral: updates["How They Found Us"] = discord.utils.escape_markdown(normalize_referral(referral))
                if details: updates["Additional Information"] = discord.utils.escape_markdown(details)
                if any(not (updates.get(k) or values.get(k)) for k in ("Account Type", "Membership Pathway", "How They Found Us")):
                    return await notice(interaction, True, "Complete any missing required answers.", ephemeral=True)
                retained = [a for a in original.attachments if (a.content_type or "").startswith("image/") or re.search(r"\.(png|jpe?g|gif|webp|bmp|avif)$", a.filename, re.I)]
                if not attachments and not any(values.get(k) != v for k,v in updates.items()):
                    return await notice(interaction, True, "No application changes submitted.", ephemeral=True)
                if attachments:
                    for i, attachment in enumerate(attachments, 1):
                        suffix = attachment.filename.rsplit(".", 1)[-1].lower()
                        if not re.fullmatch(r"[a-z0-9]{1,5}", suffix): suffix = "img"
                        files.append(await asyncio.wait_for(attachment.to_file(filename=f"gear-{report_id}-{i}.{suffix}"), timeout=30))
                if not attachments and not retained:
                    files.extend(await self.download_gear_files(channel.guild,[e.copy() for e in original.embeds[1:]]))
                images = files if files else retained
                count = len(images)
                # Any actual revision requires fresh staff review; preserve unchanged answers.
                updates["Gear Screenshots"] = f"{count} screenshot{'s' if count != 1 else ''} attached"
                submission_line = f"{check()} **Application resubmitted**"
                for name, value in updates.items():
                    index = next((i for i,f in enumerate(embed.fields) if f.name == name), None)
                    if index is None: embed.add_field(name=name, value=value, inline=False)
                    else: embed.set_field_at(index, name=name, value=value, inline=False)
                embed.set_footer(text="Novus Sync - Application")
                embed.set_image(url=f"attachment://{images[0].filename}")
                embeds = [embed]
                for i, attachment in enumerate(images[1:], 2):
                    extra = discord.Embed(title=f"Gear Screenshot {i} of {count}", color=discord.Color(0x00A8E1))
                    extra.set_image(url=f"attachment://{attachment.filename}")
                    embeds.append(extra)
                # Clear approval eligibility before editing evidence, so failures fail closed.
                set_gear_review(channel.id, report_id, None)
                report_card = private_eligibility(report)
                report_card.title = REPORT_TITLE
                for i, field in enumerate(report_card.fields):
                    if field.name == "Application Status":
                        kc = field.value.replace("\\n", "\n").partition("\n")[0]
                        report_card.set_field_at(i, name=field.name, value=f"{kc}\n▫️ Gear verification pending\n▫️ Staff approval pending", inline=False)
                row = get_report(channel.id)
                await self.edit_application_report(report, report_card, details=embeds, attachments=images, submission_line=submission_line, view=ApplicationView(self, row[1], submitted=True, separate_prompt=bool(get_form_prompt(channel.id)), trial=any(f.name == "Trial Member Graduation" for f in report_card.fields)))
                await self.confirm_combined_application(channel, report_id, [a.filename for a in images])
                logger.info("Application resubmitted channel=%s report=%s attachments=%s", channel.id, report_id, count)
                await notice(interaction, True, "Application updated. Staff will review your revised application.", ephemeral=True)
                if pathway=="rpp" and values.get("Membership Pathway")!=APPLICATION_OPTIONS["rpp"]:
                    await self.send_applicant_rpp_preview(interaction,report_id)
            except Exception:
                logger.exception("Application resubmission failed channel=%s", channel.id)
                await notice(interaction, True, "Unable to finish resubmission. Check your ticket and retry or contact staff.", ephemeral=True)
            finally:
                for file in files: file.close()

    async def send_applicant_rpp_preview(self, interaction, report_id):
        """Private, read-only RPP checklist; no role or trial changes."""
        channel=interaction.channel
        try:
            row=get_report(channel.id)
            submission=form_submission(channel.id,report_id)
            if not row or row[2]!=report_id or row[0]!=interaction.user.id or not submission or submission[0]!=row[0]:
                return
            embed=discord.Embed(title="Novus RPP | Your Progress",
                description="**Selected Pathway:** Raid Prep Program",color=discord.Color(0x00A8E1))
            embed.set_thumbnail(url=novus_icon_url(interaction.guild))
            values={}
            raw=None
            parsed=None
            wom_note=None
            try:
                fresh=await self.bot.fetch_channel(channel.id)
                applicant_id,rsn=await self.resolve_applicant(fresh,allow_auto_verify=False)
                if applicant_id==row[0] and rsn and sanitize_rsn(rsn).casefold()==sanitize_rsn(row[1]).casefold():
                    # Independent lookups preserve partial results if either service fails.
                    wom,ca=await asyncio.gather(
                        asyncio.wait_for(self.get_payload(rsn,applicant_id,include_ca=False),timeout=25),
                        asyncio.wait_for(self.application_ca_evidence(rsn,{"name":rsn,"values":{}},include_qualified=True),timeout=25),
                        return_exceptions=True)
                    if not isinstance(wom,BaseException):
                        payload,wom_note=wom
                        if payload and sanitize_rsn(str(payload.get("name") or "")).casefold()==sanitize_rsn(rsn).casefold():
                            values=payload.get("values") or {}
                    if not isinstance(ca,BaseException):
                        evidence=ca.get("runeprofile") or {}
                        if evidence.get("status")=="verified":
                            raw=evidence.get("tasks")
                            from cogs.runeprofile_cog import parse_tasks
                            parsed=parse_tasks(raw)
            except Exception:
                logger.exception("Applicant RPP preview lookup unavailable channel=%s",channel.id)
            progress=rpp_progress(values,raw)
            wom_known=any(t["kc"] is not None for t in progress["kc"])
            wom_complete=all(t["kc"] is not None for t in progress["kc"])
            ca_known=any(t["status"] in ("complete","incomplete") for t in progress["ca"])
            ca_complete=all(t["status"] in ("complete","incomplete") for t in progress["ca"])
            if wom_known or ca_known:
                from cogs.trial_kc_eligibility_cog import add_rpp_display_fields
                add_rpp_display_fields(embed,values,progress,parsed,show_ca_total=False)
                if rpp_complete(progress) and not wom_note:
                    embed.colour=discord.Color.green()
                if wom_known and wom_note:
                    embed.add_field(name="Wise Old Man",value="Saved KC snapshot; latest update unconfirmed.",inline=False)
            else:
                embed.description+=f"\n\n{STATUS_WARNING} **Progress could not be verified**"
            plugins=[]
            if not wom_complete or wom_note:
                plugins.append("`Wise Old Man`")
            if not ca_complete:
                plugins.append("`RuneProfile`")
            if plugins:
                embed.add_field(name="RuneLite Setup",
                    value="Install and enable "+" and ".join(plugins)+" from the Plugin Hub."+(" Open Combat Achievements and Collection Log in-game to sync." if not ca_complete else ""),inline=False)
            else:
                embed.set_footer(text="Update WOM after tasks; open Combat Achievements and Collection Log to sync RuneProfile.")
            await interaction.followup.send(embed=embed,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
            logger.info("Applicant RPP preview delivered channel=%s applicant=%s wom=%s ca=%s",channel.id,row[0],wom_known,ca_known)
        except Exception:
            # An optional preview must never invalidate a saved application.
            logger.exception("Applicant RPP preview delivery failed channel=%s",channel.id)

    async def submit_application(self, interaction, report_id, account_type, pathway, referral, attachments, details):
        channel = interaction.channel
        if not self.form_allowed(channel, interaction.user, report_id):
            await notice(interaction, False, "This form is no longer available to you.", ephemeral=True)
            return
        referral = normalize_referral(referral)
        details = details.strip()
        if account_type not in ("Main", "Ironman") or pathway not in APPLICATION_OPTIONS or not referral or not 1 <= len(attachments) <= 4:
            await notice(interaction, False, "Please complete all required fields and include gear screenshots. Reopen the form to try again.", ephemeral=True)
            return
        if any(not (a.content_type or "").startswith("image/") for a in attachments):
            await notice(interaction, False, "Please upload image files only (PNG, JPG, or another supported image format). Reopen the form to try again.", ephemeral=True)
            return
        limit = min(getattr(channel.guild, "filesize_limit", 10 * 1024 * 1024), 10 * 1024 * 1024)
        if any(a.size > limit for a in attachments) or sum(a.size for a in attachments) > 25 * 1024 * 1024:
            await notice(interaction, False, "Screenshots are too large. Please use smaller images and reopen the form.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        lock = self.locks.setdefault(channel.id, asyncio.Lock())
        async with lock:
            if not self.form_allowed(channel, interaction.user, report_id) or final_approval(channel.id, report_id) or form_submission(channel.id, report_id) or gear_reviewer(channel.id, report_id):
                await notice(interaction, True, "Application already submitted, verified or closed. Contact staff for changes.", ephemeral=True)
                return
            files = []
            try:
                report = await channel.fetch_message(report_id)
                if report.author.id != self.bot.user.id or not any(e.title in REPORT_TITLES for e in report.embeds):
                    await notice(interaction, True, "The application report is no longer available.", ephemeral=True)
                    return
                if len(report.embeds)>1 and report.embeds[1].title in DETAILS_TITLES:
                    names=[a.filename for a in report.attachments] or [discord_gear_url(e)[1] for e in report.embeds[1:] if e.image.url]
                    if not names or any(not name for name in names):
                        raise RuntimeError("Recovered application gear missing")
                    await self.confirm_combined_application(channel, report_id, names)
                    save_form_submission(channel.id, report_id, interaction.user.id, report_id)
                    await self.update_form_prompt(channel, APPLICATION_SUBMITTED)
                    await notice(interaction, True, "Your existing application was recovered. Staff can review it now.", ephemeral=True)
                    return
                # Recover a legacy submission whose Discord send succeeded before the database commit.
                # The new attachment filenames carry the report ID, replacing
                # the visible reply reference while retaining restart recovery.
                marker = f"gear-{report_id}-"
                async for candidate in channel.history(limit=100, after=report, oldest_first=False):
                    if candidate.author.id != self.bot.user.id or not candidate.embeds or not candidate.attachments:
                        continue
                    legacy = candidate.embeds[0].title == "Application Details" and candidate.reference and candidate.reference.message_id == report_id
                    current = candidate.embeds[0].title in DETAILS_TITLES and any(a.filename.startswith(marker) for a in candidate.attachments)
                    if legacy or current:
                        save_form_submission(channel.id, report_id, interaction.user.id, candidate.id)
                        try:
                            await self.update_form_prompt(channel, APPLICATION_SUBMITTED)
                            prompt_id = get_form_prompt(channel.id)
                            await self.sync_details_status(channel, report_id)
                        except discord.HTTPException:
                            logger.exception("Recovered submission saved but application UI update failed")
                        await notice(interaction, True, "Your existing application was recovered. Staff can review it now.", ephemeral=True)
                        return
                row = get_report(channel.id)
                rsn = row[1]
                escape = discord.utils.escape_markdown
                response = discord.Embed(title=DETAILS_TITLE, color=discord.Color(0x00A8E1))
                response.set_thumbnail(url=novus_icon_url(channel.guild))
                response.add_field(name="Account Type", value=account_type, inline=False)
                response.add_field(name="Membership Pathway", value=APPLICATION_OPTIONS[pathway], inline=False)
                response.add_field(name="How They Found Us", value=escape(referral), inline=False)
                if details:
                    response.add_field(name="Additional Information", value=escape(details), inline=False)
                count = len(attachments)
                response.add_field(name="Gear Screenshots", value=f"{count} screenshot{'s' if count != 1 else ''} attached", inline=False)
                for i, attachment in enumerate(attachments, 1):
                    suffix = attachment.filename.rsplit(".", 1)[-1].lower()
                    if not re.fullmatch(r"[a-z0-9]{1,5}", suffix):
                        suffix = "img"
                    files.append(await asyncio.wait_for(attachment.to_file(filename=f"{marker}{i}.{suffix}"), timeout=30))
                # Reference every upload in an embed so Discord displays the
                # first within the details card and extras as separate images below.
                response.set_image(url=f"attachment://{files[0].filename}")
                embeds = [response]
                for i, file in enumerate(files[1:], 2):
                    extra = discord.Embed(title=f"Gear Screenshot {i} of {count}", color=discord.Color(0x00A8E1))
                    extra.set_image(url=f"attachment://{file.filename}")
                    embeds.append(extra)
                prompt_id = get_form_prompt(channel.id)
                await self.edit_application_report(report, private_eligibility(report), details=embeds, attachments=files, submission_line=f"{check()} **Application submitted**", content=None, view=ApplicationView(self, rsn, submitted=True, separate_prompt=bool(prompt_id), trial=any(f.name == "Trial Member Graduation" for f in private_eligibility(report).fields)))
                await self.confirm_combined_application(channel, report_id, [a.filename for a in files])
                save_form_submission(channel.id, report_id, interaction.user.id, report_id)
                if prompt_id:
                    try:
                        await self.update_form_prompt(channel, APPLICATION_SUBMITTED)
                    except discord.HTTPException:
                        logger.exception("Form saved but application prompt update failed")
                await self.notify_application_staff(channel,report_id)
                logger.info("Application form submitted channel=%s report=%s response=%s attachments=%s", channel.id, report_id, report_id, len(attachments))
                await notice(interaction, True, "Application submitted. Staff will review your details and gear.", ephemeral=True)
                if pathway=="rpp":
                    await self.send_applicant_rpp_preview(interaction,report_id)
            except Exception:
                logger.exception("Application form submission failed channel=%s", channel.id)
                await notice(interaction, True, "Could not complete submission. Check the ticket before retrying; if screenshots already appear, ask staff to review them. You can also post details and gear manually.", ephemeral=True)
            finally:
                for file in files:
                    file.close()

    async def open_trial_offer(self, interaction, *, report_id=None, parent=None):
        if not await self.native_production_approval_allowed(interaction.channel,interaction.user,report_id):
            return await notice(interaction,False,"Native trial approval is not authorized for this ticket.",ephemeral=True)
        channel=interaction.channel
        if not isinstance(channel,discord.TextChannel) or channel.guild.id!=GUILD or channel.category_id!=CATEGORY or not is_staff(interaction.user):
            return await notice(interaction,False,"Only staff may offer trial membership.",ephemeral=True)
        row=get_report(channel.id)
        if not row or not interaction.message or row[2]!=(report_id or interaction.message.id) or not form_submission(channel.id,row[2]) or final_approval(channel.id,row[2]) or row[0]==interaction.user.id:
            return await notice(interaction,False,"A submitted, unapproved application and another staff reviewer are required.",ephemeral=True)
        member=await channel.guild.fetch_member(row[0])
        if is_trial(member) or trial_offer(channel.id,row[2]):
            if parent is not None:
                await self.update_granted_staff_panel(channel,row[2],parent)
            return await notice(interaction,False,"Trial membership is already recorded. Reopen Staff Review for the current status.",ephemeral=True)
        await notice(interaction,False,"Select a pathway to grant Trial Member access now. This starts the trial, not full membership. Gear verification stays unchanged.",view=TrialOfferChoice(self,interaction.user.id,row[2],interaction,parent=parent),ephemeral=True)

    async def complete_trial_offer(self,interaction,report_id,pathway):
        if not await self.native_production_approval_allowed(interaction.channel,interaction.user,report_id):
            await notice(interaction,False,"Native trial approval is not authorized for this ticket.",ephemeral=True)
            return False
        channel=interaction.channel
        if not isinstance(channel,discord.TextChannel) or channel.guild.id!=GUILD or channel.category_id!=CATEGORY or not is_staff(interaction.user) or pathway not in TRIAL_OFFER_PATHWAYS:
            await notice(interaction,False,"Only authorized staff may offer a trial.",ephemeral=True)
            return False
        await interaction.response.defer(ephemeral=True,thinking=True)
        async with self.locks.setdefault(channel.id,asyncio.Lock()):
            try:
                row=get_report(channel.id)
                if channel.id==TEST_CHANNEL or not row or row[2]!=report_id or not row[0] or row[0]==interaction.user.id or not form_submission(channel.id,report_id) or final_approval(channel.id,report_id):
                    raise ValueError("This application is no longer eligible for a trial offer.")
                if channel.permissions_for(channel.guild.default_role).view_channel:
                    raise ValueError("This ticket must be private.")
                report=await channel.fetch_message(report_id)
                if report.author.id!=self.bot.user.id or len(report.embeds)<2 or report.embeds[0].title not in REPORT_TITLES or report.embeds[1].title not in DETAILS_TITLES or not report.embeds[1].image.url:
                    raise ValueError("The submitted application and gear evidence could not be verified.")
                member=await channel.guild.fetch_member(row[0])
                verify=self.bot.get_cog("VerifyCog")
                analytics=self.bot.get_cog("TrialAnalyticsCog")
                progress=self.bot.get_cog("TrialKCEligibilityCog")
                role=channel.guild.get_role(ROLE_IDS["trial member"])
                if not verify or not analytics or not progress or not role or not channel.guild.me or not channel.guild.me.guild_permissions.manage_roles or role>=channel.guild.me.top_role or role.managed:
                    raise ValueError("Trial role or tracking is unavailable; no roles changed.")
                async with verify.lock(member):
                    member=await channel.guild.fetch_member(member.id)
                    names=canonical_role_names(member)
                    if member.bot or is_staff(member) or "member" in names or "verified" not in names or not channel.permissions_for(member).view_channel:
                        raise ValueError("Only a verified non-member applicant may receive a trial.")
                    offer=trial_offer(channel.id,report_id)
                    if is_trial(member) and not offer:
                        raise ValueError("Already a Trial Member. Use /trialpathway for an existing trial.")
                    if offer and (offer[0]!=member.id or offer[2]!=pathway):
                        raise ValueError("An existing trial decision is recorded. Staff must review it rather than start a different trial.")
                    if offer and offer[4] is not None and not is_trial(member):
                        raise ValueError("This trial was already granted and subsequently removed. Staff must review manually.")
                    if not offer:
                        with closing(db()) as conn,conn:
                            conn.execute("INSERT INTO application_trial_offers VALUES (?,?,?,?,?,?,NULL,NULL)",(channel.id,report_id,member.id,interaction.user.id,pathway,datetime.datetime.now(datetime.timezone.utc).isoformat()))
                    if not is_trial(member):
                        if not await self.native_production_approval_allowed(channel,interaction.user,report_id):
                            raise ValueError("Native trial approval authorization changed.")
                        await member.add_roles(role,reason=f"Novus application trial authorized by {interaction.user.id}: {pathway}")
                    member=await channel.guild.fetch_member(member.id)
                    if not is_trial(member):
                        raise RuntimeError("Trial role grant could not be confirmed")
                await self.finish_trial_offer(channel,report_id)
                await notice(interaction,True,"Trial membership granted. Gear verification remains unchanged; full approval remains separate.",ephemeral=True)
                return True
            except ValueError as exc:
                await notice(interaction,True,str(exc),ephemeral=True)
            except Exception:
                logger.exception("Application trial offer failed or delivery pending channel=%s report=%s",channel.id,report_id)
                await notice(interaction,True,"Unable to finish the trial offer. Check the ticket and member role before retrying; confirmed grants will be reconciled.",ephemeral=True)
            return False

    async def notify_trial_approval(self,channel,report_id,member,offer,pathway,deadline):
        """Staff-only approval card, once per confirmed trial episode."""
        did,staff,_,requested,eid,_=offer
        if not eid or channel.id==TEST_CHANNEL or channel.guild.id!=GUILD:
            return
        try:
            requested_at=datetime.datetime.fromisoformat(requested)
            if requested_at.tzinfo is None:
                requested_at=requested_at.replace(tzinfo=datetime.timezone.utc)
            # Include the explicitly shown current gt86 grant, but not unrelated
            # historic trials. New grants after rollout are all eligible.
            rollout=datetime.datetime(2026,12,8,5,9,tzinfo=datetime.timezone.utc)
            row=get_report(channel.id)
            current_example=bool(row and sanitize_rsn(row[1]).casefold()=="gt86" and requested_at>=rollout-datetime.timedelta(days=1))
            if requested_at<rollout and not current_example:
                return
            with closing(db()) as conn:
                if conn.execute("SELECT 1 FROM application_trial_approval_notices WHERE episode_id=?",(eid,)).fetchone():
                    return
            guild=channel.guild
            target=guild.get_channel(MOD_CHAT_ID)
            if not isinstance(target,discord.TextChannel) or target.id!=MOD_CHAT_ID or target.guild.id!=GUILD or not guild.me:
                return
            if target.permissions_for(guild.default_role).view_channel:
                return
            perms=target.permissions_for(guild.me)
            if not (perms.view_channel and perms.send_messages and perms.embed_links and perms.read_message_history):
                return
            title=f"{check()} Trial Membership Approved"
            description=member.mention+"\n\n"+"\n".join([f"**Pathway:** {PATHWAY_NAMES[pathway]}",f"**Approved by:** <@{staff}>",f"**Deadline:** <t:{int(deadline.timestamp())}:D>"])
            stamp=requested_at.replace(microsecond=0)
            card=discord.Embed(title=title,description=description,color=discord.Color.green(),timestamp=stamp)
            card.set_thumbnail(url=novus_icon_url(guild))
            sent=None
            async for old in target.history(limit=None,after=requested_at-datetime.timedelta(seconds=1)):
                if old.author.id!=self.bot.user.id or len(old.embeds)!=1:
                    continue
                prior=old.embeds[0]
                if prior.title==title and prior.timestamp==stamp and (prior.description or "").startswith(member.mention+"\n"):
                    sent=old
                    break
            if sent is None:
                live=await guild.fetch_member(did)
                if not is_trial(live) or "member" in canonical_role_names(live) or final_approval(channel.id,report_id):
                    return
                sent=await target.send(embed=card,allowed_mentions=discord.AllowedMentions.none())
            confirmed=await target.fetch_message(sent.id)
            if confirmed.author.id!=self.bot.user.id or not confirmed.embeds or confirmed.embeds[0].title!=title:
                raise RuntimeError("Trial approval card readback mismatch")
            with closing(db()) as conn,conn:
                conn.execute("INSERT OR IGNORE INTO application_trial_approval_notices VALUES (?,?)",(eid,confirmed.id))
            logger.info("Trial approval mod-chat verified episode=%s member=%s message=%s",eid,did,confirmed.id)
        except Exception:
            logger.exception("Trial approval mod-chat delivery pending episode=%s",eid)

    async def ensure_trial_welcome(self,channel,report_id):
        """Reconcile one applicant-facing welcome against the current authorized trial.
        This is delivery only: no role, pathway, episode or deadline writes.
        Caller holds the application channel lock.
        """
        from cogs.trial_kc_eligibility_cog import episode
        row=get_report(channel.id)
        offer=trial_offer(channel.id,report_id)
        if (not row or row[2]!=report_id or not offer or offer[0]!=row[0]
                or offer[4] is None or final_approval(channel.id,report_id)
                or channel.id==TEST_CHANNEL or channel.guild.id!=GUILD
                or channel.category_id!=CATEGORY
                or channel.permissions_for(channel.guild.default_role).view_channel):
            return
        did,_,_,_,eid,notice_id=offer
        member=await channel.guild.fetch_member(did)
        active=episode(did)
        if (not is_trial(member) or "member" in canonical_role_names(member)
                or not active or active["episode_id"]!=eid):
            return
        perms=channel.permissions_for(member)
        if not (perms.view_channel and perms.send_messages):
            return
        tc=self.bot.get_cog("TrialKCEligibilityCog")
        if not tc:return
        pathway,start,deadline=await tc.trial_timing(channel.guild,member)
        if pathway not in PATHWAY_NAMES or not start or not deadline or deadline<=datetime.datetime.now(datetime.timezone.utc):
            return
        key=(channel.id,report_id,eid,pathway,deadline.isoformat())
        if key in self.trial_welcome_verified:
            await self.notify_trial_approval(channel,report_id,member,offer,pathway,deadline)
            return
        report=await channel.fetch_message(report_id)
        if (report.author.id!=self.bot.user.id or not report.embeds
                or report.embeds[0].title not in REPORT_TITLES
                or not form_submission(channel.id,report_id)):
            return
        verified_id,rsn=await self.resolve_applicant(channel,allow_auto_verify=False)
        if verified_id!=did or not rsn or sanitize_rsn(rsn).casefold()!=sanitize_rsn(row[1]).casefold():
            return
        text=compact_trial_grant_notice(f"<@{did}>\n**Trial Membership Granted**\n**Pathway:** {PATHWAY_NAMES[pathway]}\n**Deadline:** <t:{int(deadline.timestamp())}:D>",channel.guild)
        content, card = approval_welcome_embed(text, did)
        if len(card.description)>4096:
            raise RuntimeError("Trial welcome exceeds Discord embed limit")
        sent=None
        if notice_id:
            try:
                candidate=await channel.fetch_message(notice_id)
                if candidate.author.id==self.bot.user.id and is_trial_grant_notice(approval_welcome_body(candidate),did):
                    sent=candidate
            except discord.NotFound:
                pass
        if not sent:
            # Recover an earlier delivery even when its wording, pathway or
            # deadline differs. Do not send a duplicate on restart.
            async for candidate in channel.history(limit=None,after=report):
                if candidate.author.id==self.bot.user.id and is_trial_grant_notice(approval_welcome_body(candidate),did):
                    sent=candidate
                    break
        if sent:
            if not approval_welcome_matches(sent,content,card):
                sent=await sent.edit(content=content,embed=card,allowed_mentions=discord.AllowedMentions.none())
        else:
            # Recheck membership before a missing welcome is delivered.
            live=await channel.guild.fetch_member(did)
            current=episode(did)
            if (not is_trial(live) or "member" in canonical_role_names(live)
                    or not current or current["episode_id"]!=eid
                    or final_approval(channel.id,report_id)):
                return
            sent=await channel.send(content,embed=card,allowed_mentions=discord.AllowedMentions(users=[live],roles=False,everyone=False,replied_user=False))
        confirmed=await channel.fetch_message(sent.id)
        if confirmed.author.id!=self.bot.user.id or not approval_welcome_matches(confirmed,content,card):
            raise RuntimeError("Trial welcome readback mismatch")
        with closing(db()) as conn,conn:
            conn.execute("UPDATE application_trial_offers SET notice_id=? WHERE channel_id=? AND report_id=? AND episode_id=?",
                         (confirmed.id,channel.id,report_id,eid))
        self.trial_welcome_verified.add(key)
        await self.notify_trial_approval(channel,report_id,member,offer,pathway,deadline)
        logger.info("Trial welcome verified channel=%s report=%s applicant=%s episode=%s pathway=%s notice=%s",channel.id,report_id,did,eid,pathway,confirmed.id)

    async def finish_trial_offer(self,channel,report_id):
        # Recovery never grants a role. Only reconcile a staff-authorized,
        # read-back confirmed role, and never restart an old trial.
        from cogs.trial_analytics_cog import active,begin
        from cogs.trial_kc_eligibility_cog import trial_deadline
        offer=trial_offer(channel.id,report_id)
        row=get_report(channel.id)
        if not offer or not row or row[2]!=report_id or row[0]!=offer[0] or final_approval(channel.id,report_id):
            return
        did,staff,pathway,requested,episode_id,notice_id=offer
        member=await channel.guild.fetch_member(did)
        if not is_trial(member) or "member" in canonical_role_names(member):
            return
        analytics=self.bot.get_cog("TrialAnalyticsCog")
        if not analytics:
            raise RuntimeError("Trial analytics unavailable")
        async with analytics.lock(did):
            episode=active(did)
            if episode_id is not None and (not episode or episode["episode_id"]!=episode_id):
                return
            if not episode:
                rsn,wid=analytics.account(member)
                episode=begin(did,rsn or row[1],wid,"role_event")
            if not episode or datetime.datetime.fromisoformat(episode["started_at"])<datetime.datetime.fromisoformat(requested):
                raise RuntimeError("Trial episode predates the authorized offer")
            if episode_id is None:
                episode_id=episode["episode_id"]
                # Start once, with the observed episode entry; a later retry cannot extend it.
                with closing(db()) as conn,conn:
                    conn.execute("INSERT OR REPLACE INTO trial_kc_pathways VALUES (?,?,?)",(episode_id,pathway,staff))
                    conn.execute("INSERT OR IGNORE INTO trial_kc_start_dates VALUES (?,?,?)",(episode_id,episode["started_at"],staff))
                    conn.execute("UPDATE application_trial_offers SET episode_id=? WHERE channel_id=? AND report_id=?",(episode_id,channel.id,report_id))
        report=await channel.fetch_message(report_id)
        if report.author.id!=self.bot.user.id or len(report.embeds)<2 or not report.embeds[1].image.url:
            raise RuntimeError("Application evidence unavailable")
        trial=await self.trial_context(channel,did)
        card=active_trial_card(private_eligibility(report),trial)
        reviewer=gear_reviewer(channel.id,report_id)
        await self.edit_application_report(report,card,content=None,view=ApplicationView(self,row[1],verified=bool(reviewer),submitted=True,separate_prompt=bool(get_form_prompt(channel.id)),trial=True))
        await self.clean_submitted_ticket(channel,report_id)
        await self.ensure_trial_welcome(channel,report_id)

    async def confirm_approval(self, interaction, *, report_id=None):
        if not await self.native_production_approval_allowed(interaction.channel,interaction.user,report_id):
            return await notice(interaction,False,"Native membership approval is not authorized for this ticket.",ephemeral=True)
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != GUILD or channel.category_id != CATEGORY or not is_staff(interaction.user):
            await notice(interaction, False, "Only staff may approve applications.", ephemeral=True)
            return
        row = get_report(channel.id)
        if not row or not interaction.message or row[2] != (report_id or interaction.message.id):
            await notice(interaction, False, "This report is no longer active.", ephemeral=True)
            return
        trial=await self.trial_context(channel,row[0])
        from trial_cp_notice import notice_enabled
        if trial and notice_enabled() and trial.get("cp_state")!="met":
            return await notice(interaction,False,"Verified trial-earned NP requirement is still pending.",ephemeral=True)
        graduating=trial.get("approval_pathway") if graduation_ready(trial) else False
        if not graduating and not form_submission(channel.id, row[2]):
            await notice(interaction, False, "The applicant must complete the application form before approval.", ephemeral=True)
            return
        if final_approval(channel.id, row[2]) or (not graduating and not gear_reviewer(channel.id, row[2])):
            await notice(interaction, False, "Application already approved or gear review still pending.", ephemeral=True)
            return
        if row[0] == interaction.user.id:
            await notice(interaction, False, "Another staff member must approve your application.", ephemeral=True)
            return
        await notice(interaction, False, 
            "Select the completed membership pathway to confirm final approval. Selecting a pathway grants Member access and posts the welcome message." + ("\n**Test ticket: no roles will change.**" if channel.id == TEST_CHANNEL else ""),
            view=ApprovalChoice(self, interaction.user.id, row[2], interaction, graduation=graduating), ephemeral=True,
        )

    async def approve_from_command(self, interaction, member):
        """Link a manual full-member /approve to the selected applicant's ticket.
        Do not claim a completed KC/CA/vouch pathway without evidence.
        Return None for a command outside a matching private application.
        """
        channel=interaction.channel
        if (not isinstance(channel,discord.TextChannel) or channel.guild.id!=GUILD
                or channel.category_id!=CATEGORY or channel.id==TEST_CHANNEL
                or not is_staff(interaction.user)):
            return None
        async with self.locks.setdefault(channel.id,asyncio.Lock()):
            channel=await self.bot.fetch_channel(channel.id)
            row=get_report(channel.id)
            if (not row or row[0]!=member.id or member.id==interaction.user.id
                    or channel.category_id!=CATEGORY
                    or channel.permissions_for(channel.guild.default_role).view_channel):
                return None
            report=await channel.fetch_message(row[2])
            if (report.author.id!=self.bot.user.id or not report.embeds
                    or report.embeds[0].title not in REPORT_TITLES):
                return None
            applicant_id,rsn=await self.resolve_applicant(channel,allow_auto_verify=False)
            if applicant_id!=member.id or not rsn or sanitize_rsn(rsn).casefold()!=sanitize_rsn(row[1]).casefold():
                return None
            verify=self.bot.get_cog("VerifyCog")
            if not verify:
                raise ValueError("Approval service unavailable.")
            member=await channel.guild.fetch_member(member.id)
            was_trial=is_trial(member)
            from cogs.trial_analytics_cog import active
            ep=active(member.id) if was_trial else None
            pathway="manual_trial" if was_trial else "manual"
            existing=final_approval(channel.id,row[2])
            member,already,logged=await verify.approve_member(channel.guild,interaction.user,member)
            confirmed=await channel.guild.fetch_member(member.id)
            names=canonical_role_names(confirmed)
            if "member" not in names or "trial member" in names:
                raise ValueError("Could not confirm full membership after /approve. Check roles and retry.")
            if not existing:
                save_final_approval(channel.id,row[2],interaction.user.id,pathway,
                                    trial_episode_id=ep["episode_id"] if ep else None,applicant_id=member.id)
            try:
                await self.finish_approved_application(channel,row[2])
                delivery=" Application marked approved; welcome recorded." if delivered_welcome(channel.id,row[2]) else " Application approved; welcome delivery pending."
            except Exception:
                logger.exception("Slash approval recorded; application welcome delivery pending channel=%s report=%s",channel.id,row[2])
                delivery=" Application approval recorded; welcome delivery will retry."
            logger.info("Slash approval linked to application channel=%s report=%s member=%s already=%s",channel.id,row[2],member.id,already)
            return confirmed,already,logged,delivery

    async def capture_recruitment_candidate(self,channel,report_id,applicant_id,reviewer_id):
        """Optional observation only. Failure must never block membership approval."""
        from ranking_recruitment import explicit_referrer,eligible_recruiter,record_candidate
        if (channel.guild.id!=GUILD or channel.id==TEST_CHANNEL
                or channel.permissions_for(channel.guild.default_role).view_channel):
            return
        submitted=form_submission(channel.id,report_id)
        if not submitted or submitted[0]!=applicant_id:
            return
        message=await channel.fetch_message(submitted[1])
        if message.author.id!=self.bot.user.id or message.webhook_id:
            return
        details=[e for e in message.embeds if e.title in DETAILS_TITLES]
        if len(details)!=1:
            return
        fields=[f.value for f in details[0].fields if f.name=="How They Found Us"]
        if len(fields)!=1:
            return
        recruiter_id=explicit_referrer(fields[0])
        if not recruiter_id or recruiter_id==applicant_id:
            return
        applicant,recruiter=await asyncio.gather(channel.guild.fetch_member(applicant_id),channel.guild.fetch_member(recruiter_id))
        if not eligible_recruiter(applicant) or not eligible_recruiter(recruiter):
            return
        with closing(db()) as conn,conn:
            approval=conn.execute("SELECT reviewer_id,approved_at FROM application_final_approvals WHERE channel_id=? AND message_id=?",(channel.id,report_id)).fetchone()
            if not approval or approval[0]!=reviewer_id:
                return
            def primary(did):
                rows=conn.execute("SELECT wom_id FROM links WHERE guild_id=? AND discord_id=?",(GUILD,did)).fetchall()
                if len(rows)!=1 or type(rows[0][0]) is not int or rows[0][0]<=0:
                    return None
                wid=rows[0][0]
                owners=conn.execute("SELECT discord_id FROM links WHERE guild_id=? AND wom_id=? UNION ALL SELECT discord_id FROM alt_links WHERE guild_id=? AND wom_id=?",(GUILD,wid,GUILD,wid)).fetchall()
                return wid if owners==[(did,)] else None
            aw,rw=primary(applicant_id),primary(recruiter_id)
            if aw is None or rw is None:
                return
            record_candidate(conn,applicant_id=applicant_id,recruiter_id=recruiter_id,
                channel_id=channel.id,report_id=report_id,response_id=submitted[1],reviewer_id=reviewer_id,
                approved_at=approval[1],applicant_wom_id=aw,recruiter_wom_id=rw)

    async def complete_approval(self, interaction, message_id, pathway):
        if not await self.native_production_approval_allowed(interaction.channel,interaction.user,message_id):
            return await notice(interaction,False,"Native membership approval is not authorized for this ticket.",ephemeral=True)
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != GUILD or channel.category_id != CATEGORY or not is_staff(interaction.user) or pathway not in ("standard","alternative","rpp","raidtrial"):
            await notice(interaction, False, "Only authorized staff may approve applications.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        lock = self.locks.setdefault(channel.id, asyncio.Lock())
        async with lock:
            row = get_report(channel.id)
            trial=await self.trial_context(await self.bot.fetch_channel(channel.id),row[0],fresh=True) if row else None
            from trial_cp_notice import notice_enabled
            if trial and notice_enabled() and trial.get("cp_state")!="met":
                return await notice(interaction,False,"Verified trial-earned NP requirement is still pending.",ephemeral=True)
            graduating=bool(graduation_ready(trial) and trial.get("approval_pathway")==pathway)
            if not row or row[2] != message_id or final_approval(channel.id, message_id) or (not graduating and (not form_submission(channel.id, message_id) or not gear_reviewer(channel.id, message_id))):
                await notice(interaction, True, "Approval is no longer available. Check gear verification and application status.", ephemeral=True)
                return
            applicant_id, rsn, _ = row
            test = channel.id == TEST_CHANNEL
            if applicant_id == interaction.user.id or (not applicant_id and not test):
                await notice(interaction, True, "Applicant identity cannot be confirmed for approval.", ephemeral=True)
                return
            try:
                message = await channel.fetch_message(message_id)
                if message.author.id != self.bot.user.id or not message.embeds or message.embeds[0].title not in REPORT_TITLES:
                    await notice(interaction, True, "This report is no longer active.", ephemeral=True)
                    return
                embed = private_eligibility(message)
                status_index = next((i for i, field in enumerate(embed.fields) if field.name == "Application Status"), None)
                next_index = next((i for i, field in enumerate(embed.fields) if field.name == "Next Step"), None)
                if status_index is None:
                    await notice(interaction, True, "Refresh the report before approval.", ephemeral=True)
                    return
                if pathway in ("standard", "alternative"):
                    payload, note = await self.get_payload(rsn, applicant_id, update=False, include_ca=False)
                    values = (payload or {}).get("values", {})
                    total = sum(values.get(key) or 0 for _, key in RAIDS)
                    special = any((values.get(key) or 0) >= 1 for _, key in EXTRAS)
                    valid = total >= STANDARD_RAID_KC if pathway == "standard" else total >= ALTERNATE_RAID_KC and special
                    if not valid:
                        await notice(interaction, True, "WOM does not confirm the selected pathway. Refresh stats or select a genuinely completed manual pathway.", ephemeral=True)
                        return
                member = None
                logged = True
                trial_episode_id = None
                if not test:
                    member = await channel.guild.fetch_member(applicant_id)
                    current_id, current_rsn = await self.resolve_applicant(await self.bot.fetch_channel(channel.id))
                    if current_id != applicant_id or not current_rsn or sanitize_rsn(current_rsn).casefold() != sanitize_rsn(rsn).casefold():
                        await notice(interaction, True, "Applicant or RSN no longer matches this report. Use manual staff review.", ephemeral=True)
                        return
                    if pathway == "rpp" and not graduating:
                        return await notice(interaction, True, "The assigned RPP must have all required KC and CAs verified before approval.", ephemeral=True)
                    if pathway == "raidtrial":
                        if not is_trial(member):
                            await notice(interaction, True, "The Raid Trial pathway requires a current Trial Member. Choose another completed pathway.", ephemeral=True)
                            return
                        window=await active_vouch_window(self.bot,channel.guild,member)
                        if not window or not window[1]<=datetime.datetime.now(datetime.timezone.utc)<=window[2]:
                            await notice(interaction,True,"A verified active Raid Trial is required for this pathway.",ephemeral=True)
                            return
                        rows=get_vouches(GUILD,applicant_id,window)
                        if len(rows) < REQUIRED_VOUCHES:
                            await notice(interaction, True, f"Only {len(rows)}/{REQUIRED_VOUCHES} vouches recorded for this trial. Wait for more vouches or select another completed pathway.", ephemeral=True)
                            return
                    verify = self.bot.get_cog("VerifyCog")
                    if verify is None or not hasattr(verify, "approve_member"):
                        await notice(interaction, True, "Approval service unavailable. No roles changed.", ephemeral=True)
                        return
                    if is_trial(member):
                        # Capture the episode before the approval removes the
                        # trial role and the analytics listener closes it.
                        with closing(db()) as conn:
                            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='trial_analytics_episodes'").fetchone():
                                current = conn.execute("SELECT episode_id FROM trial_analytics_episodes WHERE guild_id=? AND discord_id=? AND ended_at IS NULL", (GUILD, applicant_id)).fetchone()
                                trial_episode_id = current[0] if current else None
                    if not await self.native_production_approval_allowed(channel,interaction.user,message_id):
                        raise ValueError("Native membership approval authorization changed.")
                    def authorize_transition(episode, required, forbidden, already):
                        if episode != trial_episode_id:
                            raise ValueError("Trial episode changed during approval; refresh and retry.")
                        record_approval_intent(channel.id,message_id,applicant_id,interaction.user.id,
                                               pathway,episode,sanitize_rsn(rsn).casefold(),required,forbidden,already)
                    member, already, logged = await verify.approve_member(
                        channel.guild, interaction.user, member, pathway=PATHWAYS[pathway],
                        pathway_verified=graduating, authorize_transition=authorize_transition,
                        trial_evidence={k:trial.get(k) for k in ("episode_id","pathway","deadline")} if graduating else None)
                save_final_approval(channel.id, message_id, interaction.user.id, pathway,
                                    trial_episode_id=trial_episode_id, applicant_id=applicant_id)
                if not test and not already and os.getenv("CP_RECRUITMENT_OBSERVATION_ENABLED")=="true":
                    try:
                        await asyncio.wait_for(self.capture_recruitment_candidate(channel,message_id,applicant_id,interaction.user.id),timeout=8)
                    except Exception:
                        logger.warning("Recruitment claim capture unavailable; existing membership approval retained")
                try:
                    await self.finish_approved_application(channel, message_id)
                    welcome_status = "Welcome message posted."
                except Exception:
                    logger.exception("Approval saved but final delivery pending channel=%s", channel.id)
                    welcome_status = "Approval saved. Welcome/report delivery will retry automatically; do not reapprove."
                logger.info("Application final approval channel=%s applicant=%s actor=%s pathway=%s test=%s", channel.id, applicant_id, interaction.user.id, pathway, test)
                await notice(interaction, True, ("Test approval complete; no roles changed. " if test else "Applicant approved. ") + welcome_status + ("" if logged else " Staff approval log could not be sent."), ephemeral=True)
            except ValueError as exc:
                await notice(interaction, True, str(exc), ephemeral=True)
            except Exception:
                logger.exception("Application approval failed for channel %s", channel.id)
                await notice(interaction, True, "Approval could not finish. Check the applicant's roles and report before retrying.", ephemeral=True)

    async def sync_details_status(self, channel, report_id):
        """Migrate legacy details only after the evidence is safely copied."""
        submission = form_submission(channel.id, report_id)
        if not submission:
            return
        report = await channel.fetch_message(report_id)
        if report.author.id != self.bot.user.id or not report.embeds or report.embeds[0].title not in REPORT_TITLES:
            raise RuntimeError("Application report ownership mismatch")
        if submission[1] == report_id:
            if len(report.embeds)<2 or report.embeds[1].title not in DETAILS_TITLES:
                raise RuntimeError("Combined application details missing")
            return
        original = await channel.fetch_message(submission[1])
        if original.author.id != self.bot.user.id or not original.embeds or original.embeds[0].title not in DETAILS_TITLES:
            raise RuntimeError("Legacy application details ownership mismatch")
        details = [e.copy() for e in original.embeds]
        images = list(original.attachments)
        restored=restore_gear_image_references(details, images)
        evidence=[e for e in details if e.image.url]
        if not evidence or len(evidence)>4:
            raise RuntimeError("Legacy gear evidence missing or invalid")
        use_attachments=bool(images) and restored==len(images)==len(evidence)
        if not use_attachments:
            logger.info("Legacy gear fallback channel=%s attachments=%s embeds=%s matched=%s",channel.id,len(images),len(evidence),restored)
            details=[e.copy() for e in original.embeds]
            evidence=[e for e in details if e.image.url]
        if report.attachments and not (len(report.embeds)>1 and report.embeds[1].title in DETAILS_TITLES):
            raise RuntimeError("Report contains unrelated attachments")
        row = get_report(channel.id)
        if not row or row[2] != report_id:
            raise RuntimeError("Application report changed during migration")
        approval = final_approval(channel.id, report_id)
        reviewer = gear_reviewer(channel.id, report_id)
        card = private_eligibility(report)
        index = next((i for i,f in enumerate(card.fields) if f.name=="Application Status"),None)
        if index is None:
            raise RuntimeError("Application status missing")
        kc = card.fields[index].value.partition("\n")[0]
        line = application_submission_line(card, details[0])
        value = kc+"\n"+details_status(line, reviewer, approval, channel.id==TEST_CHANNEL)
        if approval:
            value += "\n**Pathway:** "+PATHWAYS[approval[1]]
        card.set_field_at(index,name="Application Status",value=value,inline=False)
        files=[]
        try:
            if use_attachments:
                for image in images:
                    files.append(await asyncio.wait_for(image.to_file(filename=image.filename),timeout=30))
            else:
                files.extend(await self.download_gear_files(channel.guild,evidence))
                for embed,file in zip(evidence,files):
                    embed.set_image(url=f"attachment://{file.filename}")
            await self.edit_application_report(report, card, details=details, attachments=files, submission_line=line,
                view=ApplicationView(self,row[1],verified=bool(reviewer),approved=bool(approval),submitted=True,separate_prompt=bool(get_form_prompt(channel.id)),trial=any(f.name=="Trial Member Graduation" for f in card.fields)))
            source_paths={urlsplit(url).path for url,_ in (discord_gear_url(e) for e in original.embeds) if url}
            await self.confirm_combined_application(channel, report_id, [a.filename for a in files], source_paths)
            move_form_submission(channel.id, report_id, original.id)
            try:
                await original.delete()
            except discord.HTTPException:
                logger.warning("Combined application saved; legacy details removal failed channel=%s details=%s",channel.id,original.id)
            logger.info("Application combined in place channel=%s report=%s old_details=%s gear_images=%s",channel.id,report_id,original.id,len(files))
        finally:
            for file in files:
                file.close()

    async def reconcile_details_status(self, channel, report_id):
        try:
            await self.sync_details_status(channel, report_id)
            self.details_reconciled.add((channel.id, report_id))
            return True
        except discord.NotFound:
            self.details_reconciled.add((channel.id, report_id))
            logger.warning("Application details message unavailable channel=%s report=%s", channel.id, report_id)
        except Exception:
            self.details_reconciled.discard((channel.id, report_id))
            logger.exception("Application details status sync failed channel=%s report=%s", channel.id, report_id)
        return False

    async def finish_approved_application(self, channel, report_id):
        row = get_report(channel.id)
        approval = final_approval(channel.id, report_id)
        if not row or row[2] != report_id or not approval:
            raise RuntimeError("Approval record mismatch")
        if delivered_welcome(channel.id, report_id):
            await self.reconcile_details_status(channel, report_id)
            return
        applicant_id, rsn, _ = row
        reviewer_id, pathway = approval
        test = channel.id == TEST_CHANNEL
        report = await channel.fetch_message(report_id)
        if report.author.id != self.bot.user.id or not report.embeds or report.embeds[0].title not in REPORT_TITLES:
            raise RuntimeError("Approved report ownership mismatch")
        embed = private_eligibility(report)
        index = next((i for i, field in enumerate(embed.fields) if field.name == "Application Status"), None)
        if index is None:
            raise RuntimeError("Approved report status missing")
        kc_result = embed.fields[index].value.partition("\n")[0]
        compact=any(f.name=="Trial Member Graduation" and any(x in f.value for x in ("**Raid Trial completed**","**KC requirement met**","**RPP benchmarks met**")) for f in embed.fields)
        status=f"{check()} **{'Test approval' if test else 'Staff approval'} complete** (by <@{reviewer_id}>)"
        if not compact:status=f"{kc_result}\n{gear_status(gear_reviewer(channel.id, report_id))}\n"+status+f"\n**Pathway:** {PATHWAYS[pathway]}"
        embed.set_field_at(index,name="Application Status",value=status,inline=False)
        if not test:
            embed.color = discord.Color.green()
        embed.set_thumbnail(url=novus_icon_url(channel.guild))
        await self.edit_application_report(report, embed, content=None, view=ApplicationView(self, rsn, verified=True, approved=True, graduation=compact))
        await self.refresh_final_staff_panels(channel, report_id, embed)
        await self.reconcile_details_status(channel, report_id)
        if get_form_prompt(channel.id):
            await self.remove_completed_form_prompt(channel,report_id)
        graduating=not test and is_recorded_graduation(channel.id,report_id,applicant_id,pathway)
        # Recover either old reply-based or new standalone welcomes before posting.
        async for candidate in channel.history(limit=150, after=report):
            if candidate.author.id == self.bot.user.id and is_full_welcome_delivery(candidate,applicant_id,report_id,graduating=graduating,test=test):
                mark_welcome_delivered(channel.id, report_id, candidate.id)
                return
        rank = "Squire"
        if os.getenv("CP_MEMBERSHIP_APPROVAL_ENABLED") == "true":
            if test:
                rank = "Duellist"
            else:
                confirmed = await channel.guild.fetch_member(applicant_id)
                if "duellist" in canonical_role_names(confirmed):
                    rank = "Duellist"
        body=graduation_welcome(applicant_id,pathway,rank=rank) if graduating else full_member_welcome(channel.guild,applicant_id,test=test,rank=rank)
        content, card = approval_welcome_embed(body, applicant_id, test=test)
        welcome = await channel.send(content, embed=card, allowed_mentions=discord.AllowedMentions(users=[discord.Object(id=applicant_id)] if applicant_id and not test else False, roles=False, everyone=False))
        mark_welcome_delivered(channel.id, report_id, welcome.id)
        logger.info("Application welcome delivered channel=%s report=%s welcome=%s", channel.id, report_id, welcome.id)

    async def refresh_full_welcome_layout(self, channel, report_id, applicant_id):
        welcome_id = delivered_welcome(channel.id, report_id)
        if not welcome_id or not applicant_id:
            return
        await self.refresh_recorded_welcome_layout(channel, report_id, applicant_id, welcome_id)
        self.welcome_layout_checked.add((channel.id, report_id))

    async def refresh_recorded_welcome_layout(self, channel, report_id, applicant_id, welcome_id, *, trial=False):
        """Edit only the recorded, bot-owned welcome card; no approval or role actions."""
        try:
            message = await channel.fetch_message(welcome_id)
        except discord.NotFound:
            return False
        if (message.author.id != self.bot.user.id
                or (message.reference and message.reference.message_id != report_id)
                or message.content != f"<@{applicant_id}>"
                or len(message.embeds) != 1):
            return False
        card = message.embeds[0].copy()
        original = card.description or ""
        headings = ("## Trial Membership Granted",) if trial else (
            "## Full Membership Granted", "## NOVUS | Membership Granted")
        if not original.startswith(headings) or "### Getting Started" not in original:
            return False
        revised = original
        if not trial:
            revised = re.sub(r"\n{3,}(?=### Getting Started)", "\n\n", revised)
            revised = revised.removesuffix("\n\nSee you on `346`!").rstrip()
            revised = revised.replace("## Full Membership Granted", "## NOVUS | Membership Granted", 1)
        revised = tidy_welcome_resources(revised)
        if revised == original:
            return False
        card.description = revised
        await message.edit(embed=card, allowed_mentions=discord.AllowedMentions.none())
        confirmed = await channel.fetch_message(message.id)
        if not confirmed.embeds or confirmed.embeds[0].description != revised:
            raise RuntimeError("Membership welcome layout readback mismatch")
        logger.info("Membership welcome layout refreshed channel=%s message=%s", channel.id, message.id)
        return True

    async def refresh_recorded_welcome_layouts(self, guild):
        """Refresh delivered cards independently of legacy application migrations."""
        with closing(db()) as conn:
            rows = conn.execute(
                "SELECT w.channel_id,w.report_id,r.applicant_id,w.welcome_id,0 "
                "FROM application_welcome_delivery w JOIN application_kc_reports r "
                "ON r.channel_id=w.channel_id AND r.message_id=w.report_id "
                "JOIN application_final_approvals a ON a.channel_id=w.channel_id AND a.message_id=w.report_id "
                "WHERE w.welcome_id IS NOT NULL AND r.applicant_id IS NOT NULL "
                "UNION ALL SELECT channel_id,report_id,applicant_id,notice_id,1 "
                "FROM application_trial_offers WHERE notice_id IS NOT NULL"
            ).fetchall()
        checked = refreshed = 0
        for cid, rid, did, mid, trial in rows:
            key = (cid, rid, mid)
            if key in self.welcome_layout_checked:
                continue
            channel = guild.get_channel(cid)
            if not isinstance(channel, discord.TextChannel):
                self.welcome_layout_checked.add(key)
                continue
            try:
                async with self.locks.setdefault(cid, asyncio.Lock()):
                    refreshed += bool(await self.refresh_recorded_welcome_layout(
                        channel, rid, did, mid, trial=bool(trial)))
                    self.welcome_layout_checked.add(key)
                    checked += 1
            except discord.Forbidden:
                self.welcome_layout_checked.add(key)
                logger.warning("Recorded welcome inaccessible channel=%s message=%s", cid, mid)
            except Exception:
                logger.exception("Recorded welcome layout refresh failed channel=%s message=%s", cid, mid)
        if checked:
            logger.info("Recorded welcome layout refresh checked=%s refreshed=%s", checked, refreshed)

    async def revise_existing_welcome(self):
        # Target the already delivered Monke y welcome; never create another
        # message or modify an unrelated ticket or approval.
        channel_id, report_id, welcome_id = 1576817380028448810, 1576818880901419220, 1576822380137812022
        if delivered_welcome(channel_id, report_id) != welcome_id:
            return
        row = get_report(channel_id)
        if not row or row[2] != report_id or not row[0] or not final_approval(channel_id, report_id):
            return
        try:
            channel = self.bot.get_channel(channel_id) or await self.bot.fetch_channel(channel_id)
            if not isinstance(channel, discord.TextChannel) or channel.guild.id != GUILD:
                return
            message = await channel.fetch_message(welcome_id)
            if message.author.id != self.bot.user.id or not message.reference or message.reference.message_id != report_id:
                return
            if "## Welcome to Novus!" not in message.content or not message.content.startswith(f"<@{row[0]}>"):
                return
            desired = full_member_welcome(channel.guild,row[0])
            if message.content != desired:
                await message.edit(content=desired, allowed_mentions=discord.AllowedMentions.none())
                logger.info("Application existing welcome updated channel=%s welcome=%s", channel_id, welcome_id)
            else:
                logger.info("Application existing welcome already current channel=%s welcome=%s", channel_id, welcome_id)
            self.welcome_revision_checked = True
        except discord.NotFound:
            self.welcome_revision_checked = True
            logger.warning("Existing application welcome no longer accessible channel=%s", channel_id)
        except Exception:
            logger.exception("Existing application welcome revision failed channel=%s", channel_id)

    def add_native_delete_control(self,view):
        if any(getattr(c,"custom_id",None)=="novus:application:archive-delete:v1" for c in view.children):return
        button=discord.ui.Button(label="Delete Ticket",style=discord.ButtonStyle.danger,custom_id="novus:application:archive-delete:v1",row=4)
        button.callback=NativeTicketDeleteView(self).delete_ticket.callback
        view.add_item(button)

    async def ensure_native_delete_button(self,channel,report_id):
        if not native_review_ticket(channel):return
        report=await channel.fetch_message(report_id)
        if report.author.id!=self.bot.user.id or not report.embeds or report.embeds[0].title not in REPORT_TITLES:return
        archive_id="novus:ticket:v1:archive" if self.uses_native_ticket_marker(channel) else "novus:application:archive-delete:v1"
        if any(getattr(c,"custom_id",None)==archive_id for r in report.components for c in r.children):return
        row=get_report(channel.id)
        if not row or row[2]!=report_id:return
        approved=bool(final_approval(channel.id,report_id))
        trial=await self.trial_context(channel,row[0]) if not approved else None
        compact=any(f.name=="Trial Member Graduation" and any(x in f.value for x in ("**Raid Trial completed**","**KC requirement met**","**RPP benchmarks met**")) for f in private_eligibility(report).fields)
        view=ApplicationView(self,row[1],verified=bool(gear_reviewer(channel.id,report_id)),approved=approved,submitted=bool(form_submission(channel.id,report_id)),separate_prompt=bool(get_form_prompt(channel.id)),trial=bool(trial),graduation=(trial["approval_pathway"] if graduation_ready(trial) else (compact if approved else False)))
        if self.uses_native_ticket_marker(channel):
            view.enable_native_archive()
        else:
            self.add_native_delete_control(view)
        await self.edit_preserving_gear(report,report.embeds,view=view)
        logger.info("Native ticket delete control attached channel=%s report=%s",channel.id,report_id)

    async def archive_native_ticket(self,interaction,report_id):
        channel=await self.bot.fetch_channel(interaction.channel_id)
        if not native_review_ticket(channel) or not is_staff(await channel.guild.fetch_member(interaction.user.id)):
            raise RuntimeError("Ticket or actor invalid")
        async with self.locks.setdefault(channel.id,asyncio.Lock()):
            row=get_report(channel.id)
            if not row or row[2]!=report_id or not row[0]:raise RuntimeError("Ticket identity mismatch")
            report=await channel.fetch_message(report_id)
            if report.author.id!=self.bot.user.id or not report.embeds or report.embeds[0].title not in REPORT_TITLES:raise RuntimeError("Report identity mismatch")
            if channel.permissions_for(channel.guild.default_role).view_channel:raise RuntimeError("Ticket not private")
            destination=await self.bot.fetch_channel(TRANSCRIPT_CHANNEL)
            def safe(dest):
                if not isinstance(dest,discord.TextChannel) or dest.guild.id!=GUILD or dest.id!=TRANSCRIPT_CHANNEL:return False
                if dest.permissions_for(dest.guild.default_role).view_channel:return False
                if any(dest.permissions_for(r).view_channel for r in dest.guild.roles if r.id not in STAFF_IDS and not r.is_bot_managed() and not r.permissions.administrator):return False
                for target,ow in dest.overwrites.items():
                    if ow.view_channel is True and not isinstance(target,discord.Role) and (not isinstance(target,discord.Member) or not (target.bot or is_staff(target))):return False
                p=dest.permissions_for(dest.guild.me)
                return p.view_channel and p.send_messages and p.attach_files and p.read_message_history
            if not safe(destination):raise RuntimeError("Transcript destination privacy or permissions failed")
            if channel.threads:raise RuntimeError("Ticket has threads; manual archive required")
            async for _ in channel.archived_threads(limit=1):raise RuntimeError("Ticket has archived threads; manual archive required")
            async for _ in channel.archived_threads(limit=1,private=True):raise RuntimeError("Ticket has private archived threads; manual archive required")
            if any(t.parent_id==channel.id for t in await channel.guild.active_threads()):raise RuntimeError("Ticket has active threads; manual archive required")
            # Capture messages, embed data, and actual attachment bytes before deletion.
            limit=min(channel.guild.filesize_limit,25*1024*1024)
            buf=io.BytesIO()
            records=[]
            lines=[f"Novus ticket #{channel.name} ({channel.id})",f"Applicant: {row[0]} | RSN: {row[1]}",""]
            total=0
            with zipfile.ZipFile(buf,"w",compression=zipfile.ZIP_DEFLATED) as archive:
                async for msg in channel.history(limit=None,oldest_first=True):
                    record={"id":str(msg.id),"author":str(msg.author),"author_id":str(msg.author.id),"timestamp":msg.created_at.isoformat(),"edited_at":msg.edited_at.isoformat() if msg.edited_at else None,"content":msg.content,"embeds":[e.to_dict() for e in msg.embeds],"attachments":[],"components":[r.to_dict() for r in msg.components],"reply_to":str(msg.reference.message_id) if msg.reference and msg.reference.message_id else None}
                    lines.append(f"[{record['timestamp']}] {record['author']} ({record['author_id']}): {msg.content}")
                    for emb in msg.embeds:
                        lines.append(json.dumps(emb.to_dict(),ensure_ascii=False))
                    for attachment in msg.attachments:
                        if total+attachment.size>limit:raise RuntimeError("Transcript attachment size exceeds safe limit")
                        data=await asyncio.wait_for(attachment.read(),timeout=45)
                        if len(data)!=attachment.size:raise RuntimeError("Attachment readback incomplete")
                        total+=len(data)
                        name=re.sub(r"[^A-Za-z0-9._-]","_",attachment.filename)[:150] or "attachment"
                        saved=f"attachments/{msg.id}-{attachment.id}-{name}"
                        archive.writestr(saved,data)
                        record["attachments"].append({"filename":attachment.filename,"archive_path":saved,"size":len(data),"sha256":hashlib.sha256(data).hexdigest()})
                        lines.append("Attachment: "+saved)
                    records.append(record)
                    if len(records)>10000:raise RuntimeError("Ticket exceeds automatic archive limit")
                archive.writestr("transcript.txt","\n".join(lines).encode("utf-8"))
                archive.writestr("messages.json",json.dumps(records,ensure_ascii=False,indent=2).encode("utf-8"))
            data=buf.getvalue()
            if not records or len(data)>limit:raise RuntimeError("Transcript empty or too large")
            digest=hashlib.sha256(data).hexdigest()
            filename=f"novus-ticket-{channel.id}.zip"
            content=f"**Ticket transcript:** #{channel.name} • ID `{channel.id}`\nApplicant: <@{row[0]}> • Archived by <@{interaction.user.id}>\nMessages: {len(records)} • SHA256: `{digest}`"
            destination=await self.bot.fetch_channel(TRANSCRIPT_CHANNEL)
            if not safe(destination):raise RuntimeError("Transcript destination changed")
            sent=await destination.send(content,file=discord.File(io.BytesIO(data),filename=filename),allowed_mentions=discord.AllowedMentions.none())
            confirmed=await destination.fetch_message(sent.id)
            if confirmed.author.id!=self.bot.user.id or len(confirmed.attachments)!=1 or confirmed.attachments[0].filename!=filename:raise RuntimeError("Transcript confirmation failed")
            uploaded=await asyncio.wait_for(confirmed.attachments[0].read(),timeout=45)
            if hashlib.sha256(uploaded).hexdigest()!=digest:raise RuntimeError("Transcript checksum mismatch")
            # Refuse to delete if messages were added, removed, or edited during capture.
            current=[(str(m.id),m.edited_at.isoformat() if m.edited_at else None) async for m in channel.history(limit=None,oldest_first=True)]
            if current!=[(m["id"],m["edited_at"]) for m in records]:raise RuntimeError("Ticket changed while archiving; retry to capture final history")
            if not safe(await self.bot.fetch_channel(TRANSCRIPT_CHANNEL)):raise RuntimeError("Archive destination privacy changed")
            await channel.delete(reason=f"Novus ticket archived in transcript {sent.id}; staff {interaction.user.id}")
            logger.info("Native ticket archived and deleted channel=%s transcript=%s messages=%s",channel.id,sent.id,len(records))

    async def deliver_graduation_hub(self):
        # Backfill Ivyssa's confirmed graduation only; announce future confirmed
        # graduations without flooding the hub with historical records.
        async with self.graduation_hub_lock:
            guild=self.bot.get_guild(GUILD)
            if not guild:return
            hub=guild.get_channel(TRIAL_HUB_ID)
            if not isinstance(hub,discord.TextChannel) or hub.id!=TRIAL_HUB_ID or hub.guild.id!=GUILD:return
            with closing(db()) as conn,conn:
                conn.execute("""INSERT OR IGNORE INTO trial_graduation_hub_delivery
                    (episode_id,applicant_id,approved_at)
                    SELECT g.episode_id,g.applicant_id,g.approved_at
                    FROM application_trial_graduations g
                    JOIN application_kc_reports r ON r.channel_id=g.channel_id AND r.message_id=g.report_id
                    WHERE g.approved_at>='2026-12-03T00:45:00+00:00'
                    OR (lower(trim(r.rsn))='ivyssa' AND g.approved_at>='2026-12-03T00:00:00+00:00')""")
                rows=conn.execute("SELECT episode_id,applicant_id,approved_at FROM trial_graduation_hub_delivery WHERE message_id IS NULL").fetchall()
            for episode_id,applicant_id,approved_at in rows:
                try:
                    member=await guild.fetch_member(applicant_id)
                    role_ids={r.id for r in member.roles}
                    if ROLE_IDS["member"] not in role_ids or ROLE_IDS["trial member"] in role_ids:continue
                    stamp=datetime.datetime.fromisoformat(approved_at)
                    if stamp.tzinfo is None:stamp=stamp.replace(tzinfo=datetime.timezone.utc)
                    content=f"{check()} Congratulations to <@{applicant_id}> on graduating from **Trial Member** to **full Novus Member**!"
                    found=None
                    async for msg in hub.history(limit=None,after=stamp-datetime.timedelta(seconds=5)):
                        if msg.author.id==self.bot.user.id and msg.content==content:
                            found=msg
                            break
                    if found is None:
                        found=await hub.send(content,allowed_mentions=discord.AllowedMentions.none())
                    confirmed=await hub.fetch_message(found.id)
                    if confirmed.author.id!=self.bot.user.id or confirmed.content!=content:raise RuntimeError("Graduation hub readback mismatch")
                    with closing(db()) as conn,conn:
                        conn.execute("UPDATE trial_graduation_hub_delivery SET message_id=? WHERE episode_id=?",(found.id,episode_id))
                    logger.info("Trial graduation hub announcement confirmed episode=%s channel=%s message=%s",episode_id,hub.id,found.id)
                except discord.NotFound:
                    continue
                except Exception:
                    logger.exception("Trial graduation hub delivery failed episode=%s",episode_id)

    async def revise_ivyssa_graduation_welcome(self):
        # Explicitly requested in-place correction, scoped to the existing
        # approved Ivyssa application and its recorded welcome message.
        with closing(db()) as conn:
            rows=conn.execute("SELECT r.channel_id,r.message_id,r.applicant_id,a.pathway,w.welcome_id FROM application_kc_reports r JOIN application_final_approvals a ON a.channel_id=r.channel_id AND a.message_id=r.message_id JOIN application_welcome_delivery w ON w.channel_id=r.channel_id AND w.report_id=r.message_id WHERE lower(trim(r.rsn))='ivyssa' AND w.welcome_id IS NOT NULL ORDER BY a.rowid DESC").fetchall()
        for channel_id,report_id,applicant_id,pathway,welcome_id in rows:
            if not is_recorded_graduation(channel_id,report_id,applicant_id,pathway):continue
            try:
                channel=self.bot.get_channel(channel_id) or await self.bot.fetch_channel(channel_id)
                if not isinstance(channel,discord.TextChannel) or channel.guild.id!=GUILD or channel.category_id!=CATEGORY:continue
                message=await channel.fetch_message(welcome_id)
                if message.author.id!=self.bot.user.id or not message.reference or message.reference.message_id!=report_id:continue
                desired=graduation_welcome(applicant_id,pathway)
                if message.content==desired:
                    self.ivyssa_welcome_checked=True
                    return
                if not message.content.startswith(f"<@{applicant_id}>") or "## Welcome to Novus!" not in message.content:continue
                await message.edit(content=desired,allowed_mentions=discord.AllowedMentions.none())
                confirmed=await channel.fetch_message(welcome_id)
                if confirmed.content!=desired:raise RuntimeError("Graduation welcome readback mismatch")
                self.ivyssa_welcome_checked=True
                logger.info("Ivyssa graduation welcome revised channel=%s message=%s",channel_id,welcome_id)
                return
            except discord.NotFound:
                continue
            except Exception:
                logger.exception("Ivyssa graduation welcome revision failed channel=%s",channel_id)
                return

    async def revise_trial_grant_copy(self, guild):
        # In-place revision of the specific staff-requested BrotherMain notice.
        channel_id, report_id, notice_id = 1578172626596143254, 1578172653016064192, 1578425033229869128
        offer=trial_offer(channel_id,report_id)
        if not offer or offer[2]!="rpp" or offer[5]!=notice_id:
            return
        channel=guild.get_channel(channel_id)
        if not isinstance(channel,discord.TextChannel) or channel.category_id!=CATEGORY:
            return
        try:
            message=await channel.fetch_message(notice_id)
            if message.author.id!=self.bot.user.id or not message.content.startswith(f"<@{offer[0]}>\n") or "**trial membership granted**" not in message.content.casefold():
                return
            desired=compact_trial_grant_notice(message.content,guild)
            if len(desired)>2000:
                raise RuntimeError("Trial welcome exceeds Discord message limit")
            if desired!=message.content:
                await message.edit(content=desired,allowed_mentions=discord.AllowedMentions.none())
            confirmed=await channel.fetch_message(notice_id)
            if confirmed.content!=desired:
                raise RuntimeError("Trial grant copy readback mismatch")
            self.trial_grant_copy_checked=True
            logger.info("Trial grant copy verified channel=%s notice=%s",channel_id,notice_id)
        except discord.NotFound:
            self.trial_grant_copy_checked=True
        except Exception:
            logger.exception("Trial grant copy revision failed channel=%s",channel_id)

    async def backfill_at_attin_welcome(self,guild):
        """One requested welcome in At-Attin's existing application; never grant roles."""
        cid,rid=1578881845234245732,1578881874301034658
        if getattr(self,"at_attin_welcome_done",False):
            return
        channel=guild.get_channel(cid)
        if (not isinstance(channel,discord.TextChannel) or channel.category_id!=CATEGORY
                or channel.permissions_for(guild.default_role).view_channel):
            return
        async with self.locks.setdefault(cid,asyncio.Lock()):
            row=get_report(cid)
            if not row or row[2]!=rid or not row[0] or sanitize_rsn(row[1]).casefold()!="at attin":
                return
            report=await channel.fetch_message(rid)
            if report.author.id!=self.bot.user.id or not report.embeds or report.embeds[0].title not in REPORT_TITLES:
                return
            member=await guild.fetch_member(row[0])
            roles=canonical_role_names(member)
            if "member" not in roles or "trial member" in roles:
                logger.info("At-Attin welcome backfill skipped: full membership not confirmed channel=%s",cid)
                self.at_attin_welcome_done=True
                return
            if not channel.permissions_for(member).view_channel:
                return
            approval=final_approval(cid,rid)
            if approval and is_recorded_graduation(cid,rid,row[0],approval[1]):
                desired=graduation_welcome(row[0],approval[1])
            else:
                desired=full_member_welcome(guild,row[0])
            sent=None
            if approval and delivered_welcome(cid,rid):
                try:
                    candidate=await channel.fetch_message(delivered_welcome(cid,rid))
                    if candidate.author.id==self.bot.user.id and (candidate.content.startswith(f"<@{row[0]}>") or candidate.content.startswith(f"## Congratulations, <@{row[0]}>!")) and not is_trial_grant_notice(approval_welcome_body(candidate),row[0]):
                        sent=candidate
                except discord.NotFound:
                    pass
            if not sent:
                async for candidate in channel.history(limit=None,after=report):
                    if candidate.author.id!=self.bot.user.id or is_trial_grant_notice(approval_welcome_body(candidate),row[0]):
                        continue
                    if (candidate.content.startswith(f"<@{row[0]}>") and ("## Welcome to Novus!" in approval_welcome_body(candidate) or "## Full Membership Granted" in approval_welcome_body(candidate) or "## NOVUS | Membership Granted" in approval_welcome_body(candidate) or "## Congratulations!" in approval_welcome_body(candidate))) or candidate.content.startswith(f"## Congratulations, <@{row[0]}>!"):
                        sent=candidate
                        break
            content, card = approval_welcome_embed(desired,row[0])
            if sent:
                if not approval_welcome_matches(sent,content,card):
                    sent=await sent.edit(content=content,embed=card,allowed_mentions=discord.AllowedMentions.none())
            else:
                sent=await channel.send(content,embed=card,allowed_mentions=discord.AllowedMentions(users=[member],roles=False,everyone=False,replied_user=False))
            confirmed=await channel.fetch_message(sent.id)
            if confirmed.author.id!=self.bot.user.id or not approval_welcome_matches(confirmed,content,card):
                raise RuntimeError("At-Attin welcome readback mismatch")
            if approval:
                mark_welcome_delivered(cid,rid,confirmed.id)
            self.at_attin_welcome_done=True
            logger.info("At-Attin welcome verified channel=%s message=%s",cid,confirmed.id)

    async def reconcile_authorized_approvals(self,guild):
        if os.getenv("CP_MEMBERSHIP_APPROVAL_ENABLED")!="true":
            return
        for cid,rid,did,reviewer,pathway,episode,rsn,required,forbidden,already,stamp in pending_authorized_approvals():
            if cid==TEST_CHANNEL or pathway not in ("standard","alternative","rpp","raidtrial"):
                continue
            try:
                async with self.locks.setdefault(cid,asyncio.Lock()):
                    row=get_report(cid)
                    if not row or row[0]!=did or row[2]!=rid or sanitize_rsn(row[1]).casefold()!=rsn or final_approval(cid,rid):
                        continue
                    channel=await self.bot.fetch_channel(cid)
                    if (not isinstance(channel,discord.TextChannel) or channel.guild.id!=guild.id
                            or channel.category_id!=CATEGORY or channel.permissions_for(guild.default_role).view_channel):
                        continue
                    message=await channel.fetch_message(rid)
                    if message.author.id!=self.bot.user.id or not message.embeds or message.embeds[0].title not in REPORT_TITLES:
                        continue
                    actor=await guild.fetch_member(reviewer)
                    if actor.bot or reviewer==did or not is_staff(actor) or not await self.native_production_approval_allowed(channel,actor,rid):
                        continue
                    current_id,current_rsn=await self.resolve_applicant(channel,allow_auto_verify=False)
                    if current_id!=did or not current_rsn or sanitize_rsn(current_rsn).casefold()!=rsn:
                        continue
                    member=await guild.fetch_member(did)
                    if member.bot or not authorized_roles_confirmed(required,forbidden,{r.id for r in member.roles},stamp,
                                                                      datetime.datetime.now(datetime.timezone.utc)):
                        continue
                    save_final_approval(cid,rid,reviewer,pathway,trial_episode_id=episode,applicant_id=did)
                    logger.info("Recovered authorized membership approval channel=%s report=%s",cid,rid)
                    if not already and os.getenv("CP_RECRUITMENT_OBSERVATION_ENABLED")=="true":
                        try:
                            await asyncio.wait_for(self.capture_recruitment_candidate(channel,rid,did,reviewer),timeout=8)
                        except Exception:
                            logger.warning("Recovered approval recruitment observation unavailable")
                    # Final welcome delivery already has a durable retry queue.
            except Exception:
                logger.exception("Authorized approval reconciliation withheld channel=%s report=%s",cid,rid)

    @tasks.loop(minutes=5)
    async def recovery_loop(self):
        # Refresh only recorded welcome cards, independent of legacy migrations.
        guild=self.bot.get_guild(GUILD)
        if guild:
            await self.refresh_recorded_welcome_layouts(guild)
        # Backfill the explicit existing review ticket before other recovery work.
        if guild and os.environ.get("NOVUS_APPLICATION_LEGACY_WELCOME_REFRESH_ENABLED")=="true":
            try:
                await self.backfill_at_attin_welcome(guild)
            except Exception:
                logger.exception("At-Attin welcome backfill failed")
            if not self.trial_grant_copy_checked:
                await self.revise_trial_grant_copy(guild)
            await self.reconcile_authorized_approvals(guild)
            await self.recover_corrected_applications(guild)
            # Migrate existing ticket cards in place before other recovery work.
            with closing(db()) as conn:
                privacy_rows=conn.execute("SELECT channel_id,message_id,applicant_id,rsn FROM application_kc_reports").fetchall()
            for cid,rid,did,rsn in privacy_rows:
                channel=guild.get_channel(cid)
                if not isinstance(channel,discord.TextChannel) or channel.category_id!=CATEGORY:
                    continue
                try:
                    async with self.locks.setdefault(cid,asyncio.Lock()):
                        report=await channel.fetch_message(rid)
                        if report.author.id!=self.bot.user.id or not report.embeds or report.embeds[0].title not in REPORT_TITLES:
                            continue
                        await self.ensure_trial_welcome(channel,rid)
                        await self.clean_submitted_ticket(channel,rid)
                        report=await channel.fetch_message(rid)
                        if public_report(report.embeds[0]):
                            current=report.embeds[0]
                            clean=compact_eligibility(current)
                            cards=[clean,*[e.copy() for e in report.embeds[1:]]]
                            if self.uses_native_ticket_marker(channel):
                                # Keep the current guild icon and approved layout on
                                # pilot cards through periodic recovery and refresh.
                                owner=await self.native_application_owner(channel)
                                if not owner or owner.id!=did:
                                    continue
                                cards[0]=self.applicant_card(channel,private_eligibility(report),submitted=bool(len(cards)>1 or form_submission(cid,rid)),approved=bool(final_approval(cid,rid)))
                                for detail in cards[1:]:
                                    detail.color=discord.Color(CHAMPAGNE)
                                    detail.set_thumbnail(url=None)
                                    for i in reversed(range(len(detail.fields))):
                                        if detail.fields[i].name=="Gear Screenshots":
                                            detail.remove_field(i)
                                        elif detail.fields[i].name=="Membership Pathway":
                                            field=detail.fields[i]
                                            value=field.value.replace("200+ total raid KC", "200+ KC").replace("100+ raid KC + Infernal Cape", "100+ KC + Infernal Cape")
                                            if value!=field.value:
                                                detail.set_field_at(i,name=field.name,value=value,inline=field.inline)
                            else:
                                # Keep legacy cards and evidence intact; only restyle the neutral review line and thumbnails.
                                cards[0].set_thumbnail(url=novus_icon_url(channel.guild))
                                cards[0].description=re.sub(r"(?<!\n)\n(?=[^\n]*\*\*Ready for review\*\*$)", "\n\n", cards[0].description or "") or None
                                for i in reversed(range(len(cards[0].fields))):
                                    field=cards[0].fields[i]
                                    if field.name=="Application Status" and field.value=="Thanks! Your application is ready for staff review.":
                                        cards[0].remove_field(i)
                                        cards[0].description="\n\n".join(filter(None, [(cards[0].description or "").rstrip(), f"{check()} **Ready for review**"]))
                                for card in cards[1:2]:
                                    if card.thumbnail.url:
                                        card.set_thumbnail(url=novus_icon_url(channel.guild))
                            for detail in cards[1:]:
                                for i,field in enumerate(detail.fields):
                                    if field.name=="How They Found Us":
                                        value=normalize_referral(field.value)
                                        if value!=field.value:
                                            detail.set_field_at(i,name=field.name,value=value,inline=field.inline)
                            if [e.to_dict() for e in cards]!=[e.to_dict() for e in report.embeds]:
                                await self.edit_preserving_gear(report,cards)
                                if self.uses_native_ticket_marker(channel) and current.thumbnail.url:
                                    confirmed=await channel.fetch_message(rid)
                                    if not confirmed.embeds or confirmed.embeds[0].thumbnail.url:
                                        raise RuntimeError("Native application thumbnail removal readback mismatch")
                                    logger.info("Native application thumbnail removal verified channel=%s report=%s",cid,rid)
                            await self.consolidate_native_application_intro(channel,rid,did)
                            if final_approval(cid,rid) and (cid,rid) not in self.welcome_layout_checked:
                                await self.refresh_full_welcome_layout(channel,rid,did)
                            continue
                        full=private_eligibility(report)
                        store_private_eligibility(cid,rid,full)
                        approved=bool(final_approval(cid,rid))
                        submitted=bool(form_submission(cid,rid) or len(report.embeds)>1)
                        compact=any(f.name=="Trial Member Graduation" for f in full.fields) and "**Total Raid KC:**" not in (full.description or "")
                        view=ApplicationView(self,rsn,approved=approved,submitted=submitted,separate_prompt=bool(get_form_prompt(cid)),graduation=compact)
                        if self.uses_native_ticket_marker(channel):
                            view.enable_native_archive()
                        elif native_review_ticket(channel):
                            self.add_native_delete_control(view)
                        # Preserve every existing attachment and submitted details card.
                        await self.edit_preserving_gear(report,[self.applicant_card(channel,full,submitted=submitted,approved=approved),*report.embeds[1:]],view=view)
                        await self.consolidate_native_application_intro(channel,rid,did)
                        logger.info("Application eligibility made staff-private channel=%s report=%s",cid,rid)
                except discord.NotFound:
                    continue
                except Exception:
                    logger.exception("Application privacy migration failed channel=%s",cid)
            with closing(db()) as conn:
                native_rows=conn.execute("SELECT channel_id,message_id FROM application_kc_reports ORDER BY channel_id=? DESC",(NATIVE_TICKET_BACKFILL,)).fetchall()
            for cid,report_id in native_rows:
                ch=guild.get_channel(cid)
                if ch is None and cid==NATIVE_TICKET_BACKFILL:
                    try:
                        ch=await self.bot.fetch_channel(cid)
                    except discord.NotFound:
                        continue
                    except discord.HTTPException:
                        logger.exception("Native ticket fetch failed channel=%s",cid)
                        continue
                if not native_review_ticket(ch):continue
                try:
                    async with self.locks.setdefault(cid,asyncio.Lock()):
                        await self.remove_completed_form_prompt(ch,report_id)
                        await self.ensure_native_delete_button(ch,report_id)
                except discord.NotFound:
                    continue
                except Exception:
                    logger.exception("Native ticket delete button reconciliation failed channel=%s",cid)
        await self.deliver_graduation_hub()
        if os.environ.get("NOVUS_APPLICATION_LEGACY_WELCOME_REFRESH_ENABLED")=="true" and not self.ivyssa_welcome_checked:
            await self.revise_ivyssa_graduation_welcome()
        if os.environ.get("NOVUS_APPLICATION_LEGACY_WELCOME_REFRESH_ENABLED")=="true" and not self.welcome_revision_checked:
            await self.revise_existing_welcome()
        for channel_id, report_id in pending_deliveries():
            try:
                channel = self.bot.get_channel(channel_id) or await self.bot.fetch_channel(channel_id)
                if not isinstance(channel, discord.TextChannel) or channel.guild.id != GUILD or channel.category_id != CATEGORY:
                    continue
                async with self.locks.setdefault(channel.id, asyncio.Lock()):
                    await self.finish_approved_application(channel, report_id)
            except discord.NotFound:
                # Closed/deleted tickets need no delivery.
                with closing(db()) as conn, conn:
                    conn.execute("DELETE FROM application_welcome_delivery WHERE channel_id=? AND report_id=? AND welcome_id IS NULL", (channel_id, report_id))
            except Exception:
                logger.exception("Application delivery retry failed channel=%s", channel_id)
        # Catch recently created tickets missed during reconnects or delayed permission updates.
        guild = self.bot.get_guild(GUILD)
        if not guild:
            return
        # Reconcile completed active Raid Trials in place before ordinary application recovery.
        graduated_reports=set()
        with closing(db()) as conn:
            review_rows=conn.execute("SELECT r.channel_id,r.message_id,r.applicant_id,r.rsn FROM application_kc_reports r LEFT JOIN application_final_approvals a ON a.channel_id=r.channel_id AND a.message_id=r.message_id WHERE a.message_id IS NULL AND r.applicant_id IS NOT NULL").fetchall()
        for channel_id,report_id,applicant_id,rsn in review_rows:
            channel=guild.get_channel(channel_id)
            member=guild.get_member(applicant_id)
            if not isinstance(channel,discord.TextChannel) or channel.category_id!=CATEGORY or not member or not is_trial(member):
                continue
            try:
                async with self.locks.setdefault(channel_id,asyncio.Lock()):
                    trial=await self.trial_context(channel,applicant_id)
                    if not graduation_ready(trial):continue
                    report=await channel.fetch_message(report_id)
                    if report.author.id!=self.bot.user.id or not report.embeds or report.embeds[0].title not in REPORT_TITLES:continue
                    graduated_reports.add((channel_id,report_id))
                    desired=report_embed(rsn,None,trial=trial,logo_url=novus_icon_url(channel.guild),applicant_id=applicant_id)
                    view=ApplicationView(self,rsn,trial=True,graduation=trial["approval_pathway"],native_archive=self.uses_native_ticket_marker(channel))
                    if private_eligibility(report).to_dict()!=desired.to_dict() or application_button_layout([r.to_dict() for r in report.components])!=application_button_layout(view.to_components()):
                        await self.edit_application_report(report,desired,content=None,view=view)
                    if get_form_prompt(channel_id):
                        prompt=await channel.fetch_message(get_form_prompt(channel_id))
                        if prompt.author.id==self.bot.user.id and (prompt.components or prompt.content!="**Trial requirements ready for staff review.**"):
                            await self.update_form_prompt(channel,"**Trial requirements ready for staff review.**")
                    logger.info("Raid Trial graduation review reconciled channel=%s report=%s",channel_id,report_id)
            except discord.NotFound:
                continue
            except Exception:
                logger.exception("Raid Trial graduation reconciliation failed channel=%s",channel_id)
        # Reconcile saved details for open tickets, including submissions from older versions.
        with closing(db()) as conn:
            submitted_reports = conn.execute(
                "SELECT r.channel_id, r.message_id FROM application_kc_reports r "
                "JOIN application_form_submissions s ON s.channel_id=r.channel_id AND s.report_id=r.message_id"
            ).fetchall()
        submitted_reports=[r for r in submitted_reports if tuple(r) not in graduated_reports]
        for channel_id, report_id in submitted_reports:
            if (channel_id, report_id) in self.details_reconciled:
                continue
            channel = guild.get_channel(channel_id)
            if not isinstance(channel, discord.TextChannel) or channel.category_id != CATEGORY:
                continue
            async with self.locks.setdefault(channel_id, asyncio.Lock()):
                row = get_report(channel_id)
                if row and row[2] == report_id:
                    await self.reconcile_details_status(channel, report_id)
        # Reconcile authorized trial grants after a restart, without re-granting roles.
        for channel_id,report_id in submitted_reports:
            offer=trial_offer(channel_id,report_id)
            channel=guild.get_channel(channel_id)
            if offer and isinstance(channel,discord.TextChannel) and channel.category_id==CATEGORY:
                try:
                    async with self.locks.setdefault(channel_id,asyncio.Lock()):
                        if not offer[5]:
                            await self.finish_trial_offer(channel,report_id)
                        elif not final_approval(channel_id,report_id):
                            row=get_report(channel_id)
                            if not row or row[2]!=report_id:
                                continue
                            trial=await self.trial_context(channel,row[0])
                            if not trial or not trial.get("pathway"):
                                continue
                            report=await channel.fetch_message(report_id)
                            if report.author.id!=self.bot.user.id or not report.embeds or report.embeds[0].title not in REPORT_TITLES:
                                continue
                            card=private_eligibility(report)
                            desired=active_trial_card(card,trial)
                            # Compare the same channel-aware renderer used by edit_application_report.
                            public=self.applicant_card(channel,desired,submitted=True)
                            if public_report(report.embeds[0]) and public_status_key(report.embeds[0])!=public_status_key(public):
                                await self.edit_application_report(report,desired)
                                confirmed=await channel.fetch_message(report_id)
                                if public_status_key(confirmed.embeds[0])!=public_status_key(public):
                                    raise RuntimeError("Applicant trial status readback mismatch")
                                logger.info("Applicant trial status verified channel=%s report=%s",channel_id,report_id)
                            elif desired.to_dict()!=card.to_dict():
                                store_private_eligibility(channel_id,report_id,desired)
                                logger.info("Active trial staff card updated channel=%s report=%s pathway=%s",channel_id,report_id,trial["pathway"])
                except Exception:
                    logger.exception("Application trial delivery retry failed channel=%s",channel_id)
        # Clean up recorded redundant pings independently of layout migration.
        for channel_id, report_id in submitted_reports:
            channel=guild.get_channel(channel_id)
            if isinstance(channel,discord.TextChannel) and channel.category_id==CATEGORY:
                async with self.locks.setdefault(channel_id,asyncio.Lock()):
                    await self.notify_application_staff(channel,report_id)
        # Apply cosmetic migration once per open report, without touching roles,
        # component controls, message text or existing approval records.
        for channel_id, report_id in submitted_reports:
            if (channel_id,report_id) in self.layout_reconciled:
                continue
            channel=guild.get_channel(channel_id)
            if not isinstance(channel,discord.TextChannel) or channel.category_id!=CATEGORY:
                continue
            try:
                async with self.locks.setdefault(channel_id,asyncio.Lock()):
                    row=get_report(channel_id)
                    if not row or row[2]!=report_id:
                        continue
                    message=await channel.fetch_message(report_id)
                    if message.author.id!=self.bot.user.id or len(message.embeds)<2 or message.embeds[0].title not in REPORT_TITLES or message.embeds[1].title not in DETAILS_TITLES:
                        continue
                    desired=space_application_embeds(private_eligibility(message),[e.copy() for e in message.embeds[1:]])
                    if [e.to_dict() for e in desired]!=[e.to_dict() for e in [private_eligibility(message),*message.embeds[1:]]]:
                        # Use the existing evidence-preserving edit path.
                        await self.edit_application_report(message,desired[0])
                        confirmed=await channel.fetch_message(report_id)
                        if len(confirmed.embeds)!=len(message.embeds) or confirmed.embeds[1].footer.text not in (None,"Novus Membership","Novus Sync - Application") or not confirmed.embeds[1].image.url or (confirmed.embeds[1].description or "").startswith("**Applicant:**"):
                            raise RuntimeError("Application layout readback mismatch")
                        logger.info("Application layout revised in place channel=%s report=%s",channel_id,report_id)
                    approved=bool(final_approval(channel_id,report_id))
                    current=await channel.fetch_message(report_id)
                    trial=not approved and bool(await self.trial_context(channel,row[0]))
                    desired_view=ApplicationView(self,row[1],verified=bool(gear_reviewer(channel_id,report_id)),approved=approved,submitted=True,separate_prompt=bool(get_form_prompt(channel_id)),trial=trial,native_archive=self.uses_native_ticket_marker(channel))
                    if application_button_layout([action_row.to_dict() for action_row in current.components])!=application_button_layout(desired_view.to_components()):
                        await self.edit_preserving_gear(current,current.embeds,view=desired_view)
                        logger.info("Application controls revised channel=%s report=%s approved=%s",channel_id,report_id,approved)
                    self.layout_reconciled.add((channel_id,report_id))
            except Exception:
                logger.exception("Application layout revision failed channel=%s",channel_id)
        # Update existing unsubmitted reports in place; preserve screenshots and
        # leave legacy premature gear reviews reversible by staff.
        with closing(db()) as conn:
            pending_reports = conn.execute(
                "SELECT r.channel_id, r.message_id FROM application_kc_reports r "
                "LEFT JOIN application_form_submissions s ON s.channel_id=r.channel_id AND s.report_id=r.message_id "
                "LEFT JOIN application_final_approvals a ON a.channel_id=r.channel_id AND a.message_id=r.message_id "
                "WHERE s.report_id IS NULL AND a.message_id IS NULL"
            ).fetchall()
        for channel_id, report_id in pending_reports:
            if (channel_id,report_id) in graduated_reports:continue
            channel = guild.get_channel(channel_id)
            if not isinstance(channel, discord.TextChannel) or channel.category_id != CATEGORY:
                continue
            try:
                async with self.locks.setdefault(channel_id, asyncio.Lock()):
                    row = get_report(channel_id)
                    if not row or row[2] != report_id or form_submission(channel_id, report_id) or final_approval(channel_id, report_id):
                        continue
                    report = await channel.fetch_message(report_id)
                    if report.author.id != self.bot.user.id or not report.embeds or report.embeds[0].title not in REPORT_TITLES:
                        continue
                    if (channel_id,report_id) not in self.layout_reconciled:
                        desired=space_application_embeds(private_eligibility(report),[])[0]
                        if desired.to_dict()!=private_eligibility(report).to_dict() and len(report.embeds)==1:
                            await self.edit_application_report(report,desired)
                            confirmed=await channel.fetch_message(report_id)
                            status_index=next(i for i,f in enumerate(confirmed.embeds[0].fields) if f.name=="Application Status")
                            if confirmed.embeds[0].fields[status_index].name!="Application Status":
                                raise RuntimeError("Application layout readback mismatch")
                            logger.info("Application eligibility spacing revised in place channel=%s report=%s",channel_id,report_id)
                        self.layout_reconciled.add((channel_id,report_id))
                    buttons = {getattr(child, "custom_id", None): child for action_row in report.components for child in action_row.children}
                    gear = buttons.get("novus:application:gear:verify:v1")
                    if (gear is not None and not gear.disabled) or "novus:application:approve:v1" in buttons:
                        await report.edit(view=ApplicationView(self, row[1], verified=bool(gear_reviewer(channel_id, report_id)), separate_prompt=bool(get_form_prompt(channel_id)), trial=any(f.name == "Trial Member Graduation" for f in private_eligibility(report).fields), native_archive=self.uses_native_ticket_marker(channel)))
                        logger.info("Application gear gate reconciled channel=%s report=%s", channel_id, report_id)
                    # Consolidate only genuinely unsubmitted ordinary applications.
                    # Keep the original report ID and private eligibility.
                    if len(report.embeds)==1 and not report.attachments and not gear_reviewer(channel_id,report_id) and not trial_offer(channel_id,report_id):
                        prompt_id=get_form_prompt(channel_id)
                        prompt=None
                        if prompt_id and prompt_id!=report_id:
                            try:
                                prompt=await channel.fetch_message(prompt_id)
                            except discord.NotFound:
                                pass
                            if prompt and (prompt.author.id!=self.bot.user.id or prompt.embeds or prompt.attachments or prompt.content!=APPLICATION_INTRO):
                                continue
                        full=private_eligibility(report)
                        if public_report(full):
                            # Do not overwrite eligibility if the private record is missing.
                            continue
                        desired=self.applicant_card(channel,full)
                        desired_view=ApplicationView(self,row[1],trial=any(f.name=="Trial Member Graduation" for f in full.fields),native_archive=self.uses_native_ticket_marker(channel))
                        if report.content or desired.to_dict()!=report.embeds[0].to_dict() or application_button_layout([r.to_dict() for r in report.components])!=application_button_layout(desired_view.to_components()):
                            await report.edit(content=None,embed=desired,view=desired_view,allowed_mentions=discord.AllowedMentions.none())
                        if prompt_id:
                            if prompt:
                                await prompt.delete()
                            with closing(db()) as conn,conn:
                                conn.execute("DELETE FROM application_form_prompts WHERE channel_id=? AND message_id=?",(channel_id,prompt_id))
                            logger.info("Application prompt consolidated channel=%s report=%s",channel_id,report_id)
                    await self.remind_incomplete_application(channel,report,row[0])
            except discord.NotFound:
                continue
            except Exception:
                logger.exception("Application gear gate reconciliation failed channel=%s", channel_id)
        cutoff = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=24)
        for channel in guild.text_channels:
            if channel.id == TEST_CHANNEL or channel.category_id != CATEGORY or channel.created_at < cutoff:
                continue
            try:
                if get_report(channel.id):
                    await self.remove_verification_prompt(channel)
                    continue
                # Limit recovery to tickets with a genuine bot-generated opening embed.
                found = False
                async for message in channel.history(limit=20, oldest_first=True):
                    if message.author.id != self.bot.user.id and (message.author.bot or message.webhook_id) and any("application created" in ((e.title or "") + "\n" + (e.description or "")).casefold() for e in message.embeds):
                        found = True
                        break
                if found:
                    await self.publish(await self.bot.fetch_channel(channel.id))
            except Exception:
                logger.exception("Application ticket recovery failed channel=%s", channel.id)

    async def notify_application_staff(self,channel,report_id):
        """Remove only previously recorded, bot-authored application staff pings."""
        row=get_report(channel.id)
        if not row or row[2]!=report_id or not row[0]:
            return
        if self.uses_native_ticket_marker(channel):
            adapter=self.bot.get_cog("NativeTicketCog")
            owner=await adapter.production_ticket_owner(channel,"application") if adapter else None
            if not owner or row[0]!=owner.id:
                return
        try:
            with closing(db()) as conn:
                sent=conn.execute("SELECT message_id FROM application_staff_notices WHERE channel_id=? AND report_id=?",(channel.id,report_id)).fetchone()
            if not sent:
                return
            checked=getattr(self,"staff_notice_layout_reconciled",None)
            if checked is None:
                checked=self.staff_notice_layout_reconciled=set()
            if sent[0] in checked:
                return
            roles=[channel.guild.get_role(ROLE_IDS[name]) for name in ("moderator","trial moderator","council")]
            exact=set()
            for group in (roles[:2],roles):
                if all(group):
                    exact.update(legacy_application_staff_notice_texts(group))
                    exact.add(application_staff_notice_text(group))
            if not exact:
                return
            destinations=[channel]
            fallback=channel.guild.get_channel(MOD_CHAT_ID)
            if isinstance(fallback,discord.TextChannel) and fallback.id!=channel.id:
                destinations.append(fallback)
            report=await channel.fetch_message(report_id)
            if report.author.id!=self.bot.user.id or not report.embeds or report.embeds[0].title not in REPORT_TITLES:
                return
            for dest in destinations:
                try:
                    existing=await dest.fetch_message(sent[0])
                except discord.NotFound:
                    continue
                expected=exact if dest.id==channel.id else {f"{t}\n{report.jump_url}" for t in exact}
                if (existing.author.id==self.bot.user.id and not existing.webhook_id
                        and existing.content in expected and not existing.embeds
                        and not existing.attachments and not existing.components and not existing.pinned):
                    await existing.delete()
                    logger.info("Redundant application staff notice removed channel=%s notice=%s",channel.id,existing.id)
                checked.add(sent[0])
                return
            checked.add(sent[0])
        except Exception:
            logger.exception("Application staff notice cleanup pending retry channel=%s report=%s",channel.id,report_id)

    async def remind_incomplete_application(self,channel,report,applicant_id):
        """One private-ticket nudge after 24 hours of inactivity; never remind a submitted applicant."""
        if channel.id==TEST_CHANNEL or not applicant_id or len(report.embeds)!=1:
            return
        cutoff=datetime.datetime.now(datetime.timezone.utc)-datetime.timedelta(hours=24)
        if report.created_at>cutoff:
            return
        if form_submission(channel.id,report.id) or final_approval(channel.id,report.id):
            return
        with closing(db()) as conn:
            if conn.execute("SELECT 1 FROM application_inactivity_reminders WHERE channel_id=?",(channel.id,)).fetchone():
                return
        member=channel.guild.get_member(applicant_id)
        if not member or member.bot or channel.permissions_for(channel.guild.default_role).view_channel:
            return
        perms=channel.permissions_for(member)
        if not (perms.view_channel and perms.send_messages):
            return
        original=await application_ticket_opening(channel)
        if not original or not ticket_open_state(original):
            return
        info=metadata(channel.topic)
        if info and info[2]!=applicant_id:
            return
        text=(f"<@{applicant_id}> Just a reminder to complete your Novus application when you have a chance. "
              "Use **Complete Application** above to submit your details and gear screenshots. "
              "If you need help, let staff know here.")
        # Recover a previous send if a restart interrupted the database write.
        sent=None
        async for old in channel.history(limit=None,after=report):
            if old.author.id==self.bot.user.id and old.content==text:
                sent=old
                break
        if sent is None:
            async for recent in channel.history(limit=None,after=cutoff):
                if not recent.author.bot and not recent.webhook_id:
                    return
            if form_submission(channel.id,report.id) or final_approval(channel.id,report.id):
                return
            live=await channel.guild.fetch_channel(channel.id)
            if (live.category_id!=CATEGORY or live.permissions_for(live.guild.default_role).view_channel
                    or not live.permissions_for(member).view_channel or not live.permissions_for(member).send_messages):
                return
            info=metadata(live.topic)
            if info and info[2]!=applicant_id:
                return
            try:
                original=await live.fetch_message(original.id)
            except discord.NotFound:
                return
            if not ticket_open_state(original):
                return
            sent=await live.send(text,allowed_mentions=discord.AllowedMentions(users=[member],roles=False,everyone=False,replied_user=False))
        with closing(db()) as conn,conn:
            conn.execute("INSERT OR IGNORE INTO application_inactivity_reminders VALUES (?,?,?)",(channel.id,report.id,sent.id))
        logger.info("Application 24-hour reminder recorded channel=%s report=%s message=%s",channel.id,report.id,sent.id)

    @recovery_loop.before_loop
    async def before_recovery(self):
        await self.bot.wait_until_ready()

    async def review_gear(self, interaction, verified, *, report_id=None):
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != GUILD or channel.category_id != CATEGORY:
            await notice(interaction, False, "This action is only available in application tickets.", ephemeral=True)
            return
        if not is_staff(interaction.user):
            await notice(interaction, False, "Only staff may verify gear.", ephemeral=True)
            return
        row = get_report(channel.id)
        if not row or not interaction.message or (report_id or interaction.message.id) != row[2]:
            await notice(interaction, False, "This report is no longer active.", ephemeral=True)
            return
        applicant_id, rsn, message_id = row
        if applicant_id == interaction.user.id and channel.id != TEST_CHANNEL:
            await notice(interaction, False, "Another staff member must verify your gear.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        lock = self.locks.setdefault(channel.id, asyncio.Lock())
        async with lock:
            try:
                message = await channel.fetch_message(message_id)
                if message.author.id != self.bot.user.id or not message.embeds or message.embeds[0].title not in REPORT_TITLES:
                    await notice(interaction, True, "This report is no longer active.", ephemeral=True)
                    return
                embed = private_eligibility(message)
                status_index = next((i for i, field in enumerate(embed.fields) if field.name == "Application Status"), None)
                next_index = next((i for i, field in enumerate(embed.fields) if field.name == "Next Step"), None)
                if status_index is None:
                    await notice(interaction, True, "Refresh the report before verifying gear.", ephemeral=True)
                    return
                if final_approval(channel.id, message_id):
                    await notice(interaction, True, "This application has already been approved.", ephemeral=True)
                    return
                if verified and not form_submission(channel.id, message_id):
                    await notice(interaction, True, "The applicant must complete the application form before staff can verify gear.", ephemeral=True)
                    return
                previous = gear_reviewer(channel.id, message_id)
                if bool(previous) == verified:
                    synced = await self.reconcile_details_status(channel, message_id)
                    text = "Gear is already verified." if verified else "Gear verification is already pending."
                    await notice(interaction, True, text if synced else text + " Details card could not be updated.", ephemeral=True)
                    return
                reviewer = interaction.user.id if verified else None
                status = embed.fields[status_index].value
                result, _, _ = status.partition("\n")
                embed.set_field_at(status_index, name="Application Status", value=f"{result}\n{gear_status(reviewer)}\n▫️ Staff approval pending", inline=False)
                if next_index is not None:
                    embed.remove_field(next_index)
                set_gear_review(channel.id, message_id, reviewer)
                try:
                    await self.edit_application_report(message, embed, content=form_content(channel.id, message.id), view=ApplicationView(self, rsn, verified=verified, submitted=bool(form_submission(channel.id, message.id)), separate_prompt=bool(get_form_prompt(channel.id)), trial=any(f.name == "Trial Member Graduation" for f in embed.fields)))
                except Exception:
                    set_gear_review(channel.id, message_id, previous)
                    raise
                synced = await self.reconcile_details_status(channel, message_id)
                logger.info("Application gear review channel=%s staff=%s verified=%s", channel.id, interaction.user.id, verified)
                text = "Gear requirement marked as met." if verified else "Gear verification returned to pending."
                await notice(interaction, True, text if synced else text + " Details card update pending; staff can refresh.", ephemeral=True)
            except Exception:
                logger.exception("Application gear review failed for %s", channel.id)
                await notice(interaction, True, "Unable to update the gear review. Please try again.", ephemeral=True)

    async def refresh_report_identity(self, channel, row, rsn):
        """Refresh an existing report under its channel lock, preserving evidence and staff decisions."""
        applicant_id, previous_rsn, report_id = row
        changed = sanitize_rsn(previous_rsn).casefold() != sanitize_rsn(rsn).casefold()
        message = await channel.fetch_message(report_id)
        if message.author.id != self.bot.user.id or not message.embeds or message.embeds[0].title not in REPORT_TITLES:
            return None, "Application report unavailable."
        payload, note = await self.get_payload(rsn, applicant_id, update=True)
        if not changed and not payload and note != "WOM profile not found." and not report_has_no_raid_data(message):
            return None, note or "WOM unavailable. Existing report retained."
        # A correction must never inherit the old account's KC or CA data.
        reviewer = gear_reviewer(channel.id, report_id)
        trial = await self.trial_context(channel, applicant_id, fresh=True)
        graduation = trial["approval_pathway"] if graduation_ready(trial) else False
        submitted = bool(form_submission(channel.id, report_id))
        eligibility = report_embed(rsn, payload, channel.id == TEST_CHANNEL, note, reviewer, trial=trial, logo_url=novus_icon_url(channel.guild), applicant_id=applicant_id)
        view = ApplicationView(self, rsn, verified=bool(reviewer), submitted=submitted, separate_prompt=bool(get_form_prompt(channel.id)), trial=trial is not None, graduation=graduation)
        await self.edit_application_report(message, eligibility, content=None if graduation else form_content(channel.id, report_id), view=view)
        # Keep the original message ID, application answers, gear review and approval history.
        if changed:
            save_report(channel.id, applicant_id, rsn, report_id)
            self.layout_reconciled.discard((channel.id, report_id))
            logger.info("Application RSN corrected channel=%s report=%s old=%s new=%s stats=%s", channel.id, report_id, previous_rsn, rsn, "available" if payload else (note or "unavailable"))
            await self.rename_corrected_ticket(channel, applicant_id, rsn)
        if submitted:
            await self.reconcile_details_status(channel, report_id)
        return await channel.fetch_message(report_id), None

    async def rename_corrected_ticket(self, channel, applicant_id, rsn):
        # Native review tickets have a separate naming convention.
        info = metadata(channel.topic)
        if not info or info[2] != applicant_id or not channel.permissions_for(channel.guild.me).manage_channels:
            return
        try:
            member = await channel.guild.fetch_member(applicant_id)
            number = info[0]
            display_primary = primary_name(member.display_name)
            desired = ticket_name(number, member, "application") if display_primary and display_primary.casefold() == rsn.casefold() else f"{number}-{slug(rsn)}-application"
            if channel.name != desired:
                updated = await channel.edit(name=desired, reason="Novus application RSN correction")
                if updated.name != desired:
                    raise RuntimeError("Corrected ticket name readback mismatch")
            logger.info("Application corrected ticket name verified channel=%s name=%s", channel.id, desired)
        except Exception:
            logger.exception("Application corrected ticket naming failed channel=%s", channel.id)

    async def reconcile_corrected_application(self, channel):
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != GUILD or channel.category_id != CATEGORY or channel.id == TEST_CHANNEL:
            return
        async with self.locks.setdefault(channel.id, asyncio.Lock()):
            row = get_report(channel.id)
            if not row or not row[0] or final_approval(channel.id, row[2]):
                return
            channel = await self.bot.fetch_channel(channel.id)
            applicant_id, rsn = await self.resolve_applicant(channel, allow_auto_verify=False)
            if applicant_id != row[0] or not rsn or sanitize_rsn(row[1]).casefold() == sanitize_rsn(rsn).casefold():
                return
            if not native_review_ticket(channel) and not await self.application_is_open(channel,applicant_id):
                return
            await self.refresh_report_identity(channel, row, rsn)

    async def reconcile_member_applications(self, applicant_id):
        guild = self.bot.get_guild(GUILD)
        if not guild:
            return
        with closing(db()) as conn:
            rows = conn.execute("SELECT r.channel_id FROM application_kc_reports r LEFT JOIN application_final_approvals a ON a.channel_id=r.channel_id AND a.message_id=r.message_id WHERE r.applicant_id=? AND a.message_id IS NULL", (applicant_id,)).fetchall()
        for (channel_id,) in rows:
            channel = guild.get_channel(channel_id)
            if not channel:
                continue
            try:
                await self.reconcile_corrected_application(channel)
            except Exception:
                logger.exception("Application RSN correction deferred channel=%s", channel_id)

    async def recover_corrected_applications(self, guild):
        # Recover corrections missed during reconnects or restarts, without refreshing unchanged reports.
        with closing(db()) as conn:
            rows = conn.execute("SELECT r.channel_id,r.applicant_id,r.rsn,l.rsn FROM application_kc_reports r LEFT JOIN application_final_approvals a ON a.channel_id=r.channel_id AND a.message_id=r.message_id LEFT JOIN links l ON l.guild_id=? AND l.discord_id=r.applicant_id WHERE a.message_id IS NULL AND r.applicant_id IS NOT NULL", (GUILD,)).fetchall()
        for channel_id, applicant_id, old_rsn, linked_rsn in rows:
            member = guild.get_member(applicant_id)
            if not member or not any(role.id == ROLE_IDS["verified"] for role in member.roles):
                continue
            current = primary_name(linked_rsn or member.nick)
            if not current or current.casefold() == sanitize_rsn(old_rsn).casefold():
                continue
            try:
                await self.reconcile_corrected_application(guild.get_channel(channel_id))
            except Exception:
                logger.exception("Application RSN recovery deferred channel=%s", channel_id)

    async def refresh(self, interaction, *, report_id=None):
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != GUILD or channel.category_id != CATEGORY:
            await notice(interaction, False, "This report is only available inside an application ticket.", ephemeral=True)
            return
        row = get_report(channel.id)
        if not row or not interaction.message or (report_id or interaction.message.id) != row[2]:
            await notice(interaction, False, "This report is no longer active.", ephemeral=True)
            return
        applicant_id, rsn, _ = row
        if not is_staff(interaction.user):
            await notice(interaction, False, "Only staff may refresh this report.", ephemeral=True)
            return
        lock = self.locks.setdefault(channel.id, asyncio.Lock())
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with lock:
            if time.monotonic() - self.cooldowns.get(channel.id, -1000) < 60:
                await notice(interaction, True, "Please wait a minute between refreshes.", ephemeral=True)
                return
            row = get_report(channel.id)
            if not row or row[2] != (report_id or interaction.message.id):
                return await notice(interaction, True, "This report is no longer active.", ephemeral=True)
            if final_approval(channel.id, row[2]):
                return await notice(interaction, True, "This application has already been approved.", ephemeral=True)
            applicant_id, rsn, _ = row
            if channel.id != TEST_CHANNEL:
                fresh = await self.bot.fetch_channel(channel.id)
                current_id, current_rsn = await self.resolve_applicant(fresh, allow_auto_verify=False)
                if current_id != applicant_id or not current_rsn:
                    return await notice(interaction, True, "Applicant RSN could not be verified. Ask the applicant to use /rsn or review the saved link.", ephemeral=True)
                if self.uses_native_ticket_marker(fresh):
                    if not await self.application_is_open(fresh,applicant_id):
                        return await notice(interaction, True, "Native ticket ownership or open state could not be verified.", ephemeral=True)
                elif not native_review_ticket(fresh):
                    opening = await application_ticket_opening(fresh)
                    if opening and not ticket_open_state(opening):
                        return await notice(interaction, True, "This application ticket is closed or its controls are inconsistent.", ephemeral=True)
                    if not opening:
                        # Stats-only fallback for submitted applicants and approved active trials.
                        # A customized or missing MEE6 opening card must not block an otherwise
                        # verified applicant. Never use this fallback for grants or RSN changes.
                        offer=trial_offer(fresh.id,row[2])
                        submission=form_submission(fresh.id,row[2])
                        member=await fresh.guild.fetch_member(applicant_id)
                        report=await fresh.fetch_message(row[2])
                        perms=fresh.permissions_for(member)
                        same_rsn=sanitize_rsn(current_rsn).casefold()==sanitize_rsn(row[1]).casefold()
                        active_trial=(is_trial(member) and offer and offer[0]==applicant_id and offer[4] is not None)
                        pending_applicant=(not is_trial(member) and
                                           (not offer or (offer[0]==applicant_id and offer[4] is None)))
                        allowed=(fresh.category_id==CATEGORY and fresh.guild.id==GUILD
                                 and not fresh.permissions_for(fresh.guild.default_role).view_channel
                                 and perms.view_channel and perms.send_messages
                                 and same_rsn and "member" not in canonical_role_names(member)
                                 and (active_trial or pending_applicant)
                                 and submission and submission[0]==applicant_id
                                 and report.author.id==self.bot.user.id
                                 and report.embeds and report.embeds[0].title in REPORT_TITLES)
                        if not allowed:
                            logger.warning("Application refresh ticket gate channel=%s opening unavailable; applicant fallback not verified",fresh.id)
                            return await notice(interaction, True, "This application ticket is not confirmed open.", ephemeral=True)
                        # Explicit closed controls remain a veto, including customized
                        # ticket bot cards. The applicant must also retain send access above.
                        async for candidate in fresh.history(limit=30,oldest_first=True):
                            if (candidate.created_at-fresh.created_at).total_seconds()>600:
                                break
                            if not candidate.author.bot:
                                continue
                            controls={ticket_control_label(item):item for action in candidate.components for item in action.children}
                            if (("reopen" in controls and not getattr(controls["reopen"],"disabled",False)
                                 and ("close" in controls or "delete" in controls))
                                or ({"close","delete"}<=controls.keys() and getattr(controls["close"],"disabled",True))):
                                return await notice(interaction, True, "This application ticket appears closed.", ephemeral=True)
                        logger.info("Application refresh verified %s fallback channel=%s report=%s",
                                    "active trial" if active_trial else "pending applicant",fresh.id,row[2])
                channel, rsn = fresh, current_rsn
            self.cooldowns[channel.id] = time.monotonic()
            updated, error = await self.refresh_report_identity(channel, row, rsn)
            if not updated:
                return await notice(interaction, True, error, ephemeral=True)
            trial = await self.trial_context(channel, applicant_id)
            if graduation_ready(trial):
                return await notice(interaction, True, "Raid Trial graduation review refreshed.", ephemeral=True)
            reviewer = gear_reviewer(channel.id, row[2])
            view=ApplicationView(self,rsn,verified=bool(reviewer),submitted=bool(form_submission(channel.id,row[2])),separate_prompt=True,trial=trial is not None,private_report_id=row[2])
            view.review_message=await interaction.followup.send(embed=active_trial_card(private_eligibility(updated),trial),view=view,ephemeral=True,wait=True,allowed_mentions=discord.AllowedMentions.none())
            self.remember_staff_review(channel.id, row[2], view)

async def setup(bot):
    initialize()
    cog = ApplicationCog(bot)
    await bot.add_cog(cog)
    bot.add_view(ApplicationPromptView(cog))
    bot.add_view(ApplicationView(cog))
    bot.add_view(ApplicationView(cog, verified=True))
    bot.add_view(ApplicationView(cog, trial=True))
    bot.add_view(ApplicationView(cog, verified=True, trial=True))
    bot.add_view(ApplicationView(cog, submitted=True))
    bot.add_view(ApplicationView(cog, submitted=True, verified=True))
    bot.add_view(ApplicationView(cog, trial=True, graduation=True))
    bot.add_view(NativeTicketDeleteView(cog))
