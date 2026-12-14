"""Canonical custom Discord emoji IDs for Novus Sync. Keep names and snowflakes together."""

EMOJI_DATA = {
    "challenger": ("challenger", 1537948227007946913, False),
    "corp": ("Corp", 1533162972250247188, False),
    "cox": ("cox", 1581514640800620696, False),
    "cox_cm": ("COX_CM", 1533158243449438359, False),
    "duellist": ("Duellist", 1533593935136686100, False),
    "expert": ("Expert", 1533593962344874124, False),
    "grandmaster": ("grandmaster", 1537938093041131631, False),
    "gwd": ("GWD", 1533164221661974710, False),
    "huey": ("Huey", 1533163524858183860, False),
    "infernal": ("infernal", 1578239952813293618, False),
    "inquisitor": ("Inquisitor", 1533593992724353144, False),
    "knight": ("Knight", 1533594022554374205, False),
    "master": ("master", 1537938151161471006, False),
    "neoncheck": ("neoncheck", 1575270636455076010, True),
    "nex": ("Nex", 1533163395136884848, False),
    "nightmare": ("Nightmare", 1533162891799433326, False),
    "paladin": ("Paladin", 1533594118838681600, False),
    "paragon": ("paragon", 1537938580008206357, False),
    "pb1": ("pb1", 1572259759548272752, False),
    "quiver": ("quiver", 1578239642048798720, False),
    "raid_elder": ("Raid_Elder", 1558658764205326376, False),
    "royal_titans": ("royal_titans", 1534739178158555176, False),
    "squire": ("Squire", 1533593757369237686, False),
    "tfa": ("tfa", 1577916989454811240, False),
    "toa": ("toa", 1571026885293383803, False),
    "toa_em": ("toa_em", 1571026849654382682, False),
    "tob": ("tob", 1571026918277652510, False),
    "tob_hm": ("TOB_HM", 1533159141701451886, False),
    "trialmember": ("trialmember", 1533946766242742473, False),
    "vanguard": ("vanguard", 1537938630977261638, False),
    "wildy_content": ("Wildy_content", 1533163308218318918, False),
    "yama": ("Yama", 1533163601710546964, False),
    "zukhelm": ("zukhelm", 1533235097514414171, False),
}

EMOJIS = {
    key: f"<{'a' if animated else ''}:{name}:{emoji_id}>"
    for key, (name, emoji_id, animated) in EMOJI_DATA.items()
}


def emoji_parts(key):
    """Name and exact integer ID for Discord component options."""
    name, emoji_id, _ = EMOJI_DATA[key]
    return name, emoji_id

# Shared status marks and legacy input normalization.
NOVUS_CHECK = EMOJIS["neoncheck"]
STATUS_X = "❌"
STATUS_INCOMPLETE = "✖️"
STATUS_ATTENTION = "🟡"
STATUS_PENDING = "⏳"
STATUS_WARNING = STATUS_ATTENTION  # compatibility for existing attention callers
_LEGACY_CHECKS = ("✅", "✔️", "✔", "✓", ":white_check_mark:", ":heavy_check_mark:", "<:Check:1154902522008445078>", ":Check:")

def replace_status_marks(value):
    for mark in _LEGACY_CHECKS:
        value = value.replace(mark, NOVUS_CHECK)
    # Keep neutral and rejection symbols distinct; never infer a red X\'s meaning.
    value = value.replace(":heavy_multiplication_x:", STATUS_INCOMPLETE)
    value = value.replace(":x:", STATUS_X)
    return value.replace("⚠️", STATUS_ATTENTION).replace("⚠", STATUS_ATTENTION).replace(":warning:", STATUS_ATTENTION).replace(":yellow_circle:", STATUS_ATTENTION).replace(":hourglass_flowing_sand:", STATUS_PENDING)

def check():
    return NOVUS_CHECK

