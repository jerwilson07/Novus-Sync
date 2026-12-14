"""Read-only export of existing Discord ranks and cumulative tenure for CP previews."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from novus_roles import ROLE_IDS, TENURE_NAMES, GUILD_ID
from ranking_registry import GROUP_ID
from cogs.tasks_cog import add_calendar_months

SKILL_NAMES=("challenger","vanguard","paragon","master","grandmaster")
ET=ZoneInfo("America/New_York")

def completed_months(start, now):
    """Match Sync's existing calendar-date eligibility rule (including month-end clamping)."""
    if not isinstance(start,datetime) or start.tzinfo is None or start>now:
        return None
    today=now.astimezone(ET).date()
    guess=max(0,(today.year-start.year)*12+today.month-start.month)
    if add_calendar_months(start,guess).date()>today:
        guess=max(0,guess-1)
    return guess

def build_rank_evidence(snapshot, guild, group, tasks, cursor):
    """Reuse Sync's read-only linked-account tenure helper; do not refresh or mutate history.

    Existing skill roles are held-role evidence only, not proof of current CA/Diary
    requirements. Trial pathway dates are not inferred from WOM tenure.
    """
    if guild.id!=GUILD_ID or snapshot.get("guild_id")!=GUILD_ID or snapshot.get("group_id")!=GROUP_ID:
        raise ValueError("Unexpected rank evidence scope")
    now=datetime.fromtimestamp(snapshot["generated_at"],timezone.utc)
    active=set(snapshot["active_discord_ids"])
    trials=set(snapshot["trial_discord_ids"])
    linked={}
    for link in snapshot["links"]:
        linked.setdefault(link["discord_id"],set()).add(link["wom_id"])
    result=[]
    for did in sorted(active|trials):
        member=guild.get_member(did)
        if member is None or member.bot:
            raise ValueError("Discord member cache changed")
        roles={r.id for r in member.roles}
        if (ROLE_IDS["clan friend"] in roles or
                (ROLE_IDS["member"] in roles)!=(did in active) or
                (ROLE_IDS["trial member"] in roles)!=(did in trials)):
            raise ValueError("Membership changed during export")
        held=[rank for rank in TENURE_NAMES if ROLE_IDS[rank] in roles]
        actual=held[0] if len(held)==1 else None
        months=None
        if did in active:
            accounts=tasks.get_linked_account_tenures(cursor,GUILD_ID,GROUP_ID,did,group["memberships"])
            valid=[completed_months(a.get("effective_joined_at"),now) for a in accounts
                   if a.get("player_id") in linked.get(did,set()) and a.get("expected_rank") in TENURE_NAMES]
            valid=[value for value in valid if value is not None]
            # Existing Sync rank checks accept independently earned tenure on
            # any linked active account. Never sum multiple accounts.
            months=max(valid) if valid else None
        result.append({"discord_id":did,"current_rank":actual,"completed_months":months,
                       "held_skill_ranks":[rank for rank in SKILL_NAMES if ROLE_IDS[rank] in roles]})
    return result
