"""Thursday/Sunday 2 PM ET trial reports with quiet in-place refreshes."""
import asyncio
import datetime as dt
import json
import logging
import os
import re
import sqlite3
from contextlib import closing
from zoneinfo import ZoneInfo

import discord
from discord.ext import commands,tasks
from novus_roles import ROLE_IDS
from novus_brand_palette import CHAMPAGNE
from cogs.application_cog import GUILD,EXTRAS,RAIDS
from cogs.trial_kc_eligibility_cog import episode,kc_qualification,HUB,rpp_benchmark_icon
from cogs.vouches_cog import is_trial,get_vouches
from trial_policy import STANDARD_RAID_KC, ALTERNATE_RAID_KC, REQUIRED_VOUCHES, PATHWAY_NAMES
from novus_logging import check, STATUS_WARNING, STATUS_X, STATUS_PENDING
from rpp_progress import RPP_CA
from novus_progress import load_progress_emojis, style_progress, style_trial_kc
from static_panel_rotation import rotate_edited_static_panel

ET=ZoneInfo("America/New_York")
logger=logging.getLogger("WOMBot")
LINK="https://discord.com/channels/1532817291048124466/1537889319220551753/1577123551306186765"
TITLE="✦ Novus Trial Member Progress"
REVIEW_LINK=f"[**Apply for Full Membership**]({LINK})"
OLD_REVIEW_LINK=f"[**Apply for Staff Review**]({LINK})"
VOUCH_GUIDE_LINK="[Raid Trial Vouch Guide](https://discord.com/channels/1532817291048124466/1544747251983843349/1574465292791320678)"


OLD_REPORT_COMMANDS="-# `/rpp` Raid prep progress • `/vouches` View vouches"
REPORT_COMMANDS="-# `/rpp` Raid prep progress • `/vouches` Staff review"
OLD_TRIAL_RESOURCE_PANEL="## ✦ Novus | Trial Member Resources\n\n**Membership & Eligibility**\n• `!reqs` Full membership requirements.\n• `!trial` Trial pathways, requirements and proof guidelines.\n\n**Trial Membership Pathways**\n• **KC Progression (1 Month):** Meet full membership requirements.\n• **Raid Prep Program (1 Month):** Complete structured PvM objectives and mentorship.\n• **Raid Trial (2 Weeks):** Obtain three unique member vouches.\n\n**Progress & Commands**\n• `/rpp` Track your individual KC, Combat Achievements and remaining RPP objectives.\n• `/vouch` Used by full members to submit vouches for Raid Trial participants.\n\n**Progress Tracking**\nAutomated trial progress reports are posted every **Sunday and Thursday at 2 PM ET**. Keep your Wise Old Man and RuneProfile profiles updated.\n\n**Ready for Full Membership?**\n[Apply for Full Membership](https://discord.com/channels/1532817291048124466/1537889319220551753/1577123551306186765)\n\n-# Contact staff for guidance, mentorship or assistance with your trial."
TRIAL_RESOURCE_PANEL="## ✦ Novus | Trial Member Resources\n\n**Membership & Eligibility**\n• `!reqs` Full membership requirements.\n• `!trial` Trial pathways, objectives and proof guidelines.\n\n**Trial Pathways**\n• **KC Progression (1 Month):** Meet full membership KC requirements.\n• **Raid Prep Program (1 Month):** Complete the required PvM KC and Combat Achievements.\n• **Raid Trial (2 Weeks):** Obtain three unique member vouches.\n\n**Commands**\n• `/rpp` View your personal Raid Prep progress.\n• `/vouch` Full members and staff can vouch for Raid Trial participants after raiding together.\n\n**Progress Tracking**\nThe pinned trial progress report is updated daily. New reports are posted every Sunday and Thursday at 2 PM ET.\n\nKeep Wise Old Man updated and enable RuneProfile. Open Combat Achievements and Collection Log in-game to sync your progress.\n\n**Ready for Full Membership?**\n[Apply for Full Membership](https://discord.com/channels/1532817291048124466/1537889319220551753/1577123551306186765)\n\n-# Contact staff for guidance, mentorship or an extension if needed."
VOUCH_GUIDE_MESSAGE_ID=1574465292791320678
OLD_VOUCH_GUIDE="## ✦ Raid Trial Vouches\n\nFor applicants on the **Raid Trial** pathway (see `!trial`):\n\n• Earn **3 unique vouches** from Novus members you've raided with within **2 weeks**.\n• Have each member use `/vouch` and select your Discord name.\n• At **3/3 vouches**, staff is automatically notified to review your trial.\n\n-# Vouches do not guarantee full membership approval."
VOUCH_GUIDE="## ✦ Raid Trial Vouches\n\nFor applicants on the **Raid Trial** pathway (see `!trial`):\n\n• Earn **3 unique vouches** from full Novus members or staff you've raided with during your **2-week trial**.\n• Ask each person to use `/vouch` and select your Discord name.\n• Track your vouches in the pinned trial progress report.\n• At **3/3 vouches**, staff is automatically notified for review.\n\n-# Vouches do not guarantee full membership approval."
from ranking_guide import guide_channel,TRIAL_CP_TEXT
LAUNCH_TRIAL_RESOURCE_PANEL=TRIAL_RESOURCE_PANEL.replace(
    "Keep Wise Old Man updated and enable RuneProfile. Open Combat Achievements and Collection Log in-game to sync your progress.",
    "Keep Wise Old Man updated. RuneProfile can automatically detect achievements; otherwise use `/rank` to submit proof."
).replace("**Ready for Full Membership?**","**Novus Points**\n"+TRIAL_CP_TEXT+"\nUse `/rank` to see NP and progression. Select Ranking System in The Standard for the full guide.\n\n**Ready for Full Membership?**")
LAUNCH_VOUCH_GUIDE=VOUCH_GUIDE.replace("-# Vouches do not guarantee full membership approval.",
    "**Full membership:** "+TRIAL_CP_TEXT+" Use `/rank` for progress.")

IMMEDIATE_REFRESH_KEY="2026-12-18-trial-report-known-unmet-v7"
RPP_SYNC_NOTE="-# ? CAs: Enable `RuneProfile` and open Combat Achievements and Collection Log in-game to sync."


def rpp_report_icon(kc, minimum, upper, ca_done=None, ca_total=None):
    """A known unmet requirement wins over missing evidence; checks require both."""
    kc_known=type(kc) is int and kc>=0
    ca_known=(type(ca_total) is int and ca_total>0 and
              type(ca_done) is int and 0<=ca_done<=ca_total)
    if (kc_known and kc<minimum) or (ca_known and ca_done<ca_total):
        return STATUS_X
    if not kc_known or (ca_total is not None and not ca_known):
        return STATUS_PENDING
    return rpp_benchmark_icon(kc, minimum, upper)


def required_ca_counts():
    counts={}
    for _,_,boss in RPP_CA:
        name=boss.removeprefix("The ")
        if name=="Corrupted Hunllef":
            name="Corrupted Gauntlet"
        counts[name]=counts.get(name,0)+1
    return counts


