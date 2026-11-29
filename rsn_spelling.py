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

def resolve(cursor, guild_id, discord_id, player, fallback=None):
    """Use matching confirmed spelling, then WOM displayName, then username.

    Identity is verified by the caller independently of capitalization.
    Retire old preferences on genuine renames. Do not use clan-chat messages
    or historic application-cache data as new spelling evidence.
    """
    initialize(cursor)
    display = player.get("displayName")
    username = player.get("username")
    pid = player.get("id")
    name_key = key(username or display)
    confirmed = None
    if pid is not None and name_key:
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
        if row and row[1] in (None, pid) and key(row[0]) == name_key:
            confirmed = row[0]
    if confirmed:
        return confirmed
    if isinstance(display, str) and display.strip() and key(display) == name_key:
        return display.strip()
    return wom_display_rsn({"username": username}) or fallback or ""
