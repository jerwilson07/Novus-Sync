"""Conservative, ID-based clan departure verification; no name-only role changes."""
import datetime as dt
import json
from common import sanitize_rsn
from novus_roles import ROLE_IDS, CP_TENURE_IDS, STAFF_IDS
from tenure_history import parse_timestamp

UTC = dt.timezone.utc
GRACE = dt.timedelta(hours=5, minutes=30)
MAX_CHECK_GAP = dt.timedelta(minutes=45)
MIN_CHECKS = 20
UNCERTAINTY_WINDOW = dt.timedelta(hours=4)
MIN_CONFIRMED_CHECKS = 2
CLAN_ROLE_IDS = CP_TENURE_IDS | frozenset(ROLE_IDS[name] for name in (
    "member", "trial member", "challenger", "vanguard", "paragon",
    "master", "grandmaster", "raid elder", "infernal",
))
PROTECTED_STAFF_IDS = STAFF_IDS | {ROLE_IDS["event coordinator"]}

def has_departure_roles(role_ids):
    """Scan all managed clan roles, including Member without a tenure role."""
    return bool(CLAN_ROLE_IDS.intersection(role_ids))

def key(name):
    return sanitize_rsn(name).casefold() if isinstance(name, str) else ""

def initialize(cursor):
    cursor.execute("""CREATE TABLE IF NOT EXISTS clan_departure_candidates (
        guild_id INTEGER NOT NULL, discord_id INTEGER NOT NULL,
        signature TEXT NOT NULL, first_seen TEXT NOT NULL,
        last_seen TEXT NOT NULL, checks INTEGER NOT NULL,
        PRIMARY KEY(guild_id,discord_id))""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS clan_departure_review (
        guild_id INTEGER NOT NULL, discord_id INTEGER NOT NULL,
        signature TEXT NOT NULL, PRIMARY KEY(guild_id,discord_id))""")

def initialize_absence(cursor):
    cursor.execute("""CREATE TABLE IF NOT EXISTS clan_departure_absence (
        guild_id INTEGER NOT NULL, discord_id INTEGER NOT NULL,
        signature TEXT NOT NULL, first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
        checks INTEGER NOT NULL, alerted INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(guild_id,discord_id))""")

def clear_confirmation(cursor, guild_id, discord_id=None):
    initialize(cursor)
    if discord_id is None:
        cursor.execute("DELETE FROM clan_departure_candidates WHERE guild_id=?", (guild_id,))
    else:
        cursor.execute("DELETE FROM clan_departure_candidates WHERE guild_id=? AND discord_id=?", (guild_id,discord_id))

def observe_absence(cursor, guild_id, discord_id, accounts, now):
    """Track complete-roster absences separately from identity verification."""
    initialize_absence(cursor)
    sig = json.dumps(sorted((key(name), str(pid)) for name,pid in accounts))
    row = cursor.execute("""SELECT signature,first_seen,last_seen,checks,alerted
        FROM clan_departure_absence WHERE guild_id=? AND discord_id=?""",
        (guild_id,discord_id)).fetchone()
    first = last = None
    checks = alerted = 0
    if row and row[0] == sig:
        first,last,checks,alerted = parse_timestamp(row[1]),parse_timestamp(row[2]),row[3],row[4]
    if not first or not last or now < last:
        first,last,checks,alerted = now,now,1,0
    elif now-last > MAX_CHECK_GAP:
        last,checks = now,1
    elif now-last >= dt.timedelta(minutes=10):
        last,checks = now,checks+1
    cursor.execute("""INSERT INTO clan_departure_absence VALUES(?,?,?,?,?,?,?)
        ON CONFLICT(guild_id,discord_id) DO UPDATE SET signature=excluded.signature,
        first_seen=excluded.first_seen,last_seen=excluded.last_seen,
        checks=excluded.checks,alerted=excluded.alerted""",
        (guild_id,discord_id,sig,first.isoformat(),last.isoformat(),checks,alerted))
    return now-first >= GRACE and checks >= MIN_CHECKS, now-first >= UNCERTAINTY_WINDOW and not alerted

def mark_uncertainty_alerted(cursor, guild_id, discord_id):
    initialize_absence(cursor)
    cursor.execute("UPDATE clan_departure_absence SET alerted=1 WHERE guild_id=? AND discord_id=?",
                   (guild_id,discord_id))

def clear(cursor, guild_id, discord_id=None):
    initialize(cursor)
    initialize_absence(cursor)
    for table in ("clan_departure_candidates", "clan_departure_review", "clan_departure_absence"):
        if discord_id is None:
            cursor.execute(f"DELETE FROM {table} WHERE guild_id=?", (guild_id,))
        else:
            cursor.execute(f"DELETE FROM {table} WHERE guild_id=? AND discord_id=?", (guild_id, discord_id))

def roster_index(group, group_id):
    """Fail closed on malformed, partial, empty or inconsistent responses."""
    if not isinstance(group, dict) or group.get("id") != group_id:
        return None
    members = group.get("memberships")
    if not isinstance(members, list) or not members:
        return None
    if isinstance(group.get("memberCount"), int) and group["memberCount"] != len(members):
        return None
    index = {}
    for row in members:
        if not isinstance(row, dict):
            return None
        player = row.get("player")
        if not isinstance(player, dict) or type(player.get("id")) is not int or not key(player.get("username")):
            return None
        if player["id"] in index:
            return None
        index[player["id"]] = row
    return index

