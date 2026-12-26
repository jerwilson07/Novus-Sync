"""Native ticket adapter, isolated pilot only. No automatic publication.

Specialized application/diary/elder workflows remain gated until their existing
review adapters have been verified. No MEE6 messages are impersonated.
"""
import asyncio
import copy
import io
import json
import hashlib
import logging
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

import discord
from novus_artwork import novus_icon_url
from novus_brand_palette import CHAMPAGNE
from weekly_claim_identity import claim_topic_matches
from discord.ext import commands
from discord import app_commands
import aiohttp
from aiohttp import web
from PIL import Image
from native_ticket_viewer_web import create_app, valid_origin

from native_ticket_policy import (
    GUILD_ID, TYPES, PANEL_TEXT, RAIDS, GENERAL_OPTIONS, CYAN, RED,
    STAFF_IDS, ROLE_IDS, ACADEMY_PROMPTS, ELDER_PROMPTS, panel_channel,
    panel_options, reviewer_roles, channel_name, ticket_topic, parse_topic,
    validate_answers, intro_color, TRANSCRIPT_CHANNEL, primary_ticket_name, raid_guide_link,
    panel_for_kind, public_panel_authorized, opening_ping_roles,
    LEGACY_ACADEMY_CHANNEL, SUPPORT_CHANNEL, SUPPORT_PANEL_ORDER,
)
from novus_logging import notice, start_logged_task, _dismiss_private, branded_title
from native_ticket_store import TicketStore
from novus_roles import MOD_CHAT_ID
from novus_live_config import LiveConfig
from native_ticket_archive import history_snapshot, archive_bytes, digest, AttachmentUnavailable

logger=logging.getLogger("WOMBot")
REOPEN_KINDS=frozenset(GENERAL_OPTIONS)|frozenset(RAIDS)
OWNER_SHAREABLE_KINDS=frozenset({"support","suggestions","feedback"})|frozenset(RAIDS)
PARTICIPANT_KINDS=OWNER_SHAREABLE_KINDS|{"report"}

def participant_actor_allowed(kind, *, staff, owner, public, add):
    return kind in PARTICIPANT_KINDS and (staff or (add and public and owner and kind in OWNER_SHAREABLE_KINDS))

def ticket_access_note(kind):
    if kind=="report":
        return "Keep discussions constructive and allow staff time to respond.\n\nStaff may invite relevant participants if necessary."
    if kind in OWNER_SHAREABLE_KINDS:
        return "Use **Add Member** to invite someone involved. They can read previous messages."
    return ""
PILOT_KINDS=frozenset(TYPES)
NO_MENTIONS=discord.AllowedMentions.none()

def panel_title_matches(title,*expected):
    """Match semantic titles across known decorative prefix revisions."""
    def normalize(value):
        return (value or "").strip().lstrip("✦✧◆◇★☆ ").strip().casefold()
    return bool(title) and normalize(title) in {normalize(value) for value in expected}


def is_staff(member):
    return isinstance(member,discord.Member) and bool({r.id for r in member.roles}&STAFF_IDS)

def panel_embed(panel):
    title,description,_=PANEL_TEXT[panel]
    # Static navigation uses champagne; PvM prestige keeps its red accent.
    accent = RED if panel in ("pvm-diary", "raid-elder") else CHAMPAGNE
    return discord.Embed(title=title,description=description,color=accent)

PUBLIC_ARTWORK_ENV={
    "pvm-diary":"NATIVE_DIARY_PANEL_IMAGE_URL",
}
# Exact original PNGs uploaded by Jeremy. Pin the Git blob identity and
# size; read back the same bytes from Discord after publication.
CONFIRMED_ARTWORK_MESSAGES={"pvm-diary":1565518684263293022}
PANEL_ARTWORK={
    "application":("reqs.png",1999005,"51503a5afa38a71537fed98bd301a1c8f9020ac4"),
    "pvm-diary":("pvm-diary.png",2277053,"0401a0c7695716f4ee6966b400a39628555cf1f7"),
}
RPP_ARTWORK=("rpp.png",2833596,"dfcd1cc34de4e42b5919eddc05117d474a649434")
ARTWORK_ROOT=Path(__file__).resolve().parents[1]

def panel_artwork(panel):
    filename,size,blob=RPP_ARTWORK if panel=="trials" else PANEL_ARTWORK[panel]
    path=ARTWORK_ROOT/filename
    if not path.is_file():
        raise ValueError(f"Original artwork missing: {filename}")
    if path.stat().st_size!=size:
        raise ValueError(f"Original artwork size mismatch: {filename}")
    data=path.read_bytes()
    if (not data.startswith(b"\x89PNG\r\n\x1a\n") or
            hashlib.sha1(f"blob {len(data)}\0".encode()+data).hexdigest()!=blob):
        raise ValueError(f"Original artwork identity mismatch: {filename}")
    return data

def panel_artwork_file(panel,data):
    return discord.File(io.BytesIO(data),filename=PANEL_ARTWORK[panel][0])


def same_artwork(original,received):
    # Discord may losslessly re-encode a PNG. Exact bytes are preferred;
    # otherwise require identical full-resolution RGBA pixels.
    if digest(original)==digest(received):
        return True
    try:
        with Image.open(io.BytesIO(original)) as a, Image.open(io.BytesIO(received)) as b:
            if a.format!="PNG" or b.format!="PNG" or a.size!=b.size or a.width*a.height>16000000:
                return False
            return a.convert("RGBA").tobytes()==b.convert("RGBA").tobytes()
    except (OSError,ValueError):
        return False


def embedded_artwork_cdn_url(message,channel_id,filename):
    """Discord may omit attachments that are referenced inline by an embed."""
    for embed in message.embeds:
        image=embed.image
        if not image:
            continue
        for value in (getattr(image,"url",None),getattr(image,"proxy_url",None)):
            if not value:
                continue
            parsed=urlsplit(str(value))
            if (parsed.scheme=="https" and parsed.netloc in ("cdn.discordapp.com","media.discordapp.net")
                    and re.fullmatch(r"/attachments/"+str(channel_id)+r"/[0-9]+/"+re.escape(filename),parsed.path)):
                return str(value)
    return None


async def fetch_embedded_artwork(url,limit):
    # Only called with the exact Discord CDN reference from our own panel.
    # No redirects, credentials or unrestricted third-party fetches.
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12)) as session:
        async with session.get(url,allow_redirects=False) as response:
            if response.status!=200:
                raise ValueError(f"Discord image CDN status {response.status}")
            if response.content_length is not None and response.content_length>limit:
                raise ValueError("Discord image exceeds verification limit")
            chunks=bytearray()
            async for chunk in response.content.iter_chunked(65536):
                chunks.extend(chunk)
                if len(chunks)>limit:
                    raise ValueError("Discord image exceeds verification limit")
            return bytes(chunks)


class ConfirmedArtworkMismatch(ValueError):
    """A complete readback proved the artwork is absent or differs."""


async def verify_public_artwork(channel,message_id,panel,original,matches,*,delays=(0,1,2,4,8)):
    # Discord hides inline attachments from message.attachments. Verify the
    # original via the embed's trusted CDN reference in that case.
    reason="unknown"
    confirmed_mismatch=False
    for delay in delays:
        confirmed_mismatch=False
        if delay:
            await asyncio.sleep(delay)
        message=await channel.fetch_message(message_id)
        if not matches(message):
            raise ValueError(f"{panel}: public panel identity mismatch")
        filename=PANEL_ARTWORK[panel][0]
        limit=max(len(original)*3,8000000)
        image_urls=[str(e.image.url) for e in message.embeds if e.image and e.image.url]
        try:
            if len(message.attachments)==1 and message.attachments[0].filename==filename:
                attachment=message.attachments[0]
                if not 0<attachment.size<=limit:
                    raise ValueError(f"{panel}: artwork attachment size outside safe bounds")
                expected=urlsplit(str(attachment.url)).path
                if not any(url=="attachment://"+filename or (expected and urlsplit(url).path==expected) for url in image_urls):
                    reason="embed image reference not yet available or differs from attachment"
                    continue
                received=await attachment.read()
            elif not message.attachments:
                url=embedded_artwork_cdn_url(message,channel.id,filename)
                if not url:
                    reason="hidden attachment has no matching Discord CDN embed image reference"
                    confirmed_mismatch=not image_urls
                    continue
                received=await fetch_embedded_artwork(url,limit)
            else:
                reason=f"unexpected attachment count or filename: {len(message.attachments)}"
                continue
        except (discord.HTTPException,aiohttp.ClientError,asyncio.TimeoutError,ValueError) as exc:
            reason=f"artwork read unavailable ({type(exc).__name__})"
            continue
        if not 0<len(received)<=limit:
            reason="artwork readback size outside safe bounds"
            continue
        if not await asyncio.to_thread(same_artwork,original,received):
            reason=f"original pixels differ (uploaded={len(original)} received={len(received)})"
            confirmed_mismatch=True
            continue
        logger.info("Native public artwork verified panel=%s message=%s bytes=%s exact=%s inline=%s",panel,message_id,len(received),digest(original)==digest(received),not message.attachments)
        return message
    error=ConfirmedArtworkMismatch if confirmed_mismatch else ValueError
    raise error(f"{panel}: published original artwork failed verification: {reason}")


async def verify_plain_application(channel,message_id,matches):
    message=await channel.fetch_message(message_id)
    if not matches(message) or message.embeds[0].image.url or message.attachments:
        raise ValueError("Application panel identity or artwork removal mismatch")
    return message


def artwork_source_url(message):
    if not (message.author.bot or message.webhook_id):
        raise ValueError("Artwork source is not a bot panel")
    urls={str(embed.image.url) for embed in message.embeds if embed.image and embed.image.url}
    urls.update(str(a.url) for a in message.attachments if (a.content_type or "").startswith("image/"))
    if len(urls)!=1:
        raise ValueError("Approved source must contain one unambiguous image")
    url=urls.pop()
    parsed=urlsplit(url)
    if parsed.scheme!="https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Approved image URL must be HTTPS")
    return url

def public_panel_embed(panel,guild,artwork_url=None,config=None):
    embed=panel_embed(panel)
    if config is not None:
        key="branding.diary_color" if panel in ("pvm-diary","raid-elder") else "branding.general_color"
        configured=int(config.values[key][1:],16)
        embed.colour=discord.Colour(CHAMPAGNE if key=="branding.general_color" and configured==CYAN else configured)
    symbol=TYPES[panel].emoji if panel in TYPES else ("🎫" if panel=="general" else TYPES["raid-elder"].emoji)
    embed.title="✦ NOVUS | "+symbol+" "+PANEL_TEXT[panel][0].removeprefix("NOVUS | ")
    if panel not in SUPPORT_PANEL_ORDER:
        embed.set_thumbnail(url=novus_icon_url(guild))
    if panel in PUBLIC_ARTWORK_ENV:
        url=artwork_url or os.environ.get(PUBLIC_ARTWORK_ENV[panel],"")
        parsed=urlsplit(url)
        local=(panel in PANEL_ARTWORK and url=="attachment://"+PANEL_ARTWORK[panel][0])
        if not local and (parsed.scheme!="https" or not parsed.hostname or parsed.username or parsed.password):
            raise ValueError(f"Approved original artwork is not configured for {panel}")
        embed.set_image(url=url)
    return embed

def intro_title(kind):
    spec=TYPES[kind]
    return "NOVUS | "+(spec.emoji+" " if spec.emoji else "")+spec.label

def intro_embed(kind,answers=()):
    spec=TYPES[kind]
    description="\n\n".join(part for part in (spec.intro,ticket_access_note(kind)) if part)
    embed=discord.Embed(title=intro_title(kind),description=description,color=intro_color(kind))
    if kind in RAIDS:
        embed.add_field(name="Raid",value=RAIDS[kind],inline=False)
    for (label,_),answer in zip(spec.fields,answers):
        if answer:
            embed.add_field(name=label,value=answer,inline=False)
    guide=raid_guide_link(kind)
    if guide:
        embed.add_field(name="Resources",value=guide,inline=False)
    return embed

def updated_ticket_intro(message, kind, bot_id, *, public=False):
    """Only replace an exact former generated opening; never touch conversation or review cards."""
    if message.author.id!=bot_id or message.webhook_id or len(message.embeds)!=1:
        return None
    original=message.embeds[0]
    if original.title!=intro_title(kind):
        return None
    expected={"novus:ticket:v1:public-diary:archive" if public and kind=="pvm-diary" else "novus:ticket:v1:archive"}
    if kind in PARTICIPANT_KINDS:
        expected.update(("novus:ticket:v1:add","novus:ticket:v1:remove"))
    controls={getattr(component,"custom_id",None) for row in message.components for component in row.children}
    if controls!=expected:
        return None
    previous_intro={
        "report":"Please describe the issue, including any members involved and relevant evidence.",
        "support":"Please describe what you need assistance with.",
        "suggestions":"Tell us your suggestion and how it could improve Novus.",
        "feedback":"Share your feedback with our staff team.",
    }.get(kind,TYPES[kind].intro)
    previous_note="Provide relevant details, screenshots or clips here. Keep discussion constructive and allow reviewers time to respond."
    if kind in OWNER_SHAREABLE_KINDS:
        previous_note+="\n\nUse **Add Member** to invite someone involved. They can read previous messages."
    elif kind=="report":
        previous_note+="\n\nStaff can invite relevant participants if needed. Ask staff before involving others."
    current=intro_embed(kind)
    if original.description not in (previous_intro+"\n\n**What happens next**\n"+previous_note,current.description):
        return None
    desired=original.copy()
    desired.description=current.description
    desired.colour=current.colour
    return desired if desired.to_dict()!=original.to_dict() else None


def ticket_owner_name(owner):
    linked=None
    try:
        with closing(sqlite3.connect("wom_multi.db")) as db:
            row=db.execute("SELECT rsn FROM links WHERE guild_id=? AND discord_id=?",
                           (owner.guild.id,owner.id)).fetchone()
            linked=row[0] if row else None
    except sqlite3.Error:
        logger.warning("Primary ticket RSN lookup unavailable; using first nickname segment",exc_info=True)
    return primary_ticket_name(linked,owner.nick,owner.name)

def participant_permissions():
    return discord.PermissionOverwrite(view_channel=True,send_messages=True,
        read_message_history=True,attach_files=True,embed_links=True,
        manage_channels=False,manage_roles=False,manage_messages=False,
        mention_everyone=False,create_public_threads=False,create_private_threads=False,
        send_messages_in_threads=False)

def diary_bot(guild,kind):
    if kind!="pvm-diary":
        return None
    configured=os.environ.get("NATIVE_DIARY_APEX_BOT_ID","")
    if not configured.isdecimal():
        raise ValueError("Apex bot identity must be explicitly configured")
    member=guild.get_member(int(configured))
    if not member or not member.bot or member.id==guild.me.id:
        raise ValueError("Configured Apex bot not available")
    return member

def ticket_overwrites(guild,owner,kind):
    if guild.me is None:
        raise ValueError("Bot membership unavailable")
    result={guild.default_role:discord.PermissionOverwrite(view_channel=False),
            owner:participant_permissions(),
            guild.me:discord.PermissionOverwrite(view_channel=True,send_messages=True,
                read_message_history=True,attach_files=True,embed_links=True,
                manage_channels=True,manage_roles=True,manage_messages=True)}
    apex=diary_bot(guild,kind)
    if apex:
        result[apex]=discord.PermissionOverwrite(view_channel=True,send_messages=True,
            read_message_history=True,attach_files=True,embed_links=True,
            manage_channels=False,manage_roles=False,create_public_threads=False,create_private_threads=False)
    for rid in reviewer_roles(kind):
        role=guild.get_role(rid)
        if role is None:
            raise ValueError("Required reviewer role unavailable")
        result[role]=discord.PermissionOverwrite(view_channel=True,send_messages=True,
            read_message_history=True,attach_files=True,embed_links=True)
    return result

def privacy_ok(channel,owner,kind,participants=(),*,departed_owner_id=None):
    # A missing owner is acceptable only for the explicit staff archive path,
    # after Discord confirms Unknown Member. All remaining privacy rules apply.
    if owner is None:
        if type(departed_owner_id) is not int or departed_owner_id<=0:
            return False
        owner_id=departed_owner_id
    else:
        if departed_owner_id is not None:
            return False
        owner_id=owner.id
    guild=channel.guild
    if guild.me is None or not guild.chunked or channel.category_id!=TYPES[kind].category:
        return False
    if (channel.overwrites_for(guild.default_role).view_channel is not False
            or channel.permissions_for(guild.default_role).view_channel):
        return False
    if owner is not None and (not channel.permissions_for(owner).view_channel or not channel.permissions_for(owner).send_messages):
        return False
    required=reviewer_roles(kind)
    for rid in required:
        role=guild.get_role(rid)
        if role is None or not channel.permissions_for(role).view_channel or not channel.permissions_for(role).send_messages:
            return False
    participants=set(participants)
    try:
        apex=diary_bot(guild,kind)
    except ValueError:
        return False
    if apex and (not channel.permissions_for(apex).view_channel or not channel.permissions_for(apex).send_messages):
        return False
    allowed=set(required)|participants|({apex.id} if apex else set())
    # Explicit overwrites may grant only the owner, bot and reviewer roles.
    for target,overwrite in channel.overwrites.items():
        if overwrite.view_channel is True and target.id not in allowed|{owner_id,guild.me.id}:
            return False
    for member in guild.members:
        if member.id in (owner_id,guild.me.id,guild.owner_id) or member.guild_permissions.administrator:
            continue
        authorized=member.id in participants or (apex is not None and member.id==apex.id) or bool({r.id for r in member.roles}&required)
        if channel.permissions_for(member).view_channel != authorized:
            return False
    return True

