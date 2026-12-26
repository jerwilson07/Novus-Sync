"""Read-only retrospective tenure reconciliation; no Discord or CP writes.

Use an authoritative, complete roster snapshot and a SQLite backup. The caller
must independently verify the founder's stable WOM player ID and any rename
or departure history before applying a report.
"""
from tenure_history import (cumulative_effective_join, iso, parse_timestamp, UTC,
                            TENURE_RESTORE_EFFECTIVE, current_grace_decision, record_tenure_grace, get_tenure_reset, tenure_grace_review_required)
from datetime import datetime
from tenure_history import tenure_grace_decision, EASTERN


def audit_tenure(cursor, guild_id, group_id, memberships, *, founder_id,
                 confirmed_rejoins=None, confirmed_renames=None, now=None):
    """Return one entry per current player, including uncertain histories.

    Confirmation maps are keyed by stable WOM player ID and exact in-game
    clientSyncJoinedAt timestamp. A match by name alone is not confirmation.
    Confirmed renames retain continuity; CP is deliberately separate.
    """
    if type(founder_id) is not int or founder_id <= 0:
        raise ValueError("A verified founder WOM ID is required")
    if not isinstance(memberships, list) or not memberships:
        raise ValueError("A complete nonempty roster snapshot is required")
    now = now or datetime.now(UTC)
    confirmed_rejoins = confirmed_rejoins or {}
    confirmed_renames = confirmed_renames or {}
    entries = {}
    for entry in memberships:
        if not isinstance(entry, dict) or not isinstance(entry.get("player"), dict):
            raise ValueError("Invalid roster entry")
        player = entry["player"]
        player_id = player.get("id")
        if type(player_id) is not int or player_id <= 0 or player_id in entries:
            raise ValueError("Invalid or duplicate WOM player identity")
        joined = parse_timestamp(entry.get("clientSyncJoinedAt") or player.get("clientSyncJoinedAt"))
        entries[player_id] = joined
    if founder_id not in entries:
        raise ValueError("Founder missing from roster; refusing reconciliation")

    report = []
    for player_id, joined in entries.items():
        row = {"player_id": player_id, "latest_join": iso(joined) if joined else None,
               "effective_join": None, "proposed_join": None, "status": None}
        if joined is None or joined > now:
            row["status"] = "missing_or_invalid_join"
        else:
            effective, _ = cumulative_effective_join(cursor, guild_id, group_id, player_id, joined)
            row["effective_join"] = iso(effective) if effective else None
            if player_id == founder_id:
                row["status"] = "founder_exempt"
            elif parse_timestamp(confirmed_renames.get(player_id)) == joined:
                row["status"] = "confirmed_rename_preserve"
            elif parse_timestamp(confirmed_rejoins.get(player_id)) == joined:
                row["proposed_join"] = iso(joined)
                row["status"] = "verified_rejoin" if effective != joined else "already_correct"
            elif tenure_grace_review_required(cursor, guild_id, group_id, player_id, joined):
                row["status"] = "review_grace_boundary"
            elif current_grace_decision(cursor, guild_id, group_id, player_id, joined) == "restore":
                existing_reset = get_tenure_reset(cursor, guild_id, group_id, player_id)
                row["status"] = ("review_existing_reset" if existing_reset and existing_reset >= joined
                                 else "verified_grace_restore")
            elif current_grace_decision(cursor, guild_id, group_id, player_id, joined) == "reset":
                row["status"] = "verified_grace_reset"
            elif effective == joined:
                row["status"] = "already_correct"
            else:
                row["status"] = "review_departure_or_rename"
        report.append(row)
    return report


def apply_verified_rejoins(cursor, guild_id, group_id, memberships, *, founder_id,
                           confirmed_rejoins, confirmed_renames=None, now=None):
    """Record verified tenure-only resets inside the caller's transaction.

    Use only after dry-run, fresh snapshot verification and backup. Returns
    newly inserted receipts for downstream rank/role reconciliation. Never
    touches CP, roles, or deletes history; repeat calls are idempotent.
    """
    rows = audit_tenure(cursor, guild_id, group_id, memberships,
                        founder_id=founder_id, confirmed_rejoins=confirmed_rejoins,
                        confirmed_renames=confirmed_renames, now=now)
    applied = []
    for row in rows:
        if row["status"] != "verified_rejoin":
            continue
        player_id, join = row["player_id"], row["proposed_join"]
        key = f"verified-retrospective-rejoin:{player_id}:{join}"
        cursor.execute("""INSERT OR IGNORE INTO tenure_staff_exceptions
            (guild_id,group_id,request_key,player_id,reset_at) VALUES (?,?,?,?,?)""",
            (guild_id, group_id, key, player_id, join))
        if cursor.rowcount:
            applied.append(row)
    return applied


