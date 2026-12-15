"""Trial-specific ticket identity: readable topics with legacy compatibility."""
import re

LABELS={"application":"Membership Application","support":"Trial Support"}
LEGACY=re.compile(r"novus-(raidtrial-review|trial-support):([1-9][0-9]*):([1-9][0-9]*)")
READABLE=re.compile(r"Novus Trial Ticket \| (Membership Application|Trial Support) \| Owner: <@([1-9][0-9]*)> \| Trial: ([1-9][0-9]*)")


def trial_ticket_identity(topic):
    match=LEGACY.fullmatch(topic or "")
    if match:
        return ("application" if match[1]=="raidtrial-review" else "support",int(match[2]),int(match[3]))
    match=READABLE.fullmatch(topic or "")
    if match:
        kind=next(k for k,v in LABELS.items() if v==match[1])
        return (kind,int(match[2]),int(match[3]))
    return None


def trial_ticket_topic(kind,owner_id,episode_id):
    if kind not in LABELS or type(owner_id) is not int or type(episode_id) is not int or min(owner_id,episode_id)<=0:
        raise ValueError("Invalid trial ticket identity")
    return f"Novus Trial Ticket | {LABELS[kind]} | Owner: <@{owner_id}> | Trial: {episode_id}"
