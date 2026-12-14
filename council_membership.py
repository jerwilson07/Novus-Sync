"""Publish only aggregate membership counts to the approved Council endpoint."""
import hashlib
import hmac
import json
import logging
import os
import re
import time

from novus_roles import GUILD_ID, ROLE_IDS
from common import has_non_clan_role
from departure_guard import roster_index

log=logging.getLogger("novus.council")
ENDPOINT="https://novus-council.up.railway.app/membership-ingest"
GROUP_ID=25802

def aggregate(guild, group, links):
    """Return counts only from a complete current Discord and WOM snapshot."""
    if guild.id!=GUILD_ID or not guild.chunked:
        return None
    roster=roster_index(group,GROUP_ID)
    if roster is None:
        return None
    counts=dict(discord_members=0,discord_trials=0,verified_only=0,clan_friends=0,
                linked_active_members=0,wom_accounts=len(group["memberships"]),discord_humans=0)
    # Duplicate stable IDs are ambiguous; do not count either linked owner as verified.
    seen=set()
    duplicates=set()
    by_member={}
    for did,rsn,wid in links:
        if type(wid) is not int:
            continue
        if wid in seen:
            duplicates.add(wid)
        seen.add(wid)
        by_member[did]=wid
    active_ids={m["player"]["id"] for m in group["memberships"]
                if m.get("role","").strip().casefold() not in ("trial","trial member")}
    for member in guild.members:
        if member.bot:
            continue
        counts["discord_humans"]+=1
        roles={r.id for r in member.roles}
        if ROLE_IDS["clan friend"] in roles:
            counts["clan_friends"]+=1
        elif ROLE_IDS["trial member"] in roles:
            counts["discord_trials"]+=1
        elif ROLE_IDS["member"] in roles and not has_non_clan_role(member):
            counts["discord_members"]+=1
            wid=by_member.get(member.id)
            if wid in active_ids and wid not in duplicates:
                counts["linked_active_members"]+=1
        elif ROLE_IDS["verified"] in roles:
            counts["verified_only"]+=1
    return counts

def key_from_env():
    raw=os.getenv("NOVUS_MEMBERSHIP_KEY","")
    if not raw:
        return None
    if not re.fullmatch(r"[a-fA-F0-9]{64}",raw):
        log.warning("Council membership publisher disabled: invalid key format")
        return None
    return bytes.fromhex(raw)

async def publish(session,key,counts):
    body=json.dumps({"timestamp":int(time.time()),"counts":counts},separators=(",",":"),sort_keys=True).encode()
    sig=hmac.new(key,b"novus-membership-v1\n"+body,hashlib.sha256).hexdigest()
    # Fixed HTTPS destination; do not follow redirects or send raw roster/link records.
    async with session.post(ENDPOINT,data=body,headers={"Content-Type":"application/json",
                          "X-Novus-Signature":sig},timeout=10,allow_redirects=False) as response:
        if response.status!=200:
            log.warning("Council membership snapshot rejected status=%s",response.status)
            return False
    log.info("Council aggregate membership snapshot delivered")
    return True