def live_audit_report(cursor, guild_id, group_id, memberships, *, now=None):
    """Resolve the founder from a unique verified primary, then dry-run all players."""
    founder_links = cursor.execute(
        "SELECT wom_id FROM links WHERE guild_id=? AND lower(trim(rsn))='vecs'",
        (guild_id,),
    ).fetchall()
    if len(founder_links) != 1 or type(founder_links[0][0]) is not int:
        raise ValueError("Founder stable primary link not verified")
    founder_id = founder_links[0][0]
    owners = cursor.execute(
        "SELECT discord_id FROM links WHERE guild_id=? AND wom_id=? UNION ALL "
        "SELECT discord_id FROM alt_links WHERE guild_id=? AND wom_id=?",
        (guild_id, founder_id, guild_id, founder_id),
    ).fetchall()
    if len(owners) != 1:
        raise ValueError("Founder identity has ambiguous ownership")
    rows = audit_tenure(cursor, guild_id, group_id, memberships, founder_id=founder_id, now=now)
    # Owner-confirmed alt: only exempt if its unique saved linkage matches the founder.
    if founder_id == 730257:
        alt_owners = cursor.execute(
            "SELECT discord_id FROM alt_links WHERE guild_id=? AND wom_id=?",
            (guild_id, 3089518),
        ).fetchall()
        alt_primaries = cursor.execute(
            "SELECT discord_id FROM links WHERE guild_id=? AND wom_id=?",
            (guild_id, 3089518),
        ).fetchall()
        if alt_owners == owners and not alt_primaries:
            for row in rows:
                if row["player_id"] == 3089518 and row["effective_join"] is not None:
                    row["status"] = "founder_alt_exempt"
    return sorted(rows, key=lambda row: row["player_id"])


