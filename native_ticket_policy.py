"""Native ticket configuration and identity primitives.

Development only: no cog setup, Discord API calls, or production registration.
Existing MEE6 listeners remain untouched until the approved cutover.
"""
from dataclasses import dataclass
import re
import unicodedata

from novus_roles import ROLE_IDS, STAFF_IDS, GUILD_ID, APPLICATION_CATEGORY_ID, NOVUS_ACCENT

JOIN_CHANNEL = 1537889319220551753
SUPPORT_CHANNEL = 1533481323883401216
LEGACY_ACADEMY_CHANNEL = 1558346492144656465
ACADEMY_CHANNEL = SUPPORT_CHANNEL
SUPPORT_PANEL_ORDER = ("general", "academy", "raid-elder", "pvm-diary")
GENERAL_CATEGORY = 1532957347507601419
DIARY_CATEGORY = 1560643971623944203
ELDER_CATEGORY = 1560644228420341770
ACADEMY_CATEGORY = 1560642906518331402
TRANSCRIPT_CHANNEL = 1533185114593427627
CYAN = NOVUS_ACCENT
RED = 0xFF312D
PING_STAFF = frozenset(ROLE_IDS[name] for name in ("council", "moderator", "trial moderator"))
RAID_ELDER = ROLE_IDS["raid elder"]

@dataclass(frozen=True)
class TicketType:
    label: str
    category: int
    panel_channel: int
    description: str
    intro: str
    emoji: str = ""
    bot: str = "Novus Sync"
    fields: tuple = ()
    ping_roles: frozenset = PING_STAFF

STAFF_FIELDS = (
    ("Why do you want to become staff?", True),
    ("What would you bring to the staff team?", True),
    ("How would you handle a conflict between members?", True),
    ("Availability / Time Zone", True),
    ("Additional Information (Optional)", False),
)
ELDER_FIELDS = (
    ("Raids You Wish to Teach", True),
    ("Raid Experience & Proficiency", True),
    ("Teaching Experience", True),
    ("Teaching Approach", True),
    ("Availability / Time Zone", True),
)
ELDER_PROMPTS = (
    "Specify raids, difficulty modes and roles you're comfortable teaching.",
    "Describe your KC, mechanical knowledge and advanced strategies.",
    "Describe any experience mentoring learners or helping others improve.",
    "How would you help a learner who repeatedly struggles with a mechanic?",
    "When are you generally available to teach?",
)
ELDER_INTRO = (
    "Your Raid Elder application has been submitted.\n\n"
    "If selected to move forward, staff will coordinate one or more "
    "**trial teaching runs** to evaluate your raid knowledge, communication, "
    "and teaching ability."
)
ELDER_INTRO_COLOR = 0xFF312D
ACADEMY_FIELDS = (
    ("Current Experience / KC", True),
    ("Learning Goals", True),
    ("Areas of Difficulty", True),
    ("Availability / Time Zone", True),
    ("Additional Information (Optional)", False),
)
ACADEMY_PROMPTS = (
    "Describe your experience with this raid, including any previous completions.",
    "First completion, improving consistency, advanced strategies, specific roles, etc.",
    "Which mechanics, rooms or strategies do you struggle with?",
    "When are you generally available?",
    "Gear limitations, preferred team size or anything else we should know.",
)
ACADEMY_INTRO = (
    "A Raid Elder will coordinate your session based on the details below."
)
# Button styles are native Discord styles, not arbitrary embed hex colors.
ACADEMY_BUTTON_STYLES = {
    "cox": "success", "cmcox": "success", "tob": "danger",
    "hmt": "danger", "toa": "secondary", "tfa": "primary",
}
RAIDS = {
    "tfa": "The Fractured Archive",
    "cox": "Chambers of Xeric",
    "cmcox": "Chambers of Xeric (CM)",
    "tob": "Theatre of Blood",
    "hmt": "Theatre of Blood (HM)",
    "toa": "Tombs of Amascut",
}
# Verified Novus raid-guide channels. CoX/CM guide is a work in progress.
RAID_GUIDE_CHANNELS = {
    "cox": 1537471262962491464,
    "cmcox": 1537471262962491464,
    "tob": 1545859377586511964,
    "hmt": 1545859377586511964,
    "toa": 1548732915196764261,
    "tfa": 1562300923823263764,
}