def compact_rpp_report(content):
    """Keep each RPP boss row, omit redundant totals and apply the 5 KC CG rule."""
    lines=[]
    in_rpp=False
    ca_counts=required_ca_counts()
    for line in content.split("\n"):
        if line.startswith("### "):
            in_rpp=line.strip()=="### Raid Prep Program"
        elif line.startswith("## "):
            in_rpp=False
        if not in_rpp:
            lines.append(line)
            continue
        if (line.startswith("**KC benchmarks:**") or
            re.fullmatch(r"\*\*\d+/\d+ required CAs(?: \(partial\))?\*\*",line)
            or "RuneProfile CA data unverified" in line):
            continue
        match=re.fullmatch(r"(\S+) (.+?): (\d+|\?)/(\d+)(?:[-–](\d+))?(?: KC)?(?: • (\d+|\?)/(\d+) CAs)?",line)
        if match:
            icon,name,kc,low,high,ca_done,ca_total=match.groups()
            if name=="Corrupted Gauntlet" and low=="5" and high=="10":
                high=None
            target=low+("-"+high if high else "")
            expected=ca_counts.get(name)
            if expected is not None and (ca_total is None or int(ca_total)!=expected):
                ca_done,ca_total="?",str(expected)
            done=int(ca_done) if ca_done is not None and ca_done.isdigit() else None
            total=int(ca_total) if ca_total is not None else None
            tail=f" • {ca_done}/{ca_total} CAs" if ca_done is not None else ""
            icon=rpp_report_icon(int(kc) if kc.isdigit() else None,int(low),int(high or low),done,total)
            line=f"{icon} {name}: {kc}/{target}{tail}"
        lines.append(line)
    return "\n".join(lines)


def format_trial_report_resources(content):
    """Keep report resources concise, preserving member progress and dates."""
    lines=[]
    for line in content.split("\n"):
        stripped=line.strip()
        if re.fullmatch(r"-#\s+\d+ active trials?\s+•\s+\d+ ready for staff review",stripped):
            continue
        if stripped in ("Mentor / recorded proof still required.","Mentor/recorded proof required for staff review."):
            continue
        if stripped in (VOUCH_GUIDE_LINK,"-# "+VOUCH_GUIDE_LINK,RPP_SYNC_NOTE):
            continue
        if stripped.startswith("-# ") and re.match(r"^\s*`?(?:!reqs|!trial|!rpp|!raidtrial|/rpp|/vouch(?:es)?)`?(?:\s|$)",stripped[3:]):
            continue
        lines.append(line)
    footer=next((i for i in range(len(lines)-1,-1,-1) if lines[i].startswith("-# Last updated:")),len(lines))
    while footer>0 and not lines[footer-1].strip():
        del lines[footer-1]
        footer-=1
    lines[footer:footer]=["",REPORT_COMMANDS,""]
    compact=compact_rpp_report("\n".join(lines))
    if re.search(r" • \?/\d+ CAs",compact):
        compact=compact.replace(REPORT_COMMANDS,RPP_SYNC_NOTE+"\n"+REPORT_COMMANDS,1)
    return compact


def strip_report_mention_row(content):
    """Remove only the redundant standalone mention row directly below the report title."""
    lines=content.split("\n")
    if (len(lines)>1 and lines[0]==f"## {TITLE}"
            and re.fullmatch(r"<@[!&]?\d+>(?:\s+<@[!&]?\d+>)*",lines[1].strip())):
        del lines[1]
    return "\n".join(lines)


def overflow_report(content, members, footer):
    """Return a single report header and Discord-safe pages; never attach files."""
    names = {str(m.id): discord.utils.escape_mentions(
        discord.utils.escape_markdown(" ".join(m.display_name.split()) or str(m.id)))
        for m in members}
    def name_label(match):
        member_id=match.group(1)
        label=names.get(member_id,"Unresolved member")
        return f"**[{label}](https://discord.com/users/{member_id})**"
    lines = strip_report_mention_row(content).splitlines()[1:]
    body = "\n".join(lines)
    body = re.sub(r"\*\*<@!?(\d+)>\*\*", name_label, body)
    body = "\n".join(line for line in body.splitlines()
                     if line not in (REPORT_COMMANDS, footer)).strip()
    header = f"## {TITLE}"
    resources = f"\n\n{REPORT_COMMANDS}\n\n{footer}"
    header += resources
    parts = re.split(r"(?m)^### (.+)\n", body)
    groups = [(None, parts[0].strip())] if parts[0].strip() else []
    groups.extend((parts[i], parts[i+1].strip()) for i in range(1,len(parts),2))
    cards = []
    for title, detail in groups:
        chunks = []
        current = ""
        # Prefer whole member blocks; for an oversized block split by line,
        # and split exceptionally long lines only when unavoidable.
        for block in detail.split("\n\n"):
            units = [block] if len(block) <= 3900 else block.split("\n")
            for unit in units:
                pieces = [unit[i:i+3900] for i in range(0,len(unit),3900)] or [""]
                for piece in pieces:
                    joined = current + ("\n\n" if len(units)==1 else "\n") + piece if current else piece
                    if len(joined) > 3900:
                        chunks.append(current)
                        current = piece
                    else:
                        current = joined
        if current:
            chunks.append(current)
        for index, chunk in enumerate(chunks):
            label = (title or "Progress") + (" (continued)" if index else "")
            cards.append(discord.Embed(title=label, description=chunk, color=CHAMPAGNE))
    pages = []
    page = []
    for card in cards:
        if page and (len(page) >= 10 or sum(len(c) for c in page)+len(card)>6000):
            pages.append(page)
            page = []
        page.append(card)
    if page:
        pages.append(page)
    if not pages:
        pages = [[]]
    if len(pages)>1:
        header += f"\n-# Page 1 of {len(pages)} • View full progress below"
    if len(header)>2000:
        raise ValueError("Trial report header exceeds Discord message limit")
    return header, pages


class ProgressPages(discord.ui.View):
    """Private per-reader navigation; never edits the shared pinned report."""
    def __init__(self, pages, owner):
        super().__init__(timeout=300)
        self.pages=pages
        self.owner=owner
        self.index=0
        self.update_buttons()

    def update_buttons(self):
        self.previous.disabled=self.index==0
        self.next.disabled=self.index==len(self.pages)-1

    def page_label(self):
        return f"**Novus Trial Member Progress** • Page {self.index+1}/{len(self.pages)}"

    async def interaction_check(self, interaction):
        return interaction.user.id==self.owner

    @discord.ui.button(label="Previous", style=discord.ButtonStyle.secondary)
    async def previous(self, interaction, button):
        self.index=max(0,self.index-1)
        self.update_buttons()
        await interaction.response.edit_message(content=self.page_label(),embeds=self.pages[self.index],view=self)

    @discord.ui.button(label="Next", style=discord.ButtonStyle.secondary)
    async def next(self, interaction, button):
        self.index=min(len(self.pages)-1,self.index+1)
        self.update_buttons()
        await interaction.response.edit_message(content=self.page_label(),embeds=self.pages[self.index],view=self)