def historical_grace_audit(cursor, guild_id, group_id, memberships, *, now=None):
    """Read-only, full-roster rehearsal under the 48h rule.

    Keep settled legacy receipts intact. Identify mismatches from stable-ID
    departure/return receipts or a previously observed in-game start plus
    documented activity. WOM-only re-adds and ambiguous date boundaries never
    authorize a correction. Explicit staff-confirmed resets remain protected
    unless independently supported by a timed departure/return.
    """
    if (guild_id, group_id) != (1532817291048124466, 25802):
        raise ValueError("Unexpected clan scope")
    now = now or datetime.now(UTC)
    report = live_audit_report(cursor, guild_id, group_id, memberships, now=now)
    guard_tables = {r[0] for r in cursor.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name IN "
        "('tenure_confirmed_departures','tenure_confirmed_departure_returns')")}
    for row in report:
        pid = row["player_id"]
        status = row["status"]
        row["historical_status"] = status
        if status in ("founder_exempt", "founder_alt_exempt", "missing_or_invalid_join",
                      "verified_grace_restore", "verified_grace_reset", "review_grace_boundary"):
            continue
        joined, effective = map(parse_timestamp, (row["latest_join"], row["effective_join"]))
        if joined is None or effective is None:
            continue
        reset = get_tenure_reset(cursor, guild_id, group_id, pid)
        key = (guild_id, group_id, pid)
        observations = {moment for (stamp,) in cursor.execute(
            "SELECT joined_at FROM tenure_observed WHERE guild_id=? AND group_id=? AND player_id=?",
            key) if (moment := parse_timestamp(stamp)) and moment <= joined}
        events = [(kind, moment) for kind, stamp in cursor.execute(
            "SELECT event_type,event_at FROM tenure_activity WHERE guild_id=? AND group_id=? AND player_id=?",
            key) if (moment := parse_timestamp(stamp)) and moment <= now]
        cycles = {}
        def add(left, returned, source):
            if left is None or returned is None or returned > joined or left > now:
                return
            if returned >= TENURE_RESTORE_EFFECTIVE:
                return
            if left >= returned and (source != "guard" or left.date()!=returned.date()):
                return
            if returned not in (joined, reset):
                return
            cycles.setdefault(returned, {}).setdefault(left, set()).add(source)
        for left, returned in cursor.execute(
            "SELECT departure_at,rejoined_at FROM tenure_rejoin_episodes "
            "WHERE guild_id=? AND group_id=? AND player_id=?",key):
            add(parse_timestamp(left),parse_timestamp(returned),"episode")
        for returned, left in cursor.execute(
            "SELECT reset_at,departure_at FROM tenure_gap_resets "
            "WHERE guild_id=? AND group_id=? AND player_id=?",key):
            add(parse_timestamp(left),parse_timestamp(returned),"reset_receipt")
        if len(guard_tables)==2:
            for left, returned, owner, previous in cursor.execute("""
                SELECT r.departed_at,r.joined_at,d.discord_id,d.previous_join
                FROM tenure_confirmed_departure_returns r JOIN tenure_confirmed_departures d
                USING(guild_id,group_id,player_id,departed_at)
                WHERE r.guild_id=? AND r.group_id=? AND r.player_id=?""",key):
                before, ret = map(parse_timestamp,(previous,returned))
                if account_owners(cursor,guild_id,pid)==[(owner,)] and before and ret and before<ret:
                    add(parse_timestamp(left),ret,"guard")
        # For pre-episode policy history, use only a locally observed prior
        # in-game start with a matching real leave and no intervening WOM stint.
        for target in {joined, reset} - {None}:
            if target >= TENURE_RESTORE_EFFECTIVE:
                continue
            preceding=[(kind, moment) for kind,moment in events if moment<target]
            leaves=[moment for kind,moment in preceding if kind=="left"]
            if not leaves:
                continue
            left=max(leaves)
            if (any(old < left for old in observations)
                    and not any(kind in ("joined","changed_role") and left < moment
                                and moment.astimezone(EASTERN).date()!=target.astimezone(EASTERN).date()
                                for kind,moment in preceding)):
                add(left,target,"observed_activity")
        if not cycles:
            if status == "review_departure_or_rename":
                row["historical_status"]="review_unverified_prior_service"
            elif reset is not None and reset==joined:
                row["historical_status"]="settled_reset_no_timed_return"
            continue
        target=max(cycles)
        matches=cycles[target]
        row["historical_rejoin"]=iso(target)
        if len(matches)!=1:
            row["historical_status"]="review_conflicting_departure"
            continue
        left,sources=next(iter(matches.items()))
        row["historical_departure"]=iso(left)
        row["historical_sources"]=sorted(sources)
        decision=tenure_grace_decision(left,target,now)
        # The latest roster can certify a date, not the time of a historical
        # rejoin. The helper uses the full calendar-day upper bound.
        if decision=="review":
            row["historical_status"]="review_historical_48h_boundary"
        elif decision=="reset":
            if target==joined:
                row["historical_status"]="verified_historical_reset" if effective>=joined else "historical_reset_candidate"
            else:
                row["historical_status"]="verified_historical_reset" if reset==target else "review_historical_chain"
        elif reset==target:
            row["historical_status"]="historical_restore_candidate"
        elif target==joined and effective==joined:
            row["historical_status"]="review_missing_prior_service"
        else:
            # A short gap and some prior credit do not establish the whole
            # earlier service chain. Keep pre-existing credit for review.
            row["historical_status"]="review_historical_chain"
    return report


def historical_grace_holds(report):
    """Return stable-ID/current-join holds for rank evidence consumers.

    Never carry a prior hold onto a later join. Historical assessment is
    intentionally read-only; resolving these holds requires verified history.
    """
    held={"historical_restore_candidate","historical_reset_candidate",
          "review_unverified_prior_service","review_historical_48h_boundary",
          "review_conflicting_departure","review_historical_chain","review_missing_prior_service"}
    return {row["player_id"]:parse_timestamp(row["latest_join"]) for row in report
            if row.get("historical_status") in held and parse_timestamp(row.get("latest_join"))}


# Council explicitly confirmed the return. The production read-only audit
# independently matched the exact stable identity and current in-game join.
CONFIRMED_REJOIN_DATES = {
    280086: "2026-12-21T00:00:00+00:00",
    1813287: "2026-12-14T00:00:00+00:00",
}