def raid_guide_link(kind):
    channel_id=RAID_GUIDE_CHANNELS.get(kind)
    if not channel_id:
        return None
    suffix=" (work in progress)" if kind in ("cox","cmcox") else ""
    return f"[{RAIDS[kind]} Guide](https://discord.com/channels/{GUILD_ID}/{channel_id}){suffix}"

RAID_ICONS = {
    "tfa": "<:tfa:1577916989454811240>",
    "cox": "<:cox:1581514640800620696>",
    "cmcox": "<:COX_CM:1533158243449438359>",
    "tob": "<:tob:1571026918277652510>",
    "hmt": "<:TOB_HM:1533159141701451886>",
    "toa": "<:toa:1571026885293383803>",
}
SPECIAL_ICONS = {
    "application": "📝",
    "pvm-diary": "<:paragon:1537938580008206357>",
    "raid-elder": "<:Raid_Elder:1558658764205326376>",
}

TYPES = {
    "winnings": TicketType("Competition Rewards", GENERAL_CATEGORY, SUPPORT_CHANNEL,
        "Competition prize claim.", "Staff will coordinate your reward delivery.", "<:pb1:1572259759548272752>"),
    "report": TicketType("Report an Issue", GENERAL_CATEGORY, SUPPORT_CHANNEL,
        "Report member conduct or server issues.",
        "Please describe the issue, including any members involved and relevant evidence.", "‼️"),
    "support": TicketType("Request Help", GENERAL_CATEGORY, SUPPORT_CHANNEL,
        "General questions or assistance.", "Please describe what you need assistance with.", "✉️"),
    "suggestions": TicketType("Suggestion", GENERAL_CATEGORY, SUPPORT_CHANNEL,
        "Ideas to improve Novus.", "Tell us your suggestion and how it could improve Novus.", "💌"),
    "feedback": TicketType("Feedback", GENERAL_CATEGORY, SUPPORT_CHANNEL,
        "Share your thoughts about the clan.", "Share your feedback with our staff team.", "💬"),
    "staff": TicketType("Become Staff", GENERAL_CATEGORY, SUPPORT_CHANNEL,
        "Apply to join the Novus staff team.", "Your staff application has been submitted for review.",
        "⚕️", fields=STAFF_FIELDS),
    "application": TicketType("Membership Application", APPLICATION_CATEGORY_ID, JOIN_CHANNEL,
        "Apply to Novus.", "Complete your application below for staff review.", SPECIAL_ICONS["application"]),
    "pvm-diary": TicketType("PvM Diary Application", DIARY_CATEGORY, SUPPORT_CHANNEL,
        "Apply for a PvM rank.", "Select your desired rank on your diary card below for staff review.",
        emoji=SPECIAL_ICONS["pvm-diary"], bot="Novus Apex"),
    "raid-elder": TicketType("Raid Elder Application", ELDER_CATEGORY, ACADEMY_CHANNEL,
        "Apply to become a Raid Elder.",
        ELDER_INTRO, emoji=SPECIAL_ICONS["raid-elder"],
        fields=ELDER_FIELDS, ping_roles=PING_STAFF | frozenset({RAID_ELDER})),
    **{key: TicketType("Raid Academy Request", ACADEMY_CATEGORY, ACADEMY_CHANNEL, label,
        ACADEMY_INTRO, emoji=RAID_ICONS[key],
        fields=ACADEMY_FIELDS, ping_roles=frozenset({RAID_ELDER})) for key, label in RAIDS.items()},
}
GENERAL_OPTIONS = ("report", "support", "suggestions", "feedback", "staff")
PANEL_TEXT = {
    "application": ("NOVUS | Membership Application", "Ready to join Novus?\n\nSelect **Apply** below to begin your membership application.", "Apply"),
    "general": ("NOVUS | Support & Tickets", "Select a category below to open a private ticket with the appropriate staff team.\n\n**What happens next**\n• Describe your request and attach relevant screenshots or clips inside the ticket.\n• In eligible tickets, use **Add Member** to invite someone involved.\n• Keep discussion constructive and allow time for a response.", "Select a ticket category..."),
    "pvm-diary": ("NOVUS | PvM Diary Applications", "Use `/diary` to check your progress.\nSelect **Apply** below for staff review.", "Apply"),
    "academy": ("NOVUS | Raid Academy", "Learn new raids, refine your mechanics, and progress into advanced raid content with guidance from our Raid Elders.\n\nSelect a raid below.", "Select a raid..."),
    "raid-elder": ("NOVUS | Become a Raid Elder", "Help members improve through the Novus Raid Academy.\n\nWe're seeking proficient raiders who can teach current strategies and uphold Novus standards. You do **not** need to teach every raid.\n\nSelect **Apply** below for staff review.", "Apply for Raid Elder"),
}
CONTROLS = ("Add Member", "Remove Member", "Transcript & Delete")
TOPIC_RE = re.compile(r"novus-native-ticket:v1:([a-z0-9-]+):([1-9][0-9]{16,19})")

