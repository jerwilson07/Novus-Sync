"""Opt-in final trial graduation guard; read-only evidence, no CP deductions.

Called by the shared membership transition, not merely by a progress card.
The production policy is not active by default. A partial activation fails closed.
"""
import asyncio
import os
import time
from datetime import datetime
from novus_roles import GUILD_ID, ROLE_IDS, STAFF_IDS, TENURE_NAMES
from trial_cp_notice import positive, valid_projection

POLICY_VERSION = "council-draft-2026-12-14"
PATHWAYS = {
    "raidtrial": frozenset(("raidtrial",)),
    "kc": frozenset(("standard", "alternative")),
    "rpp": frozenset(("rpp",)),
}

def gate_requested(environ=None):
    env = os.environ if environ is None else environ
    return (env.get("CP_TRIAL_GRADUATION_ENABLED", "").lower() == "true"
            or bool(env.get("CP_TRIAL_GRADUATION_APPROVED_POLICY")))

def policy_ready(environ=None):
    env = os.environ if environ is None else environ
    return (env.get("CP_TRIAL_GRADUATION_ENABLED") == "true"
            and env.get("CP_TRIAL_GRADUATION_APPROVED_POLICY") == POLICY_VERSION
            and env.get("CP_TRIAL_NOTICE_ENABLED") == "true"
            and env.get("CP_TRIAL_PROJECTION_CLIENT_ENABLED") == "true")

async def require_trial_graduation(bot, guild, actor, member, episode_id, *, environ=None):
    """Return the verified projection or raise before any Discord mutation."""
    if not gate_requested(environ):
        return None
    if not policy_ready(environ):
        raise ValueError("Trial graduation policy is not fully enabled.")
    role_ids = {r.id for r in member.roles}
    if (guild.id != GUILD_ID or member.bot or actor.id == member.id
            or not STAFF_IDS.intersection(r.id for r in actor.roles)
            or not {ROLE_IDS["verified"], ROLE_IDS["trial member"]} <= role_ids
            or ROLE_IDS["member"] in role_ids or ROLE_IDS["clan friend"] in role_ids
            or not positive(episode_id)):
        raise ValueError("Independent staff approval and a verified current trial are required.")
    app = bot.get_cog("ApplicationCog")
    provider = getattr(bot, "trial_cp_notice_provider", None)
    if app is None or not callable(provider):
        raise ValueError("Trial graduation evidence is unavailable. No roles changed.")
    try:
        evidence = await app.graduation_evidence(guild, member, fresh=True)
    except Exception as exc:
        raise ValueError("Could not verify the assigned trial pathway.") from exc
    if not isinstance(evidence, dict) or evidence.get("episode_id") != episode_id:
        raise ValueError("Current trial episode could not be verified.")
    if (evidence.get("graduation") is not True
            or evidence.get("approval_pathway") not in PATHWAYS.get(evidence.get("pathway"), ())):
        raise ValueError("Complete your assigned trial pathway before graduation.")
    deadline = evidence.get("deadline")
    if not isinstance(deadline, datetime) or deadline.tzinfo is None or deadline.utcoffset() is None:
        raise ValueError("Current trial deadline could not be verified.")
    try:
        data = await asyncio.wait_for(provider(member.id, episode_id), timeout=3)
    except Exception as exc:
        raise ValueError("Trial CP verification unavailable. No roles changed.") from exc
    now = int(time.time())
    if not valid_projection(data, discord_id=member.id, episode_id=episode_id, now=now):
        raise ValueError("Trial CP evidence is stale or does not match this episode.")
    if data["deadline"] != int(deadline.timestamp()) or data["deadline"] <= now:
        raise ValueError("Trial deadline changed or expired. Refresh the review.")
    remaining = data["required_trial_points"] - data["trial_points"]
    if remaining > 0:
        raise ValueError(f"Trial graduation requires {remaining:,} more eligible CP.")
    return data

def entry_rank_plan(role_ids):
    """Duellist minimum for new full members; preserve an existing higher rank."""
    ids = set(role_ids)
    higher = {ROLE_IDS[name] for name in TENURE_NAMES[2:]}
    add = () if ids & (higher | {ROLE_IDS["duellist"]}) else (ROLE_IDS["duellist"],)
    remove = (ROLE_IDS["squire"],) if ROLE_IDS["squire"] in ids else ()
    return add, remove