def initialize_confirmed_departures(cursor):
    """Tenure-only receipts; never used to award or reset CP."""
    cursor.execute("""CREATE TABLE IF NOT EXISTS tenure_confirmed_departures (
        guild_id INTEGER NOT NULL, group_id INTEGER NOT NULL,
        player_id INTEGER NOT NULL, discord_id INTEGER NOT NULL,
        departed_at TEXT NOT NULL, confirmed_at TEXT NOT NULL,
        previous_join TEXT,
        PRIMARY KEY(guild_id,group_id,player_id,departed_at))""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS tenure_confirmed_departure_returns (
        guild_id INTEGER NOT NULL, group_id INTEGER NOT NULL,
        player_id INTEGER NOT NULL, departed_at TEXT NOT NULL, joined_at TEXT NOT NULL,
        PRIMARY KEY(guild_id,group_id,player_id,departed_at))""")


def account_owners(cursor, guild_id, player_id):
    return cursor.execute(
        "SELECT discord_id FROM links WHERE guild_id=? AND wom_id=? UNION ALL "
        "SELECT discord_id FROM alt_links WHERE guild_id=? AND wom_id=?",
        (guild_id, player_id, guild_id, player_id),
    ).fetchall()


def record_confirmed_tenure_departure(cursor, guild_id, group_id, discord_id,
                                       accounts, departures, *, now):
    """Archive the departure guard's final verified absence independently of CP.

    The caller must have verified a complete fresh roster, unchanged stable
    linked identities, latest leave events, and name history. This records
    proof immediately when confirmed, not after a CP grace period.
    """
    if guild_id != 1532817291048124466 or group_id != 25802:
        return 0
    ids = [pid for _, pid in accounts]
    if (not ids or len(ids) != len(set(ids)) or set(ids) != set(departures)
            or any(type(pid) is not int for pid in ids)
            or any(account_owners(cursor, guild_id, pid) != [(discord_id,)] for pid in ids)
            or account_owners(cursor, guild_id, 730257) == [(discord_id,)]):
        return 0
    if any(left.tzinfo is None or left > now for left in departures.values()):
        return 0
    initialize_confirmed_departures(cursor)
    added = 0
    for pid in ids:
        if pid in (730257, 3089518):
            continue
        left = departures[pid]
        prior = [parse_timestamp(value) for (value,) in cursor.execute(
            """SELECT joined_at FROM tenure_observed
               WHERE guild_id=? AND group_id=? AND player_id=?""",
            (guild_id, group_id, pid))]
        prior = max((value for value in prior if value is not None and value <= left), default=None)
        cursor.execute("""INSERT OR IGNORE INTO tenure_confirmed_departures
            VALUES (?,?,?,?,?,?,?)""", (guild_id, group_id, pid, discord_id,
                                       iso(left), iso(now), iso(prior) if prior else None))
        added += cursor.rowcount
    return added


def confirmed_departure_rejoins(cursor, guild_id, group_id, memberships, *, now=None):
    """Resolve current in-game join dates from previously confirmed departures.

    A same-day return is valid only with an independently recorded older
    stint. WOM's in-game join day is often midnight rather than exact time.
    Preserve any uncertain or re-linked identity.
    """
    initialize_confirmed_departures(cursor)
    now = now or datetime.now(UTC)
    rows = cursor.execute("""SELECT player_id,discord_id,departed_at,confirmed_at,previous_join
        FROM tenure_confirmed_departures WHERE guild_id=? AND group_id=?
        ORDER BY confirmed_at DESC""", (guild_id, group_id)).fetchall()
    active = {row["player"]["id"]: row for row in memberships}
    confirmed = {}
    seen = set()
    for pid, did, left_raw, checked_raw, previous_raw in rows:
        if pid in seen:
            continue
        seen.add(pid)
        if cursor.execute("""SELECT 1 FROM tenure_confirmed_departure_returns
                WHERE guild_id=? AND group_id=? AND player_id=? AND departed_at=?""",
                (guild_id, group_id, pid, left_raw)).fetchone():
            continue
        if (pid not in active or pid in (730257, 3089518)
                or account_owners(cursor, guild_id, pid) != [(did,)]
                or account_owners(cursor, guild_id, 730257) == [(did,)]):
            continue
        entry = active[pid]
        joined = parse_timestamp(entry.get("clientSyncJoinedAt") or entry["player"].get("clientSyncJoinedAt"))
        left, checked, previous = map(parse_timestamp, (left_raw, checked_raw, previous_raw))
        if not joined or not left or not checked or left > checked or joined > now:
            continue
        if joined.date() < checked.date() or (previous and joined <= previous):
            continue
        if joined <= checked and previous is None:
            continue
        confirmed[pid] = (iso(joined), left_raw)
    return confirmed