def report_payload_unchanged(message, content, cards, view):
    """Skip only a proven identical public report; keep its message ID and pin."""
    def components(value):
        if isinstance(value, list):
            return [components(item) for item in value]
        if isinstance(value, dict):
            # Discord assigns numeric component IDs on delivery.
            return {key: components(item) for key, item in value.items() if key != "id"}
        return value

    try:
        return (
            message.content == content
            and not message.attachments
            and [embed.to_dict() for embed in message.embeds] == [embed.to_dict() for embed in cards]
            and components([item.to_dict() for item in message.components])
                == components(view.to_components() if view is not None else [])
        )
    except (AttributeError, TypeError, ValueError):
        return False


class ProgressReportView(discord.ui.View):
    """Persistent entry point, scoped to the bot's current hub report."""
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="View full progress",style=discord.ButtonStyle.primary,
                       custom_id="novus:trial-progress:pages:v1")
    async def open_pages(self, interaction, button):
        message=interaction.message
        guild=interaction.guild
        if (not guild or guild.id!=GUILD or interaction.channel_id!=HUB
                or not message or message.author.id!=interaction.client.user.id):
            return await interaction.response.send_message("This report is unavailable.",ephemeral=True)
        with closing(db()) as c:
            row=c.execute("""SELECT p.header,p.pages FROM trial_progress_pages p
                JOIN trial_progress_current t ON t.message_id=p.message_id
                WHERE p.message_id=?""",(message.id,)).fetchone()
        if not row or row[0]!=message.content:
            return await interaction.response.send_message("The report is refreshing. Please try again.",ephemeral=True)
        pages=[[discord.Embed.from_dict(e) for e in page] for page in json.loads(row[1])]
        if not pages or [(e.title,e.description) for e in pages[0]]!=[(e.title,e.description) for e in message.embeds]:
            return await interaction.response.send_message("The report is refreshing. Please try again.",ephemeral=True)
        view=ProgressPages(pages,interaction.user.id)
        await interaction.response.send_message(view.page_label(),embeds=pages[0],view=view,ephemeral=True)


def db():
    return sqlite3.connect("wom_multi.db",timeout=5)

def init():
    with closing(db()) as c,c:
        c.execute("CREATE TABLE IF NOT EXISTS trial_progress_deliveries (day TEXT PRIMARY KEY,message_id INTEGER NOT NULL)")
        c.execute("CREATE TABLE IF NOT EXISTS trial_progress_ca (episode_id INTEGER PRIMARY KEY,completed TEXT NOT NULL)")
        c.execute("CREATE TABLE IF NOT EXISTS trial_progress_current (id INTEGER PRIMARY KEY CHECK(id=1),message_id INTEGER NOT NULL)")
        c.execute("CREATE TABLE IF NOT EXISTS trial_progress_pages (message_id INTEGER PRIMARY KEY,header TEXT NOT NULL,pages TEXT NOT NULL)")
        c.execute("CREATE TABLE IF NOT EXISTS trial_progress_retired (message_id INTEGER PRIMARY KEY)")
        c.execute("CREATE TABLE IF NOT EXISTS trial_progress_refreshes (day TEXT PRIMARY KEY,message_id INTEGER NOT NULL)")
        c.execute("CREATE TABLE IF NOT EXISTS trial_progress_one_time_refreshes (key TEXT PRIMARY KEY,message_id INTEGER NOT NULL)")
        c.execute("INSERT OR IGNORE INTO trial_progress_current SELECT 1,message_id FROM trial_progress_deliveries ORDER BY day DESC LIMIT 1")

def due(now):
    local=now.astimezone(ET)
    return local.weekday() in (3,6) and local.hour>=14

def daily_refresh_due(now,refreshed,current_id):
    return bool(now.astimezone(ET).hour>=12 and current_id is not None and
                (not refreshed or refreshed[0]!=current_id))

def scheduled_replacement(scheduled,force,delivered,current_id):
    return bool(scheduled and not force and current_id is not None and
                (not delivered or delivered[0]!=current_id))

def report_footer(day):
    date=dt.date.fromisoformat(day)
    return f"-# Last updated: {date:%B} {date.day}, {date.year}"

def normalized_resource_text(content):
    # Ignore Discord's insignificant newline/spacing differences, but not words,
    # headings, links, or the order of the original resource panel.
    return " ".join(content.split())


async def refresh_trial_resource_panel(hub,bot_id):
    """Edit only the exact known resource panel, and only when authored by Novus."""
    if hub.id!=HUB or hub.guild.id!=GUILD:
        raise ValueError("Unexpected trial resource channel")
    desired=LAUNCH_TRIAL_RESOURCE_PANEL if guide_channel(hub.guild) else TRIAL_RESOURCE_PANEL
    old=normalized_resource_text(OLD_TRIAL_RESOURCE_PANEL)
    previous=normalized_resource_text(TRIAL_RESOURCE_PANEL)
    launched=normalized_resource_text(LAUNCH_TRIAL_RESOURCE_PANEL)
    current=normalized_resource_text(desired)
    recognized=(old,previous,launched)
    # Pinned resources may be older than the bounded history window. Check both
    # sources and deduplicate by message ID, never by title or approximate text.
    candidates={}
    pinned_title_ids=[]
    async for m in hub.pins(limit=None):
        if normalized_resource_text(m.content) in recognized:
            candidates[m.id]=m
        elif m.content.splitlines()[:1]==["## ✦ Novus | Trial Member Resources"]:
            pinned_title_ids.append(m.id)
            # Read-only drift diagnosis scoped to the known pinned resource post.
            # Do not dump unrelated posts or content authored by a member.
            if m.id==1577557800752648303:
                owned=m.author.id==bot_id and not m.webhook_id
                plain=not (m.attachments or m.embeds or m.components or m.reactions
                           or m.reference or getattr(m,"thread",None))
                logger.info("Trial resource drift audit message=%s bot_owned=%s plain=%s edited=%s pinned=%s",
                            m.id,owned,plain,m.edited_at is not None,m.pinned)
                if owned and plain:
                    logger.info("Trial resource drift audit bot-owned resource copy=%r",m.content)
    async for m in hub.history(limit=300):
        if normalized_resource_text(m.content) in recognized:
            candidates[m.id]=m
    if len(candidates)!=1:
        logger.info("Trial resource panel not changed: %s exact matches; other pinned title IDs=%s",
                    len(candidates),pinned_title_ids)
        return "not_found" if not candidates else "ambiguous"
    if pinned_title_ids:
        logger.info("Trial resource panel not changed: additional pinned title IDs=%s",pinned_title_ids)
        return "ambiguous"
    message=next(iter(candidates.values()))
    if normalized_resource_text(message.content) in (current,launched):
        logger.info("Trial resource panel already current message=%s",message.id)
        return "current"
    if message.author.id!=bot_id or message.webhook_id or message.attachments or message.embeds or message.components:
        logger.info("Trial resource panel requires manual edit message=%s",message.id)
        return "manual"
    # Re-fetch to avoid overwriting a concurrent staff change.
    live=await hub.fetch_message(message.id)
    if (live.author.id!=bot_id or live.webhook_id or normalized_resource_text(live.content) not in (old,previous)
            or live.attachments or live.embeds or live.components):
        logger.info("Trial resource panel changed before edit message=%s",message.id)
        return "changed"
    was_pinned=live.pinned
    await live.edit(content=desired,allowed_mentions=discord.AllowedMentions.none())
    confirmed=await hub.fetch_message(live.id)
    if (confirmed.id!=live.id or confirmed.author.id!=bot_id or confirmed.content!=desired
            or confirmed.pinned!=was_pinned or confirmed.attachments or confirmed.components):
        raise RuntimeError("Trial resource panel readback failed")
    logger.info("Trial resource panel updated and verified message=%s",confirmed.id)
    return "updated"


