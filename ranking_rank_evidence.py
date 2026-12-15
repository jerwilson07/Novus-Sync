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
    primary={link["discord_id"]:link["wom_id"] for link in snapshot["links"] if link.get("primary") is True}
    usernames={row["wom_id"]:row["rsn"] for row in snapshot.get("roster",[])}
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
        extra={}
        if did in active:
            accounts=tasks.get_linked_account_tenures(cursor,GUILD_ID,GROUP_ID,did,group["memberships"])
            valid=[]
            for a in accounts:
                if a.get("player_id") not in linked.get(did,set()) or a.get("expected_rank") not in TENURE_NAMES:
                    continue
                start=a.get("effective_joined_at")
                count=completed_months(start,now)
                if count is not None:
                    valid.append((count,start.date()))
            # Existing Sync rank checks accept independently earned tenure on
            # any linked active account. Never sum multiple accounts.
            # Export only the effective calendar date, not a raw join or alt history.
            if valid:
                months,start_date=min(valid,key=lambda x:(-x[0],x[1]))
                extra["effective_tenure_date"]=start_date.isoformat()
        if did in trials and did in primary:
            import sqlite3
            try:
                trial_months,pathway=trial_evidence(cursor,did,primary[did],now)
            except sqlite3.OperationalError:
                trial_months,pathway=None,None
            extra.update(trial_completed_months=trial_months,trial_pathway=pathway)
            try:
                extra.update(trial_window_evidence(cursor,did,primary[did],now))
            except sqlite3.OperationalError:
                # Older databases may not have the lifecycle tables yet.
                pass
        if did in active and primary.get(did) in usernames:
            import sqlite3
            wid=primary[did]
            try:
                tier=ca_evidence(cursor,wid,usernames[wid],now)
            except sqlite3.OperationalError:
                tier=None
            if tier:
                extra.update(ca_tier=tier,prestige_wom_id=wid)
        result.append({"discord_id":did,"current_rank":actual,"completed_months":months,
                       "held_skill_ranks":[rank for rank in SKILL_NAMES if ROLE_IDS[rank] in roles],**extra})
    return result


PATHWAYS={"kc":"kc_requirements","rpp":"raid_prep_program","raidtrial":"raid_trial"}

def trial_evidence(cursor,did,primary_wid,now):
    """Only recorded role-add or staff-confirmed timing; no inferred completion."""
    rows=cursor.execute("""SELECT e.wom_id,e.started_at,e.entry_source,s.started_at,p.pathway
        FROM trial_analytics_episodes e LEFT JOIN trial_kc_start_dates s ON s.episode_id=e.episode_id
        LEFT JOIN trial_kc_pathways p ON p.episode_id=e.episode_id
        WHERE e.guild_id=? AND e.discord_id=? AND e.ended_at IS NULL""",(GUILD_ID,did)).fetchall()
    if len(rows)!=1:
        return None,None
    wid,started,source,override,pathway=rows[0]
    if wid is not None and wid!=primary_wid:
        return None,None
    raw=override or (started if source=="role_event" else None)
    try:
        date=datetime.fromisoformat(raw) if raw else None
        months=completed_months(date,now)
    except (TypeError,ValueError):
        months=None
    return months,PATHWAYS.get(pathway)

TRIAL_WINDOW_FIELDS=frozenset(("trial_episode_id","trial_started_at","trial_deadline"))

