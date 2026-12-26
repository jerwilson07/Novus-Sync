"""Read-only retrospective tenure reconciliation; no Discord or CP writes.

Use an authoritative, complete roster snapshot and a SQLite backup. The caller
must independently verify the founder's stable WOM player ID and any rename
or departure history before applying a report.
"""
from tenure_history import cumulative_effective_join, iso, parse_timestamp, UTC
from datetime import datetime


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


def live_audit_report(cursor, guild_id, group_id, memberships):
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
    rows = audit_tenure(cursor, guild_id, group_id, memberships, founder_id=founder_id)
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


# Council explicitly confirmed the return. The production read-only audit
# independently matched the exact stable identity and current in-game join.
CONFIRMED_REJOIN_DATES = {
    280086: "2026-12-21T00:00:00+00:00",
    1813287: "2026-12-14T00:00:00+00:00",
}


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
                                backup_database=backup_live_tenure_database):
    """Apply staff-confirmed retrospective receipts; skip stale or unlinked IDs."""
    if guild_id != 1532817291048124466 or group_id != 25802:
        return []
    report = live_audit_report(cursor, guild_id, group_id, memberships)
    founder = next(row["player_id"] for row in report if row["status"] == "founder_exempt")
    if founder != 730257:
        raise ValueError("Founder ID differs from verified production identity")
    confirmed = {}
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
            confirmed[player_id] = date
    candidates = audit_tenure(cursor, guild_id, group_id, memberships,
                              founder_id=founder, confirmed_rejoins=confirmed)
    if not any(row["status"] == "verified_rejoin" for row in candidates):
        return []
    backup_path = backup_database(cursor)
    import logging
    logging.getLogger("WOMBot").info("Verified tenure correction pre-write backup=%s", backup_path)
    return apply_verified_rejoins(cursor, guild_id, group_id, memberships,
                                  founder_id=founder, confirmed_rejoins=confirmed)