async def rotate_trial_resources(hub, bot_id, now):
    """Only the distinct static resource panel; never the linked vouch guide or report."""
    if hub.id!=HUB or hub.guild.id!=GUILD:
        raise ValueError("Unexpected trial resource channel")
    desired=LAUNCH_TRIAL_RESOURCE_PANEL if guide_channel(hub.guild) else TRIAL_RESOURCE_PANEL
    async def candidates():
        return [m async for m in hub.pins(limit=None)
                if m.content.splitlines()[:1]==["## ✦ Novus | Trial Member Resources"]]
    def matches(message):
        return (message.author.id==bot_id and message.content==desired
                and not message.embeds and not message.components)
    async def send():
        return await hub.send(desired,allowed_mentions=discord.AllowedMentions.none(),
                              silent=True,suppress_embeds=True)
    return await rotate_edited_static_panel("wom_multi.db","trial-member-resources",hub,
                                            candidates=candidates,matches=matches,send=send,now=now)


async def refresh_raid_trial_guide(hub,bot_id):
    """Maintain the explicitly requested pinned Novus guide without replacing it."""
    if hub.id!=HUB or hub.guild.id!=GUILD:
        raise ValueError("Unexpected raid trial guide channel")
    try:
        message=await hub.fetch_message(VOUCH_GUIDE_MESSAGE_ID)
    except discord.NotFound:
        logger.info("Raid trial guide not found message=%s",VOUCH_GUIDE_MESSAGE_ID)
        return "not_found"
    if (message.id!=VOUCH_GUIDE_MESSAGE_ID or not message.pinned or message.author.id!=bot_id
            or message.webhook_id or message.attachments or message.embeds or message.components):
        logger.info("Raid trial guide requires manual edit message=%s",message.id)
        return "manual"
    desired=LAUNCH_VOUCH_GUIDE if guide_channel(hub.guild) else VOUCH_GUIDE
    if message.content in (desired,LAUNCH_VOUCH_GUIDE):
        logger.info("Raid trial guide already current message=%s",message.id)
        return "current"
    if normalized_resource_text(message.content) not in (normalized_resource_text(OLD_VOUCH_GUIDE),normalized_resource_text(VOUCH_GUIDE)):
        logger.info("Raid trial guide content differs from supplied copy message=%s",message.id)
        return "changed"
    await message.edit(content=desired,allowed_mentions=discord.AllowedMentions.none())
    confirmed=await hub.fetch_message(VOUCH_GUIDE_MESSAGE_ID)
    if (confirmed.id!=VOUCH_GUIDE_MESSAGE_ID or not confirmed.pinned or confirmed.author.id!=bot_id
            or confirmed.content!=desired or confirmed.webhook_id
            or confirmed.attachments or confirmed.embeds or confirmed.components):
        raise RuntimeError("Raid trial guide readback failed")
    logger.info("Raid trial guide updated and verified message=%s",confirmed.id)
    return "updated"


def correct_report_header(content):
    return "\n".join(REPORT_COMMANDS if line==OLD_REPORT_COMMANDS else line
                      for line in strip_report_mention_row(content).split("\n"))


async def ensure_report_pin(hub,msg,bot_id):
    """Confirm exact report identity and pin before allowing retirement."""
    if msg.author.id!=bot_id or not msg.content.startswith(f"## {TITLE}\n"):
        return False
    if not msg.pinned:
        await msg.pin(reason="Keep current Novus trial progress accessible")
    confirmed=await hub.fetch_message(msg.id)
    return (confirmed.author.id==bot_id and confirmed.content.startswith(f"## {TITLE}\n")
            and confirmed.pinned)


async def silence_report_header(hub,msg,bot_id):
    """Edit the verified pinned report without refreshing or changing its progress cards."""
    if (hub.id!=HUB or hub.guild.id!=GUILD or msg.author.id!=bot_id or not msg.pinned
            or not msg.content.startswith(f"## {TITLE}\n")):
        return msg
    revised=correct_report_header(msg.content)
    if revised!=msg.content:
        await msg.edit(content=revised,allowed_mentions=discord.AllowedMentions.none())
        confirmed=await hub.fetch_message(msg.id)
        if (confirmed.id!=msg.id or confirmed.author.id!=bot_id or not confirmed.pinned
                or confirmed.content!=revised
                or [e.to_dict() for e in confirmed.embeds]!=[e.to_dict() for e in msg.embeds]
                or [a.id for a in confirmed.attachments]!=[a.id for a in msg.attachments]):
            raise RuntimeError("Trial report mention removal readback failed")
        msg=confirmed
        logger.info("Trial report header updated and verified message=%s",msg.id)
    # Repair only the matching pagination header, including after an interrupted edit.
    with closing(db()) as c,c:
        row=c.execute("SELECT header FROM trial_progress_pages WHERE message_id=?",(msg.id,)).fetchone()
        if row and row[0]!=msg.content and correct_report_header(row[0])==msg.content:
            c.execute("UPDATE trial_progress_pages SET header=? WHERE message_id=? AND header=?",
                      (msg.content,msg.id,row[0]))
    return msg


def legacy_marker(day):
    return f"Novus Membership • WOM + RuneProfile • {day}"

