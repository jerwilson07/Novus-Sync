"""Read-only, ranking-independent membership snapshot for the Novus Dink feed."""
import time
from novus_roles import GUILD_ID, ROLE_IDS
from common import sanitize_rsn
from cogs.tasks_cog import has_verifiable_wom_roster

GROUP_ID = 25802

def build_feed_snapshot(group, primary_links, alt_links, guild, *, now=None):
    if (guild.id != GUILD_ID or not guild.chunked
            or not has_verifiable_wom_roster(group, GROUP_ID)):
        raise ValueError("Complete Novus membership evidence required")
    players = {m["player"]["id"]: m["player"]["username"] for m in group["memberships"]}
    links, primaries = {}, {}
    for primary, rows in ((True, primary_links), (False, alt_links)):
        for owner, _old_name, wid in rows:
            if type(wid) is not int or wid not in players:
                continue
            if type(owner) is not int or owner <= 0 or wid in links:
                raise ValueError("Ambiguous account link")
            links[wid] = owner
            if primary:
                if owner in primaries:
                    raise ValueError("Ambiguous primary")
                primaries[owner] = wid
    active = set()
    for owner in primaries:
        member = guild.get_member(owner)
        if member is None or getattr(member, "bot", False):
            continue
        roles = {r.id for r in member.roles}
        if ROLE_IDS["clan friend"] in roles:
            continue
        if roles & {ROLE_IDS["member"], ROLE_IDS["trial member"]}:
            active.add(owner)
    accounts = []
    names = set()
    for wid, owner in sorted(links.items()):
        if owner not in active:
            continue
        name = sanitize_rsn(players[wid]).casefold()
        if not name or name in names:
            raise ValueError("Ambiguous current RSN")
        names.add(name)
        # Only eligible account names and stable IDs, no Discord profile data.
        accounts.append({"rsn": name, "wom_id": wid})
    return {"schema_version": 1, "guild_id": GUILD_ID, "group_id": GROUP_ID,
            "generated_at": int(time.time()) if now is None else now,
            "complete": True, "accounts": accounts}

def authorize_enrollment(group, primary_links, alt_links, guild, *, actor_id, wom_id,
                         observed_at, key, rotate=False, now=None):
    """Called only with a server-authenticated Discord actor and a freshly fetched WOM roster."""
    from dink_enrollment_protocol import mint
    now = int(time.time()) if now is None else now
    if type(observed_at) is not int or not 0 <= now - observed_at <= 60:
        raise ValueError("Fresh roster evidence required")
    primary_links, alt_links = list(primary_links), list(alt_links)
    snapshot = build_feed_snapshot(group, primary_links, alt_links, guild, now=now)
    if wom_id not in {row["wom_id"] for row in snapshot["accounts"]}:
        raise ValueError("Account not eligible")
    owners = [owner for owner, _, wid in primary_links + alt_links if wid == wom_id]
    if owners != [actor_id]:
        raise ValueError("Account not linked to authenticated member")
    return mint(key, actor_id=actor_id, wom_id=wom_id, rotate=rotate, now=now)
