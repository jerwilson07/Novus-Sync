"""Extract sender spelling only from Novus's configured ClanChat.net webhook."""
import re
from common import sanitize_rsn

CHANNEL_ID = 1534965733077946520
WEBHOOK_NAME = "NovusChat"
# ClanChat.net emits optional custom emoji badges, then " **RSN**: text".
# Its chat content is escaped. Do not parse arbitrary names or broadcasts.
SENDER = re.compile(r"^\s*(?:(?:<a?:[A-Za-z0-9_]+:[0-9]+>)\s*)*\*\*([A-Za-z0-9 _-]{1,12})\*\*:[ \t]")

def extract_senders(content):
    for line in (content or "").splitlines():
        match = SENDER.match(line)
        if match:
            name = match.group(1).strip()
            if name and sanitize_rsn(name):
                yield name

def linked_roster_names(memberships, linked_ids):
    """Only accept unambiguous, currently rostered WOM identities."""
    by_name = {}
    ambiguous = set()
    for row in memberships:
        if not isinstance(row,dict) or not isinstance(row.get("player"),dict):
            continue
        player = row["player"]
        name = player.get("username")
        pid = player.get("id")
        if not isinstance(name,str) or type(pid) is not int:
            continue
        k = sanitize_rsn(name).casefold()
        if k in by_name and by_name[k]["id"] != pid:
            ambiguous.add(k)
        by_name[k] = player
    return {k:p for k,p in by_name.items() if k not in ambiguous and p["id"] in linked_ids}

def trusted_message(message, webhook_id):
    return (getattr(message,"webhook_id",None) == webhook_id
            and getattr(getattr(message,"author",None),"name",None) == WEBHOOK_NAME)
