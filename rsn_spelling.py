"""Member-confirmed RSN display spelling, never an account-ownership source."""
from common import sanitize_rsn, wom_display_rsn

def key(name):
    return sanitize_rsn(name).casefold() if isinstance(name, str) else ""

def initialize(cursor):
    cursor.execute("""CREATE TABLE IF NOT EXISTS rsn_spelling (
        guild_id INTEGER NOT NULL, discord_id INTEGER NOT NULL,
        name_key TEXT NOT NULL, spelling TEXT NOT NULL, player_id INTEGER,
        PRIMARY KEY (guild_id, discord_id, name_key)
    )""")

    cursor.execute("""CREATE TABLE IF NOT EXISTS rsn_feed_spelling (
        guild_id INTEGER NOT NULL, player_id INTEGER NOT NULL,
        name_key TEXT NOT NULL, spelling TEXT NOT NULL, seen_at TEXT NOT NULL,
        PRIMARY KEY(guild_id,player_id,name_key)
    )""")

def remember(cursor, guild_id, discord_id, names):
    """Save only the member's own submitted spellings; bind verified links if present."""
    initialize(cursor)
    rows = cursor.execute(
        """SELECT rsn,wom_id FROM links WHERE guild_id=? AND discord_id=?
           UNION ALL SELECT rsn,wom_id FROM alt_links WHERE guild_id=? AND discord_id=?""",
        (guild_id, discord_id, guild_id, discord_id)).fetchall()
    by_name = {key(name): pid for name, pid in rows if name and pid is not None}
    cursor.execute("DELETE FROM rsn_spelling WHERE guild_id=? AND discord_id=?",
                   (guild_id, discord_id))
    for name in names:
        name = name.strip()
        cursor.execute("INSERT INTO rsn_spelling VALUES (?,?,?,?,?)",
                       (guild_id, discord_id, key(name), name, by_name.get(key(name))))

def resolve(cursor, guild_id, discord_id, player, fallback=None, *, verified_ingame_name=None):
    """Use verified in-game spelling, matching /rsn spelling, WOM displayName, username.
    
    The caller must already verify account identity. The optional in-game name
    must come from an independently trusted roster, not a Discord nickname.
    """
    initialize(cursor)
    display = wom_display_rsn(player) or fallback or ""
    pid = player.get("id")
    name_key = key(player.get("username") or display)
    if pid is not None and name_key:
        # An actual rename invalidates older confirmations for the same player.
        cursor.execute("""DELETE FROM rsn_spelling WHERE guild_id=? AND discord_id=?
                          AND player_id=? AND name_key!=?""",
                       (guild_id, discord_id, pid, name_key))
        row = cursor.execute("""SELECT spelling,player_id FROM rsn_spelling
             WHERE guild_id=? AND discord_id=? AND name_key=?""",
             (guild_id, discord_id, name_key)).fetchone()
        if row and row[1] is None:
            cursor.execute("""UPDATE rsn_spelling SET player_id=? WHERE guild_id=?
                              AND discord_id=? AND name_key=?""",
                           (pid, guild_id, discord_id, name_key))
        if verified_ingame_name and key(verified_ingame_name) == name_key:
            return verified_ingame_name.strip()
        feed = cursor.execute("""SELECT spelling FROM rsn_feed_spelling
            WHERE guild_id=? AND player_id=? AND name_key=?""",
            (guild_id,pid,name_key)).fetchone()
        if feed and key(feed[0]) == name_key:
            return feed[0]
        if row and row[1] in (None, pid) and key(row[0]) == name_key:
            return row[0]
    return display

def recover_cached_primary(cursor, guild_id, discord_id, player):
    """Recover case from the old primary cache once, only on verified identity."""
    initialize(cursor)
    pid = player.get("id")
    name_key = key(player.get("username"))
    if pid is None or not name_key:
        return False
    if cursor.execute("SELECT 1 FROM rsn_spelling WHERE guild_id=? AND discord_id=? AND (player_id=? OR name_key=?)",
                      (guild_id, discord_id, pid, name_key)).fetchone():
        return False
    if not cursor.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='application_kc_cache'").fetchone():
        return False
    row = cursor.execute("SELECT rsn FROM application_kc_cache WHERE guild_id=? AND discord_id=?",
                         (guild_id, discord_id)).fetchone()
    if not row or key(row[0]) != name_key or row[0] == row[0].lower():
        return False
    cursor.execute("INSERT OR IGNORE INTO rsn_spelling VALUES (?,?,?,?,?)",
                   (guild_id, discord_id, name_key, row[0], pid))
    return cursor.rowcount == 1

def save_feed_spelling(cursor, guild_id, player, spelling, seen_at):
    """Store sender spelling only, with no chat text or Discord message content."""
    initialize(cursor)
    pid = player.get("id")
    name_key = key(player.get("username"))
    if pid is None or not name_key or key(spelling) != name_key:
        return False
    cursor.execute("""INSERT INTO rsn_feed_spelling VALUES (?,?,?,?,?)
        ON CONFLICT(guild_id,player_id,name_key) DO UPDATE SET
        spelling=excluded.spelling,seen_at=excluded.seen_at
        WHERE excluded.seen_at > rsn_feed_spelling.seen_at""",
        (guild_id,pid,name_key,spelling,seen_at))
    return cursor.rowcount == 1

def recover_staff_confirmed(cursor, guild_id, discord_id, player):
    """Apply explicit Council casing corrections once to the verified WOM ID."""
    initialize(cursor)
    name_key = key(player.get("username"))
    confirmed = {"sirgrotesque": "SirGrotesque", "xaffluence": "xAffluence"}
    spelling = confirmed.get(name_key)
    if spelling is None or player.get("id") is None:
        return False
    marker = f"rsn_case_correction_{name_key}_v1"
    if cursor.execute("SELECT 1 FROM bot_stats WHERE key=?", (marker,)).fetchone():
        return False
    cursor.execute("""INSERT INTO rsn_spelling VALUES (?,?,?,?,?)
        ON CONFLICT(guild_id,discord_id,name_key) DO UPDATE SET
        spelling=excluded.spelling,player_id=excluded.player_id""",
        (guild_id,discord_id,name_key,spelling,player["id"]))
    cursor.execute("INSERT OR IGNORE INTO bot_stats(key,value) VALUES (?,?)",(marker,str(player["id"])))
    return True
