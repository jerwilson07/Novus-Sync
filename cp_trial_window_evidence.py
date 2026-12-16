"""Verified role-observed trial window evidence. Read-only; no inferred start dates."""
from datetime import datetime
from novus_roles import GUILD_ID
from trial_policy import PATHWAY_NAMES

PATHWAYS=PATHWAY_NAMES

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

