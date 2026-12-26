"""Canonical Novus Discord roles, confirmed by Council. Maxed is retired."""

from novus_emojis import EMOJIS
from novus_brand_palette import BLUE
from novus_channels import GUILD_ID, COMMUNITY_CATEGORY_ID, GENERAL_CHAT_ID, EVENTS_CHANNEL_ID, MOD_CHAT_ID, TRIAL_HUB_ID, APPLICATION_CATEGORY_ID

ROLE_IDS = {
    "squire": 1532834507705684170,
    "duellist": 1533599400427913236,
    "inquisitor": 1533600455861469205,
    "expert": 1533600535309975675,
    "knight": 1533600636313145505,
    "paladin": 1533600723273781438,
    "templar": 1581963954723356773,
    "sovereign": 1581964662847836160,
    "ascendant": 1581964748151324762,
    "challenger": 1537939415429546045,
    "vanguard": 1537939281409081354,
    "paragon": 1537939200295444540,
    "raid elder": 1558352664167972864,
    "trial member": 1533946244018344016,
    "event coordinator": 1555579727031435436,
    "infernal": 1572838827796463707,
    "member": 1534651761246212238,
    "founder": 1532829195657285843,
    "verified": 1533530993393401989,
    "clan friend": 1534581044274270388,
    "council": 1532830356875513906,
    "moderator": 1532830960062693396,
    "trial moderator": 1533587986204069908,
    "master": 1537939642366828574,
    "grandmaster": 1537939595977695315,
}
EVENTS_ROLE_ID = 1541481222113329192
NOVUS_CHECK = EMOJIS["neoncheck"]
NOVUS_ACCENT = BLUE
STAFF_IDS = frozenset(ROLE_IDS[name] for name in ("founder", "council", "moderator", "trial moderator"))

TENURE_NAMES = ("squire", "duellist", "inquisitor", "expert", "knight", "paladin")
TENURE_IDS = frozenset(ROLE_IDS[name] for name in TENURE_NAMES)
# CP evidence recognizes all existing ranks; legacy tenure writers stay six-rank only.
CP_TENURE_NAMES = TENURE_NAMES + ("templar", "sovereign", "ascendant")
CP_TENURE_IDS = frozenset(ROLE_IDS[name] for name in CP_TENURE_NAMES)
ROLE_NAMES_BY_ID = {role_id: name for name, role_id in ROLE_IDS.items()}

def canonical_role_names(member):
    return {ROLE_NAMES_BY_ID[r.id] for r in member.roles if r.id in ROLE_NAMES_BY_ID}