def backup_live_tenure_database(cursor):
    """Create and integrity-check a persistent SQLite backup before any reset."""
    import os
    import sqlite3
    import tempfile
    from contextlib import closing

    connection = cursor.connection
    if connection.in_transaction:
        raise RuntimeError("Tenure backup requires a committed database")
    rows = cursor.execute("PRAGMA database_list").fetchall()
    main = next((row[2] for row in rows if row[1] == "main"), "")
    if not main:
        raise RuntimeError("Persistent main database not available")
    directory = os.path.join(os.path.dirname(main), "backups")
    os.makedirs(directory, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix="tenure-before-", suffix=".tmp", dir=directory)
    os.close(fd)
    try:
        with closing(sqlite3.connect(temp)) as destination:
            connection.backup(destination)
            if destination.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise RuntimeError("Tenure backup integrity check failed")
        final = temp.removesuffix(".tmp") + ".db"
        os.replace(temp, final)
        return final
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def apply_live_confirmed_rejoins(cursor, guild_id, group_id, memberships, *,
                                backup_database=backup_live_tenure_database, now=None):
    """Apply staff-confirmed retrospective receipts; skip stale or unlinked IDs."""
    if guild_id != 1532817291048124466 or group_id != 25802:
        return []
    now = now or datetime.now(UTC)
    report = live_audit_report(cursor, guild_id, group_id, memberships, now=now)
    founder = next(row["player_id"] for row in report if row["status"] == "founder_exempt")
    if founder != 730257:
        raise ValueError("Founder ID differs from verified production identity")
    returned = confirmed_departure_rejoins(cursor, guild_id, group_id, memberships, now=now)
    # The confirmed departure guard is independent of WOM activity and can
    # prove same-day returns even when WOM reports midnight. Apply the new
    # grace policy here too, not the legacy unconditional retrospective reset.
    grace = {pid: value for pid, value in returned.items()
             if parse_timestamp(value[0]) >= TENURE_RESTORE_EFFECTIVE}
    if grace:
        backup_database(cursor)
        for pid, (joined, departed) in grace.items():
            row = cursor.execute("""SELECT previous_join FROM tenure_confirmed_departures
                WHERE guild_id=? AND group_id=? AND player_id=? AND departed_at=?""",
                (guild_id, group_id, pid, departed)).fetchone()
            record_tenure_grace(cursor, guild_id, group_id, pid, parse_timestamp(departed),
                                parse_timestamp(joined), now,
                                parse_timestamp(row[0]) if row else None)
            cursor.execute("""INSERT OR IGNORE INTO tenure_confirmed_departure_returns
                VALUES (?,?,?,?,?)""", (guild_id, group_id, pid, departed, joined))
    confirmed = {pid: value[0] for pid, value in returned.items() if pid not in grace}
    for player_id, date in CONFIRMED_REJOIN_DATES.items():
        primaries = cursor.execute(
            "SELECT discord_id FROM links WHERE guild_id=? AND wom_id=?",
            (guild_id, player_id),
        ).fetchall()
        alts = cursor.execute(
            "SELECT discord_id FROM alt_links WHERE guild_id=? AND wom_id=?",
            (guild_id, player_id),
        ).fetchall()
        if len(primaries) == 1 and not alts:
            confirmed.setdefault(player_id, date)
    candidates = audit_tenure(cursor, guild_id, group_id, memberships,
                              founder_id=founder, confirmed_rejoins=confirmed, now=now)
    changes = []
    if any(row["status"] == "verified_rejoin" for row in candidates):
        backup_path = None if grace else backup_database(cursor)
        import logging
        logging.getLogger("WOMBot").info("Verified tenure correction pre-write backup=%s", backup_path)
        changes = apply_verified_rejoins(cursor, guild_id, group_id, memberships,
                                         founder_id=founder, confirmed_rejoins=confirmed, now=now)
    # Bind the first proven return once, even if legacy sync already corrected
    # its tenure. A later client-sync timestamp cannot reuse this departure.
    completed = {row["player_id"] for row in candidates
                 if row["status"] in ("already_correct", "verified_rejoin")}
    for pid, (joined, departed) in returned.items():
        if pid in completed:
            cursor.execute("""INSERT OR IGNORE INTO tenure_confirmed_departure_returns
                VALUES (?,?,?,?,?)""", (guild_id, group_id, pid, departed, joined))
    return changes
