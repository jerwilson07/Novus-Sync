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
        if row and row[1] in (None, pid) and key(row[0]) == name_key:
            return row[0]
    return display