def ticket_topic(kind, owner_id):
    if kind not in TYPES or type(owner_id) is not int:
        raise ValueError("Invalid ticket identity")
    result = f"novus-native-ticket:v1:{kind}:{owner_id}"
    if not TOPIC_RE.fullmatch(result):
        raise ValueError("Invalid owner ID")
    return result

def parse_topic(topic, guild_id, category_id):
    """Only recognize native markers in the canonical guild/category.
    A topic alone is not authorization: runtime must verify persisted ownership.
    """
    match = TOPIC_RE.fullmatch(topic or "")
    if guild_id != GUILD_ID or not match:
        return None
    kind, owner = match.groups()
    if kind not in TYPES or TYPES[kind].category != category_id:
        return None
    return kind, int(owner)

def primary_ticket_name(linked_rsn, nickname, username):
    """Use the linked main RSN first, then the first valid nickname segment."""
    from common import nickname_rsn_parts
    for value in (linked_rsn,nickname):
        parts=nickname_rsn_parts(value)
        if parts and re.fullmatch(r"[A-Za-z0-9 _-]{1,12}",parts[0]) and parts[0].strip(" _-"):
            return parts[0]
    # Unverified applicants may not have an RSN yet. Never concatenate alts.
    parts=nickname_rsn_parts(username)
    return parts[0] if parts else "member"


def channel_name(number, display_name, kind):
    if kind not in TYPES or type(number) is not int or number < 1:
        raise ValueError("Invalid ticket number or category")
    slug = unicodedata.normalize("NFKD", display_name).encode("ascii", "ignore").decode().casefold()
    slug = re.sub(r"[^a-z0-9]+", "-", slug).strip("-") or "member"
    prefix, suffix = f"{number}-", f"-{kind}"
    return prefix + slug[:100-len(prefix)-len(suffix)].rstrip("-") + suffix

def reviewer_roles(kind):
    """Staff retain management; Raid Elders additionally see mentorship tickets."""
    return STAFF_IDS | ({RAID_ELDER} if kind in RAIDS or kind=="raid-elder" else set()) if kind in TYPES else frozenset()

def validate_answers(kind, answers):
    fields = TYPES[kind].fields
    if not fields or len(answers) != len(fields):
        raise ValueError("Unexpected form fields")
    normalized = tuple(value.strip() if isinstance(value, str) else "" for value in answers)
    if any((required and not value) or len(value)>4000
           for (_, required), value in zip(fields, normalized)):
        raise ValueError("Incomplete or oversized form")
    return normalized