class RequestModal(discord.ui.Modal):
    def __init__(self,cog,kind,panel_message_id,actor_id):
        super().__init__(title=TYPES[kind].label,timeout=300)
        self.cog=cog
        self.kind=kind
        self.panel_message_id=panel_message_id
        self.actor_id=actor_id
        prompts=ACADEMY_PROMPTS if kind in RAIDS else ELDER_PROMPTS if kind=="raid-elder" else ()
        for index,(label,required) in enumerate(TYPES[kind].fields):
            self.add_item(discord.ui.TextInput(label=label[:45],required=required,
                placeholder=prompts[index][:100] if prompts else None,
                style=discord.TextStyle.paragraph,max_length=900))
    async def on_submit(self,interaction):
        if interaction.user.id!=self.actor_id:
            await interaction.response.send_message("This form is not yours.",ephemeral=True)
            return
        try:
            answers=validate_answers(self.kind,[item.value for item in self.children])
        except ValueError:
            await interaction.response.send_message("Complete all required fields.",ephemeral=True)
            return
        await self.cog.create_ticket(interaction,self.kind,self.panel_message_id,answers)

STANDARD_TITLES = frozenset(("NOVUS | The Standard", "✦ NOVUS | The Standard"))
STANDARD_INTRO = ("Novus is a **PvM-first, social-second clan** built on high-quality gameplay, continuous improvement and mutual respect. We value skill, accountability and teamwork without ego or unnecessary drama.\n\n"
    "Leave your ego at the door, respect your teammates and always strive to improve.\n\n"
    "Explore our standards and membership pathways below.\n\n🌍 **Home World:** 346")
ROSTER_TITLES = frozenset(("NOVUS | Leadership & Staff", "✦ NOVUS | Leadership & Staff"))
STANDARD_LEGACY_CONTROLS = {"novus:standard:v1:"+k for k in ("requirements","trials","ranks","diary")}
STANDARD_SELECT_ID = "novus:standard:v2:navigate"
STANDARD_OPTIONS = (
    ("rules", "Rules"),
    ("requirements", "Membership Requirements"),
    ("trials", "Trial Pathways"),
    ("ranks", "Ranking System"),
    ("diary", "PvM Diary"),
)


COMMUNITY_RULES_DESCRIPTION = "Novus is a PvM-first, social-second clan built on high-quality gameplay, continuous improvement and mutual respect. We value skill, accountability and teamwork without ego or unnecessary drama.\n\n**Our Culture**\nLeave your ego at the door. Confidence and friendly banter are welcome; elitism, gatekeeping, belittling others and unnecessary drama are not. Accept constructive feedback, own your mistakes and respect your teammates' time.\n\n**Game Integrity**\nFollow Jagex's rules. Botting, RWT, cheating and promoting prohibited activities are not tolerated. Scamming, luring or intentionally deceiving members will result in **immediate removal**.\n\n**PvM & Splits**\nAll PvM is split by default. FFA requires unanimous agreement before the activity begins, including Ironmen. The requesting player must retain proof of agreement.\nArrive prepared, bring appropriate gear and play to the best of your ability. No intentional griefing, flaming, raging or excessive blaming.\n\n**Respect & Communication**\nNo harassment, discrimination, personal attacks, stalking or intimidation. Racism, slurs and hate speech may result in immediate removal or a permanent ban. Keep personal disputes and divisive political discussions out of Novus.\n\n**Discord & Voice Channels**\nUse designated channels for conversations, LFG and media. No spam, excessive pings or unapproved advertising. Respect others in voice chat; minimize background noise, talking over others and disruptions during PvM.\n\n**Item Loans**\nLoans are at the lender's own risk. Full-value collateral and supporting evidence are strongly encouraged.\n\n**Membership & Tenure**\nConfirmed departures reset tenure. Rejoining within 48 hours restores prior eligible tenure, excluding time outside Novus; later returns start from the latest rejoin. Confirmed name changes preserve tenure. Reinstatement is at staff discretion.\n\n**Disciplinary Process**\nWarnings, temporary restrictions or removal may be issued based on the severity and recurrence of misconduct. Staff reserve the right to address behavior that negatively impacts the community, even if not explicitly listed above.\n\n**Earn your achievements. Respect your teammates. Enjoy the game.**"

def community_rules_embed():
    return discord.Embed(title="✦ NOVUS | Code of Conduct",
                         description=COMMUNITY_RULES_DESCRIPTION,color=CHAMPAGNE)

def standard_menu_current(message):
    return any(
        getattr(component,"custom_id",None)==STANDARD_SELECT_ID
        and [(option.value,option.label) for option in getattr(component,"options",())] == list(STANDARD_OPTIONS)
        for row in message.components for component in row.children)


# Confirmed prestige sprites from the Council proposal; display only.
_PRESTIGE_SPRITES = (
    ("Templar", "iVBORw0KGgoAAAANSUhEUgAAADQAAAA0CAYAAADFeBvrAAABd0lEQVR4nO1aOw7CMAxNql4AiQswwMDFWJDY4AxlQ2LhCowcgGMwwMAFkLhBy+yXKK7VSriW3xY1H786lp+txMCjg3HsseZv6yvh5urhhLQjdx/JnW3blnysquQf4B5k/fv7IB8Xs7VovfR8cx5yQtrBxlCHWQA3gB0wZhC3652Md5stPVx4XvAYmhjMEaq5Ca/DnJnxGcmUcc4z5yEnpB11EGqn5758x1GrnS5nMsa8w2F1pDGTsY/Yb85DTkg7Yhio3QLfI5D2FAbZY85DTkg7Ei03gnbjegqimJLaY85DTkg72HoItVQGxZhBZLRdMdPg+ZyWNOchJ6QddYA8sDp+ilqq69he8yBgvRNjBeMkpr0vNymYIyTuyy0b+g8wxmKU9RTSeofun2o578tNG+YI9XkzQG45p6WWDb3jWPNjzHD1TkZL+juFScMcITYPBUbrIZ6hnDcwZnrUW6K3QeY85IS0Q/p2rQ+4vtvQ93NFmPOQE9KOH4m7c+ONItIHAAAAAElFTkSuQmCC"),
    ("Sovereign", "iVBORw0KGgoAAAANSUhEUgAAADQAAAA0CAYAAADFeBvrAAABfklEQVR4nO2asW0DMQxFqYMXCJAFXNiFx8gAKbNCGgPp7BnszoCbrJAyA2SMFE6RBQxkg5Nr/jNIMWp4BF8n6yjdN0kcxbtCOlWZL0Z76/Wm/QbFeHakIO/ci0cWwxUiutaRjYdB/k9+/77ZePmwEa8fR75+KQOMJybsl3AeSkHeWWgX/Owf2Xh1sOWMNo85hTmD+xNdxfXDeSgFeUfNofWRx+yF5Jj+/Phi4+eXJ3EewZzB/TXCeSgFeacQ1G7/qKVETu9nNn573ZrsrbVkOA+lIO9McghjVnsuWM87iGZ/2WEtyffHnA7noRTknUktZ80ZRMuJXnutlgznoRTknQVBX2t9vIq95d7zTq/9nfNR9uVmRThB5t421k4N5x3cg62o2Wv74/rhPJSCvNPSIWBRjOeThr6ZmENIw/r5jnXWhBNk7LIRkZID2nOj4bmCmO4xnIdSkHfU90MaWh8Pz/w4X6vcZ7MSzkMpyDudEUtE9u/ber+/EwnnoRTknRsnvYI+IKo71wAAAABJRU5ErkJggg=="),
    ("Ascendant", "iVBORw0KGgoAAAANSUhEUgAAADQAAAA0CAYAAADFeBvrAAABgUlEQVR4nO1aMU4DQQzcPZEHIPGBFKHIT3gJDVI6IjrapENKky9Q8gAKHkERFPEBJH5wS+250845d0g+y9NZe2vvnG3Z59ucOApZzwN0aDDKXjPhQUwgCFlHXzyKGC4Q0aW0Qm6azjtBnZgT1fW2lfpzbkBGc1KfOw8FIeu4Yg98bW+EvNrRdyBy4vv3Uywur9fVOoM5g/ZT+qkad+ehIGQdNIdu9zJmT6ke05gziJfjQcib+wchY86gfQZ3HgpC1pHTyF6qp84ImeUM26/tJd15KAhZRyeHMGaxLiyePqoK317fhcxyhu2/Oz8LebWTdQlz2p2HgpB1dHo52kvtp60zbP8Gzsd6SXceCkLWoZ7LdRSQ3g7B6pTWXoq53MzgjtAFc7n6N762zmjtx1xu7nBHaMj/UVEZTo/j5mYMA/THP9ZZwx2hS+4YVLst7MWw92LrPVCd0Z2HgpB10F6Ogc3xsPfC9VLqczYt3HkoCFnHFHfdtPfb/vX+nTsPBSHr+AMVi38+AUs63gAAAABJRU5ErkJggg=="),
)