def missing_accounts(accounts, roster):
    """Return all verified linked IDs only if none is currently active.

    A missing saved ID or a matching name on another ID is ambiguous.
    """
    if not accounts or any(type(pid) is not int or not key(name) for name,pid in accounts):
        return None
    ids = {pid for _,pid in accounts}
    if ids.intersection(roster):
        return None
    names = {key(name) for name,_ in accounts}
    if any(key(row["player"].get("username")) in names for row in roster.values()):
        return None
    return ids

def departure_events(cursor, guild_id, group_id, ids, now):
    """Require the latest documented membership event for each ID to be left."""
    result = {}
    for pid in ids:
        rows = cursor.execute("""SELECT event_type,event_at FROM tenure_activity
            WHERE guild_id=? AND group_id=? AND player_id=?
            AND event_type IN ('left','joined','changed_role')
            ORDER BY event_at DESC""", (guild_id,group_id,pid)).fetchall()
        events = [(kind, parse_timestamp(stamp)) for kind,stamp in rows]
        events = [(kind,stamp) for kind,stamp in events if stamp and stamp <= now]
        if not events:
            return None
        latest = max(stamp for _,stamp in events)
        if {kind for kind,stamp in events if stamp == latest} != {"left"}:
            return None
        result[pid] = latest
    return result

def signature_for(events):
    return json.dumps([(pid, stamp.isoformat()) for pid,stamp in sorted(events.items())])

def observe(cursor, guild_id, discord_id, signature, now, *, absence_ready=False):
    """Require sustained, regularly repeated absence, not a timer alone."""
    initialize(cursor)
    row = cursor.execute("""SELECT signature,first_seen,last_seen,checks
        FROM clan_departure_candidates WHERE guild_id=? AND discord_id=?""",
        (guild_id,discord_id)).fetchone()
    first = last = None
    checks = 0
    if row and row[0] == signature:
        first,last,checks = parse_timestamp(row[1]),parse_timestamp(row[2]),row[3]
    if not first or not last or now < last or now-last > MAX_CHECK_GAP:
        first, checks = now, 1
    elif now-last >= dt.timedelta(minutes=10):
        checks += 1
    else:
        return False
    cursor.execute("""INSERT INTO clan_departure_candidates VALUES(?,?,?,?,?,?)
        ON CONFLICT(guild_id,discord_id) DO UPDATE SET
        signature=excluded.signature,first_seen=excluded.first_seen,
        last_seen=excluded.last_seen,checks=excluded.checks""",
        (guild_id,discord_id,signature,first.isoformat(),now.isoformat(),checks))
    return (now-first >= GRACE and checks >= MIN_CHECKS) or (absence_ready and checks >= MIN_CONFIRMED_CHECKS)

def possible_rename(changes, pid, names, roster, now=None):
    """Protect fresh pending requests and any rename pointing to the live roster.

    A dated pending request older than 24h cannot indefinitely veto a separately
    documented departure if its destination is also absent. Missing dates fail closed.
    """
    now = now or dt.datetime.now(UTC)
    if not isinstance(changes, list) or len(changes) >= 50:
        return True
    current_names = {key(row["player"].get("username")) for row in roster.values()}
    for change in changes:
        if not isinstance(change,dict):
            return True
        old,new = key(change.get("oldName")),key(change.get("newName"))
        if change.get("playerId") != pid and old not in names and new not in names:
            continue
        status = change.get("status")
        if status == "pending":
            if not new or new in current_names:
                return True
            requested = parse_timestamp(change.get("createdAt"))
            if not requested or now - requested < dt.timedelta(hours=24):
                return True
            # Stale pending requests to absent names are not proof of presence.
            # The caller still requires leave events, repeated stable-ID checks,
            # and a fresh player-group check before changing any roles.
        elif status == "approved" and new in current_names:
            return True
    return False

def paired_rename_possible(cursor,guild_id,group_id,departures,roster,linked_ids):
    """Hold unresolved leave/join pairs that could be the same in-game account.

    A new WOM ID with the same original in-game join date is strong ambiguity.
    If either date is unknown, a near-simultaneous unlinked join also warrants
    review rather than removal. Never transfer account ownership on this basis.
    """
    for pid,left in departures.items():
        old_dates = {parse_timestamp(row[0]) for row in cursor.execute(
            """SELECT joined_at FROM tenure_observed
               WHERE guild_id=? AND group_id=? AND player_id=?""",
            (guild_id,group_id,pid)).fetchall()}
        old_dates.discard(None)
        nearby = cursor.execute("""SELECT player_id,event_at FROM tenure_activity
            WHERE guild_id=? AND group_id=? AND event_type='joined'""",
            (guild_id,group_id)).fetchall()
        for new_id,stamp in nearby:
            when = parse_timestamp(stamp)
            if (new_id in departures or new_id not in roster or new_id in linked_ids
                or when is None or abs(when-left) > dt.timedelta(hours=2)):
                continue
            row = roster[new_id]
            joined = parse_timestamp(row.get("clientSyncJoinedAt") or row["player"].get("clientSyncJoinedAt"))
            if not joined or not old_dates or any(d.date() == joined.date() for d in old_dates):
                return True
    return False