def bar(n,d,slots=10):
    filled=max(0,min(slots,n*slots//d))
    return "🟩"*filled+"⬛"*(slots-filled)

def deadline_text(deadline,now):
    if not deadline:
        return "▫️ Trial start/deadline unverified"
    days=(deadline.astimezone(ET).date()-now.astimezone(ET).date()).days
    local=deadline.astimezone(ET)
    stamp=f"{local:%b} {local.day}"
    if deadline<=now:
        return f"⚠️ Deadline passed · {stamp} · Awaiting staff review"
    remaining=f"{max(0,days)} {'day' if days==1 else 'days'} remaining · {stamp}"
    return f"⚠️ {remaining}" if days<=3 else remaining

def fresh(payload,now):
    try:
        stamp=dt.datetime.fromisoformat(payload["snapshot"].replace("Z","+00:00"))
        return dt.timedelta(0)<=now-stamp<=dt.timedelta(days=7)
    except (KeyError,TypeError,ValueError,AttributeError):
        return False

def kc_eligibility_text(pathway,payload,now):
    """Report standard KC eligibility only from fresh evidence and a known pathway."""
    if pathway not in ("kc","rpp") or not payload or not fresh(payload,now):
        return None
    _,qualification=kc_qualification(payload["values"])
    if not qualification:
        return None
    if pathway=="rpp":
        return f"**Standard KC requirements met** ({qualification})\n-# RPP is not automatically complete.\n{REVIEW_LINK} for alternate pathway consideration."
    return f"**KC requirements met** ({qualification})\n{REVIEW_LINK}"

def rpp_review_text(progress,payload,now):
    """Verified KC and CA benchmarks; final approval remains with staff."""
    ca=progress.get("ca",[])
    kc=progress.get("kc",[])
    if not fresh(payload,now) or not ca or not kc:
        return None
    if len(ca)!=progress.get("ca_total") or not all(t["status"]=="complete" for t in ca):
        return None
    if not all(t["status"]=="baseline_met" for t in kc):
        return None
    return f"**Automated RPP benchmarks met**\n{REVIEW_LINK}"

def raidtrial_review_text(vouch_count):
    if vouch_count>=REQUIRED_VOUCHES:
        return f"**Vouch requirement met**\n{REVIEW_LINK}"
    return None

def remove_section_counts(content):
    """Keep pathway headings concise, without changing the overall summary."""
    names=r"KC Requirements|KC Progression|Raids? Prep Program|Raid Trial|Pending Classification"
    content=re.sub(rf"(?m)^(### (?:{names})) [·•] \d+$",r"\1",content)
    return re.sub(rf"(?m)^(\*\*(?:{names})) [·•] \d+(\*\*)$",r"\1\2",content)

def place_membership_links(content):
    """Move explicit eligibility links beside names; never infer from live data."""
    lines=content.split("\n")
    starts=[i for i,line in enumerate(lines) if re.fullmatch(r"\*\*<@!?\d+>\*\*",line)]
    for i in reversed(starts):
        end=i+1
        while end<len(lines) and lines[end].strip() and not lines[end].startswith(("## ","### ")):
            end+=1
        block=lines[i+1:end]
        if not any(REVIEW_LINK in line or OLD_REVIEW_LINK in line for line in block):
            continue
        lines[i]+=" • "+REVIEW_LINK
        cleaned=[]
        for line in block:
            for link in (REVIEW_LINK,OLD_REVIEW_LINK):
                if line.startswith(link):
                    line=line[len(link):].strip()
                    if line=="with mentor/recorded proof.":
                        line=""
                    elif line=="for alternate pathway consideration.":
                        line="Staff review for alternate pathway consideration."
                elif link in line:
                    line=line.replace(" • "+link,"").replace(link,"").rstrip()
            if line:
                cleaned.append(line)
        lines[i+1:end]=cleaned
    bottom_links={f"[**Apply for Membership**]({LINK})",f"[Apply for Membership]({LINK})",REVIEW_LINK,OLD_REVIEW_LINK}
    # Remove only general, standalone links, not links attached to names.
    return "\n".join(line for line in lines if line.strip() not in bottom_links)

class TrialProgressCog(commands.Cog):
    def __init__(self,bot):
        self.bot=bot
        self.progress_emojis={}
        self.publish_lock=asyncio.Lock()
        init()
        self.report_view=ProgressReportView()
        self.bot.add_view(self.report_view)
        self.run.start()

    def cog_unload(self):
        self.run.cancel()
        self.report_view.stop()

    async def entry(self,tc,guild,member,now):
        pathway,start,deadline=await tc.trial_timing(guild,member)
        row=episode(member.id)
        eid=row["episode_id"] if row else None
        end=deadline_text(deadline,now)
        current_ca=None
        if pathway=="raidtrial":
            if not (eid and start and deadline):
                detail="▫️ Vouch period unverified"
            else:
                n=len(get_vouches(GUILD,member.id,(eid,start,deadline),now))
                detail=f"{bar(n,REQUIRED_VOUCHES,REQUIRED_VOUCHES)} **{n}/{REQUIRED_VOUCHES} vouches**"
                if n<REQUIRED_VOUCHES:
                    detail+=f" • {REQUIRED_VOUCHES-n} remaining"
                review=raidtrial_review_text(n)
                if review:
                    detail+=f"\n{check()} {review}"
        elif pathway in ("kc","rpp"):
            payload=await tc.wom_payload(member)
            if not payload or not fresh(payload,now):
                detail="⚠️ WOM profile update required"
            else:
                vals=payload["values"]
                total,_=kc_qualification(vals)
                cape=any(type(vals.get(key)) is int and vals[key]>0 for _,key in EXTRAS)
                target=ALTERNATE_RAID_KC if cape else STANDARD_RAID_KC
                known=any(type(vals.get(key)) is int for _,key in RAIDS)
                detail=f"{bar(total,target)} **{total:,}/{target} raid KC**" if known else "▫️ Raid KC unverified"
                if cape:
                    detail+=f"\n{check()} Inferno / Colosseum requirement met"
            if pathway=="rpp":
                progress=await tc.rpp_member_progress(payload)
                complete={t["id"] for t in progress["ca"] if t["status"]=="complete"}
                verified=any(t["status"] in ("complete","incomplete") for t in progress["ca"])
                fully_verified=all(t["status"] in ("complete","incomplete") for t in progress["ca"])
                current_ca=complete if fully_verified else None
                detail=f"**{len(complete)}/{progress['ca_total']} required CAs{' (partial)' if not fully_verified else ''}**" if verified else f"{STATUS_WARNING} RuneProfile CA data unverified"
                if verified:
                    with closing(db()) as c:
                        prev=c.execute("SELECT completed FROM trial_progress_ca WHERE episode_id=?",(eid,)).fetchone()
                    if prev:
                        new=complete-set(json.loads(prev[0]))
                        if new:
                            detail+="\n"+check()+" New: "+", ".join(t["name"] for t in progress["ca"] if t["id"] in new)
                for boss in progress["kc"]:
                    ca=[t for t in progress["ca"] if t["boss"].casefold().removeprefix("the ")==boss["name"].casefold() or (boss["name"]=="Corrupted Gauntlet" and t["boss"]=="Corrupted Hunllef")]
                    kc=boss["kc"] if payload and fresh(payload,now) else None
                    limit=str(boss["minimum"]) if boss["minimum"]==boss["upper"] else f"{boss['minimum']}-{boss['upper']}"
                    expected=required_ca_counts().get(boss["name"])
                    ca_known=bool(expected and len(ca)==expected and
                                  all(t["status"] in ("complete","incomplete") for t in ca))
                    ca_done=sum(t["status"]=="complete" for t in ca) if ca_known else None
                    icon=rpp_report_icon(kc,boss["minimum"],boss["upper"],ca_done,expected)
                    line=f"{icon} {boss['name']}: {kc if kc is not None else '?'}/{limit} KC"
                    if expected is not None:
                        line+=f" • {ca_done if ca_done is not None else '?'}/{expected} CAs"
                    detail+="\n"+line
            review=rpp_review_text(progress,payload,now) if pathway=="rpp" else None
            eligibility=review or kc_eligibility_text(pathway,payload,now)
            if eligibility:
                detail+=f"\n{check()} {eligibility}"
        else:
            detail="⚠️ Pathway pending staff confirmation"
        from trial_cp_notice import add_trial_cp_notice,notice_enabled,PENDING_STATES
        if os.environ.get("CP_MEMBERSHIP_APPROVAL_ENABLED")=="true" and notice_enabled():
            cp_card=discord.Embed()
            state=await add_trial_cp_notice(cp_card,self.bot,guild,member,eid,include_lifetime=False)
            if state in PENDING_STATES:
                detail=detail.replace(REVIEW_LINK,"").replace(OLD_REVIEW_LINK,"").rstrip()
            if cp_card.fields:
                # The hub is shared: publish trial progress only, never lifetime balances.
                text=cp_card.fields[0].value.splitlines()[0]
                detail+=f"\n{text}"
        return pathway or "unknown",place_membership_links(f"**{member.mention}**\n{detail}\n-# {end}"),eid,current_ca

    async def revise_sirgrotesque(self,guild,tc,hub,now):
        """One-time requested edit of the existing Nov 26 trial report."""
        if now.astimezone(ET).date()!=dt.date(2026,11,26):
            return
        sync=self.bot.get_cog("TasksCog")
        if not sync:
            return
        key=f"novus_sirgrotesque_trial_revision_20261126:{GUILD}"
        with closing(db()) as conn:
            if sync._one_time_delivery_sent(conn.cursor(),key):
                return
        matches=[m for m in guild.members if m.display_name.casefold()=="sirgrotesque" and is_trial(m)]
        if len(matches)!=1:
            return
        member=await guild.fetch_member(matches[0].id)
        if not is_trial(member):
            return
        group,status=await sync.get_wom_group(25802)
        if status!=200 or group.get("id")!=25802:
            return
        roster=[m for m in group.get("memberships",[]) if any(isinstance(n,str) and n.strip().casefold()=="sirgrotesque" for n in (m.get("player",{}).get("username"),m.get("player",{}).get("displayName")))]
        if len(roster)!=1:
            logger.info("SirGrotesque trial revision: WOM clan roster not yet updated")
            return
        payload=await tc.wom_payload(member)
        if not payload or not fresh(payload,now):
            logger.info("SirGrotesque trial revision: WOM KC snapshot not yet fresh")
            return
        vals=payload["values"]
        if not any(type(vals.get(key)) is int for _,key in RAIDS):
            logger.info("SirGrotesque trial revision: raid KC still unverified")
            return
        pathway,line,eid,_=await self.entry(tc,guild,member,now)
        if pathway!="kc" or "profile update required" in line or "KC unverified" in line:
            return
        msg=await hub.fetch_message(1575570534094213215)
        if msg.author.id!=self.bot.user.id or TITLE not in msg.content:
            return
        import re
        pattern=r"(?m)^\*\*<@!?"+str(member.id)+r">\*\*\n[^\n]*(?:\n[^\n]+)*?(?=\n\n|\Z)"
        content,count=re.subn(pattern,lambda _:line,msg.content)
        if count!=1 or len(content)>2000:
            logger.warning("SirGrotesque trial revision could not identify unique message entry")
            return
        await msg.edit(content=content,allowed_mentions=discord.AllowedMentions.none())
        sync._mark_one_time_delivery(key,msg.id)
        logger.info("SirGrotesque trial progress revised message=%s kc=%s snapshot=%s",msg.id,kc_qualification(vals)[0],payload.get("snapshot"))

    async def revise_membership_link(self,guild,hub,now):
        if now.astimezone(ET).date()!=dt.date(2026,11,26):
            return
        sync=self.bot.get_cog("TasksCog")
        if not sync:
            return
        key=f"novus_trial_membership_link_bold_20261126:{GUILD}"
        with closing(db()) as conn:
            if sync._one_time_delivery_sent(conn.cursor(),key):
                return
        msg=await hub.fetch_message(1575570534094213215)
        if msg.author.id!=self.bot.user.id or TITLE not in msg.content:
            return
        old=f"[Apply for Membership]({LINK})"
        new=f"[**Apply for Membership**]({LINK})"
        if msg.content.count(old)==1:
            await msg.edit(content=msg.content.replace(old,new),allowed_mentions=discord.AllowedMentions.none())
        elif new not in msg.content:
            return
        sync._mark_one_time_delivery(key,msg.id)
        logger.info("Novus trial membership link bold verified message=%s",msg.id)

    async def simplify_existing_footer(self,hub,day,message_id):
        if getattr(self,"_footer_checked_day",None)==day:
            return
        msg=await hub.fetch_message(message_id)
        if msg.author.id!=self.bot.user.id or not msg.content.startswith(f"## {TITLE}\n"):
            return
        old=f"-# {legacy_marker(day)} • Sundays & Thursdays, 2 PM ET"
        lines=msg.content.split("\n")
        matches=[i for i,line in enumerate(lines) if line in (old,old+" • Full progress attached")]
        if len(matches)==1:
            index=matches[0]
            lines[index]=report_footer(day)+(" • Full progress attached" if msg.attachments else "")
            await msg.edit(content="\n".join(lines),allowed_mentions=discord.AllowedMentions.none())
            logger.info("Trial progress footer simplified message=%s day=%s",msg.id,day)
        self._footer_checked_day=day

    async def revise_progress_style(self,hub,day,message_id):
        if not self.progress_emojis or getattr(self,"_style_checked_day",None)==day:
            return
        msg=await hub.fetch_message(message_id)
        if msg.author.id!=self.bot.user.id or not msg.content.startswith(f"## {TITLE}\n"):
            return
        if msg.created_at.astimezone(ET).date().isoformat()!=day or msg.attachments or msg.embeds:
            return
        styled=style_progress(remove_section_counts(place_membership_links(msg.content)),self.progress_emojis)
        if styled!=msg.content:
            await msg.edit(content=styled,allowed_mentions=discord.AllowedMentions.none())
            logger.info("Novus trial progress styling updated message=%s day=%s",msg.id,day)
        self._style_checked_day=day

    async def migrate_previous_reports(self):
        """Restyle saved report messages in place, leaving historical evidence unchanged."""
        if getattr(self,"_history_style_done",False):
            return
        guild=self.bot.get_guild(GUILD)
        hub=guild.get_channel(HUB) if guild else None
        if guild.id!=GUILD or not isinstance(hub,discord.TextChannel) or hub.id!=HUB or hub.guild.id!=GUILD:
            return
        with closing(db()) as c:
            rows=c.execute("SELECT day,message_id FROM trial_progress_deliveries ORDER BY day DESC").fetchall()
        complete=True
        for day,message_id in rows:
            try:
                msg=await hub.fetch_message(message_id)
                if msg.author.id!=self.bot.user.id or not msg.content.startswith(f"## {TITLE}\n") or msg.created_at.astimezone(ET).date().isoformat()!=day:
                    continue
                if msg.attachments or msg.embeds:
                    logger.info("Trial historical restyle skipped rich report message=%s",msg.id)
                    continue
                updated=remove_section_counts(place_membership_links(msg.content.replace("https://discord.com/channels/1532817291048124466/1537889319220551753/1565523333762785311",LINK)))
                old=f"-# {legacy_marker(day)} • Mondays & Thursdays, 5 PM ET"
                new=f"-# {legacy_marker(day)} • Sundays & Thursdays, 2 PM ET"
                updated="\n".join(report_footer(day) if line in (old,new) else line for line in updated.splitlines())
                updated=style_progress(updated,self.progress_emojis)
                if updated!=msg.content and len(updated)<=2000:
                    await msg.edit(content=updated,allowed_mentions=discord.AllowedMentions.none())
                    logger.info("Novus historical trial report restyled day=%s message=%s",day,msg.id)
                await asyncio.sleep(.5)
            except discord.NotFound:
                continue
            except Exception:
                complete=False
                logger.exception("Trial historical restyle failed message=%s",message_id)
        self._history_style_done=complete
        logger.info("Novus historical trial report migration complete=%s reports=%s",complete,len(rows))

    @tasks.loop(minutes=10)
    async def run(self):
        await self.publish()

    async def publish(self, force=False):
        async with self.publish_lock:
            return await self._publish(force)

    @commands.Cog.listener()
    async def on_message(self, message):
        # Delete only this bot\'s system notice for a trial report pin.
        if (message.type != discord.MessageType.pins_add or message.channel.id != HUB
                or not self.bot.user or message.author.id != self.bot.user.id
                or not message.reference or not message.reference.message_id):
            return
        try:
            report=await message.channel.fetch_message(message.reference.message_id)
            if report.author.id==self.bot.user.id and report.pinned and report.content.startswith(f"## {TITLE}\n"):
                await message.delete()
                logger.info("Trial report pin notice removed message=%s report=%s",message.id,report.id)
        except discord.NotFound:
            pass
        except discord.HTTPException:
            logger.exception("Trial report pin notice removal failed message=%s",message.id)

    async def cleanup_report_pin_notices(self, hub, report):
        # Also remove an existing notice or recover a missed gateway event.
        if getattr(self,"_pin_notice_cleaned",None)==report.id:
            return
        try:
            async for message in hub.history(limit=50,after=discord.Object(id=report.id),oldest_first=True):
                if (message.type==discord.MessageType.pins_add and message.author.id==self.bot.user.id
                        and message.reference and message.reference.message_id==report.id):
                    try:
                        await message.delete()
                        logger.info("Trial report pin notice removed message=%s report=%s",message.id,report.id)
                    except discord.NotFound:
                        pass
            self._pin_notice_cleaned=report.id
        except discord.HTTPException:
            logger.exception("Trial report pin notice cleanup failed report=%s",report.id)

    async def _publish(self, force=False):
        now=dt.datetime.now(dt.timezone.utc)
        scheduled=due(now)
        day=now.astimezone(ET).date().isoformat()
        try:
            with closing(db()) as c:
                delivered=c.execute("SELECT message_id FROM trial_progress_deliveries WHERE day=?",(day,)).fetchone()
                current=c.execute("SELECT message_id FROM trial_progress_current WHERE id=1").fetchone()
                refreshed=c.execute("SELECT message_id FROM trial_progress_refreshes WHERE day=?",(day,)).fetchone()
                immediate_done=c.execute("SELECT message_id FROM trial_progress_one_time_refreshes WHERE key=?",(IMMEDIATE_REFRESH_KEY,)).fetchone()
            guild=self.bot.get_guild(GUILD)
            tc=self.bot.get_cog("TrialKCEligibilityCog")
            if not guild or not tc or not guild.me:
                return
            hub=guild.get_channel(HUB)
            if not isinstance(hub,discord.TextChannel) or hub.id!=HUB or hub.guild.id!=GUILD:
                return
            perms=hub.permissions_for(guild.me)
            if not (perms.send_messages and perms.read_message_history):
                return
            guide_live=guide_channel(guild) is not None
            if getattr(self,"_resource_panel_checked",None)!=guide_live:
                try:
                    await refresh_trial_resource_panel(hub,self.bot.user.id)
                    self._resource_panel_checked=guide_live
                except (discord.HTTPException,RuntimeError):
                    # Resource-panel maintenance must not interrupt the scheduled report.
                    logger.exception("Trial resource panel refresh pending")
            if os.getenv("NOVUS_DATA_DIR") and now.astimezone(ET).hour==15:
                try:
                    result=await rotate_trial_resources(hub,self.bot.user.id,now)
                    if result not in ("checked","not_due"):
                        logger.info("Trial resource static panel daily rotation result=%s",result)
                except Exception:
                    logger.exception("Trial resource static panel rotation withheld; report unaffected")
            if getattr(self,"_raid_trial_guide_checked",None)!=guide_live:
                try:
                    await refresh_raid_trial_guide(hub,self.bot.user.id)
                    self._raid_trial_guide_checked=guide_live
                except (discord.HTTPException,RuntimeError):
                    logger.exception("Raid trial guide refresh pending")
            def owned_report(msg):
                return msg.author.id==self.bot.user.id and msg.content.startswith(f"## {TITLE}\n")
            existing=None
            if current:
                try:
                    existing=await hub.fetch_message(current[0])
                except discord.NotFound:
                    pass
                if existing and not owned_report(existing):
                    logger.error("Current trial report identity mismatch; refusing to edit or replace")
                    return
            # Recover a new send interrupted before the ledger write.
            async for candidate in hub.history(limit=100,after=discord.Object(id=current[0]) if current else None,oldest_first=False):
                if owned_report(candidate):
                    with closing(db()) as c,c:
                        if current and current[0]!=candidate.id:
                            c.execute("INSERT OR IGNORE INTO trial_progress_retired VALUES (?)",(current[0],))
                        c.execute("INSERT OR REPLACE INTO trial_progress_current VALUES (1,?)",(candidate.id,))
                        if scheduled and candidate.created_at.astimezone(ET).date().isoformat()==day and candidate.created_at.astimezone(ET).hour>=14:
                            c.execute("INSERT OR REPLACE INTO trial_progress_deliveries VALUES (?,?)",(day,candidate.id))
                            delivered=(candidate.id,)
                    existing=candidate
                    break
            # Pin repair runs every ten minutes, even outside report days.
            # Retire old reports only after the current report is verified pinned.
            if existing and not await ensure_report_pin(hub,existing,self.bot.user.id):
                return False
            if existing:
                # Edit the redundant row even if this day's report already ran.
                existing=await silence_report_header(hub,existing,self.bot.user.id)
                await self.cleanup_report_pin_notices(hub,existing)
            # Refresh the current pinned report in place, preserving its
            # progress, dates, and pin, without sending pings.
            if existing and not existing.attachments and not existing.embeds:
                revised=style_trial_kc(format_trial_report_resources(existing.content),self.progress_emojis)
                if revised!=existing.content and len(revised)<=2000:
                    await existing.edit(content=revised,allowed_mentions=discord.AllowedMentions.none())
                    confirmed=await hub.fetch_message(existing.id)
                    if not owned_report(confirmed) or confirmed.content!=revised or not confirmed.pinned:
                        raise RuntimeError("Trial report resource update readback failed")
                    existing=confirmed
                    logger.info("Trial report resources updated and verified message=%s",existing.id)
            # Retry cleanup only for previously confirmed replacements.
            with closing(db()) as c:
                retired=c.execute("SELECT message_id FROM trial_progress_retired").fetchall()
            for (mid,) in retired:
                if not existing or mid==existing.id:
                    continue
                try:
                    old=await hub.fetch_message(mid)
                    if not owned_report(old):
                        logger.warning("Retired report identity mismatch message=%s",mid)
                        continue
                    await old.delete()
                except discord.NotFound:
                    pass
                except discord.HTTPException:
                    logger.exception("Retired trial report cleanup pending message=%s",mid)
                    continue
                with closing(db()) as c,c:
                    c.execute("DELETE FROM trial_progress_retired WHERE message_id=?",(mid,))
            immediate_refresh=bool(existing and not immediate_done)
            if not force:
                if scheduled:
                    if delivered and existing and delivered[0]==existing.id and not immediate_refresh:
                        return True
                elif not immediate_refresh and not daily_refresh_due(now,refreshed,existing.id if existing else None):
                    return True
            replace=None
            if existing and not immediate_refresh and scheduled_replacement(scheduled,force,delivered,existing.id):
                replace=existing
                existing=None
            if not guild.chunked:
                await guild.chunk(cache=True)
            if not guild.chunked:
                return
            trial_roles=[r for r in guild.roles if r.id == ROLE_IDS["trial member"]]
            if len(trial_roles)!=1:
                return
            members=[m for m in trial_roles[0].members if not m.bot and is_trial(m)]
            footer=report_footer(day)
            sections={k:[] for k in ("kc","rpp","raidtrial","unknown")}
            snapshots=[]
            verified_members=[]
            review_members=[]
            failures=0
            for member in members:
                try:
                    live=await guild.fetch_member(member.id)
                    if not is_trial(live):
                        continue
                    pathway,line,eid,completed=await self.entry(tc,guild,live,now)
                    sections.get(pathway,sections["unknown"]).append(line)
                    verified_members.append(live)
                    if REVIEW_LINK in line:
                        review_members.append(live)
                    if completed is not None and eid:
                        snapshots.append((eid,json.dumps(sorted(completed))))
                except Exception:
                    logger.exception("Trial progress member lookup failed discord=%s",member.id)
                    failures+=1
            if failures:
                logger.warning("Trial progress report withheld: %s member checks failed; will retry",failures)
                return
            headings={**PATHWAY_NAMES,"unknown":"Pending Classification"}
            content=f"## {TITLE}\n"
            if not verified_members:
                content+="\nNo active trials.\n"
            for key,entries in sections.items():
                if entries:
                    content+=f"\n### {headings[key]}\n"+"\n\n".join(entries)+"\n"
            content+=f"\n{footer}"
            content=format_trial_report_resources(content)
            content=style_trial_kc(content,self.progress_emojis)
            content=style_progress(content,self.progress_emojis)
            # Preserve a single pinned report. Rich overflow avoids forcing
            # members to download a text file for ordinary larger rosters.
            allowed=discord.AllowedMentions.none()
            content,pages=overflow_report(content,verified_members,footer)
            if not pages[0]:
                pages=[[discord.Embed(description="No active trials.",color=CHAMPAGNE)]]
            cards=pages[0]
            view=ProgressReportView() if len(pages)>1 else None
            if existing and report_payload_unchanged(existing,content,cards,view):
                msg=existing
            elif existing:
                msg=await existing.edit(content=content,embeds=cards,
                    attachments=[],view=view,allowed_mentions=allowed)
            else:
                msg=await hub.send(content,embeds=cards,view=view,allowed_mentions=allowed)
            confirmed=await hub.fetch_message(msg.id)
            if (confirmed.author.id!=self.bot.user.id or confirmed.content!=content
                    or [(e.title,e.description,e.colour) for e in confirmed.embeds]!=[(e.title,e.description,e.colour) for e in cards]
                    or confirmed.attachments or bool(confirmed.components)!=(view is not None)):
                raise RuntimeError("Trial progress report readback mismatch")
            with closing(db()) as c,c:
                c.execute("INSERT OR REPLACE INTO trial_progress_current VALUES (1,?)",(msg.id,))
                c.execute("DELETE FROM trial_progress_pages")
                if len(pages)>1:
                    c.execute("INSERT INTO trial_progress_pages VALUES (?,?,?)",(msg.id,content,json.dumps([[e.to_dict() for e in page] for page in pages])))
                if scheduled and not force:
                    c.execute("INSERT OR REPLACE INTO trial_progress_deliveries VALUES (?,?)",(day,msg.id))
                if now.astimezone(ET).hour>=12:
                    c.execute("INSERT OR REPLACE INTO trial_progress_refreshes VALUES (?,?)",(day,msg.id))
                c.executemany("INSERT OR REPLACE INTO trial_progress_ca VALUES (?,?)",snapshots)
                if replace and replace.id!=msg.id:
                    c.execute("INSERT OR IGNORE INTO trial_progress_retired VALUES (?)",(replace.id,))
            if not await ensure_report_pin(hub,confirmed,self.bot.user.id):
                logger.warning("Trial report pin unverified; retaining previous report")
                return False
            if not immediate_done:
                with closing(db()) as c,c:
                    c.execute("INSERT OR IGNORE INTO trial_progress_one_time_refreshes VALUES (?,?)",(IMMEDIATE_REFRESH_KEY,msg.id))
                logger.info("Novus trial progress immediate refresh verified message=%s members=%s",msg.id,len(verified_members))
            await self.cleanup_report_pin_notices(hub,confirmed)
            if replace and replace.id!=msg.id:
                try:
                    await replace.delete()
                except discord.NotFound:
                    pass
                except discord.HTTPException:
                    logger.exception("Previous trial report retained; cleanup will retry")
                    return True
                with closing(db()) as c,c:
                    c.execute("DELETE FROM trial_progress_retired WHERE message_id=?",(replace.id,))
            logger.info("Novus trial progress %s day=%s message=%s members=%s","updated" if existing else "posted",day,msg.id,len(verified_members))
            return True
        except Exception:
            logger.exception("Novus trial progress report failed")

    @run.before_loop
    async def ready(self):
        await self.bot.wait_until_ready()
        self.progress_emojis=await load_progress_emojis(self.bot)
        await asyncio.sleep(90)

async def setup(bot):
    await bot.add_cog(TrialProgressCog(bot))
