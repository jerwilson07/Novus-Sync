"""Native informational commands. Disabled unless explicitly enabled.
Does not change membership, ranks, CP, permissions, or tenure.
"""
import logging
import os
from pathlib import Path

import discord
from discord.ext import commands

GUILD_ID = 1532817291048124466
COLOR = 0xD2AA7A
LOG = logging.getLogger(__name__)
RAIDS = "<:cox:1581514640800620696> <:tob:1571026918277652510> <:toa_em:1571026849654382682> <:tfa:1577916989454811240>"
PATHWAYS = (
    ("KC Requirements", "1 month", "Meet standard membership KC requirements."),
    ("Raid Prep Program (RPP)", "1 month", "Complete Novus-selected KC requirements and Combat Achievements."),
    ("Raid Trial", "Up to 2 weeks", "Obtain 3 unique member vouches through raids."),
)
RANK_SECTIONS = (
    ("PvM Achievements", (
        ("<:paragon:1537938580008206357>", 1537939200295444540, "Highest PvM Diary tier"),
        ("<:vanguard:1537938630977261638>", 1537939281409081354, "Intermediate PvM Diary tier"),
        ("<:challenger:1537948227007946913>", 1537939415429546045, "Entry PvM Diary tier"),
        ("<:grandmaster:1537938093041131631>", 1537939595977695315, "Grandmaster Combat Achievements"),
        ("<:master:1537938151161471006>", 1537939642366828574, "Master Combat Achievements"),
    )),
    ("Specialty Ranks", (
        ("<:Raid_Elder:1558658764205326376>", 1558352664167972864, "Approved raid mentor"),
    )),
    ("Membership Ranks", (
        ("<:Paladin:1533594118838681600>", 1533600723273781438, "12 months"),
        ("<:Knight:1533594022554374205>", 1533600636313145505, "9 months"),
        ("<:Expert:1533593962344874124>", 1533600535309975675, "6 months"),
        ("<:Inquisitor:1533593992724353144>", 1533600455861469205, "3 months"),
        ("<:Duellist:1533593935136686100>", 1533599400427913236, "1 month"),
        ("<:Squire:1533593757369237686>", 1532834507705684170, "Full membership"),
        ("<:trialmember:1533946766242742473>", 1533946244018344016, "Progressing toward full membership"),
    )),
)
WELCOME = """**🌍 Home World:** 346

Find teammates in <#1532828125048733777> and select your preferred activities in <#1532961221698129990> to be notified when teams form.

**<:Raid_Elder:1558658764205326376> Raid Academy:** Learn raids and improve your mechanics in <#1558346492144656465>.

**<:paragon:1537938580008206357> PvM Diary:** Use `/diary` to track your PvM rank progress.

**<:pb1:1572259759548272752> PB Leaderboard:** View records and submit PBs in <#1568280192936443934>.

**Raid Guides:** <#1545859377586511964> • <#1548732915196764261> • <#1562300923823263764>

PvM is split by default. FFA requires unanimous agreement before starting, with proof retained by the requester.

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
            description=f"## NOVUS | Membership Requirements\nMeet **one** of the following:\n\n**1. 200+ raid KC** {RAIDS}\n\n**2.** <:infernal:1578239952813293618> or <:quiver:1578239642048798720> + **100+ raid KC** {RAIDS}")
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
        e = discord.Embed(title="NOVUS | Clan Ranks", color=COLOR)
        for title, entries in RANK_SECTIONS:
            e.add_field(name=title, value="\n\n".join(
                f"{emoji} <@&{role}>\n{description}" for emoji, role, description in entries), inline=False)
        e.set_footer(text="PvM Achievement and Specialty ranks require a minimum of 3 months in Novus.")
        return e
    if name == "welcome":
        return discord.Embed(title="NOVUS | Welcome", description=WELCOME, color=COLOR)
    return discord.Embed(title=f"NOVUS | {name.title()}", color=COLOR)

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