def prestige_teaser_artwork():
    import base64
    from PIL import ImageDraw, ImageFont
    canvas=Image.new("RGBA",(480,100),(0,0,0,0))
    draw=ImageDraw.Draw(canvas)
    font=ImageFont.load_default(size=20)
    for i,(name,encoded) in enumerate(_PRESTIGE_SPRITES):
        sprite=Image.open(io.BytesIO(base64.b64decode(encoded))).convert("RGBA")
        sprite=sprite.crop(sprite.getbbox())
        sprite.thumbnail((48,48),Image.Resampling.NEAREST)
        x=80+160*i
        canvas.alpha_composite(sprite,(x-sprite.width//2,8+(48-sprite.height)//2))
        draw.text((x,72),name,fill="#D2AA7A",font=font,anchor="mm")
    out=io.BytesIO()
    canvas.save(out,format="PNG")
    return out.getvalue()


class StandardInfoView(discord.ui.View):
    """Persistent informational navigation; no ticket or role mutations."""
    def __init__(self,cog):
        super().__init__(timeout=None)
        self.cog=cog
        menu=discord.ui.Select(custom_id=STANDARD_SELECT_ID,placeholder="Explore Novus",
            min_values=1,max_values=1,
            options=[discord.SelectOption(label=label,value=key,default=False,
                emoji="<:paragon:1537938580008206357>" if key=="diary" else "<:Duellist:1533593935136686100>" if key=="ranks" else None)
                for key,label in STANDARD_OPTIONS])
        async def callback(interaction):
            values=(interaction.data or {}).get("values",[])
            if not isinstance(values,list) or len(values)!=1 or values[0] not in dict(STANDARD_OPTIONS):
                return await interaction.response.send_message("This option is unavailable.",ephemeral=True)
            await self.show_info(interaction,values[0])
        menu.callback=callback
        self.add_item(menu)

    async def show_info(self,interaction,kind):
        if (not self.cog.public_enabled or interaction.guild_id!=GUILD_ID
                or interaction.channel_id!=panel_channel("application")
                or not interaction.message or interaction.message.id!=self.cog.standard_message_id
                or interaction.message.author.id!=self.cog.bot.user.id):
            return await interaction.response.send_message("This panel is unavailable.",ephemeral=True)
        guild=interaction.guild
        from ranking_guide import guide_channel,read_guide,embed_batches,TRIAL_CP_TEXT
        if kind=="ranks":
            await interaction.response.edit_message(view=StandardInfoView(self.cog),allowed_mentions=NO_MENTIONS)
            try:
                channel,embeds=await read_guide(guild)
                for batch in embed_batches(embeds):
                    await interaction.followup.send(embeds=batch,ephemeral=True,allowed_mentions=NO_MENTIONS)
            except Exception:
                logger.warning("Ranking guide render unavailable")
                await interaction.followup.send("The ranking guide is being updated. Please try again shortly.",ephemeral=True,allowed_mentions=NO_MENTIONS)
            return
        def icon(name):
            matches=[e for e in guild.emojis if e.name.casefold()==name.casefold()]
            return (str(matches[0])+" ") if len(matches)==1 else ""
        filename=None
        if kind=="rules":
            embed=community_rules_embed()
        elif kind=="requirements":
            embed=discord.Embed(title="NOVUS | Membership Requirements",color=CHAMPAGNE,description=(
                "**Raid Killcount**\n"
                "Meet one of the following:\n"
                "• 200+ total raid KC\n"
                "• Infernal Cape or Dizana's Quiver + 100+ total raid KC\n"
                "\n"
                "**Main Account Equipment**\n"
                "• **(1/2):** Full Oathplate or Torva Armour\n"
                "• **(2/4):** Dragon Claws, Zaryte Crossbow, Voidwaker, Burning Claws\n"
                "• **(2/4):** Elder Maul, Tonalztics of Ralos, Dragon Warhammer + Avernic Defender, Bandos Godsword\n"
                "• **(1/4):** Twisted Bow, Scythe of Vitur, Tumeken's Shadow, Obligator\n"
                "• **(1/2):** Toxic Blowpipe or Ascension Crossbows\n"
                "• Full Elite Void with all three helmets\n"
                "• Necklace of Anguish, Amulet of Torture, Tormented Bracelet, Ultor Ring\n"
                "• Rigour, Augury, Double Death Charge\n"
                "\n"
                "**Ironman Equipment**\n"
                "• **(1/3):** Full Torva, Bandos or Blood Moon Armour\n"
                "• **(1/4):** Dragon Claws, Zaryte Crossbow, Voidwaker, Burning Claws\n"
                "• **(1/4):** Elder Maul, Tonalztics of Ralos, Dragon Warhammer, Bandos Godsword\n"
                "• **(1/4):** Trident of the Swamp, Sanguinesti Staff, Eye of Ayak, Zorya's Tome\n"
                "• **(1/2):** Toxic Blowpipe or Ascension Crossbows\n"
                "• Full Elite Void with all three helmets, Imbued Mage Arena II Cape\n"
                "• Necklace of Anguish, Amulet of Torture, Tormented Bracelet, Lightbearer\n"
                "\n"
                "**Trial Membership Pathways**\n"
                "• **KC Requirements:** 1 month to meet membership requirements.\n"
                "• **Raid Prep Program:** 1 month to complete the mentorship program.\n"
                "• **Raid Trial:** 2 weeks to obtain 3 unique member vouches.\n"
                "\n"
                "Use `!trial` for additional information."
            ))
            filename="reqs.png"
        elif kind=="trials":
            pathways=(
                ("KC Requirements","1 Month","Meet our standard membership KC requirements."),
                ("Raid Prep Program (RPP)","1 Month","Complete **Novus-selected KC requirements and Combat Achievements.**"),
                ("Raid Trial","Up to 2 Weeks","Obtain **vouches from 3 different Novus members** through raids."))
            embed=discord.Embed(title="NOVUS | Trial Membership Pathways",color=CHAMPAGNE,
                description="Applicants may satisfy entry requirements by completing **one** of the following pathways:\n\n"+
                "\n\n".join(f"**{title}**\nDuration: {duration}\n{body}" for title,duration,body in pathways))
            filename="rpp.png"
        elif kind=="ranks":
            from cogs.tasks_cog import PROMOTION_THRESHOLDS
            lines=[]
            for name,months in reversed(PROMOTION_THRESHOLDS):
                rank=guild.get_role(ROLE_IDS[name])
                label=rank.name if rank else name.title()
                duration="Upon full membership" if months==0 else f"{months} month"+("s" if months!=1 else "")
                lines.append(f"{icon(name)}**{label}:** {duration}")
            embed=discord.Embed(title="NOVUS | Ranking System Preview",color=CHAMPAGNE,
                description="Clan tenure ranks are currently based on your in-game clan join date.\n\n"+"\n".join(lines)+
                "\n\n**✦ Coming Soon**\nA new era of Novus progression. Earn **Novus Points (NP)** through PvM achievements and contributions, and work toward three new ranks:\n\n**Templar · Sovereign · Ascendant**\n\n*Preview only. Current rank requirements remain in effect.*")
        else:
            binding=self.cog.public_panels.get("pvm-diary")
            target=f"https://discord.com/channels/{GUILD_ID}/{binding[0]}/{binding[1]}" if binding else f"https://discord.com/channels/{GUILD_ID}/{panel_channel('pvm-diary')}"
            embed=discord.Embed(title="NOVUS | PvM Diary",color=RED,
                description="\n".join(icon(n)+f"**{n.title()}**" for n in ("challenger","vanguard","paragon"))+
                f"\n\nUse `/diary` to view your qualifying times and eligibility.\n\n[Open a PvM Diary Application]({target}) once eligible for a tier.")
            filename="pvm-diary.png"
        if kind in ("requirements","trials") and guide_channel(guild) is not None:
            embed.description+="\n\n**From the January 1 NP launch:** "+TRIAL_CP_TEXT+" See **Ranking System** in this menu."
        # Acknowledge the component by replacing its view with an unselected
        # menu. Keep the information private in a followup, not on the panel.
        await interaction.response.edit_message(view=StandardInfoView(self.cog),
            allowed_mentions=NO_MENTIONS)
        if kind=="ranks":
            data=await asyncio.to_thread(prestige_teaser_artwork)
            embed.set_image(url="attachment://novus-prestige-preview.png")
            await interaction.followup.send(embed=embed,file=discord.File(io.BytesIO(data),filename="novus-prestige-preview.png"),
                ephemeral=True,allowed_mentions=NO_MENTIONS)
        elif filename:
            artwork_key={"requirements":"application","trials":"trials","diary":"pvm-diary"}[kind]
            try:
                data=await asyncio.to_thread(panel_artwork,artwork_key)
            except (OSError,ValueError):
                logger.exception("Native Standard artwork withheld kind=%s",kind)
                await interaction.followup.send(embed=embed,ephemeral=True,allowed_mentions=NO_MENTIONS)
                return
            embed.set_image(url="attachment://"+filename)
            await interaction.followup.send(embed=embed,file=discord.File(io.BytesIO(data),filename=filename),
                ephemeral=True,allowed_mentions=NO_MENTIONS)
        else:
            await interaction.followup.send(embed=embed,ephemeral=True,allowed_mentions=NO_MENTIONS)

class PanelView(discord.ui.View):
    def __init__(self,cog,panel,raid_emojis=None):
        super().__init__(timeout=None)
        self.cog=cog
        self.panel=panel
        options=panel_options(panel)
        if len(options)>1:
            menu=discord.ui.Select(custom_id=f"novus:ticket:v1:{panel}",
                placeholder=PANEL_TEXT[panel][2],
                options=[discord.SelectOption(
                    label=RAIDS[k] if k in RAIDS else TYPES[k].label,
                    value=k,description=None if k in RAIDS else TYPES[k].description,
                    emoji=TYPES[k].emoji or None)
                    for k in options])
            async def choose(interaction):
                kind=menu.values[0]
                # A modal must be the initial interaction response; reset the
                # public menu separately after the original action is acknowledged.
                message=interaction.message
                reset=self.cog.authorized(interaction,kind,getattr(message,"id",None)) or (
                    message is not None and interaction.guild_id==GUILD_ID
                    and self.cog.public_enabled
                    and interaction.channel_id==panel_channel(self.panel)
                    and self.cog.public_panels.get(self.panel)==(interaction.channel_id,message.id)
                    and message.author.id==self.cog.bot.user.id and not message.webhook_id)
                await self.choose(interaction,kind)
                if reset and message is not None:
                    try:
                        await message.edit(view=PanelView(self.cog,self.panel),
                            allowed_mentions=NO_MENTIONS)
                    except discord.HTTPException:
                        logger.warning("Ticket menu reset failed message=%s",message.id,exc_info=True)
            menu.callback=choose
            self.add_item(menu)
        else:
            button=discord.ui.Button(label=PANEL_TEXT[panel][2],
                style=discord.ButtonStyle.success,
                custom_id=f"novus:ticket:v1:{panel}",emoji=TYPES[options[0]].emoji or None)
            async def apply(interaction):
                await self.choose(interaction,options[0])
            button.callback=apply
            self.add_item(button)

    async def choose(self,interaction,kind):
        message_id=getattr(interaction.message,"id",None)
        if not self.cog.authorized(interaction,kind,message_id):
            if kind in RAIDS or kind in ("raid-elder","pvm-diary"):
                await interaction.response.send_message("This option is reserved for full Novus members.",ephemeral=True)
            else:
                await interaction.response.send_message("This ticket option is unavailable.",ephemeral=True)
            return
        if TYPES[kind].fields:
            await interaction.response.send_modal(RequestModal(self.cog,kind,message_id,interaction.user.id))
        else:
            await self.cog.create_ticket(interaction,kind,message_id,())

class ParticipantSelect(discord.ui.View):
    def __init__(self,cog,actor_id,channel_id,add):
        super().__init__(timeout=120)
        self.cog=cog
        self.actor_id=actor_id
        self.channel_id=channel_id
        self.add=add
        selector=discord.ui.UserSelect(placeholder="Select a member",min_values=1,max_values=1)
        async def select(interaction):
            if interaction.user.id!=self.actor_id or interaction.channel_id!=self.channel_id:
                await interaction.response.send_message("This selection is not yours.",ephemeral=True)
                return
            await self.cog.change_participant(interaction,selector.values[0].id,self.add)
            self.stop()
            if interaction.message and interaction.message.flags.ephemeral:
                start_logged_task(_dismiss_private(interaction.message),name="native-participant-selection-dismiss")
        selector.callback=select
        self.add_item(selector)

class ArchiveConfirmation(discord.ui.View):
    def __init__(self,cog,actor_id,channel_id):
        super().__init__(timeout=90)
        self.cog=cog
        self.actor_id=actor_id
        self.channel_id=channel_id
    @discord.ui.button(label="Confirm",style=discord.ButtonStyle.danger)
    async def confirm(self,interaction,button):
        if interaction.user.id!=self.actor_id or interaction.channel_id!=self.channel_id:
            await interaction.response.send_message("This confirmation is not yours.",ephemeral=True)
            return
        self.stop()
        await self.cog.archive_ticket(interaction)
    @discord.ui.button(label="Cancel",style=discord.ButtonStyle.secondary)
    async def cancel(self,interaction,button):
        if interaction.user.id!=self.actor_id:
            await interaction.response.send_message("This confirmation is not yours.",ephemeral=True)
            return
        self.stop()
        await interaction.response.edit_message(content="Cancelled.",view=None)

class ArchiveView(discord.ui.View):
    def __init__(self,cog,number=None,reopen=True):
        super().__init__(timeout=None)
        self.cog=cog
        if not reopen:
            self.remove_item(self.reopen)
        if number is not None and cog.viewer_origin:
            self.add_item(discord.ui.Button(label="View Transcript",style=discord.ButtonStyle.link,
                url=f"{cog.viewer_origin}/tickets/{number}"))
    @discord.ui.button(label="Reopen Ticket",style=discord.ButtonStyle.success,
                       custom_id="novus:ticket:v1:reopen")
    async def reopen(self,interaction,button):
        await self.cog.reopen_ticket(interaction)

class TicketControlView(discord.ui.View):
    def __init__(self,cog,kind=None,*,public_diary=False):
        super().__init__(timeout=None)
        self.cog=cog
        # A separate Sync-authored persistent component identifies a real
        # production diary handoff to Apex without relying on a mutable topic.
        if public_diary:
            self.archive.custom_id="novus:ticket:v1:public-diary:archive"
        # kind=None registers all persistent callbacks; actual ticket views are scoped.
        if kind is not None and kind not in PARTICIPANT_KINDS:
            self.remove_item(self.add)
            self.remove_item(self.remove)
    @discord.ui.button(label="Add Member",style=discord.ButtonStyle.secondary,
                       custom_id="novus:ticket:v1:add")
    async def add(self,interaction,button):
        await self.cog.open_participant_select(interaction,True)
    @discord.ui.button(label="Remove Member",style=discord.ButtonStyle.secondary,
                       custom_id="novus:ticket:v1:remove")
    async def remove(self,interaction,button):
        await self.cog.open_participant_select(interaction,False)

    @discord.ui.button(label="Transcript & Delete",style=discord.ButtonStyle.danger,
                       custom_id="novus:ticket:v1:archive")
    async def archive(self,interaction,button):
        await self.cog.open_archive_confirmation(interaction)

class NativeTicketCog(commands.Cog):
    def __init__(self,bot,owner_id,panel_ids,store,pilot_channel_id):
        self.bot=bot
        self.owner_id=owner_id
        self.panel_ids=panel_ids
        self.pilot_channel_id=pilot_channel_id
        self.production=not bool(pilot_channel_id)
        self.release_channel_id=MOD_CHAT_ID
        # Public creation is a separate explicit gate; never infer it from
        # pilot activation, a panel title, or a channel topic.
        self.public_enabled=os.environ.get("NATIVE_TICKET_PUBLIC_ENABLED")=="true"
        self.public_grants_enabled=os.environ.get("NATIVE_TICKET_PUBLIC_GRANTS_ENABLED")=="true"
        self.public_panels=store.public_panels()
        self.panel_lock=asyncio.Lock()
        self.store=store
        self.views=[]
        self.standard_message_id=None
        self.viewer_origin=None
        self.viewer_runner=None
        self.dink_pilot_guild=None
    async def cog_load(self):
        if os.environ.get("NATIVE_TRANSCRIPT_VIEWER_ENABLED")=="true":
            origin=valid_origin(os.environ["NATIVE_TRANSCRIPT_ORIGIN"])
            app=create_app(origin,os.environ["NATIVE_TRANSCRIPT_CLIENT_ID"],
                os.environ["NATIVE_TRANSCRIPT_CLIENT_SECRET"],self.viewer_authorize,self.viewer_archive)
            if os.environ.get("DINK_PILOT_ENABLED")=="true":
                try:
                    from dink_pilot_sync import attach_pilot
                    self.dink_pilot_guild=attach_pilot(self.bot,app,os.environ)
                except Exception as exc:
                    logger.warning("Dink pilot attachment withheld: %s",type(exc).__name__)
            if os.environ.get("CP_CONNECTIVITY_PILOT_ENABLED")=="true":
                try:
                    from cp_connectivity_probe import attach_probe
                    attach_probe(self.bot,app,os.environ)
                except Exception:
                    logger.warning("CP connectivity pilot attachment withheld")
            if os.environ.get("CP_COHORT_PILOT_ENABLED")=="true":
                try:
                    from cp_cohort_pilot import attach_cohort
                    attach_cohort(self.bot,app,os.environ)
                except Exception:
                    logger.warning("CP cohort pilot attachment withheld")
            if os.environ.get("CP_REJOIN_EXPORT_ENABLED")=="true":
                try:
                    from cp_rejoin_export import attach_rejoin_export
                    attach_rejoin_export(self.bot,app,os.environ)
                except Exception:
                    logger.warning("CP rejoin evidence export withheld")
            if os.environ.get("NOVUS_RECOVERY_EXCHANGE_ENABLED")=="true":
                try:
                    from contributions_recovery_exchange import attach_sync
                    attach_sync(self.bot,app,os.environ)
                    logger.info("NOVUS reciprocal recovery exchange attached; encrypted scoped transfer only")
                except Exception as exc:
                    logger.warning("NOVUS reciprocal recovery attachment withheld reason=%s",type(exc).__name__)
            runner=web.AppRunner(app,access_log=None)
            await runner.setup()
            try:
                await web.TCPSite(runner,"0.0.0.0",int(os.environ.get("NATIVE_TRANSCRIPT_PORT","8093"))).start()
            except BaseException:
                await runner.cleanup()
                raise
            self.viewer_runner=runner
            self.viewer_origin=origin
        controls=TicketControlView(self)
        self.bot.add_view(controls)
        self.views.append(controls)
        public_diary=TicketControlView(self,"pvm-diary",public_diary=True)
        self.bot.add_view(public_diary)
        self.views.append(public_diary)
        archive=ArchiveView(self)
        self.bot.add_view(archive)
        self.views.append(archive)
        for panel,message_id in self.panel_ids.items():
            view=PanelView(self,panel)
            self.bot.add_view(view,message_id=message_id)
            self.views.append(view)
        if self.public_enabled:
            standard=StandardInfoView(self)
            self.bot.add_view(standard)
            self.views.append(standard)
            for panel,(channel_id,message_id) in self.public_panels.items():
                if channel_id!=panel_channel(panel):
                    if panel in ("academy","raid-elder") and channel_id==LEGACY_ACADEMY_CHANNEL:
                        continue  # Verified migration runs on_ready.
                    raise ValueError("Public panel binding has wrong destination")
                view=PanelView(self,panel)
                self.bot.add_view(view,message_id=message_id)
                self.views.append(view)
    async def cog_unload(self):
        for view in self.views:
            view.stop()
        if self.viewer_runner:
            await self.viewer_runner.cleanup()
        if self.dink_pilot_guild:
            self.bot.tree.remove_command("dinksetup",guild=self.dink_pilot_guild)
    def is_pilot_request(self,interaction,kind,message_id):
        return (type(message_id) is int and message_id>0 and kind in PILOT_KINDS and interaction.guild_id==GUILD_ID
                and interaction.user.id==self.owner_id
                and interaction.channel_id==self.pilot_channel_id
                and self.panel_ids.get(panel_for_kind(kind))==message_id)

    def authorized(self,interaction,kind,message_id):
        if self.is_pilot_request(interaction,kind,message_id):
            return True
        member=interaction.user
        channel=interaction.channel
        return (isinstance(member,discord.Member) and isinstance(channel,discord.TextChannel)
                and public_panel_authorized(kind,interaction.guild_id,channel.id,message_id,self.public_panels,
                    enabled=self.public_enabled,bot=member.bot,can_view=channel.permissions_for(member).view_channel,
                    role_ids={role.id for role in member.roles}))

    async def record_in_scope(self,record):
        if not record:
            return False
        return record.owner_id==self.owner_id or await asyncio.to_thread(self.store.is_public_ticket,record.number)

    async def production_ticket_owner(self,channel,kind):
        # A verified persisted production-origin ticket, never a pilot or
        # topic-only match, is required before any real role mutation.
        if not self.public_grants_enabled:
            return None
        owner=await self.verified_owner(channel,kind)
        if not owner:
            return None
        record=await asyncio.to_thread(self.store.by_channel,channel.id)
        if not record or record.state!="open" or record.kind!=kind or record.owner_id!=owner.id:
            return None
        return owner if await asyncio.to_thread(self.store.is_public_ticket,record.number) else None

    async def public_request_owner(self,guild,interaction,kind,message_id):
        if not self.public_enabled or not guild or guild.id!=GUILD_ID or not guild.chunked:
            raise ValueError("Public creation is disabled")
        panel=panel_for_kind(kind)
        channel=await guild.fetch_channel(panel_channel(panel))
        owner=await guild.fetch_member(interaction.user.id)
        if (not isinstance(channel,discord.TextChannel) or interaction.channel_id!=channel.id
                or not public_panel_authorized(kind,guild.id,channel.id,message_id,self.public_panels,
                    enabled=self.public_enabled,bot=owner.bot,can_view=channel.permissions_for(owner).view_channel,
                    role_ids={role.id for role in owner.roles})):
            raise ValueError("Public panel access not verified")
        message=await channel.fetch_message(message_id)
        if (message.author.id!=guild.me.id or message.webhook_id
                or not any(getattr(c,"custom_id",None)==f"novus:ticket:v1:{panel}" and not getattr(c,"disabled",True)
                           for row in message.components for c in row.children)):
            raise ValueError("Public panel identity not verified")
        return owner

    async def private_pilot_channel(self,guild):
        if guild.id!=GUILD_ID or not guild.chunked:
            raise ValueError("Guild membership unavailable")
        if self.pilot_channel_id in {panel_channel(p) for p in PANEL_TEXT}:
            raise ValueError("Pilot cannot use public panel channels")
        ch=await guild.fetch_channel(self.pilot_channel_id)
        if not isinstance(ch,discord.TextChannel) or ch.permissions_for(guild.default_role).view_channel:
            raise ValueError("Private pilot channel required")
        owner=await guild.fetch_member(self.owner_id)
        if owner.bot or not ch.permissions_for(owner).view_channel:
            raise ValueError("Pilot applicant must be able to view the test channel")
        for member in guild.members:
            if member.id not in (self.owner_id,guild.me.id) and not member.guild_permissions.administrator and not is_staff(member) and ch.permissions_for(member).view_channel:
                raise ValueError("Unexpected pilot channel viewer")
        return ch

    async def refresh_pilot_academy(self,guild,channel):
        message_id=self.panel_ids.get("academy")
        if not message_id:
            return
        message=await channel.fetch_message(message_id)
        if message.author.id!=guild.me.id or not any(panel_title_matches(e.title,PANEL_TEXT["academy"][0]) for e in message.embeds):
            raise ValueError("Academy pilot panel identity mismatch")
        menus=[c for row in message.components for c in row.children
               if getattr(c,"custom_id",None)=="novus:ticket:v1:academy"]
        if len(menus)!=1:
            raise ValueError("Academy pilot menu identity mismatch")
        desired=panel_options("academy")
        actual=tuple(o.value for o in menus[0].options)
        if actual==desired and all(str(o.emoji)==TYPES[o.value].emoji for o in menus[0].options):
            return
        if set(actual)!=set(desired) or len(actual)!=len(desired):
            raise ValueError("Unexpected academy pilot options")
        view=PanelView(self,"academy")
        await message.edit(view=view,allowed_mentions=NO_MENTIONS)
        fresh=await channel.fetch_message(message_id)
        updated=[c for row in fresh.components for c in row.children
                 if getattr(c,"custom_id",None)=="novus:ticket:v1:academy"]
        if len(updated)!=1 or tuple(o.value for o in updated[0].options)!=desired:
            raise ValueError("Academy pilot order readback mismatch")
        self.bot.add_view(view,message_id=message_id)
        self.views.append(view)
        logger.info("Native academy pilot dropdown updated and verified message=%s order=%s",message_id,",".join(desired))

    async def refresh_open_pilot_tickets(self,guild):
        # Only persisted, currently open pilot tickets. Never rename legacy MEE6 channels.
        records=await asyncio.to_thread(self.store.open_for_owner,self.owner_id)
        for record in records:
            if await asyncio.to_thread(self.store.is_public_ticket,record.number):
                continue
            try:
                channel=await guild.fetch_channel(record.channel_id)
            except discord.NotFound:
                continue
            if not isinstance(channel,discord.TextChannel):
                continue
            identity=parse_topic(channel.topic,guild.id,channel.category_id)
            if identity!=(record.kind,self.owner_id):
                continue
            kind=record.kind
            owner=await self.verified_owner(channel,kind)
            if not owner:
                continue
            record=await asyncio.to_thread(self.store.by_channel,channel.id)
            if not record or record.state!="open":
                continue
            desired=channel_name(record.number,await asyncio.to_thread(ticket_owner_name,owner),kind)
            if channel.name!=desired:
                await channel.edit(name=desired,reason="Native pilot primary RSN naming")
                fresh=await guild.fetch_channel(channel.id)
                if fresh.name!=desired or not await self.verified_owner(fresh,kind):
                    raise ValueError("Pilot ticket name readback mismatch")
                logger.info("Native pilot primary RSN ticket name verified channel=%s name=%s",channel.id,desired)
            if TYPES[kind].emoji:
                old_title="NOVUS | "+TYPES[kind].label
                async for msg in channel.history(limit=30,oldest_first=True):
                    if msg.author.id!=guild.me.id or not any(panel_title_matches(e.title,old_title,intro_title(kind)) for e in msg.embeds):
                        continue
                    if not any(getattr(c,"custom_id",None)=="novus:ticket:v1:archive" for row in msg.components for c in row.children):
                        continue
                    embeds=[e.copy() for e in msg.embeds]
                    for embed in embeds:
                        if panel_title_matches(embed.title,old_title,intro_title(kind)):
                            embed.title=intro_title(kind)
                            guide=raid_guide_link(kind)
                            if guide and not any(f.name=="Resources" for f in embed.fields):
                                embed.add_field(name="Resources",value=guide,inline=False)
                    if [e.to_dict() for e in embeds]==[e.to_dict() for e in msg.embeds]:
                        break
                    await msg.edit(embeds=embeds,allowed_mentions=NO_MENTIONS)
                    fresh=await channel.fetch_message(msg.id)
                    if not any(e.title==intro_title(kind) for e in fresh.embeds):
                        raise ValueError("Pilot ticket icon readback mismatch")
                    logger.info("Native pilot ticket icon verified channel=%s message=%s",channel.id,msg.id)
                    break

    async def compact_archive_receipt(self,number):
        """Remove only a verified native receipt attachment after durable readback."""
        if (not self.production or not self.viewer_origin
                or os.environ.get("NATIVE_TRANSCRIPT_COMPACT_RECEIPTS")!="true"):
            return
        # Railway's persistent volume is /data; never strip on ephemeral storage.
        if Path(self.store.path).resolve().parent!=Path("/data") or not os.path.ismount("/data"):
            raise ValueError("Persistent transcript volume not verified")
        record=await asyncio.to_thread(self.store.get,number)
        if not record or record.state!="deleted" or not record.transcript_id:
            return
        guild=self.bot.get_guild(GUILD_ID)
        if not guild:
            return
        channel=await self.private_archive_channel(guild)
        receipt=await channel.fetch_message(record.transcript_id)
        if receipt.author.id!=guild.me.id or not receipt.attachments:
            return
        data=await self.viewer_archive(number)
        if data is None:
            raise ValueError("Archive verification failed before compaction")
        await asyncio.to_thread(self.store.retain_archive,number,receipt.id,data)
        if await asyncio.to_thread(self.store.retained_archive,number)!=data:
            raise ValueError("Durable archive readback failed")
        # Re-fetch before editing; preserve all embed fields and components.
        receipt=await channel.fetch_message(receipt.id)
        url=f"{self.viewer_origin}/tickets/{number}"
        if (receipt.author.id!=guild.me.id or len(receipt.attachments)!=1
                or receipt.attachments[0].filename!=f"novus-ticket-{number}.zip"
                or digest(await receipt.attachments[0].read())!=digest(data)
                or not any(getattr(child,"url",None)==url for row in receipt.components for child in row.children)):
            raise ValueError("Receipt changed or viewer link unavailable")
        await receipt.edit(attachments=[])
        fresh=await channel.fetch_message(receipt.id)
        if fresh.attachments or await self.viewer_archive(number)!=data:
            raise ValueError("Compact receipt readback failed; retained archive preserved")
        logger.info("Native transcript compact receipt verified number=%s receipt=%s",number,receipt.id)

    async def refresh_first_reward_receipt(self):
        # One-time, idempotent migration of the verified first production reward archive.
        # Never infer a production ticket from a pilot ticket number.
        if not self.production or not self.viewer_origin:
            return
        record=await asyncio.to_thread(self.store.get,1)
        if (not record or record.kind!="winnings" or record.state!="deleted"
                or record.transcript_id!=1581059174580752485):
            return
        guild=self.bot.get_guild(GUILD_ID)
        if not guild or not guild.chunked:
            return
        channel=await self.private_archive_channel(guild)
        receipt=await channel.fetch_message(record.transcript_id)
        if len(receipt.embeds)!=1 or await self.viewer_archive(record.number) is None:
            expected=await asyncio.to_thread(self.store.archive_hash,record.number)
            retained=await asyncio.to_thread(self.store.retained_archive,record.number)
            logger.warning("Reward receipt audit number=%s embeds=%s attachments=%s hash_recorded=%s retained=%s retained_hash_matches=%s",record.number,len(receipt.embeds),len(receipt.attachments),bool(expected),bool(retained),bool(expected and retained and digest(retained)==expected))
            raise ValueError("Existing reward receipt failed archive verification; evidence preserved")
        logger.info("Reward receipt archive verified number=%s receipt=%s",record.number,receipt.id)
        embed=receipt.embeds[0].copy()
        embed.description=intro_title(record.kind)
        url=f"{self.viewer_origin}/tickets/{record.number}"
        if (receipt.embeds[0].description==embed.description
                and any(getattr(child,"url",None)==url and getattr(child,"label",None)=="View Transcript"
                        for row in receipt.components for child in row.children)):
            return
        await receipt.edit(embed=embed,view=ArchiveView(self,record.number,reopen=False),allowed_mentions=NO_MENTIONS)
        fresh=await channel.fetch_message(receipt.id)
        if (len(fresh.embeds)!=1 or fresh.embeds[0].description!=embed.description
                or not any(getattr(child,"url",None)==url and getattr(child,"label",None)=="View Transcript"
                           for row in fresh.components for child in row.children)
                or await self.viewer_archive(record.number) is None):
            raise ValueError("Updated reward receipt failed verification")
        logger.info("Verified existing reward transcript link receipt=%s",receipt.id)

    async def live_branding(self):
        return await asyncio.to_thread(lambda: LiveConfig("wom_multi.db").snapshot())

    async def refresh_bound_public_panels(self,guild,only=None):
        """Update existing bound messages, never create or ping."""
        results={}
        changes_report=[]
        if not self.production or not self.public_enabled or not guild or guild.id!=GUILD_ID:
            return results
        async with self.panel_lock:
            config=await self.live_branding()
            for panel,(channel_id,message_id) in self.public_panels.items():
                if only is not None and panel!=only:
                    continue
                try:
                    if channel_id!=panel_channel(panel):
                        raise ValueError("Saved public destination mismatch")
                    channel=await guild.fetch_channel(channel_id)
                    def matches(message):
                        return (message.author.id==guild.me.id and not message.webhook_id
                                and len(message.embeds)==1
                                and any(getattr(c,"custom_id",None)==f"novus:ticket:v1:{panel}" for row in message.components for c in row.children))
                    message=await channel.fetch_message(message_id)
                    if not matches(message):
                        raise ValueError("Saved public panel identity mismatch")
                    current=message.embeds[0]
                    desired=public_panel_embed(panel,guild,current.image.url,config)
                    refresh_application_button = panel=="application" and any(
                        str(getattr(c,"emoji",""))=="📋" for row in message.components for c in row.children
                        if getattr(c,"custom_id",None)=="novus:ticket:v1:application")
                    def application_control_current(msg):
                        controls=[c for row in msg.components for c in row.children
                                  if getattr(c,"custom_id",None)==f"novus:ticket:v1:{panel}"]
                        return (len(controls)==1 and getattr(controls[0],"label",None)==PANEL_TEXT[panel][2]
                                and getattr(controls[0],"style",None)==discord.ButtonStyle.success)
                    refresh_prestige_button = panel in ("pvm-diary","raid-elder") and not application_control_current(message)
                    refresh_button = refresh_application_button or refresh_prestige_button
                    remove_application_art = panel=="application" and (current.image.url or message.attachments)
                    artwork=None
                    if panel in PANEL_ARTWORK and panel!="application":
                        artwork=await asyncio.to_thread(panel_artwork,panel)
                    if not remove_application_art and not refresh_button and (current.title,current.description,current.colour,current.thumbnail.url)==(desired.title,desired.description,desired.colour,desired.thumbnail.url):
                        if artwork is None:
                            results[panel]="unchanged"
                            continue
                        try:
                            await verify_public_artwork(channel,message_id,panel,artwork,matches,delays=(0,))
                        except ConfirmedArtworkMismatch:
                            logger.info("Native bound artwork needs refresh panel=%s message=%s",panel,message_id)
                        except ValueError:
                            results[panel]="artwork verification pending"
                            logger.warning("Native bound artwork readback uncertain; panel left untouched panel=%s message=%s",panel,message_id)
                            continue
                        else:
                            results[panel]="unchanged"
                            continue
                    current.title=desired.title
                    current.description=desired.description
                    current.colour=desired.colour
                    current.set_thumbnail(url=desired.thumbnail.url)
                    kwargs={}
                    if panel=="application":
                        current.set_image(url=None)
                        kwargs["attachments"]=[]
                    elif artwork is not None:
                        current.set_image(url="attachment://"+PANEL_ARTWORK[panel][0])
                        kwargs["attachments"]=[panel_artwork_file(panel,artwork)]
                    if refresh_button:
                        view=PanelView(self,panel)
                        kwargs["view"]=view
                    await message.edit(embed=current,allowed_mentions=NO_MENTIONS,**kwargs)
                    verified=await channel.fetch_message(message_id)
                    if (not matches(verified) or verified.embeds[0].title!=desired.title
                            or verified.embeds[0].description!=desired.description or verified.embeds[0].colour!=desired.colour
                            or verified.embeds[0].thumbnail.url!=desired.thumbnail.url):
                        raise ValueError("Public panel refresh readback mismatch")
                    if refresh_application_button:
                        if not any(str(getattr(c,"emoji",""))=="📝" for row in verified.components for c in row.children
                                   if getattr(c,"custom_id",None)=="novus:ticket:v1:application"):
                            raise ValueError("Application button icon readback mismatch")
                    if refresh_prestige_button and not application_control_current(verified):
                        raise ValueError("Prestige application button readback mismatch")
                    if refresh_button:
                        self.bot.add_view(view,message_id=message_id)
                        self.views.append(view)
                    if panel=="application" and (verified.embeds[0].image.url or verified.attachments):
                        raise ValueError("Application artwork removal readback mismatch")
                    if artwork is not None:
                        await verify_public_artwork(channel,message_id,panel,artwork,matches)
                    results[panel]="verified"
                    changes_report.append((panel,channel_id,message_id))
                    logger.info("Native bound panel refreshed panel=%s message=%s revision=%s",panel,message_id,config.revision)
                except Exception:
                    results[panel]="not verified"
                    logger.exception("Native bound panel refresh withheld panel=%s",panel)
        if changes_report:
            logger.info("Sync public panel changes (verified): %s", changes_report)
        return results

    async def refresh_open_ticket_topics(self,guild):
        """Edit only verified open native channel topics; never rename channels."""
        if not self.production or not guild or guild.id!=GUILD_ID:
            return
        for record in await asyncio.to_thread(self.store.open_records):
            try:
                if record.kind not in TYPES or not await self.record_in_scope(record):
                    continue
                desired=ticket_topic(record.kind,record.owner_id)
                channel=await guild.fetch_channel(record.channel_id)
                legacy=ticket_topic(record.kind,record.owner_id,readable=False)
                if not isinstance(channel,discord.TextChannel) or channel.topic!=legacy or channel.topic==desired:
                    continue
                if not await self.verified_owner(channel,record.kind):
                    continue
                fresh=await guild.fetch_channel(channel.id)
                if fresh.topic!=legacy or await asyncio.to_thread(self.store.by_channel,channel.id)!=record:
                    continue
                await fresh.edit(topic=desired,reason="Readable native ticket topic")
                verified=await guild.fetch_channel(channel.id)
                if verified.topic!=desired or not await self.verified_owner(verified,record.kind):
                    raise ValueError("Ticket topic refresh readback mismatch")
                logger.info("Native ticket topic refreshed channel=%s",channel.id)
            except discord.NotFound:
                continue
            except Exception:
                logger.exception("Native ticket topic refresh withheld channel=%s",record.channel_id)

    async def refresh_open_ticket_intros(self,guild):
        """Refresh exact legacy introductions without reposting, pinging or changing access."""
        if not self.production or not guild or guild.id!=GUILD_ID or not guild.me:
            return
        for record in await asyncio.to_thread(self.store.open_records):
            try:
                if record.kind not in TYPES or not await self.record_in_scope(record):
                    continue
                channel=await guild.fetch_channel(record.channel_id)
                if not await self.verified_owner(channel,record.kind):
                    continue
                public=await asyncio.to_thread(self.store.is_public_ticket,record.number)
                matches=[]
                async for message in channel.history(limit=30,oldest_first=True):
                    revised=updated_ticket_intro(message,record.kind,guild.me.id,public=public)
                    if revised is not None:
                        matches.append(message)
                if len(matches)!=1:
                    continue
                message=await channel.fetch_message(matches[0].id)
                revised=updated_ticket_intro(message,record.kind,guild.me.id,public=public)
                if revised is None or await asyncio.to_thread(self.store.by_channel,channel.id)!=record:
                    continue
                await message.edit(embed=revised,allowed_mentions=NO_MENTIONS)
                fresh=await channel.fetch_message(message.id)
                if len(fresh.embeds)!=1 or fresh.embeds[0].to_dict()!=revised.to_dict():
                    raise ValueError("Ticket introduction refresh readback mismatch")
                logger.info("Native ticket introduction refreshed channel=%s message=%s",channel.id,message.id)
            except discord.NotFound:
                continue
            except Exception:
                logger.exception("Native ticket introduction refresh withheld channel=%s",record.channel_id)

    async def refresh_application_header_icons(self,guild):
        """Update only verified open native application introductions, in place."""
        if not self.production or not guild or guild.id!=GUILD_ID:
            return
        category=guild.get_channel(TYPES["application"].category)
        if not isinstance(category,discord.CategoryChannel):
            return
        old_title="NOVUS | 📋 Membership Application"
        for channel in category.text_channels:
            record=await asyncio.to_thread(self.store.by_channel,channel.id)
            if not record or record.kind!="application" or record.state!="open":
                continue
            if not await self.verified_owner(channel,"application"):
                continue
            async for msg in channel.history(limit=30,oldest_first=True):
                if msg.author.id!=guild.me.id or msg.webhook_id:
                    continue
                if not any(getattr(c,"custom_id",None)=="novus:ticket:v1:archive" for row in msg.components for c in row.children):
                    continue
                if not any(panel_title_matches(e.title,old_title) for e in msg.embeds):
                    continue
                embeds=[e.copy() for e in msg.embeds]
                for embed in embeds:
                    if panel_title_matches(embed.title,old_title):
                        embed.title=intro_title("application")
                await msg.edit(embeds=embeds,allowed_mentions=NO_MENTIONS)
                fresh=await channel.fetch_message(msg.id)
                if not any(e.title==intro_title("application") for e in fresh.embeds):
                    raise ValueError("Application introduction icon readback mismatch")
                logger.info("Native application introduction icon verified channel=%s message=%s",channel.id,msg.id)
                break

    async def inventory_legacy_public_panels(self,guild):
        """Read-only inventory of possible superseded controls; never delete by label."""
        if not self.production or not self.public_enabled or not guild or guild.id!=GUILD_ID:
            return
        if set(self.public_panels)!=set(PANEL_TEXT):
            return
        protected={message_id for _,message_id in self.public_panels.values()}
        for channel_id in sorted({panel_channel(p) for p in PANEL_TEXT}):
            channel=await guild.fetch_channel(channel_id)
            if not isinstance(channel,discord.TextChannel):
                continue
            async for message in channel.history(limit=100):
                if message.id in protected or not (message.author.bot or message.webhook_id):
                    continue
                labels=[str(getattr(c,"label",None) or getattr(c,"placeholder",None) or "")[:80]
                        for row in message.components for c in row.children]
                titles=[str(e.title or "")[:120] for e in message.embeds]
                if labels or any(panel_title_matches(title,*ROSTER_TITLES) for title in titles):
                    logger.info("Legacy panel inventory channel=%s message=%s author=%s webhook=%s titles=%r controls=%r pinned=%s",
                        channel.id,message.id,message.author.id,message.webhook_id,titles,labels,message.pinned)

    async def refresh_staff_roster(self,guild):
        """Publish one native roster; refresh its own message on role changes."""
        if not self.production or not self.public_enabled or not guild or guild.id!=GUILD_ID or not guild.chunked:
            return
        async with self.panel_lock:
            try:
                channel=await guild.fetch_channel(panel_channel("application"))
                if not isinstance(channel,discord.TextChannel):
                    return
                matches=[m async for m in channel.history(limit=100)
                         if m.author.id==guild.me.id and not m.webhook_id and len(m.embeds)==1
                         and panel_title_matches(m.embeds[0].title,*ROSTER_TITLES) and not m.components]
                if len(matches)>1:
                    raise ValueError("Ambiguous native staff roster")
                message=matches[0] if matches else None
                sections=[]
                listed=set()
                for name,icon_id in (("founder",1534758826199355483),("council",1534759015052083310),
                        ("moderator",1534759333881970839),("trial moderator",1534759524475474155)):
                    role=guild.get_role(ROLE_IDS[name])
                    if role is None:
                        raise ValueError("Staff role unavailable")
                    emoji=guild.get_emoji(icon_id)
                    members=sorted((m for m in role.members if not m.bot and m.id not in listed),key=lambda m:m.id)
                    listed.update(m.id for m in members)
                    header=role.mention+(" "+str(emoji) if emoji else "")
                    sections.append(header+"\n"+("\n".join(m.mention for m in members) or "*Vacant*"))
                description="\n\n".join(sections)
                if len(description)>4096:
                    raise ValueError("Staff roster exceeds embed limit")
                if message:
                    embed=message.embeds[0]
                    if embed.title!="✦ NOVUS | Leadership & Staff" or embed.description!=description or embed.fields or embed.colour!=discord.Colour(CHAMPAGNE):
                        embed.title="✦ NOVUS | Leadership & Staff"
                        embed.description=description
                        embed.clear_fields()
                        embed.colour=discord.Colour(CHAMPAGNE)
                        await message.edit(embed=embed,allowed_mentions=NO_MENTIONS)
                else:
                    legacy=await channel.fetch_message(1579064152150773792)
                    if (legacy.author.id!=1565513296889516072 or legacy.webhook_id
                            or len(legacy.embeds)!=1 or not panel_title_matches(legacy.embeds[0].title,"NOVUS | Leadership & Staff")
                            or legacy.components):
                        raise ValueError("Original roster identity mismatch")
                    embed=discord.Embed(title="✦ NOVUS | Leadership & Staff",description=description,color=CHAMPAGNE)
                    message=await channel.send(embed=embed,allowed_mentions=NO_MENTIONS)
                fresh=await channel.fetch_message(message.id)
                if (fresh.author.id!=guild.me.id or len(fresh.embeds)!=1 or
                        fresh.embeds[0].description!=description):
                    raise ValueError("Staff roster readback mismatch")
                logger.info("Native staff roster verified message=%s",message.id)
                return message.id
            except Exception:
                logger.exception("Staff roster refresh withheld")

    async def publish_native_standard(self,guild,roster_id):
        if not self.production or not self.public_enabled or not guild or guild.id!=GUILD_ID:
            return
        async with self.panel_lock:
            channel=await guild.fetch_channel(panel_channel("application"))
            expected={STANDARD_SELECT_ID}
            def controls(m):
                return {getattr(c,"custom_id",None) for row in m.components for c in row.children}
            def is_standard(m):
                return (m.author.id==guild.me.id and not m.webhook_id and len(m.embeds)==1
                        and panel_title_matches(m.embeds[0].title,*STANDARD_TITLES) and controls(m) in (expected,STANDARD_LEGACY_CONTROLS))
            found=[m async for m in channel.history(limit=100) if is_standard(m)]
            if len(found)>1:
                raise ValueError("Ambiguous native Standard")
            if found:
                message=found[0]
                # When roster recognition fails, edit only the existing panel confirmed
                # to precede the currently bound application. Never publish a fallback.
                if not roster_id:
                    bound=self.public_panels.get("application")
                    if not bound or bound[0]!=channel.id or message.id>=bound[1]:
                        raise ValueError("Existing Standard order cannot be established")
            else:
                if not roster_id:
                    logger.warning("Native Standard unavailable; no replacement without verified roster")
                    return
                legacy=await channel.fetch_message(1579064194316247196)
                labels=[getattr(c,"label",None) for row in legacy.components for c in row.children]
                if (legacy.author.id!=1565513296889516072 or legacy.webhook_id
                        or len(legacy.embeds)!=1 or not panel_title_matches(legacy.embeds[0].title,"NOVUS | The Standard")
                        or labels!=["Requirements","Trial Pathways","Clan Ranks","PvM Diary"]):
                    raise ValueError("Original Standard identity mismatch")
                for filename in ("reqs.png","rpp.png","pvm-diary.png"):
                    if not (ARTWORK_ROOT/filename).is_file():
                        raise ValueError("Original Standard artwork missing: "+filename)
                embed=legacy.embeds[0].copy()
                embed.colour=discord.Colour(CHAMPAGNE)
                message=await channel.send(embed=embed,view=StandardInfoView(self),allowed_mentions=NO_MENTIONS)
            if roster_id and message.id<=roster_id:
                raise ValueError("Native Standard identity/order mismatch")
            desired=message.embeds[0].copy()
            desired.title="✦ NOVUS | The Standard"
            desired.description=STANDARD_INTRO
            desired.colour=discord.Colour(CHAMPAGNE)
            if not standard_menu_current(message) or message.embeds[0].title!=desired.title or message.embeds[0].description!=STANDARD_INTRO or message.embeds[0].colour!=desired.colour:
                await message.edit(embed=desired,view=StandardInfoView(self),allowed_mentions=NO_MENTIONS)
            fresh=await channel.fetch_message(message.id)
            if not is_standard(fresh) or controls(fresh)!=expected or not standard_menu_current(fresh) or fresh.embeds[0].description!=STANDARD_INTRO or fresh.embeds[0].colour!=desired.colour:
                raise ValueError("Native Standard dropdown readback mismatch")
            self.standard_message_id=message.id
            logger.info("Native Standard verified message=%s",message.id)
            return message.id

    async def order_native_application(self,guild,standard_id):
        """Move only the known Sync-owned application after the two native information posts."""
        if not self.production or not self.public_enabled or not standard_id:
            return
        original_id=1581087183690014832
        async with self.panel_lock:
            channel=await guild.fetch_channel(panel_channel("application"))
            bound=self.public_panels.get("application")
            if not bound or bound[0]!=channel.id:
                raise ValueError("Native membership binding missing")
            embed=public_panel_embed("application",guild,config=await self.live_branding())
            def matches(message):
                return (message.author.id==guild.me.id and not message.webhook_id
                        and len(message.embeds)==1 and panel_title_matches(message.embeds[0].title,embed.title)
                        and {getattr(c,"custom_id",None) for row in message.components for c in row.children}
                        =={"novus:ticket:v1:application"})
            if bound[1]>standard_id:
                await verify_plain_application(channel,bound[1],matches)
            else:
                if bound[1]!=original_id:
                    raise ValueError("Unrecognized application panel; relocation withheld")
                old=await channel.fetch_message(original_id)
                if not matches(old) or old.pinned:
                    raise ValueError("Original application identity mismatch or pinned")
                candidates=[m async for m in channel.history(limit=100,after=discord.Object(id=standard_id))
                            if matches(m)]
                if len(candidates)>1:
                    raise ValueError("Ambiguous application relocation recovery")
                view=PanelView(self,"application")
                replacement=candidates[0] if candidates else await channel.send(embed=embed,view=view,
                    allowed_mentions=NO_MENTIONS)
                if replacement.id<=standard_id:
                    raise ValueError("Replacement application ordering mismatch")
                await verify_plain_application(channel,replacement.id,matches)
                def switch_binding():
                    with self.store.transaction() as db:
                        changed=db.execute("UPDATE native_ticket_public_panels_v1 SET message_id=? "
                            "WHERE panel='application' AND channel_id=? AND message_id=?",
                            (replacement.id,channel.id,original_id)).rowcount
                        if changed!=1:
                            raise ValueError("Application binding changed concurrently")
                await asyncio.to_thread(switch_binding)
                self.public_panels["application"]=(channel.id,replacement.id)
                self.bot.add_view(view,message_id=replacement.id)
                self.views.append(view)
                bound=self.public_panels["application"]
            # Only the exact previously verified native message is superseded.
            # All legacy Novus/MEE6 posts are intentionally left to Jeremy.
            if bound[1]!=original_id and bound[1]>standard_id:
                try:
                    old=await channel.fetch_message(original_id)
                except discord.NotFound:
                    old=None
                if old:
                    if not matches(old) or old.pinned:
                        raise ValueError("Original native application changed; manual cleanup required")
                    await old.delete()
                logger.info("Native join-novus order verified standard=%s application=%s legacy retained",standard_id,bound[1])

    async def republish_join_novus_batch(self,guild):
        """One-time requested refresh of the three existing native posts, in order."""
        if not self.production or not self.public_enabled or not guild or guild.id!=GUILD_ID or not guild.chunked:
            return
        old_ids=(1581166649002954807,1581166654493032499,1581166835582369953)
        async with self.panel_lock:
            channel=await guild.fetch_channel(panel_channel("application"))
            if not isinstance(channel,discord.TextChannel):
                raise ValueError("Join channel unavailable")
            app_embed=public_panel_embed("application",guild,config=await self.live_branding())
            expected=(
                ("NOVUS | Leadership & Staff",set()),
                ("NOVUS | The Standard",STANDARD_LEGACY_CONTROLS),
                (app_embed.title,{"novus:ticket:v1:application"}),
            )
            def matches(message,index):
                title,controls=expected[index]
                return (message.author.id==guild.me.id and not message.webhook_id and not message.pinned
                        and len(message.embeds)==1 and panel_title_matches(message.embeds[0].title,title)
                        and ({getattr(c,"custom_id",None) for row in message.components for c in row.children}==controls
                             or (index==1 and {getattr(c,"custom_id",None) for row in message.components for c in row.children}=={STANDARD_SELECT_ID})))
            def receipt():
                with self.store.transaction() as db:
                    db.execute("CREATE TABLE IF NOT EXISTS native_join_repost_20261211 (id INTEGER PRIMARY KEY CHECK(id=1), roster INTEGER NOT NULL, standard INTEGER NOT NULL, application INTEGER NOT NULL, cleaned INTEGER NOT NULL DEFAULT 0)")
                    return db.execute("SELECT roster,standard,application,cleaned FROM native_join_repost_20261211 WHERE id=1").fetchone()
            saved=await asyncio.to_thread(receipt)
            if saved and saved[3]:
                return
            if saved:
                ids=tuple(saved[:3])
            else:
                if self.public_panels.get("application")!=(channel.id,old_ids[2]):
                    raise ValueError("Unexpected application binding; batch withheld")
                sources=[await channel.fetch_message(mid) for mid in old_ids]
                if not all(matches(m,i) for i,m in enumerate(sources)):
                    raise ValueError("Original native post identity mismatch")
                # Recover already-sent messages after an interrupted deployment.
                later=[m async for m in channel.history(limit=100,after=discord.Object(id=old_ids[2]))]
                ids=[]
                for index in range(3):
                    found=[m for m in later if matches(m,index)]
                    if len(found)>1:
                        raise ValueError("Ambiguous join batch recovery")
                    if found:
                        message=found[0]
                    else:
                        if any(matches(m,j) for m in later for j in range(index+1,3)):
                            raise ValueError("Incomplete batch order; manual reconciliation required")
                        if index==0:
                            message=await channel.send(embed=sources[0].embeds[0].copy(),allowed_mentions=NO_MENTIONS)
                        elif index==1:
                            message=await channel.send(embed=sources[1].embeds[0].copy(),view=StandardInfoView(self),allowed_mentions=NO_MENTIONS)
                        else:
                            message=await channel.send(embed=app_embed,view=PanelView(self,"application"),
                                allowed_mentions=NO_MENTIONS)
                    if ids and message.id<=ids[-1]:
                        raise ValueError("Join batch order mismatch")
                    ids.append(message.id)
                ids=tuple(ids)
                for i,mid in enumerate(ids):
                    if not matches(await channel.fetch_message(mid),i):
                        raise ValueError("New join post identity mismatch")
                await verify_plain_application(channel,ids[2],lambda m:matches(m,2))
                def activate():
                    with self.store.transaction() as db:
                        changed=db.execute("UPDATE native_ticket_public_panels_v1 SET message_id=? WHERE panel='application' AND channel_id=? AND message_id=?",
                            (ids[2],channel.id,old_ids[2])).rowcount
                        if changed!=1:
                            raise ValueError("Application binding changed concurrently")
                        db.execute("INSERT INTO native_join_repost_20261211 (id,roster,standard,application) VALUES (1,?,?,?)",ids)
                await asyncio.to_thread(activate)
            if not (ids[0]<ids[1]<ids[2]):
                raise ValueError("Saved join batch order mismatch")
            for i,mid in enumerate(ids):
                if not matches(await channel.fetch_message(mid),i):
                    raise ValueError("Saved join post identity mismatch")
            self.public_panels["application"]=(channel.id,ids[2])
            self.standard_message_id=ids[1]
            view=PanelView(self,"application")
            self.bot.add_view(view,message_id=ids[2])
            self.views.append(view)
            # Delete only the three exact superseded Sync-owned native posts.
            for i,mid in enumerate(old_ids):
                try:
                    old=await channel.fetch_message(mid)
                except discord.NotFound:
                    continue
                if not matches(old,i):
                    raise ValueError("Superseded native post changed; cleanup withheld")
                await old.delete()
            def finish():
                with self.store.transaction() as db:
                    db.execute("UPDATE native_join_repost_20261211 SET cleaned=1 WHERE id=1")
            await asyncio.to_thread(finish)
            logger.info("Native join batch verified roster=%s standard=%s application=%s legacy retained",*ids)

    async def cosmetic_public_repost(self,guild):
        """One-time refresh of edited permanent native panels; preserve bindings and order."""
        if not self.production or not self.public_enabled or not guild or guild.id!=GUILD_ID or not guild.chunked:
            return
        batches=(
            ("join",panel_channel("application"),(("roster",1581168211603234849),("standard",1581168212425576450),("application",1581168215004946622))),
            ("support",SUPPORT_CHANNEL,tuple(zip(SUPPORT_PANEL_ORDER,(1581920232258281573,1581920234976055327,1581920236746186844,1581920239493447742)))),
        )
        for group,cid,sources in batches:
            try:
                async with self.panel_lock:
                    channel=await guild.fetch_channel(cid)
                    if not isinstance(channel,discord.TextChannel) or channel.guild.id!=GUILD_ID or channel.id!=cid:
                        raise ValueError("Cosmetic destination mismatch")
                    config=await self.live_branding()
                    def matches(m,key):
                        if (m.author.id!=guild.me.id or m.webhook_id or len(m.embeds)!=1 or m.content):
                            return False
                        titles={"rules":("NOVUS | Code of Conduct","NOVUS | Community Rules"),
                                "roster":tuple(ROSTER_TITLES),"standard":tuple(STANDARD_TITLES)}
                        controls={getattr(c,"custom_id",None) for row in m.components for c in row.children}
                        if key in titles:
                            return panel_title_matches(m.embeds[0].title,*titles[key]) and controls==({STANDARD_SELECT_ID} if key=="standard" else set()) and not m.attachments
                        desired=public_panel_embed(key,guild,"attachment://pvm-diary.png" if key=="pvm-diary" else None,config)
                        return panel_title_matches(m.embeds[0].title,desired.title) and controls=={"novus:ticket:v1:"+key} and (key=="pvm-diary" or not m.attachments)
                    def receipt():
                        with self.store.transaction() as db:
                            db.execute("CREATE TABLE IF NOT EXISTS native_cosmetic_refresh_20261214 (batch TEXT PRIMARY KEY, destinations TEXT NOT NULL, cleaned INTEGER NOT NULL DEFAULT 0)")
                            return db.execute("SELECT destinations,cleaned FROM native_cosmetic_refresh_20261214 WHERE batch=?",(group,)).fetchone()
                    saved=await asyncio.to_thread(receipt)
                    if saved and saved[1]:
                        continue
                    if saved:
                        ids=json.loads(saved[0])
                    else:
                        originals=[]
                        for key,mid in sources:
                            if key in self.public_panels and self.public_panels[key]!=(cid,mid):
                                raise ValueError("Original binding changed")
                            old=await channel.fetch_message(mid)
                            if not matches(old,key):
                                raise ValueError("Original cosmetic panel identity mismatch")
                            originals.append(old)
                        if all(m.edited_at is None for m in originals):
                            logger.info("Native cosmetic refresh already clean batch=%s",group)
                            continue
                        later=[m async for m in channel.history(limit=None,after=discord.Object(id=max(mid for _,mid in sources)))]
                        ids=[]
                        for (key,mid),old in zip(sources,originals):
                            candidates=[m for m in later if matches(m,key)]
                            if len(candidates)>1:
                                raise ValueError("Ambiguous cosmetic recovery")
                            desired=old.embeds[0].copy()
                            kwargs={}
                            if key in self.public_panels:
                                desired=public_panel_embed(key,guild,"attachment://pvm-diary.png" if key=="pvm-diary" else None,config)
                                kwargs["view"]=PanelView(self,key)
                            elif key=="standard":
                                kwargs["view"]=StandardInfoView(self)
                            artwork=None
                            if key=="pvm-diary":
                                artwork=await asyncio.to_thread(panel_artwork,key)
                                kwargs["file"]=panel_artwork_file(key,artwork)
                            if candidates:
                                fresh=candidates[0]
                            else:
                                await asyncio.sleep(0.15)
                                fresh=await channel.send(embed=desired,allowed_mentions=NO_MENTIONS,silent=True,**kwargs)
                            fresh=await channel.fetch_message(fresh.id)
                            actual=fresh.embeds[0]
                            if (not matches(fresh,key) or fresh.edited_at is not None
                                    or (actual.title,actual.description,actual.colour,actual.thumbnail.url)!=(desired.title,desired.description,desired.colour,desired.thumbnail.url)
                                    or (ids and fresh.id<=ids[-1])):
                                raise ValueError("Cosmetic panel content or order mismatch")
                            if artwork is not None:
                                await verify_public_artwork(channel,fresh.id,key,artwork,lambda m:matches(m,key))
                            if old.pinned and not fresh.pinned:
                                await fresh.pin(reason="Preserve permanent panel pin")
                                if not (await channel.fetch_message(fresh.id)).pinned:
                                    raise ValueError("Cosmetic pin readback mismatch")
                            ids.append(fresh.id)
                        def activate():
                            with self.store.transaction() as db:
                                for (key,old),new in zip(sources,ids):
                                    if key in self.public_panels:
                                        count=db.execute("UPDATE native_ticket_public_panels_v1 SET message_id=? WHERE panel=? AND channel_id=? AND message_id=?",(new,key,cid,old)).rowcount
                                    elif key=="rules":
                                        count=db.execute("UPDATE native_community_rules_v1 SET message_id=? WHERE id=1 AND message_id=?",(new,old)).rowcount
                                    else:
                                        continue
                                    if count!=1:
                                        raise ValueError("Cosmetic binding changed concurrently")
                                db.execute("INSERT INTO native_cosmetic_refresh_20261214 (batch,destinations) VALUES (?,?)",(group,json.dumps(ids)))
                        await asyncio.to_thread(activate)
                    if len(ids)!=len(sources) or ids!=sorted(set(ids)):
                        raise ValueError("Cosmetic receipt order invalid")
                    for (key,old),new in zip(sources,ids):
                        if not matches(await channel.fetch_message(new),key):
                            raise ValueError("Cosmetic destination identity changed")
                        if key in self.public_panels:
                            self.public_panels[key]=(cid,new)
                            view=PanelView(self,key)
                            self.bot.add_view(view,message_id=new)
                            self.views.append(view)
                        elif key=="standard":
                            self.standard_message_id=new
                    for key,mid in sources:
                        try:
                            old=await channel.fetch_message(mid)
                        except discord.NotFound:
                            continue
                        if not matches(old,key):
                            raise ValueError("Superseded cosmetic message identity changed")
                        await old.delete()
                        try:
                            await channel.fetch_message(mid)
                        except discord.NotFound:
                            continue
                        raise ValueError("Cosmetic source deletion unverified")
                    def finish():
                        with self.store.transaction() as db:
                            db.execute("UPDATE native_cosmetic_refresh_20261214 SET cleaned=1 WHERE batch=?",(group,))
                    await asyncio.to_thread(finish)
                    logger.info("Native permanent cosmetic repost verified batch=%s channel=%s messages=%s",group,cid,ids)
            except Exception:
                logger.exception("Native cosmetic repost withheld batch=%s",group)

    async def publish_community_rules(self,guild):
        """Publish or refresh the single approved rules embed, without pings."""
        if not self.production or not guild or guild.id!=GUILD_ID:
            return
        async with self.panel_lock:
            channel=await guild.fetch_channel(1532827531487477800)
            if (not isinstance(channel,discord.TextChannel) or
                    channel.id!=1532827531487477800 or channel.guild.id!=GUILD_ID):
                raise ValueError("Rules channel identity mismatch")
            embed=community_rules_embed()
            title,description=embed.title,embed.description
            def receipt():
                with self.store.transaction() as db:
                    db.execute("CREATE TABLE IF NOT EXISTS native_community_rules_v1 (id INTEGER PRIMARY KEY CHECK(id=1), message_id INTEGER NOT NULL)")
                    return db.execute("SELECT message_id FROM native_community_rules_v1 WHERE id=1").fetchone()
            saved=await asyncio.to_thread(receipt)
            def matches(m):
                return (m.author.id==guild.me.id and not m.webhook_id and len(m.embeds)==1
                        and panel_title_matches(m.embeds[0].title,title,"NOVUS | Community Rules")
                        and not m.components and not m.attachments)
            if saved:
                message=await channel.fetch_message(saved[0])
                if not matches(message):
                    raise ValueError("Saved native rules identity mismatch")
                if (message.embeds[0].title!=title or message.embeds[0].description!=description
                        or message.embeds[0].colour!=discord.Colour(CHAMPAGNE)):
                    await message.edit(embed=embed,allowed_mentions=NO_MENTIONS)
                    fresh=await channel.fetch_message(message.id)
                    if not matches(fresh) or fresh.embeds[0].title!=title or fresh.embeds[0].description!=description or fresh.embeds[0].colour!=discord.Colour(CHAMPAGNE):
                        raise ValueError("Rules refresh readback mismatch")
                    logger.info("Native community rules refreshed channel=%s message=%s",channel.id,message.id)
                return
            existing=[m async for m in channel.history(limit=None) if matches(m)]
            if len(existing)>1:
                raise ValueError("Ambiguous native rules posts")
            if existing:
                message=existing[0]
                if (message.embeds[0].title!=title or message.embeds[0].description!=description
                        or message.embeds[0].colour!=discord.Colour(CHAMPAGNE)):
                    await message.edit(embed=embed,allowed_mentions=NO_MENTIONS)
            else:
                message=await channel.send(embed=embed,allowed_mentions=NO_MENTIONS)
            fresh=await channel.fetch_message(message.id)
            if not matches(fresh) or fresh.embeds[0].title!=title or fresh.embeds[0].description!=description:
                raise ValueError("Rules publication readback mismatch")
            def record():
                with self.store.transaction() as db:
                    db.execute("INSERT OR IGNORE INTO native_community_rules_v1 VALUES (1,?)",(message.id,))
            await asyncio.to_thread(record)
            logger.info("Native community rules verified channel=%s message=%s",channel.id,message.id)

    async def merge_support_hub_panels(self,guild):
        """Recoverable ordered move of the four public support panels, not ticket channels."""
        if not self.production or not self.public_enabled or not guild or guild.id!=GUILD_ID or not guild.chunked:
            return
        async with self.panel_lock:
            order=SUPPORT_PANEL_ORDER
            def receipt():
                with self.store.transaction() as db:
                    db.execute("CREATE TABLE IF NOT EXISTS native_support_merge_v1 (id INTEGER PRIMARY KEY CHECK(id=1), sources TEXT NOT NULL, anchor INTEGER NOT NULL, destinations TEXT, cleaned INTEGER NOT NULL DEFAULT 0)")
                    return db.execute("SELECT sources,anchor,destinations,cleaned FROM native_support_merge_v1 WHERE id=1").fetchone()
            saved=await asyncio.to_thread(receipt)
            if saved and saved[3]:
                return
            if not saved and all(self.public_panels.get(p,(0,0))[0]==SUPPORT_CHANNEL for p in order):
                return
            if any(p not in self.public_panels for p in order):
                raise ValueError("Incomplete support bindings; merge withheld")
            channel=await guild.fetch_channel(SUPPORT_CHANNEL)
            if not isinstance(channel,discord.TextChannel) or channel.guild.id!=GUILD_ID:
                raise ValueError("Support destination unavailable")
            perms=channel.permissions_for(guild.me)
            if not (perms.view_channel and perms.send_messages and perms.embed_links and perms.attach_files and perms.read_message_history):
                raise ValueError("Support destination permissions unavailable")
            config=await self.live_branding()
            art=await asyncio.to_thread(panel_artwork,"pvm-diary")
            embeds={p:public_panel_embed(p,guild,"attachment://"+PANEL_ARTWORK[p][0] if p=="pvm-diary" else None,config) for p in order}
            def matches(message,p):
                return (message.author.id==guild.me.id and not message.webhook_id and len(message.embeds)==1
                        and panel_title_matches(message.embeds[0].title,embeds[p].title,PANEL_TEXT[p][0])
                        and {getattr(c,"custom_id",None) for row in message.components for c in row.children}=={f"novus:ticket:v1:{p}"})
            async def source_message(p,source):
                cid,mid=source
                old_channel=channel if cid==channel.id else await guild.fetch_channel(cid)
                if not isinstance(old_channel,discord.TextChannel) or old_channel.guild.id!=GUILD_ID:
                    raise ValueError("Source channel identity mismatch")
                message=await old_channel.fetch_message(mid)
                if not matches(message,p):
                    raise ValueError("Original support panel identity mismatch")
                return message
            if not saved:
                sources={p:list(self.public_panels[p]) for p in order}
                for p in order:
                    if sources[p][0]!=(LEGACY_ACADEMY_CHANNEL if p in ("academy","raid-elder") else SUPPORT_CHANNEL):
                        raise ValueError("Unexpected original support binding")
                    await source_message(p,sources[p])
                newest=[m async for m in channel.history(limit=1)]
                anchor=newest[0].id if newest else 0
                def plan():
                    with self.store.transaction() as db:
                        db.execute("INSERT INTO native_support_merge_v1 (id,sources,anchor) VALUES (1,?,?)",(json.dumps(sources),anchor))
                await asyncio.to_thread(plan)
                saved=(json.dumps(sources),anchor,None,0)
            sources=json.loads(saved[0])
            if set(sources)!=set(order):
                raise ValueError("Support migration receipt invalid")
            if saved[2]:
                ids=json.loads(saved[2])
            else:
                originals={p:await source_message(p,sources[p]) for p in order}
                later=[m async for m in channel.history(limit=None,after=discord.Object(id=saved[1]))]
                ids=[]
                for i,p in enumerate(order):
                    found=[m for m in later if matches(m,p)]
                    if len(found)>1:
                        raise ValueError("Ambiguous support panel recovery")
                    if found:
                        message=found[0]
                    else:
                        if any(matches(m,q) for m in later for q in order[i+1:]):
                            raise ValueError("Support panel recovery order mismatch")
                        kwargs={"file":panel_artwork_file(p,art)} if p=="pvm-diary" else {}
                        message=await channel.send(embed=embeds[p],view=PanelView(self,p),allowed_mentions=NO_MENTIONS,**kwargs)
                    if ids and message.id<=ids[-1]:
                        raise ValueError("Support panel order mismatch")
                    fresh=await channel.fetch_message(message.id)
                    if not matches(fresh,p) or fresh.embeds[0].description!=embeds[p].description or fresh.embeds[0].colour!=embeds[p].colour:
                        raise ValueError("New support panel readback mismatch")
                    if p=="pvm-diary":
                        await verify_public_artwork(channel,message.id,p,art,lambda m:matches(m,p))
                    if originals[p].pinned and not fresh.pinned:
                        await fresh.pin(reason="Preserve pin during Support Hub consolidation")
                        if not (await channel.fetch_message(message.id)).pinned:
                            raise ValueError("Support panel pin verification failed")
                    ids.append(message.id)
                def activate():
                    with self.store.transaction() as db:
                        for p,mid in zip(order,ids):
                            changed=db.execute("UPDATE native_ticket_public_panels_v1 SET channel_id=?,message_id=? WHERE panel=? AND channel_id=? AND message_id=?",(SUPPORT_CHANNEL,mid,p,*sources[p])).rowcount
                            if changed!=1:
                                raise ValueError("Support binding changed concurrently")
                        db.execute("UPDATE native_support_merge_v1 SET destinations=? WHERE id=1",(json.dumps(ids),))
                await asyncio.to_thread(activate)
            if len(ids)!=len(order) or ids!=sorted(set(ids)):
                raise ValueError("Invalid support panel destination order")
            for p,mid in zip(order,ids):
                if not matches(await channel.fetch_message(mid),p):
                    raise ValueError("Saved support destination identity mismatch")
                self.public_panels[p]=(SUPPORT_CHANNEL,mid)
                view=PanelView(self,p)
                self.bot.add_view(view,message_id=mid)
                self.views.append(view)
            for p in order:
                try:
                    old=await source_message(p,sources[p])
                except discord.NotFound:
                    continue
                await old.delete()
            def finish():
                with self.store.transaction() as db:
                    db.execute("UPDATE native_support_merge_v1 SET cleaned=1 WHERE id=1")
            await asyncio.to_thread(finish)
            logger.info("Support Hub merge verified channel=%s ordered_panels=%s",channel.id,list(zip(order,ids)))

    @commands.Cog.listener()
    async def on_member_update(self,before,after):
        if ({r.id for r in before.roles}&STAFF_IDS)!=({r.id for r in after.roles}&STAFF_IDS):
            await self.refresh_staff_roster(after.guild)

    @commands.Cog.listener()
    async def on_member_remove(self,member):
        if {r.id for r in member.roles}&STAFF_IDS:
            await self.refresh_staff_roster(member.guild)

    @commands.Cog.listener()
    async def on_member_join(self,member):
        if {r.id for r in member.roles}&STAFF_IDS:
            await self.refresh_staff_roster(member.guild)

    async def audit_open_ticket_privacy(self,guild):
        """Read back open ticket identity and privacy without modifying any ticket."""
        if not guild or guild.id!=GUILD_ID or not guild.chunked:
            return
        outcomes=[]
        for record in await asyncio.to_thread(self.store.open_records):
            if record.kind=="winnings":
                outcomes.append((record.number,record.kind,"reward-workflow"))
                continue
            try:
                channel=await guild.fetch_channel(record.channel_id)
                owner=await self.verified_owner(channel,record.kind)
                status="verified" if owner else "review"
            except discord.NotFound:
                status="channel-not-found"
            except Exception:
                status="unavailable"
            outcomes.append((record.number,record.kind,status))
        logger.info("Native open ticket privacy inventory outcomes=%s",outcomes)

    @commands.Cog.listener()
    async def on_ready(self):
        if self.production and not getattr(self,"_lifecycle_inventory_logged",False):
            try:
                summary=await asyncio.to_thread(self.store.lifecycle_inventory)
                logger.info("Native ticket lifecycle inventory counts=%s",summary["counts"])
                if summary["pending"] or summary["participants"] or summary["missing_hash"]:
                    logger.warning("Native ticket lifecycle reconciliation pending=%s participant_operations=%s missing_archive_hash=%s",summary["pending"],summary["participants"],summary["missing_hash"])
                else:
                    logger.info("Native ticket lifecycle inventory no pending operations or missing archive hashes")
                await self.audit_open_ticket_privacy(self.bot.get_guild(GUILD_ID))
                self._lifecycle_inventory_logged=True
            except Exception:
                logger.warning("Native ticket lifecycle inventory unavailable",exc_info=True)
        # Optional staff-operated read-only startup check. No channel edits,
        # transcript posts, store state changes, or deletions are performed.
        preflight=os.environ.get("NATIVE_TICKET_ARCHIVE_PREFLIGHT_TICKET","")
        if self.production and preflight.isdecimal() and not getattr(self,"_archive_preflight_done",False):
            self._archive_preflight_done=True
            try:
                number=int(preflight)
                record=await asyncio.to_thread(self.store.get,number)
                guild=self.bot.get_guild(GUILD_ID)
                if not record or record.state!="open" or not record.channel_id or not guild:
                    raise ValueError("Open ticket or guild unavailable")
                channel=await guild.fetch_channel(record.channel_id)
                if (not isinstance(channel,discord.TextChannel) or channel.guild.id!=GUILD_ID
                        or parse_topic(channel.topic,guild.id,channel.category_id)!=(record.kind,record.owner_id)):
                    raise ValueError("Ticket preflight identity mismatch")
                await self.private_archive_channel(guild)
                await self.require_no_threads(channel)
                messages,snapshot=await history_snapshot(channel)
                data=await archive_bytes(record,messages,copy.deepcopy(snapshot),guild.filesize_limit)
                from native_ticket_viewer import Transcript
                transcript=Transcript(data,number)
                for path in transcript.attachments:
                    transcript.attachment(path)
                logger.info("Native ticket read-only archive preflight PASSED ticket=%s messages=%s attachments=%s bytes=%s",number,len(messages),len(transcript.attachments),len(data))
            except Exception as exc:
                logger.warning("Native ticket read-only archive preflight BLOCKED ticket=%s reason=%s",preflight,type(exc).__name__)
        # Rules are served from Explore Novus; do not publish or touch the old rules channel.
        try:
            await self.republish_join_novus_batch(self.bot.get_guild(GUILD_ID))
        except Exception:
            logger.exception("Native join batch withheld")
        try:
            await self.merge_support_hub_panels(self.bot.get_guild(GUILD_ID))
        except Exception:
            logger.exception("Support Hub merge withheld; preserving verified bindings")
        await self.refresh_bound_public_panels(self.bot.get_guild(GUILD_ID))
        try:
            await self.refresh_application_header_icons(self.bot.get_guild(GUILD_ID))
            await self.refresh_open_ticket_intros(self.bot.get_guild(GUILD_ID))
            await self.refresh_open_ticket_topics(self.bot.get_guild(GUILD_ID))
        except Exception:
            logger.exception("Native application introduction icon refresh withheld")
        try:
            await self.inventory_legacy_public_panels(self.bot.get_guild(GUILD_ID))
        except Exception:
            logger.exception("Legacy panel inventory withheld")
        roster_id=await self.refresh_staff_roster(self.bot.get_guild(GUILD_ID))
        try:
            guild=self.bot.get_guild(GUILD_ID)
            standard_id=await self.publish_native_standard(guild,roster_id)
            await self.order_native_application(guild,standard_id)
        except Exception:
            logger.exception("Native Standard publication withheld")
        if self.production and self.public_enabled and not getattr(self,"_ranking_guide_task",None):
            async def publish_clan_points():
                try:
                    from ranking_guide_publication import publish
                    await publish(self.bot,self.bot.get_guild(GUILD_ID))
                except Exception:
                    logger.exception("Clan points channel publication withheld")
            self._ranking_guide_task=asyncio.create_task(publish_clan_points())
        await self.cosmetic_public_repost(self.bot.get_guild(GUILD_ID))
        if self.production and self.viewer_origin:
            async with self.panel_lock:
                try:
                    await self.refresh_first_reward_receipt()
                    await self.compact_archive_receipt(1)
                except Exception:
                    logger.exception("Existing reward transcript link refresh withheld")
                try:
                    for line in await self.public_artwork_inventory(self.bot.get_guild(GUILD_ID)):
                        logger.info("Native panel artwork inventory %s",line)
                except Exception:
                    logger.warning("Native panel artwork inventory unavailable",exc_info=True)
                try:
                    channels=await self.public_permissions_preflight(self.bot.get_guild(GUILD_ID))
                    logger.info("Native public permissions preflight passed panels=%s",",".join(channels))
                except Exception:
                    logger.warning("Native public permissions preflight blocked",exc_info=True)
        if not self.panel_ids.get("academy"):
            return
        async with self.panel_lock:
            try:
                guild=self.bot.get_guild(GUILD_ID)
                if guild:
                    channel=await self.private_pilot_channel(guild)
                    await self.refresh_pilot_academy(guild,channel)
                    await self.refresh_open_pilot_tickets(guild)
            except Exception:
                logger.exception("Native academy pilot dropdown refresh withheld")

    # Legacy helper retained for offline regression coverage only; not a Discord command.
    async def publish_pilot_panels(self,interaction:discord.Interaction):
        if interaction.guild_id!=GUILD_ID or interaction.channel_id!=self.pilot_channel_id or not is_staff(interaction.user):
            return await interaction.response.send_message("Private pilot staff only.",ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        async with self.panel_lock:
            try:
                guild=interaction.guild
                actor=await guild.fetch_member(interaction.user.id)
                if not is_staff(actor):
                    raise ValueError("Staff authorization unavailable")
                channel=await self.private_pilot_channel(guild)
                await self.refresh_pilot_academy(guild,channel)
                await self.refresh_open_pilot_tickets(guild)
                for panel in PANEL_TEXT:
                    existing=self.panel_ids.get(panel)
                    if existing:
                        message=await channel.fetch_message(existing)
                        if message.author.id!=guild.me.id:
                            raise ValueError("Pilot panel author mismatch")
                        continue
                    # Recover an exact bot-owned opening after a crash before DB save.
                    matches=[msg async for msg in channel.history(limit=100) if msg.author.id==guild.me.id and
                        any(panel_title_matches(e.title,PANEL_TEXT[panel][0]) for e in msg.embeds) and
                        any(getattr(c,"custom_id",None)==f"novus:ticket:v1:{panel}" for row in msg.components for c in row.children)]
                    if len(matches)>1:
                        raise ValueError("Ambiguous pilot panel; manual reconciliation required")
                    view=PanelView(self,panel)
                    message=matches[0] if matches else await channel.send(embed=panel_embed(panel),view=view,allowed_mentions=NO_MENTIONS)
                    await asyncio.to_thread(self.store.save_pilot_panel,channel.id,panel,message.id)
                    self.panel_ids[panel]=message.id
                    self.bot.add_view(view,message_id=message.id)
                    self.views.append(view)
                await notice(interaction,True,"Five private pilot panels verified. No public panels changed.",ephemeral=True)
            except Exception:
                logger.exception("Native ticket pilot publication withheld")
                await interaction.followup.send("Pilot panel publication could not be verified; check private channel and logs.",ephemeral=True)
    async def private_release_channel(self,guild,actor):
        if not guild or guild.id!=GUILD_ID or not guild.chunked or not guild.me:
            raise ValueError("Full guild membership unavailable")
        if not is_staff(actor):
            raise ValueError("Release staff authorization unavailable")
        channel=await guild.fetch_channel(self.release_channel_id)
        if (not isinstance(channel,discord.TextChannel) or channel.guild.id!=GUILD_ID
                or channel.permissions_for(guild.default_role).view_channel
                or not channel.permissions_for(actor).view_channel):
            raise ValueError("Private staff release channel required")
        for member in guild.members:
            if member.id in (guild.me.id,guild.owner_id) or member.guild_permissions.administrator:
                continue
            if channel.permissions_for(member).view_channel and not is_staff(member):
                raise ValueError("Release channel is visible outside staff")
        return channel

    def release_request_allowed(self,interaction,confirm):
        return (interaction.guild_id==GUILD_ID and interaction.channel_id==self.release_channel_id
                and is_staff(interaction.user) and (self.production or not confirm))

    async def public_artwork_inventory(self,guild):
        """Read-only inventory: identify original panel messages without copying their art."""
        if not guild or guild.id!=GUILD_ID or not guild.me:
            return []
        lines=[]
        for panel,variable in PUBLIC_ARTWORK_ENV.items():
            if panel in PANEL_ARTWORK:
                await asyncio.to_thread(panel_artwork,panel)
                continue
            if os.environ.get(variable) or panel in CONFIRMED_ARTWORK_MESSAGES:
                continue
            channel=await guild.fetch_channel(panel_channel(panel))
            if not isinstance(channel,discord.TextChannel):
                continue
            if not channel.permissions_for(guild.me).read_message_history:
                continue
            candidates=[]
            async for message in channel.history(limit=100):
                if not (message.author.bot or message.webhook_id):
                    continue
                count=sum(1 for embed in message.embeds if embed.image and embed.image.url)
                count+=sum(1 for attachment in message.attachments
                    if (attachment.content_type or "").startswith("image/"))
                if not count:
                    continue
                # Do not log signed CDN URLs or message bodies. Selection stays with staff.
                candidates.append(f"{message.jump_url} ({count} image{'s' if count!=1 else ''})")
                if len(candidates)>=5:
                    break
            lines.append(f"{panel}: "+(" | ".join(candidates) if candidates else "No bot image candidates in latest 100 messages"))
        return lines

    async def public_permissions_preflight(self,guild):
        if not guild or guild.id!=GUILD_ID or not guild.chunked or not guild.me:
            raise ValueError("Full Novus guild membership unavailable")
        await self.private_archive_channel(guild)
        if not guild.me.guild_permissions.manage_channels or not guild.me.guild_permissions.manage_roles:
            raise ValueError("Sync channel/role management permission unavailable")
        required=set().union(*(reviewer_roles(kind) for kind in TYPES))
        if any(guild.get_role(rid) is None for rid in required):
            raise ValueError("Required reviewer role unavailable")
        for role_name in ("verified","member","squire","trial member","clan friend","raid elder"):
            role=guild.get_role(ROLE_IDS[role_name])
            if not role or not role.is_assignable():
                raise ValueError(f"Sync cannot manage {role_name}")
        apex=diary_bot(guild,"pvm-diary")
        if not apex.guild_permissions.manage_roles:
            raise ValueError("Apex cannot manage ranks")
        for rank in ("challenger","vanguard","paragon"):
            role=guild.get_role(ROLE_IDS[rank])
            if not role or role.managed or role>=apex.top_role:
                raise ValueError(f"Apex cannot assign {rank}")
        for category_id in {spec.category for spec in TYPES.values()}:
            category=await guild.fetch_channel(category_id)
            if not isinstance(category,discord.CategoryChannel) or not category.permissions_for(guild.me).manage_channels:
                raise ValueError(f"Ticket category {category_id} unavailable")
        result={}
        for panel in PANEL_TEXT:
            channel=await guild.fetch_channel(panel_channel(panel))
            if not isinstance(channel,discord.TextChannel):
                raise ValueError(f"Public panel destination unavailable: {panel}")
            perms=channel.permissions_for(guild.me)
            if not (perms.view_channel and perms.send_messages and perms.embed_links and perms.read_message_history):
                raise ValueError(f"Cannot publish {panel} in its intended channel")
            if panel=="application" and not perms.attach_files:
                raise ValueError("Cannot attach membership artwork")
            result[panel]=channel
        # Opening pings are never sent by this preflight.
        ping_ids=set().union(*(opening_ping_roles(kind,public=True) for kind in TYPES))
        if not guild.me.guild_permissions.mention_everyone and any(not guild.get_role(rid).mentionable for rid in ping_ids):
            raise ValueError("Sync cannot notify all configured ticket reviewer roles")
        return result

    async def public_release_preflight(self,guild):
        channels=await self.public_permissions_preflight(guild)
        config=await self.live_branding()
        result={}
        for panel,channel in channels.items():
            artwork_url=None
            artwork_bytes=None
            if panel in PANEL_ARTWORK and panel!="application":
                artwork_bytes=await asyncio.to_thread(panel_artwork,panel)
                artwork_url="attachment://"+PANEL_ARTWORK[panel][0]
            result[panel]=(channel,public_panel_embed(panel,guild,artwork_url,config),artwork_bytes)
        return result

    @app_commands.command(name="native_ticket_publish",description="Preflight or explicitly publish the five public ticket panels")
    @app_commands.guild_only()
    @app_commands.describe(confirm="False checks readiness only. True publishes after all release gates are enabled.")
    async def publish_public_panels(self,interaction:discord.Interaction,confirm:bool=False):
        if not self.release_request_allowed(interaction,confirm):
            return await interaction.response.send_message("Private release staff only.",ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        async with self.panel_lock:
            try:
                guild=interaction.guild
                actor=await guild.fetch_member(interaction.user.id)
                if not is_staff(actor):
                    raise ValueError("Staff authorization unavailable")
                await self.private_release_channel(guild,actor)
                if not confirm:
                    await self.public_permissions_preflight(guild)
                    missing=await self.public_artwork_inventory(guild)
                    if missing:
                        return await interaction.followup.send(
                            "Bot permissions and panel destinations passed. Original artwork configuration remains missing:\n"
                            +"\n".join(missing)[:1750],ephemeral=True,allowed_mentions=NO_MENTIONS,
                            suppress_embeds=True)
                targets=await self.public_release_preflight(guild)
                if not confirm:
                    return await interaction.followup.send("Public destinations, artwork and bot permissions passed preflight. No panels published or changed.",ephemeral=True)
                if not (self.public_enabled and self.public_grants_enabled and os.environ.get("NATIVE_TICKET_PUBLIC_PUBLISH_ENABLED")=="true"):
                    raise ValueError("Public publication gates are disabled")
                if not self.production:
                    raise ValueError("Pilot store cannot publish public panels")
                for panel,(channel,embed,artwork_bytes) in targets.items():
                    def matches(message):
                        return (message.author.id==guild.me.id and not message.webhook_id
                            and any(panel_title_matches(e.title,embed.title) for e in message.embeds)
                            and any(getattr(c,"custom_id",None)==f"novus:ticket:v1:{panel}" for row in message.components for c in row.children))
                    view=PanelView(self,panel)
                    existing=self.public_panels.get(panel)
                    if existing:
                        if existing[0]!=channel.id:
                            raise ValueError("Saved public destination mismatch")
                        message=await channel.fetch_message(existing[1])
                        if not matches(message):
                            raise ValueError("Existing public panel identity mismatch")
                        kwargs={"attachments":[panel_artwork_file(panel,artwork_bytes)]} if artwork_bytes else ({"attachments":[]} if panel=="application" else {})
                        await message.edit(embed=embed,view=view,allowed_mentions=NO_MENTIONS,**kwargs)
                    else:
                        found=[msg async for msg in channel.history(limit=100) if matches(msg)]
                        if len(found)>1:
                            raise ValueError("Ambiguous public panel recovery")
                        if found:
                            message=found[0]
                            kwargs={"attachments":[panel_artwork_file(panel,artwork_bytes)]} if artwork_bytes else ({"attachments":[]} if panel=="application" else {})
                            await message.edit(embed=embed,view=view,allowed_mentions=NO_MENTIONS,**kwargs)
                        else:
                            kwargs={"file":panel_artwork_file(panel,artwork_bytes)} if artwork_bytes else {}
                            message=await channel.send(embed=embed,view=view,allowed_mentions=NO_MENTIONS,**kwargs)
                        if not matches(await channel.fetch_message(message.id)):
                            raise ValueError("Public panel readback mismatch")
                        await asyncio.to_thread(self.store.save_public_panel,panel,channel.id,message.id)
                        self.public_panels[panel]=(channel.id,message.id)
                    verified=await channel.fetch_message(message.id)
                    if not matches(verified):
                        raise ValueError("Public panel verification failed")
                    if panel=="application":
                        await verify_plain_application(channel,message.id,matches)
                    if artwork_bytes:
                        await verify_public_artwork(channel,message.id,panel,artwork_bytes,matches)
                    self.bot.add_view(view,message_id=message.id)
                    self.views.append(view)
                    logger.info("Native public panel verified panel=%s channel=%s message=%s",panel,channel.id,message.id)
                await interaction.followup.send("All five native public panels verified. Existing MEE6 messages and controls were not modified.",ephemeral=True)
            except Exception:
                logger.exception("Native public panel preflight/publication stopped")
                await interaction.followup.send("Public release stopped. Check staff logs before retrying. MEE6 was not changed.",ephemeral=True)

    async def verified_owner(self,channel,kind):
        """Trusted ownership bridge for existing review cogs; no topic-only trust."""
        if not isinstance(channel,discord.TextChannel) or channel.guild.id!=GUILD_ID:
            return None
        try:
            record=await asyncio.to_thread(self.store.by_channel,channel.id)
            if not record or record.kind!=kind or record.state!="open" or not await self.record_in_scope(record):
                return None
            fresh=await channel.guild.fetch_channel(channel.id)
            try:
                owner=await fresh.guild.fetch_member(record.owner_id)
            except discord.NotFound as exc:
                if exc.code==10007:
                    # A departed owner is ineligible, not a transient recovery error.
                    # Preserve the ticket and recheck normally if they rejoin.
                    return None
                raise
            states=await asyncio.to_thread(self.store.participants,record.number)
            if (owner.bot or any(v!="active" for v in states.values())
                    or parse_topic(fresh.topic,fresh.guild.id,fresh.category_id)!=(kind,record.owner_id)
                    or not privacy_ok(fresh,owner,kind,states)):
                return None
            return owner
        except Exception:
            logger.warning("Native review owner could not be verified channel=%s",channel.id,exc_info=True)
            return None

    async def verified_form(self,channel,kind):
        owner=await self.verified_owner(channel,kind)
        if not owner:
            return None,None
        record=await asyncio.to_thread(self.store.by_channel,channel.id)
        if not record or record.state!="open" or record.kind!=kind or record.owner_id!=owner.id:
            return None,None
        answers=await asyncio.to_thread(self.store.form_answers,record.number)
        if not answers:
            return None,None
        return owner,validate_answers(kind,answers)

    async def verified_staff_context(self,interaction,*,participant_access=False,add=False,archive_only=False):
        """Require fresh staff membership, persisted ownership and actual privacy."""
        if archive_only and participant_access:
            raise ValueError("Archive authorization cannot change participants")
        guild=interaction.guild
        if guild is None or guild.id!=GUILD_ID:
            raise ValueError("Not a Novus ticket")
        record=await asyncio.to_thread(self.store.by_channel,interaction.channel_id)
        if not record or record.state!="open" or not await self.record_in_scope(record):
            raise ValueError("Not an open native pilot ticket")
        actor=await guild.fetch_member(interaction.user.id)
        channel=await guild.fetch_channel(record.channel_id)
        departed_owner_id=None
        try:
            owner=await guild.fetch_member(record.owner_id)
        except discord.NotFound as exc:
            # Only Discord's explicit Unknown Member is proof of departure.
            # Do not relax live owner requirements for approvals, participant
            # changes, reward claims, or any other missing resource.
            if not archive_only or record.kind=="winnings" or exc.code!=10007:
                raise
            owner=None
            departed_owner_id=record.owner_id
        states=await asyncio.to_thread(self.store.participants,record.number)
        authorized=is_staff(actor) if not participant_access else participant_actor_allowed(
            record.kind,staff=is_staff(actor),owner=actor.id==record.owner_id,
            public=await asyncio.to_thread(self.store.is_public_ticket,record.number),add=add)
        if (actor.bot or not authorized or (owner is not None and owner.bot)
                or not isinstance(channel,discord.TextChannel)
                or not channel.permissions_for(actor).view_channel
                or parse_topic(channel.topic,guild.id,channel.category_id)!=(record.kind,record.owner_id)
                or any(v!="active" for v in states.values())
                or not privacy_ok(channel,owner,record.kind,states,departed_owner_id=departed_owner_id)):
            raise ValueError("Ticket access could not be verified")
        return record,actor,channel,owner,states

    async def open_participant_select(self,interaction,add):
        await interaction.response.defer(ephemeral=True,thinking=True)
        try:
            record,*_=await self.verified_staff_context(interaction,participant_access=True,add=add)
        except Exception:
            await interaction.followup.send("You do not have permission to perform this participant action in this ticket.",ephemeral=True)
            return
        subject=add and record.kind=="report" and await asyncio.to_thread(self.store.is_staff_report,record.number)
        prompt=("Choose a report subject. Added members can read previous messages; the archived report will also appear in their private Conduct Record."
                if subject else "Choose a member. Added members can read previous messages." if add else "Choose a participant to remove.")
        await interaction.followup.send(
            prompt,
            view=ParticipantSelect(self,interaction.user.id,interaction.channel_id,add),ephemeral=True)

    async def change_participant(self,interaction,member_id,add):
        await interaction.response.defer(ephemeral=True,thinking=True)
        try:
            record,actor,channel,owner,states=await self.verified_staff_context(interaction,participant_access=True,add=add)
            guild=channel.guild
            member=await guild.fetch_member(member_id)
            if (member.id in (owner.id,guild.owner_id,guild.me.id) or member.bot
                    or member.guild_permissions.administrator
                    or {r.id for r in member.roles}&reviewer_roles(record.kind)):
                raise ValueError("Protected participant")
            if add and not is_staff(actor) and not ({r.id for r in member.roles}&{ROLE_IDS["member"],ROLE_IDS["trial member"],ROLE_IDS["clan friend"]}):
                raise ValueError("Owner invitations require a clan member, trial member or clan friend")
            if add and (member.id in states or channel.permissions_for(member).view_channel):
                raise ValueError("Already has access")
            if not add and member.id not in states:
                raise ValueError("Not an invited participant")
            if not await asyncio.to_thread(self.store.begin_participant,record.number,channel.id,member.id,add):
                raise ValueError("Concurrent or uncertain access change")
            overwrite=participant_permissions() if add else discord.PermissionOverwrite(view_channel=False)
            await channel.set_permissions(member,overwrite=overwrite,reason=f"Native ticket participant access by {actor.id}")
            fresh=await guild.fetch_channel(channel.id)
            expected=set(states)
            if add:
                expected.add(member.id)
            else:
                expected.remove(member.id)
            if (not privacy_ok(fresh,owner,record.kind,expected)
                    or fresh.permissions_for(member).view_channel!=add
                    or (add and not fresh.permissions_for(member).send_messages)):
                raise ValueError("Permission change not verified")
            if not await asyncio.to_thread(self.store.confirm_participant,record.number,channel.id,member.id,add):
                raise ValueError("Participant receipt not recorded")
            await fresh.send(f"{member.mention} was {'added to' if add else 'removed from'} this ticket.",
                allowed_mentions=NO_MENTIONS)
            await notice(interaction,True,"Participant access verified.",ephemeral=True)
        except Exception:
            logger.warning("Native ticket participant change withheld or requires reconciliation",exc_info=True)
            await interaction.followup.send("Access change could not be completed or verified. Staff must review before retrying.",ephemeral=True)

    async def viewer_authorize(self,member_id):
        try:
            guild=self.bot.get_guild(GUILD_ID)
            if not guild:
                return False
            member=await guild.fetch_member(member_id)
            if member.bot or not is_staff(member):
                return False
            archive=await self.private_archive_channel(guild)
            return archive.permissions_for(member).view_channel and archive.permissions_for(member).read_message_history
        except Exception:
            return False

    async def viewer_archive(self,number):
        """Retrieve only a verified recorded receipt; never accept a client URL."""
        try:
            record=await asyncio.to_thread(self.store.get,number)
            expected=await asyncio.to_thread(self.store.archive_hash,number)
            if not record or not expected or record.state not in ("archived","deleted") or not record.transcript_id:
                return None
            guild=self.bot.get_guild(GUILD_ID)
            if not guild:
                return None
            channel=await self.private_archive_channel(guild)
            message=await channel.fetch_message(record.transcript_id)
            if message.author.id!=guild.me.id:
                return None
            if not message.attachments:
                data=await asyncio.to_thread(self.store.retained_archive,number)
            elif (len(message.attachments)==1
                    and message.attachments[0].filename==f"novus-ticket-{number}.zip"
                    and message.attachments[0].size<=24*1024*1024):
                data=await message.attachments[0].read()
            else:
                return None
            return data if data and digest(data)==expected else None
        except Exception:
            return None

    async def private_archive_channel(self,guild):
        channel=await guild.fetch_channel(TRANSCRIPT_CHANNEL)
        if (not isinstance(channel,discord.TextChannel) or channel.guild.id!=GUILD_ID
                or not guild.chunked or guild.me is None
                or channel.permissions_for(guild.default_role).view_channel):
            raise ValueError("Archive destination not verified")
        for target,overwrite in channel.overwrites.items():
            if overwrite.view_channel is True and target.id not in STAFF_IDS|{guild.me.id,guild.owner_id}:
                # Refuse unknown access grants, including other bot identities.
                raise ValueError("Unexpected archive access grant")
        for member in guild.members:
            if (member.id in (guild.me.id,guild.owner_id) or member.guild_permissions.administrator):
                continue
            if channel.permissions_for(member).view_channel and not is_staff(member):
                raise ValueError("Archive is visible outside staff")
        permissions=channel.permissions_for(guild.me)
        if not all((permissions.view_channel,permissions.read_message_history,
                    permissions.send_messages,permissions.attach_files,permissions.embed_links)):
            raise ValueError("Archive destination lacks bot permissions")
        return channel

    async def open_archive_confirmation(self,interaction):
        await interaction.response.defer(ephemeral=True,thinking=True)
        try:
            await self.verified_staff_context(interaction,archive_only=True)
            await self.private_archive_channel(interaction.guild)
        except Exception:
            await interaction.followup.send("Ticket or archive permissions could not be verified.",ephemeral=True)
            return
        await interaction.followup.send(
            "Archive this ticket and delete the channel?",
            view=ArchiveConfirmation(self,interaction.user.id,interaction.channel_id),ephemeral=True)

    async def require_no_threads(self,channel):
        if any(t.parent_id==channel.id for t in await channel.guild.active_threads()):
            raise ValueError("Ticket contains active threads")
        if any([t async for t in channel.archived_threads(limit=1)]):
            raise ValueError("Ticket contains archived threads")
        if any([t async for t in channel.archived_threads(limit=1,private=True)]):
            raise ValueError("Ticket contains archived private threads")

    async def archive_ticket(self,interaction):
        await interaction.response.defer(ephemeral=True,thinking=True)
        try:
            record,actor,channel,owner,states=await self.verified_staff_context(interaction,archive_only=True)
            if record.kind == "winnings":
                raise ValueError("Reward claims must be closed through reward delivery confirmation")
            await self.archive_verified_ticket(record,actor,channel)
        except AttachmentUnavailable:
            # This exception is raised only while building the preflight archive,
            # before begin_archive, freezing, or deletion.
            logger.warning("Native archive withheld: original attachment unavailable")
            await interaction.followup.send("An original attachment could not be downloaded completely. The ticket is unchanged and remains open. Try archiving again later.",ephemeral=True)
        except Exception:
            logger.exception("Native archive stopped; reconcile uncertain archive or deletion")
            try:
                await interaction.followup.send("Archive or deletion could not be fully verified. Staff must reconcile before retrying.",ephemeral=True)
            except discord.NotFound:
                logger.warning("Native archive status could not be delivered: interaction channel unavailable")

    async def archive_reward_claim(self,guild,actor_id,competition_id,owner_id,channel_id):
        """Adopt an existing verified competition claim into the production archive."""
        if not self.production or os.environ.get("NATIVE_REWARD_ARCHIVE_ENABLED")!="true":
            raise ValueError("Production reward archival is not enabled")
        if not guild or guild.id!=GUILD_ID or not guild.chunked or not guild.me:
            raise ValueError("Guild membership unavailable")
        actor=await guild.fetch_member(actor_id)
        if actor.bot or actor.id==owner_id or not {r.id for r in actor.roles}&{ROLE_IDS[n] for n in ("founder","council","moderator")}:
            raise ValueError("Reward archival staff authorization unavailable")
        # Match the independently persisted paid competition record, never just a topic.
        with closing(sqlite3.connect("wom_multi.db")) as db:
            paid=db.execute("""SELECT 1 FROM weekly_prize_claims c JOIN weekly_payouts p
                ON p.competition_id=c.competition_id WHERE c.competition_id=?
                AND c.discord_id=? AND c.ticket_id=? AND c.ticket_state='created'""",
                (competition_id,owner_id,channel_id)).fetchone()
        if not paid:
            raise ValueError("Recorded reward payout unavailable")
        channel=await guild.fetch_channel(channel_id)
        owner=await guild.fetch_member(owner_id)
        if (not isinstance(channel,discord.TextChannel) or channel.guild.id!=GUILD_ID
                or channel.category_id!=TYPES["winnings"].category
                or not claim_topic_matches(channel.topic,competition_id,owner_id)
                or not channel.permissions_for(actor).view_channel
                or not privacy_ok(channel,owner,"winnings")):
            raise ValueError("Reward claim identity or privacy unavailable")
        await self.private_archive_channel(guild)
        await self.require_no_threads(channel)
        record,created=await asyncio.to_thread(self.store.reserve_winnings,competition_id,owner_id)
        if record.state=="creating" and record.channel_id is None:
            if not await asyncio.to_thread(self.store.opened,record.number,channel_id):
                raise ValueError("Reward archive binding unavailable")
            record=await asyncio.to_thread(self.store.get,record.number)
        if not record or record.state!="open" or record.channel_id!=channel_id:
            raise ValueError("Reward archive requires reconciliation")
        await self.archive_verified_ticket(record,actor,channel,competition_id=competition_id)

    async def archive_verified_ticket(self,record,actor,channel,*,competition_id=None):
        guild=channel.guild
        if record.kind=="winnings":
            if (not self.production or competition_id is None
                    or await asyncio.to_thread(self.store.winnings_competition,record.number)!=competition_id
                    or not claim_topic_matches(channel.topic,competition_id,record.owner_id)):
                raise ValueError("Competition archive identity mismatch")
        elif competition_id is not None:
            raise ValueError("Unexpected competition archive")
        destination=await self.private_archive_channel(guild)
        await self.require_no_threads(channel)
        # Preflight the complete history before changing permissions.
        messages,snapshot=await history_snapshot(channel)
        data=await archive_bytes(record,messages,copy.deepcopy(snapshot),guild.filesize_limit)
        if not await asyncio.to_thread(self.store.begin_archive,record.number,channel.id):
            raise ValueError("Archive already in progress")
        # Freeze ordinary participants and reviewer roles while retaining read access.
        # Administrators bypass Discord overwrites; re-read history before deletion.
        overwrites=channel.overwrites
        for target,overwrite in overwrites.items():
            if target.id!=guild.me.id:
                overwrite.send_messages=False
                overwrite.create_public_threads=False
                overwrite.create_private_threads=False
                overwrite.send_messages_in_threads=False
                overwrite.add_reactions=False
        await channel.edit(overwrites=overwrites,reason=f"Native ticket archive by {actor.id}")
        fresh=await guild.fetch_channel(channel.id)
        if record.kind=="winnings":
            identity_ok=(fresh.guild.id==GUILD_ID and fresh.category_id==TYPES["winnings"].category
                and claim_topic_matches(fresh.topic,competition_id,record.owner_id))
        else:
            identity_ok=parse_topic(fresh.topic,guild.id,fresh.category_id)==(record.kind,record.owner_id)
        if not identity_ok:
            raise ValueError("Ticket identity changed")
        for member in guild.members:
            if member.id in (guild.me.id,guild.owner_id) or member.guild_permissions.administrator:
                continue
            if fresh.permissions_for(member).view_channel and fresh.permissions_for(member).send_messages:
                raise ValueError("Ticket could not be frozen")
        await self.require_no_threads(fresh)
        _,current=await history_snapshot(fresh)
        if current!=snapshot:
            raise ValueError("Ticket changed during archive")
        destination=await self.private_archive_channel(guild)
        filename=f"novus-ticket-{record.number}.zip"
        counts={}
        for message in messages:
            if not message.author.bot:
                counts[message.author.id]=counts.get(message.author.id,0)+1
        participants=[f"{count} message{'s' if count!=1 else ''} by <@{uid}>"
                      for uid,count in sorted(counts.items(),key=lambda item:(-item[1],item[0]))]
        listed=[]
        for line in participants:
            if len("\n".join([*listed,line]))>950:
                break
            listed.append(line)
        if len(listed)<len(participants):
            listed.append(f"+{len(participants)-len(listed)} more in transcript")
        embed=discord.Embed(title=f"Ticket #{record.number} | {fresh.name.removeprefix(str(record.number)+'-')}",
            description=intro_title(record.kind),color=CYAN)
        embed.add_field(name="Created by",value=f"<@{record.owner_id}> · <t:{int(fresh.created_at.timestamp())}:R>",inline=False)
        embed.add_field(name="Closed by",value=f"<@{actor.id}> · <t:{int(discord.utils.utcnow().timestamp())}:R>",inline=False)
        embed.add_field(name="Participants",value="\n".join(listed) or "No participant messages",inline=False)
        embed.set_thumbnail(url=novus_icon_url(guild))
        receipt=await destination.send(embed=embed,file=discord.File(io.BytesIO(data),filename=filename),
            view=ArchiveView(self,record.number,reopen=record.kind in REOPEN_KINDS),allowed_mentions=NO_MENTIONS)
        destination=await self.private_archive_channel(guild)
        verified=await destination.fetch_message(receipt.id)
        if (verified.author.id!=guild.me.id or len(verified.attachments)!=1
                or verified.attachments[0].filename!=filename
                or digest(await verified.attachments[0].read())!=digest(data)):
            raise ValueError("Archive delivery not verified")
        await self.require_no_threads(fresh)
        _,current=await history_snapshot(fresh)
        if current!=snapshot:
            raise ValueError("Ticket changed after archival")
        if not await asyncio.to_thread(self.store.confirm_archive,record.number,channel.id,receipt.id,digest(data)):
            raise ValueError("Archive receipt not recorded")
        if not await asyncio.to_thread(self.store.deletion_allowed,record.number,channel.id):
            raise ValueError("Deletion is not authorized")
        await self.private_archive_channel(guild)
        await self.require_no_threads(fresh)
        _,current=await history_snapshot(fresh)
        if current!=snapshot:
            raise ValueError("Ticket changed before deletion")
        await fresh.delete(reason=f"Verified native archive {receipt.id}")
        try:
            await guild.fetch_channel(channel.id)
        except discord.NotFound:
            pass
        else:
            raise ValueError("Channel deletion not confirmed")
        if not await asyncio.to_thread(self.store.confirm_deleted,record.number,channel.id):
            raise ValueError("Deletion receipt not recorded")
        # Deleting the channel invalidates its interaction webhook.
        # Confirm durable success in logs instead of attempting a reply in it.
        logger.info("Native ticket archive and deletion verified number=%s channel=%s receipt=%s",
                    record.number,channel.id,receipt.id)
        try:
            await self.compact_archive_receipt(record.number)
        except Exception:
            # Archive/deletion succeeded; a failed cosmetic cleanup must not undo it.
            logger.exception("Native transcript compaction withheld number=%s",record.number)
        if record.kind=="report":
            try:
                review=self.bot.get_cog("MemberReviews")
                if review is not None:
                    await review.sync_report_transcripts(guild,number=record.number)
            except Exception:
                # The source transcript is durable; the private conduct link
                # is independently retried by MemberReviews.
                logger.exception("Report transcript conduct association pending number=%s",record.number)


    async def reopen_ticket(self,interaction):
        await interaction.response.defer(ephemeral=True,thinking=True)
        try:
            guild=interaction.guild
            if guild is None or guild.id!=GUILD_ID or interaction.channel_id!=TRANSCRIPT_CHANNEL:
                raise ValueError("Not the transcript channel")
            actor=await guild.fetch_member(interaction.user.id)
            if not is_staff(actor):
                raise ValueError("Staff only")
            archive=await self.private_archive_channel(guild)
            message_id=getattr(interaction.message,"id",None)
            original=await asyncio.to_thread(self.store.by_transcript,message_id)
            if original and original.state=="deleted" and await self.record_in_scope(original) and original.kind not in REOPEN_KINDS:
                await interaction.followup.send("This ticket type does not support reopening during the pilot.",ephemeral=True)
                return
            if (not original or original.state!="deleted" or original.kind not in REOPEN_KINDS
                    or not await self.record_in_scope(original)):
                raise ValueError("No verified deleted pilot ticket")
            receipt=await archive.fetch_message(message_id)
            if (receipt.author.id!=guild.me.id or await self.viewer_archive(original.number) is None):
                raise ValueError("Archive receipt invalid")
            owner=await guild.fetch_member(original.owner_id)
            category=await guild.fetch_channel(TYPES[original.kind].category)
            if owner.bot or not guild.chunked or not isinstance(category,discord.CategoryChannel):
                raise ValueError("Owner or category unavailable")
            for existing in category.text_channels:
                if owner in existing.overwrites and existing.permissions_for(owner).view_channel:
                    raise ValueError("Existing ticket requires review")
            overwrites=ticket_overwrites(guild,owner,original.kind)
            record,created=await asyncio.to_thread(self.store.reserve_reopen,original.number,receipt.id,staff_report=original.kind=="report" and is_staff(owner))
            if not created:
                raise ValueError("Ticket already reopened or pending")
            channel=await guild.create_text_channel(channel_name(record.number,await asyncio.to_thread(ticket_owner_name,owner),record.kind),
                category=category,topic=ticket_topic(record.kind,owner.id),overwrites=overwrites,
                reason=f"Reopen native ticket {original.number} by {actor.id}")
            channel=await guild.fetch_channel(channel.id)
            if (parse_topic(channel.topic,guild.id,channel.category_id)!=(record.kind,record.owner_id)
                    or not privacy_ok(channel,owner,record.kind)):
                raise ValueError("Reopened ticket privacy not verified")
            if not await asyncio.to_thread(self.store.opened,record.number,channel.id):
                raise ValueError("Reopened ticket state not recorded")
            embed=discord.Embed(title=intro_title(record.kind),
                description=f"Ticket #{original.number} has been reopened. Please continue the conversation here.",color=intro_color(record.kind))
            await channel.send(embed=embed,view=TicketControlView(self,record.kind),allowed_mentions=NO_MENTIONS)
            # Prior transcript stays staff-only. Previous invitees are not restored.
            await receipt.edit(view=ArchiveView(self,original.number,reopen=False) if self.viewer_origin else None)
            await archive.send(f"Ticket #{original.number} reopened as {channel.mention}.",allowed_mentions=NO_MENTIONS)
            await notice(interaction,True,f"Ticket reopened: {channel.mention}",ephemeral=True)
        except Exception:
            logger.exception("Native ticket reopening withheld or requires reconciliation")
            await interaction.followup.send("Ticket could not be reopened or verified. Staff must review before retrying.",ephemeral=True)

    async def create_ticket(self,interaction,kind,message_id,answers):
        if not self.authorized(interaction,kind,message_id):
            await interaction.response.send_message("This pilot is not available.",ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True,thinking=True)
        guild=interaction.guild
        try:
            public=not self.is_pilot_request(interaction,kind,message_id)
            if public:
                owner=await self.public_request_owner(guild,interaction,kind,message_id)
            else:
                await self.private_pilot_channel(guild)
                owner=await guild.fetch_member(interaction.user.id)
            category=await guild.fetch_channel(TYPES[kind].category)
            if owner.bot or not guild.chunked or not isinstance(category,discord.CategoryChannel):
                raise ValueError("Pilot preflight failed")
            # A category can be visible while its unsynced child tickets are private.
            # Supply explicit overwrites atomically at creation; never inherit or
            # change category permissions. Verify actual child visibility before posting.
            overwrites=ticket_overwrites(guild,owner,kind)
            role_ids=opening_ping_roles(kind,public=public)
            roles=[guild.get_role(rid) for rid in sorted(role_ids)]
            if any(role is None for role in roles):
                raise ValueError("Required notification role unavailable")
            if roles and any(not role.mentionable for role in roles) and not guild.me.guild_permissions.mention_everyone:
                raise ValueError("Bot cannot notify configured roles")
            # Do not create a native ticket while an existing ticket owned by
            # this user is visible in that category. Ambiguous legacy ownership
            # is deliberately conservative during the pilot.
            for existing in category.text_channels:
                if existing.permissions_for(owner).view_channel and owner in existing.overwrites:
                    await interaction.followup.send("An existing ticket needs to be reviewed first.",ephemeral=True)
                    return
            record,created=await asyncio.to_thread(self.store.reserve,kind,owner.id,public=public,staff_report=kind=="report" and is_staff(owner))
            if not created:
                await interaction.followup.send("A request already exists or is pending reconciliation.",ephemeral=True)
                return
            if TYPES[kind].fields:
                await asyncio.to_thread(self.store.save_form,record.number,answers)
            channel=await guild.create_text_channel(channel_name(record.number,await asyncio.to_thread(ticket_owner_name,owner),kind),
                category=category,topic=ticket_topic(kind,owner.id),overwrites=overwrites,
                reason="Novus native ticket pilot")
            channel=await guild.fetch_channel(channel.id)
            if parse_topic(channel.topic,guild.id,channel.category_id)!=(kind,owner.id) or not privacy_ok(channel,owner,kind):
                raise ValueError("Created channel privacy could not be verified")
            if not await asyncio.to_thread(self.store.opened,record.number,channel.id):
                raise ValueError("Ticket state could not be recorded")
            # Ping only the intended roles, once, on actual production creation.
            embed=intro_embed(kind,answers)
            if kind=="pvm-diary":
                # Apex checks this actual Sync-authored opening message, not
                # a user-provided topic or impersonated legacy ticket.
                embed.add_field(name="Applicant",value=f"<@{owner.id}>",inline=False)
            if roles and any(not role.mentionable for role in roles) and not channel.permissions_for(guild.me).mention_everyone:
                raise ValueError("Created channel notification permission not verified")
            await channel.send(content=" ".join(role.mention for role in roles) or None,
                embed=embed,view=TicketControlView(self,kind,public_diary=public and kind=="pvm-diary"),
                allowed_mentions=discord.AllowedMentions(roles=roles,users=False,everyone=False,replied_user=False) if roles else NO_MENTIONS)
            if kind=="application":
                adapter=self.bot.get_cog("ApplicationCog")
                if adapter:
                    await adapter.publish(channel)
            elif kind=="raid-elder":
                adapter=self.bot.get_cog("ElderCog")
                if adapter:
                    await adapter.scan(channel)
            await notice(interaction,True,f"Ticket created: {channel.mention}",ephemeral=True)
        except Exception:
            logger.exception("Native ticket pilot failed; reservation retained for reconciliation")
            await interaction.followup.send("Ticket creation could not be verified. Staff must review before retrying.",ephemeral=True)

async def setup(bot):
    # Production storage is independent of the private pilot database.
    # Public creation and publication remain explicitly gated.
    if os.environ.get("NATIVE_TICKET_PRODUCTION_ENABLED")=="true":
        path=Path(os.environ.get("NATIVE_TICKET_DB","native_tickets.sqlite3"))
        store=TicketStore(path)
        await bot.add_cog(NativeTicketCog(bot,0,{},store,0))
        return
    if os.environ.get("NATIVE_TICKET_PILOT_ENABLED")!="true":
        return
    owner=int(os.environ["NATIVE_TICKET_PILOT_USER_ID"])
    channel_id=int(os.environ["NATIVE_TICKET_PILOT_CHANNEL_ID"])
    if owner<=0 or channel_id<=0 or channel_id in {panel_channel(p) for p in PANEL_TEXT}:
        raise ValueError("Explicit private pilot targets required")
    path=Path(os.environ.get("NATIVE_TICKET_PILOT_DB","native_tickets_pilot.sqlite3"))
    store=TicketStore(path)
    panel_ids=store.pilot_panels(channel_id)
    await bot.add_cog(NativeTicketCog(bot,owner,panel_ids,store,channel_id))