def intro_color(kind):
    return RED if kind in ("report","raid-elder") else CYAN

def panel_options(panel):
    if panel=="general":
        return GENERAL_OPTIONS
    if panel=="academy":
        return tuple(RAIDS)
    if panel in ("application","pvm-diary","raid-elder"):
        return (panel,)
    raise ValueError("Unknown panel")

def panel_channel(panel):
    return TYPES[panel_options(panel)[0]].panel_channel


def panel_for_kind(kind):
    if kind in RAIDS:
        return "academy"
    if kind in GENERAL_OPTIONS:
        return "general"
    if kind in ("application","pvm-diary","raid-elder"):
        return kind
    raise ValueError("Unknown ticket kind")


def public_panel_authorized(kind,guild_id,channel_id,message_id,bindings,*,enabled,bot,can_view,role_ids):
    """Require the exact stored panel and real access to its canonical channel.
    Membership applications can be opened before RSN verification. Diary is
    member-only; the other panels follow existing channel access policy.
    """
    if enabled is not True or bot or not can_view or guild_id!=GUILD_ID or kind not in TYPES or kind=="winnings":
        return False
    panel=panel_for_kind(kind)
    if channel_id!=panel_channel(panel) or bindings.get(panel)!=(channel_id,message_id):
        return False
    if type(message_id) is not int or message_id<=0:
        return False
    if (kind in RAIDS or kind=="raid-elder") and not (set(role_ids)&(set(STAFF_IDS)|{ROLE_IDS[name] for name in ("verified","clan friend","trial member","member")})):
        return False
    if kind=="pvm-diary" and (ROLE_IDS["member"] not in role_ids or ROLE_IDS["clan friend"] in role_ids):
        return False
    return True


def opening_ping_roles(kind,*,public):
    # Membership notifies after completed form; diary notifies at actual review.
    if public is not True or kind not in TYPES or kind in ("application","pvm-diary"):
        return frozenset()
    return TYPES[kind].ping_roles


# Applicant-facing summary. Keep these synchronized with the approved trial policy.
MEMBERSHIP_REQUIREMENTS_INTRO = "Meet at least **one** of the following requirements:"
MEMBERSHIP_REQUIREMENTS = (
    "• **200+ total raid KC**\n"
    "• **Infernal Cape or Dizana's Quiver + 100+ total raid KC**"
)
MEMBERSHIP_TRIAL_PATHWAYS = (
    "• **KC Requirements:** 1 month to meet membership requirements.\n"
    "• **Raid Prep Program:** 1 month to complete the mentor program.\n"
    "• **Raid Trial:** Up to 2 weeks to obtain 3 unique member vouches."
)
MEMBERSHIP_COMPLETE_PROMPT = "Select **Complete Application** below to submit your details and gear screenshots."


def format_membership_requirements(guild):
    """Keep eligibility wording shared; substitute the guild's reward icons."""
    emojis = {
        re.sub(r"[^a-z0-9]", "", emoji.name.lower()): str(emoji)
        for emoji in (getattr(guild, "emojis", ()) or ())
        if getattr(emoji, "available", True)
    }
    infernal = next((emojis[key] for key in ("infernalcape", "infernal", "infernocape", "inferno") if key in emojis), "Infernal Cape")
    quiver = next((emojis[key] for key in ("dizanasquiver", "dizanaquiver", "quiver", "colosseumquiver") if key in emojis), "Dizana's Quiver")
    requirements = (MEMBERSHIP_REQUIREMENTS
                    .replace("Infernal Cape", infernal)
                    .replace("Dizana's Quiver", quiver))
    raid_icons = " ".join(RAID_ICONS[k] for k in ("cox", "tob", "toa", "tfa"))
    return MEMBERSHIP_REQUIREMENTS_INTRO + "\n\n" + "\n\n".join(f"{line} {raid_icons}" for line in requirements.splitlines())


def format_membership_trial_pathways():
    return MEMBERSHIP_TRIAL_PATHWAYS.replace("\n•", "\n\n•")
