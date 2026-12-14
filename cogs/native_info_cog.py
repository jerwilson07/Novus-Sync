"""Native informational commands. Disabled unless explicitly enabled.
Does not change membership, ranks, CP, permissions, or tenure.
"""
import logging
import os
from pathlib import Path

import discord
from discord.ext import commands
from novus_emojis import EMOJIS

GUILD_ID = 1532817291048124466
COLOR = 0xD2AA7A
LOG = logging.getLogger(__name__)
RAIDS = " ".join(EMOJIS[key] for key in ("cox", "tob", "toa_em", "tfa"))
PATHWAYS = (
    ("KC Requirements", "1 month", "Meet standard membership KC requirements."),
    ("Raid Prep Program (RPP)", "1 month", "Complete Novus-selected KC requirements and Combat Achievements."),
    ("Raid Trial", "Up to 2 weeks", "Obtain 3 unique member vouches through raids."),
)
RANK_SECTIONS = (
    ("PvM Achievements", (
        (EMOJIS["paragon"], 1537939200295444540, "Highest PvM Diary tier"),
        (EMOJIS["vanguard"], 1537939281409081354, "Intermediate PvM Diary tier"),
        (EMOJIS["challenger"], 1537939415429546045, "Entry PvM Diary tier"),
        (EMOJIS["grandmaster"], 1537939595977695315, "Grandmaster Combat Achievements"),
        (EMOJIS["master"], 1537939642366828574, "Master Combat Achievements"),
    )),
    ("Specialty Ranks", (
        (EMOJIS["raid_elder"], 1558352664167972864, "Approved raid mentor"),
    )),
    ("Membership Ranks", (
        (EMOJIS["paladin"], 1533600723273781438, "12 months"),
        (EMOJIS["knight"], 1533600636313145505, "9 months"),
        (EMOJIS["expert"], 1533600535309975675, "6 months"),
        (EMOJIS["inquisitor"], 1533600455861469205, "3 months"),
        (EMOJIS["duellist"], 1533599400427913236, "1 month"),
        (EMOJIS["squire"], 1532834507705684170, "Full membership"),
        (EMOJIS["trialmember"], 1533946244018344016, "Progressing toward full membership"),
    )),
)
WELCOME = f"""**🌍 Home World:** 346

Find teammates and select your activity notifications in <#1532828125048733777>.

**{EMOJIS['raid_elder']} Raid Academy:** Learn raids and improve your mechanics through <#1533481323883401216>.

**{EMOJIS['paragon']} PvM Diary:** Use `/diary` to track your PvM rank progress.

**{EMOJIS['pb1']} PB Leaderboard:** View records and submit PBs in <#1568280192936443934>.

**Raid Guides:** <#1545859377586511964> • <#1548732915196764261> • <#1562300923823263764>

-# PvM is split by default. FFA requires unanimous agreement before starting, with proof retained by the requester.

See you on 346!"""
ASSET_KEYS = {"reqs": "NOVUS_REQS_ART", "trial": "NOVUS_TRIAL_ART",
              "icon": "NOVUS_ICON_ART", "banner": "NOVUS_BANNER_ART"}
ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ASSETS = {"reqs": "reqs.png", "trial": "rpp.png"}
COMMANDS = frozenset({"reqs", "trial", "ranks", "welcome", "icon", "banner"})
# Reuse the canonical animated artwork already hosted by Novus Apex.
ARTWORK_URLS = {
    "icon": "https://raw.githubusercontent.com/jerwilson07/Novus-Apex/main/assets/Novus_Animated.webp",
    "banner": "https://raw.githubusercontent.com/jerwilson07/Novus-Apex/main/assets/Novus_Animated_Banner.webp",
}

def asset_for(name):
    raw = os.getenv(ASSET_KEYS.get(name, ""), DEFAULT_ASSETS.get(name, "")).strip()
    if not raw:
        return None
    path = Path(raw)
    if not path.is_absolute():
        path = ROOT / path
    return path if path.is_file() else None

def build_embed(name):
    if name == "reqs":
        e = discord.Embed(color=COLOR,
            description=f"## NOVUS | Membership Requirements\nMeet **one** of the following:\n\n**1. 200+ raid KC** {RAIDS}\n\n**2.** {EMOJIS['infernal']} or {EMOJIS['quiver']} + **100+ raid KC** {RAIDS}")
        e.description += "\n\n### Trial Membership Pathways\n" + "\n".join(
            f"- **{title}:** {duration}. {action}"
            for title, duration, action in PATHWAYS)
        e.description += "\n\n-# Use `!trial` for additional information."
        return e
    if name == "trial":
        sections = []
        for title, duration, action in PATHWAYS:
            action = action.replace("Novus-selected KC requirements and Combat Achievements", "**Novus-selected KC requirements and Combat Achievements**").replace("3 unique member vouches", "**3 unique member vouches**")
            sections.append(f"**{title}**\n-# Duration: {duration}\n{action}")
        return discord.Embed(color=COLOR, description=
            "## NOVUS | Trial Membership Pathways\n"
            "Applicants may satisfy entry requirements by completing **one** of the following pathways:\n\n"
            + "\n\n".join(sections))
    if name == "ranks":
        sections = []
        for title, entries in RANK_SECTIONS:
            sections.append("### " + title + "\n" + "\n\n".join(
                f"{emoji} <@&{role}>\n-# {description}" for emoji, role, description in entries))
        return discord.Embed(color=COLOR, description=
            "## NOVUS | Clan Ranks\n\n" + "\n\n".join(sections)
            + "\n\n-# PvM Achievement and Specialty ranks require a minimum of 3 months in Novus.")
    if name == "welcome":
        return discord.Embed(description="## NOVUS | Welcome\n\n" + WELCOME, color=COLOR)
    return discord.Embed(color=COLOR)

class NativeInfo(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.Cog.listener()
    async def on_message(self, message):
        if message.author.bot or not message.guild or message.guild.id != GUILD_ID:
            return
        if os.getenv("NOVUS_NATIVE_INFO_ENABLED", "").lower() != "true":
            return
        name = message.content.strip().lower()
        if not name.startswith("!") or name[1:] not in COMMANDS:
            return
        name = name[1:]
        allowed = {x.strip() for x in os.getenv("NOVUS_NATIVE_INFO_CHANNELS", "").split(",") if x.strip()}
        if not allowed and os.getenv("NOVUS_NATIVE_INFO_GLOBAL", "").lower() != "true":
            return
        if allowed and str(message.channel.id) not in allowed:
            return
        path = asset_for(name)
        if name in ASSET_KEYS and path is None and name not in ARTWORK_URLS:
            LOG.warning("Native info artwork not configured for %s; response withheld", name)
            return
        embed = build_embed(name)
        kwargs = {"embed": embed, "allowed_mentions": discord.AllowedMentions.none()}
        if path:
            file = discord.File(path, filename=path.name)
            embed.set_image(url=f"attachment://{path.name}")
            kwargs["file"] = file
        elif name in ARTWORK_URLS:
            embed.set_image(url=ARTWORK_URLS[name])
        await message.channel.send(**kwargs)

async def setup(bot):
    if not bot.intents.message_content:
        LOG.info("Native info commands inactive: message content intent disabled")
        return
    await bot.add_cog(NativeInfo(bot))
