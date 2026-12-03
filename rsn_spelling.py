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

    cursor.execute("""CREATE TABLE IF NOT EXISTS rsn_chat_spelling_v2 (
        guild_id INTEGER NOT NULL, player_id INTEGER NOT NULL,
        name_key TEXT NOT NULL, spelling TEXT NOT NULL, seen_at TEXT NOT NULL,
        PRIMARY KEY(guild_id,player_id)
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

def choose_display_spelling(confirmed, chat, display, username):
    """Count independent capitalization sources, not duplicate bot records.

    A member's deliberate spelling wins an unresolved conflict. The actual
    clan-chat sender and WOM displayName can corroborate an alternative.
    A lowercase WOM lookup key is not an independent capitalization vote.
    Two lowercase readings alone cannot erase deliberate member capitals.
    """
    if confirmed:
        if chat and display and chat == display and chat != confirmed and any(c.isupper() for c in chat):
            return chat
        return confirmed
    return chat or display or username or ""


def resolve(cursor, guild_id, discord_id, player, fallback=None, *, read_only=False):
    """Resolve spelling from corroboration, favoring member input on ties.

    Identity is verified by the caller independently of capitalization.
    Retire old preferences on genuine renames. Clan-chat observations must
    be collected from the configured webhook and match a linked WOM identity.
    """
    if not read_only:
        initialize(cursor)
    display = player.get("displayName")
    username = player.get("username")
    pid = player.get("id")
    name_key = key(username or display)
    # Council-confirmed display spelling, scoped to a verified Novus link.
    # Never use this as an identity lookup or apply it after a real rename.
    if guild_id == 1532817291048124466 and name_key == "itssully" and type(pid) is int:
        linked = cursor.execute(
            """SELECT rsn FROM links WHERE guild_id=? AND discord_id=? AND wom_id=?
               UNION ALL SELECT rsn FROM alt_links WHERE guild_id=? AND discord_id=? AND wom_id=?""",
            (guild_id,discord_id,pid,guild_id,discord_id,pid)).fetchall()
        if any(key(row[0]) == name_key for row in linked):
            return "ItsSully"
    confirmed = None
    chat_spelling = None
    if pid is not None and name_key:
        if not read_only:
            cursor.execute("""DELETE FROM rsn_chat_spelling_v2 WHERE guild_id=?
                              AND player_id=? AND name_key!=?""",(guild_id,pid,name_key))
        chat = None
        if not read_only or cursor.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='rsn_chat_spelling_v2'").fetchone():
            chat = cursor.execute("""SELECT spelling FROM rsn_chat_spelling_v2
                WHERE guild_id=? AND player_id=? AND name_key=?""",
                (guild_id,pid,name_key)).fetchone()
        if chat and key(chat[0]) == name_key:
            chat_spelling = chat[0]
        if not read_only:
            cursor.execute("""DELETE FROM rsn_spelling WHERE guild_id=? AND discord_id=?
                              AND player_id=? AND name_key!=?""",
                           (guild_id, discord_id, pid, name_key))
        row = None
        if not read_only or cursor.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='rsn_spelling'").fetchone():
            row = cursor.execute("""SELECT spelling,player_id FROM rsn_spelling
                 WHERE guild_id=? AND discord_id=? AND name_key=?""",
                 (guild_id, discord_id, name_key)).fetchone()
        if not read_only and row and row[1] is None:
            cursor.execute("""UPDATE rsn_spelling SET player_id=? WHERE guild_id=?
                              AND discord_id=? AND name_key=?""",
                           (pid, guild_id, discord_id, name_key))
        if row and row[1] in (None, pid) and key(row[0]) == name_key:
            confirmed = row[0]
    display_spelling = display.strip() if isinstance(display,str) and display.strip() and key(display)==name_key else None
    return choose_display_spelling(confirmed,chat_spelling,display_spelling,
                                   wom_display_rsn({"username":username}) or fallback)

def save_chat_spelling(cursor, guild_id, player, spelling, seen_at):
    initialize(cursor)
    pid = player.get("id")
    name_key = key(player.get("username"))
    if type(pid) is not int or not name_key or key(spelling) != name_key:
        return False
    cursor.execute("""INSERT INTO rsn_chat_spelling_v2 VALUES (?,?,?,?,?)
        ON CONFLICT(guild_id,player_id) DO UPDATE SET
        name_key=excluded.name_key,spelling=excluded.spelling,seen_at=excluded.seen_at
        WHERE excluded.seen_at > rsn_chat_spelling_v2.seen_at""",
        (guild_id,pid,name_key,spelling,seen_at))
    return cursor.rowcount == 1