def trial_window_evidence(cursor,did,primary_wid,now):
    """Export CP timing only for the exact active, role-observed trial episode.

    A staff-adjusted pathway start may be based on earlier WOM history. It
    controls the existing pathway deadline, but must never backdate trial CP.
    Late-discovered episodes remain unknown until separately proven.
    """
    from trial_policy import trial_deadline
    from trial_lifecycle import stamp
    rows=cursor.execute("""SELECT e.episode_id,e.wom_id,e.started_at,e.entry_source,s.started_at,p.pathway
        FROM trial_analytics_episodes e LEFT JOIN trial_kc_start_dates s ON s.episode_id=e.episode_id
        LEFT JOIN trial_kc_pathways p ON p.episode_id=e.episode_id
        WHERE e.guild_id=? AND e.discord_id=? AND e.ended_at IS NULL""",(GUILD_ID,did)).fetchall()
    if len(rows)!=1:
        return {}
    episode_id,wid,started,source,override,pathway=rows[0]
    if (type(episode_id) is not int or episode_id<=0 or type(primary_wid) is not int
            or primary_wid<=0 or wid!=primary_wid or source!="role_event" or pathway not in PATHWAYS):
        return {}
    try:
        start=datetime.fromisoformat(started)
        pathway_start=datetime.fromisoformat(override or started)
        if (start.tzinfo is None or start.utcoffset() is None
                or pathway_start.tzinfo is None or pathway_start.utcoffset() is None
                or start>now or pathway_start>now):
            return {}
        base=trial_deadline(pathway_start,pathway)
        if base is None:
            return {}
        extensions=cursor.execute("""SELECT deadline FROM trial_deadline_extensions
            WHERE episode_id=? AND base_deadline=?""",(episode_id,stamp(base))).fetchall()
        if len(extensions)>1:
            return {}
        deadline=datetime.fromisoformat(extensions[0][0]) if extensions else base
        if (deadline.tzinfo is None or deadline.utcoffset() is None or deadline<base
                or not start<=now<deadline):
            return {}
        return {"trial_episode_id":episode_id,"trial_started_at":stamp(start),
                "trial_deadline":stamp(deadline)}
    except (TypeError,ValueError,OverflowError,AttributeError):
        return {}


def ca_evidence(cursor,primary_wid,username,now):
    """Reuse the same current-day tracked primary RuneProfile check as Sync."""
    from common import sanitize_rsn
    row=cursor.execute("""SELECT rsn,tier,points,checked_at FROM runeprofile_snapshots
        WHERE wom_id=? AND status='tracked'""",(primary_wid,)).fetchone()
    if not row:
        return None
    name,tier,points,checked=row
    try:
        when=datetime.fromisoformat(checked)
        if (when.tzinfo is None or when>now or when.astimezone(ET).date()!=now.astimezone(ET).date()
                or sanitize_rsn(name).casefold()!=sanitize_rsn(username).casefold()
                or type(points) is not int or points<=0):
            return None
    except (TypeError,ValueError,AttributeError):
        return None
    return tier.casefold() if tier in ("Easy","Medium","Hard","Elite","Master","Grandmaster") else None


PRESTIGE_KC={"cox_cm":"chambers_of_xeric_challenge_mode","tob_hm":"theatre_of_blood_hard_mode",
             "toa_expert":"tombs_of_amascut_expert","tfa":"the_fractured_archive"}

def prestige_kc_evidence(profile,wid,rsn,now):
    """Verified single-account WOM snapshot; unknown metrics remain unknown."""
    from common import sanitize_rsn
    from datetime import timedelta
    if not isinstance(profile,dict) or profile.get("id")!=wid:
        return None
    name=profile.get("username")
    if not isinstance(name,str) or sanitize_rsn(name).casefold()!=sanitize_rsn(rsn).casefold():
        return None
    snapshot=profile.get("latestSnapshot")
    if not isinstance(snapshot,dict):
        return None
    try:
        at=datetime.fromisoformat(snapshot["createdAt"].replace("Z","+00:00"))
        if at.tzinfo is None or not timedelta(0)<=now-at<=timedelta(days=7):
            return None
    except (KeyError,TypeError,ValueError,AttributeError):
        return None
    bosses=(snapshot.get("data") or {}).get("bosses")
    if not isinstance(bosses,dict):
        return None
    result={}
    for key,metric in PRESTIGE_KC.items():
        row=bosses.get(metric)
        count=row.get("kills") if isinstance(row,dict) else None
        result[key]=count if type(count) is int and count>=0 else None
    return result
