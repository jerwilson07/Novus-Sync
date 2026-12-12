"""Read-only Ranking System registry export. No Discord mutations."""
from novus_roles import ROLE_IDS, GUILD_ID
from common import find_primary_wom_membership, sanitize_rsn
from cogs.tasks_cog import has_verifiable_wom_roster
import time

GROUP_ID=25802

def build_registry(group, primary_links, alt_links, guild, *, now=None, spelling_resolver=None):
    if guild.id!=GUILD_ID or not guild.chunked or not has_verifiable_wom_roster(group,GROUP_ID):
        raise ValueError("Complete Novus roster and member cache required")
    roster=group["memberships"]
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
        if ROLE_IDS["member"] not in roles or ROLE_IDS["clan friend"] in roles:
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
