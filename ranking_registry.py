"""Read-only Ranking System registry export. No Discord mutations."""
from novus_roles import ROLE_IDS, GUILD_ID
from common import find_primary_wom_membership, sanitize_rsn
from cogs.tasks_cog import has_verifiable_wom_roster
import time
import re

GROUP_ID=25802

def positive(value):
    return type(value) is int and 0 < value <= 2**63 - 1

def rsn_key(name):
    if not isinstance(name,str):
        raise ValueError("Invalid WOM account name")
    normalized=sanitize_rsn(name).casefold()
    if not re.fullmatch(r"[a-z0-9 ]{1,12}",normalized):
        raise ValueError("Invalid WOM account name")
    return normalized

def complete_roster(group,guild):
    if (guild.id!=GUILD_ID or not guild.chunked or not has_verifiable_wom_roster(group,GROUP_ID)
            or type(group.get("memberCount")) is not int or group["memberCount"]!=len(group["memberships"])):
        raise ValueError("Complete Novus roster and member cache required")
    names=set()
    for entry in group["memberships"]:
        player=entry["player"]
        name=rsn_key(player["username"])
        if not positive(player["id"]) or name in names:
            raise ValueError("Ambiguous WOM roster identity")
        names.add(name)
    return group["memberships"]

def build_registry(group, primary_links, alt_links, guild, *, now=None, spelling_resolver=None):
    roster=complete_roster(group,guild)
    accounts={}
    names=set()
    owners=set()
    def add(did, player):
        wid=player["id"]
        username=player["username"]
        key=sanitize_rsn(username).casefold()
        name=spelling_resolver(did,player) if spelling_resolver else username
        if not isinstance(name,str) or sanitize_rsn(name).casefold()!=key:
            raise ValueError("Resolved spelling must match current WOM identity")
        if wid in accounts or key in names:
            raise ValueError("Duplicate linked identity")
        names.add(key)
        accounts[wid]={"rsn":name,"wom_username":username,"wom_id":wid,"discord_id":did,"active":True,"fingerprint":None}
    for did,rsn,wid in primary_links:
        member=guild.get_member(did)
        if member is None or getattr(member,"bot",False):
            continue
        roles={r.id for r in member.roles}
        if not {ROLE_IDS["member"],ROLE_IDS["verified"]}<=roles or roles & {ROLE_IDS["clan friend"], ROLE_IDS["trial member"]}:
            continue
        if type(wid) is not int or wid<=0:
            continue
        match=find_primary_wom_membership(rsn,wid,roster)
        if match is None:
            continue
        if did in owners:
            raise ValueError("Duplicate primary")
        owners.add(did)
        add(did,match["player"])
    for did,rsn,wid in alt_links:
        if did not in owners or type(wid) is not int or wid<=0:
            continue
        match=find_primary_wom_membership(rsn,wid,roster)
        if match is not None:
            add(did,match["player"])
    return {"generated_at":int(time.time()) if now is None else now,"complete":True,
            "accounts":sorted(accounts.values(),key=lambda a:a["wom_id"])}

def build_contributions_snapshot(group, primary_links, alt_links, guild, *, now=None, external_trial_profiles=()):
    """Full roster + verified member/trial links; never grant membership roles.

    Schema 2 separates trial CP eligibility from full-member rank eligibility.
    The original member-only ranking registry remains unchanged.

    The current WOM roster and a complete Discord member cache are required.
    Existing /rsn verification precedes both Trial Member and Member roles.
    Consume the existing primary and alt links; do not initiate a second verification.
    Verified-only users are not CP-eligible until they enter a membership pathway.
    Only stable WOM IDs identify links; stale or missing IDs cannot be repaired here.
    An unlinked or ambiguous roster account remains unresolved, never a guest.
    """
    players = {entry["player"]["id"]: entry["player"] for entry in complete_roster(group,guild)}
    roster = [{"wom_id": wid, "rsn": player["username"]} for wid, player in sorted(players.items())]
    current, primaries, active, trials, ineligible = {}, {}, set(), set(), set()
    primary_links,alt_links=list(primary_links),list(alt_links)
    for primary, rows in ((True, primary_links), (False, alt_links)):
        for did, _rsn, wid in rows:
            if not positive(wid) or wid not in players:
                continue
            if not positive(did) or wid in current:
                raise ValueError("Ambiguous linked identity")
            current[wid] = (did, primary)
            if primary:
                if did in primaries:
                    raise ValueError("Duplicate primary")
                primaries[did] = wid
    def state(did):
        member = guild.get_member(did)
        if member is None or getattr(member, "bot", False):
            return "ineligible"
        roles = {r.id for r in member.roles}
        full = ROLE_IDS["member"] in roles
        trial = ROLE_IDS["trial member"] in roles
        friend=ROLE_IDS["clan friend"] in roles
        if (full and trial) or (friend and (full or trial)):
            return "unresolved"
        if not (full or trial):
            return "ineligible"
        if ROLE_IDS["verified"] not in roles:
            return "unresolved"
        return "member" if full else "trial"

    for did in primaries:
        status = state(did)
        if status == "member":
            active.add(did)
        elif status == "trial":
            trials.add(did)

    # Verified trials may not have entered the in-game clan yet. Keep their
    # independently confirmed primary profiles separate from the actual WOM roster.
    external=[]
    names={sanitize_rsn(p["username"]).casefold() for p in players.values()}
    saved_owners={}
    for did,_rsn,wid in [*primary_links,*alt_links]:
        if positive(wid):
            saved_owners.setdefault(wid,[]).append(did)
    for profile in external_trial_profiles:
        did,wid,rsn=(profile[k] for k in ("discord_id","wom_id","rsn"))
        member=guild.get_member(did)
        if (not positive(did) or not positive(wid) or state(did)!="trial"
                or ROLE_IDS["verified"] not in {r.id for r in member.roles}
                or did in primaries or wid in players or wid in current
                or saved_owners.get(wid)!=[did]
                or sum(1 for owner,_,id_ in primary_links if owner==did and id_==wid)!=1
                or sum(1 for owner,_,_ in primary_links if owner==did)!=1):
            raise ValueError("Ambiguous external trial primary")
        key=rsn_key(rsn)
        stored=next(name for owner,name,id_ in primary_links if owner==did and id_==wid)
        if rsn_key(stored)!=key or key in names:
            raise ValueError("Ambiguous external trial name")
        names.add(key)
        current[wid]=(did,True)
        primaries[did]=wid
        trials.add(did)
        external.append({"wom_id":wid,"rsn":rsn})
    links = []
    for wid, (did, primary) in sorted(current.items()):
        if did in active or did in trials:
            links.append({"wom_id": wid, "discord_id": did, "primary": primary})
        elif state(did) == "ineligible":
            ineligible.add(wid)
        # A Member or Trial Member without a verified current primary is
        # unresolved. Never infer guest status from missing evidence.
    return {"schema_version": 2, "guild_id": GUILD_ID, "group_id": GROUP_ID,
            "generated_at": int(time.time()) if now is None else now, "complete": True,
            "roster": roster, "external_trial_accounts": sorted(external,key=lambda r:r["wom_id"]),
            "links": links, "active_discord_ids": sorted(active),
            "trial_discord_ids": sorted(trials),
            "ineligible_wom_ids": sorted(ineligible)}
