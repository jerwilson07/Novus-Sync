"""Optional, read-only trial CP notice projection. No approval or role mutations.

A trusted async provider must be explicitly installed by the cross-bot adapter.
Missing/stale/wrong-episode data stays unknown. Disabled by default.
"""
import asyncio
import os
import time
from novus_roles import GUILD_ID, ROLE_IDS
from novus_brand_palette import CHAMPAGNE
from novus_artwork import ARTWORK_URLS

READY_TITLE="Trial Member Ready for Staff Review"
PENDING_TITLE="Trial Member | Pathway Requirements Met"
REVIEW_TITLES=frozenset((READY_TITLE,PENDING_TITLE))
PENDING_STATES=frozenset(("remaining","unverified"))

def completion_status(state):
    if state=="remaining":
        return "Pathway requirements met • CP requirement pending"
    if state=="unverified":
        return "Pathway requirements met • CP verification pending"
    return "Pathway requirements met • Staff approval pending"

def set_completion_state(embed,state,*,prefix=None):
    embed.title=(f"{prefix} | " if prefix else "Trial Member | ")+"Pathway Requirements Met" if state in PENDING_STATES else (f"{prefix} | Ready for Staff Review" if prefix else READY_TITLE)
    embed.color=CHAMPAGNE
    embed.set_thumbnail(url=ARTWORK_URLS["icon"])
    return embed

def graduation_credit_text():
    return "All approved Clan Points and accumulated tenure carry forward. Graduation does not consume CP."

def set_notice_status(embed,state,*,prefix=None):
    set_completion_state(embed,state,prefix=prefix)
    value=completion_status(state)
    for i,field in enumerate(embed.fields):
        if field.name=="Application Status":
            embed.set_field_at(i,name=field.name,value=value,inline=False)
            break
    else:
        embed.add_field(name="Application Status",value=value,inline=False)
    return embed

FIELDS=frozenset(("guild_id","discord_id","episode_id","observed_at",
    "membership_observed_at","deadline","trial_points","lifetime_points","required_trial_points"))

def positive(value):
    return type(value) is int and 0<value<=2**63-1

def notice_enabled():
    return os.getenv("CP_TRIAL_NOTICE_ENABLED","").lower()=="true"

def valid_projection(data, *, discord_id, episode_id, now, review_deadline=None):
    if not isinstance(data,dict) or set(data)!=FIELDS:
        return False
    if not all(positive(data[k]) for k in ("guild_id","discord_id","episode_id",
            "observed_at","membership_observed_at","deadline","required_trial_points")):
        return False
    if (data["guild_id"]!=GUILD_ID or data["discord_id"]!=discord_id
            or data["episode_id"]!=episode_id or data["required_trial_points"]!=300
            or not 0<=now-data["observed_at"]<=120
            or not 0<=now-data["membership_observed_at"]<=120
            or data["membership_observed_at"]>data["observed_at"]
            or (data["deadline"]<=now if review_deadline is None else
                not positive(review_deadline) or data["deadline"]!=review_deadline or review_deadline>now)):
        return False
    trial,lifetime=data["trial_points"],data["lifetime_points"]
    return (type(trial) is int and type(lifetime) is int
            and 0<=trial<=lifetime<=2**63-1)

def progress_text(data,*,include_lifetime=True):
    if data is None:
        lifetime="\nLifetime CP: **Awaiting verification**" if include_lifetime else ""
        return "Trial-earned CP: **Awaiting verification**"+lifetime+"\n-# CP requirement not yet confirmed."
    points,required=data["trial_points"],data["required_trial_points"]
    lifetime=data["lifetime_points"]
    filled=min(10,points*10//required)
    bar="🟩"*filled+"⬛"*(10-filled)
    status="CP requirement met" if points>=required else f"{required-points:,} CP remaining"
    balance=f"\nLifetime CP: **{lifetime:,}**" if include_lifetime else ""
    return (f"{bar} **{points:,}/{required:,} CP**"+balance+
            f"\n-# {status} • Retroactive credit does not count toward graduation.")

def notice_content_key(embed):
    """Ignore server-populated CDN/proxy attributes when comparing owned cards."""
    return (embed.title,embed.description,embed.color.value if embed.color else None,
            tuple((f.name,f.value,f.inline) for f in embed.fields),
            embed.footer.text,embed.thumbnail.url)

async def add_trial_cp_notice(embed,bot,guild,member,episode_id,*,include_lifetime=True,review_deadline=None):
    """Append one field only when the draft notice feature is enabled.

    Preserve the existing message identity and review workflow. No new posts,
    pings, commands or network calls without an installed trusted provider.
    """
    if not notice_enabled():
        return None
    data=None
    roles={r.id for r in getattr(member,"roles",())}
    provider=getattr(bot,"trial_cp_notice_provider",None)
    if (guild.id==GUILD_ID and not getattr(member,"bot",True)
            and {ROLE_IDS["trial member"],ROLE_IDS["verified"]}<=roles
            and ROLE_IDS["member"] not in roles and ROLE_IDS["clan friend"] not in roles
            and positive(episode_id) and callable(provider)):
        try:
            options={} if review_deadline is None else {"review_deadline":review_deadline}
            candidate=await asyncio.wait_for(provider(member.id,episode_id,**options),timeout=3)
            if valid_projection(candidate,discord_id=member.id,episode_id=episode_id,now=int(time.time()),review_deadline=review_deadline):
                data=candidate
        except Exception:
            pass
    value=progress_text(data,include_lifetime=include_lifetime)
    for i,field in enumerate(embed.fields):
        if field.name=="Clan Points":
            embed.set_field_at(i,name="Clan Points",value=value,inline=False)
            break
    else:
        embed.add_field(name="Clan Points",value=value,inline=False)
    return "unverified" if data is None else "met" if data["trial_points"]>=data["required_trial_points"] else "remaining"


def deadline_review_status(state,pathway_completed):
    """Expired review guidance is not a promotion or extension authorization."""
    if state=="remaining" and pathway_completed is True:
        return "CP requirement pending. Retain trial status and review a staff-approved extension if pathway completion is confirmed."
    if state=="unverified":
        return "CP verification pending. Retain trial status while staff review the evidence."
    if state=="met":
        return "CP requirement met in the expired window. Staff must review the pathway and effective deadline before graduation."
    return "Awaiting staff review. Full membership must be approved in the application ticket."
