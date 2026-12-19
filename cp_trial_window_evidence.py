"""Verified role-observed trial window evidence. Read-only; no inferred start dates."""
from datetime import datetime
from novus_roles import GUILD_ID
from trial_policy import PATHWAY_NAMES

PATHWAYS=PATHWAY_NAMES

TRIAL_WINDOW_FIELDS=frozenset(("trial_episode_id","trial_started_at","trial_deadline"))

TRIAL_REVIEW_FIELDS=frozenset(("trial_review_episode_id","trial_review_started_at","trial_review_deadline"))
RANK_TRIAL_WINDOW_FIELDS=TRIAL_WINDOW_FIELDS | TRIAL_REVIEW_FIELDS

def inspect_trial_window(cursor,did,primary_wid,now,*,include_deadline_review=False):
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
        return {}, "trial_episode_missing" if not rows else "trial_episode_ambiguous"
    episode_id,wid,started,source,override,pathway=rows[0]
    if type(episode_id) is not int or episode_id<=0:
        return {}, "trial_episode_invalid"
    if type(primary_wid) is not int or primary_wid<=0 or wid!=primary_wid:
        return {}, "trial_primary_mismatch"
    if source!="role_event":
        return {}, "trial_start_unverified"
    if pathway not in PATHWAYS:
        return {}, "trial_pathway_unverified"
    try:
        start=datetime.fromisoformat(started)
        pathway_start=datetime.fromisoformat(override or started)
        if (start.tzinfo is None or start.utcoffset() is None
                or pathway_start.tzinfo is None or pathway_start.utcoffset() is None
                or start>now or pathway_start>now):
            return {}, "trial_timestamp_invalid"
        base=trial_deadline(pathway_start,pathway)
        if base is None:
            return {}, "trial_deadline_unverified"
        extensions=cursor.execute("""SELECT deadline FROM trial_deadline_extensions
            WHERE episode_id=? AND base_deadline=?""",(episode_id,stamp(base))).fetchall()
        if len(extensions)>1:
            return {}, "trial_extension_ambiguous"
        deadline=datetime.fromisoformat(extensions[0][0]) if extensions else base
        if deadline.tzinfo is None or deadline.utcoffset() is None or deadline<base:
            return {}, "trial_deadline_unverified"
        if not start<=now<deadline:
            if include_deadline_review and start<deadline<=now:
                # Distinct fields: expired windows never constitute current CP eligibility.
                return {"trial_review_episode_id":episode_id,"trial_review_started_at":stamp(start),
                        "trial_review_deadline":stamp(deadline)}, None
            return {}, "trial_window_expired" if now>=deadline else "trial_timestamp_invalid"
        return {"trial_episode_id":episode_id,"trial_started_at":stamp(start),
                "trial_deadline":stamp(deadline)}, None
    except (TypeError,ValueError,OverflowError,AttributeError):
        return {}, "trial_timestamp_invalid"


def trial_window_evidence(cursor,did,primary_wid,now):
    """Keep the existing evidence-only interface; reason codes are diagnostic."""
    return inspect_trial_window(cursor,did,primary_wid,now)[0]


def rank_trial_window_evidence(cursor,did,primary_wid,now):
    """Rank evidence includes a separately named expired window for staff review only."""
    return inspect_trial_window(cursor,did,primary_wid,now,include_deadline_review=True)[0]
