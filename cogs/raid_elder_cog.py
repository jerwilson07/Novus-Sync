"""Persistent Raid Elder evaluation, scoped to private MEE6 tickets."""
import asyncio
import datetime as dt
from zoneinfo import ZoneInfo
import json
import logging
import re
from contextlib import closing
import discord
from discord.ext import commands, tasks
from cogs.ticket_access_cog import GUILD_ID, is_staff, reminder_db
from cogs.ticket_introduction import RAID_ELDER, metadata, opening
from novus_roles import ROLE_IDS
from native_ticket_policy import native_ticket_marker, native_topic_identity
from novus_logging import check, STATUS_X, STATUS_WARNING, notice, start_logged_task, _dismiss_private

logger = logging.getLogger("WOMBot")
TEMPLATES = {"tob": ("Theatre of Blood / Hard Mode", (
    ("Maiden", ("Proper spec procedure*", "Maintains DPS without unnecessary tick loss", "Correct positioning / spawn control", "Avoids unnecessary drains", "Understands stacking / skipping procedure*", "Understands role-specific responsibilities*")),
    ("Bloat", ("Proper spec procedure*", "Correct movement / pathing", "Proper flinch timing", "Understands tick-eating procedure*", "Avoids unnecessary damage / deaths")),
    ("Nylocas", ("Proper spec procedure*", "Understands assigned rotation", "Maintains correct attack timing", "Good cleanup / awareness", "Correct prayer and weapon switching", "Handles role-specific responsibilities correctly")),
    ("Sotetseg", ("Proper spec procedure*", "Correct maze procedure / pathing", "Minimal unnecessary tick loss", "Correct positioning after maze", "Proper Vengeance usage*", "Understands backup responsibilities*")),
    ("Xarpus", ("Correct exhumed procedure", "Proper spec procedure*", "Maintains correct attack cycle", "Correct movement / pathing", "Understands advanced patterns where applicable*")),
    ("Verzik", ("Understands and executes P1 correctly", "P2 movement / attack timing", "Avoids unnecessary tick loss", "Understands reds procedure*", "Proper tanking / positioning*", "P3 movement / attack timing", "Handles role-specific mechanics correctly", "Maintains awareness during specials")),
    ("General", ("Maintains appropriate DPS throughout the raid", "Proper brewing / stat restoration", "Correct gear switching", "Understands current Novus strategies", "Communicates mechanics clearly while teaching", "Recognizes and corrects learner mistakes appropriately", "Demonstrates strong overall raid awareness")),
)),
"cox": ("Chambers of Xeric / Challenge Mode", (
    ("Tekton", ("Proper spec procedure*", "Correct movement / pathing", "Maintains DPS without unnecessary tick loss", "Understands role-specific responsibilities*")),
    ("Crabs", ("Correct positioning / pathing", "Completes room efficiently without unnecessary delays")),
    ("Ice Demon", ("Proper room setup / preparation", "Correct weapon / attack method", "Minimizes unnecessary downtime")),
    ("Shamans", ("Correct positioning / safespot usage", "Avoids unnecessary damage", "Maintains DPS while handling movement")),
    ("Vanguards", ("Follows Ranger correctly to minimize damage", "Safespots Melee correctly where applicable", "Hits Mager at the end of its cycle where applicable", "Avoids unnecessary damage while maintaining DPS")),
    ("Thieving", ("Understands proper thieving procedure", "Correct chest / grub handling", "Maintains efficient room progression")),
    ("Vespula", ("Proper Redemption usage", "Redemptions without unnecessary tick loss")),
    ("Tightrope", ("Correct crossing procedure", "Handles Rangers / Magers efficiently", "Minimizes unnecessary damage / downtime", "Understands team crossing responsibilities*")),
    ("Guardians", ("Maintains correct attack timing", "Correct positioning", "Avoids unnecessary tick loss")),
    ("Vasa", ("Proper spec procedure*", "Maintains DPS without unnecessary tick loss", "Executes Vasa skip consistently", "Understands recovery procedure if skip timing is missed")),
    ("Mystics", ("Correct target priority", "Proper positioning / prayer usage", "Correct gear / Salve usage", "Maintains efficient DPS", "Avoids unnecessary damage")),
    ("Muttadile", ("Correct room setup / positioning", "Proper freeze / bind procedure*", "Correct weapon / spec usage", "Avoids unnecessary damage")),
    ("Olm", ("Correct pre-Olm preparation / inventory management", "Understands assigned role / positioning", "Proper prayer switching", "Maintains DPS without unnecessary tick loss", "Mage skips consistently and establishes cycle quickly", "Avoids specials while maintaining Mage skip", "Performs Flame Wall skips when necessary", "Recovers quickly if Mage skip cycle is disrupted", "Understands Melee Hand cycle / positioning", "Handles specials correctly", "Correct Head Phase movement / positioning")),
    ("General", ("Maintains appropriate DPS throughout the raid", "Proper brewing / stat restoration", "Correct gear switching", "Understands strategies appropriate for team size / raid format", "Communicates mechanics clearly while teaching", "Recognizes and corrects learner mistakes appropriately", "Demonstrates strong overall raid awareness")),
))}
RATING_LABELS = {"1":"Proficient","0.5":"Needs improvement","0":"Not proficient","na":"N/A"}
SYMBOLS = {"1":check(),"0.5":STATUS_WARNING,"0":STATUS_X,"na":"N/A"}
RATINGS = {value: (f"{SYMBOLS[value]} {title}" if value!="na" else title) for value,title in RATING_LABELS.items()}
DECISIONS = ("Approve","Additional Trial","Do Not Approve")
APPROVAL = (
    "Congratulations! Your application to become a **Raid Elder** has been approved.\n\n"
    "As a Raid Elder, you are expected to remain current with the strategies and metas for the raid formats you teach.\n\n"
    "Ensure your instruction aligns with our raid guides and the standards established by the Novus Raid Academy. If strategies evolve or a guide requires updating, bring it to staff for review.\n\n"
    "Thank you for contributing your knowledge and experience to our community.\n\nWelcome to the **Raid Elder** team!"
)
SCORING = (f"{check()} = 1 point · {STATUS_WARNING} = 0.5 · {STATUS_X} = 0 · N/A = excluded\n"
           "Points earned ÷ applicable criteria × 100\n\n"
           "**90%+** | Approve\n"
           "**80% to below 90%** | Additional Trial\n"
           "**Below 80%** | Do Not Approve\n\n"
           )
def scoring_for(raid):
    if raid=="cox":
        return SCORING+"Without N/A, 53.5/59 points are required to pass. Significant deficiencies in Olm, advanced mechanics or teaching ability may require an additional trial regardless of score."
    return SCORING+"Significant deficiencies in role-specific mechanics, Verzik or teaching may override the score."

def criteria(raid):
    return [(section,item.rstrip("*"),item.endswith("*")) for section,items in TEMPLATES[raid][1] for item in items]

def evaluation_pages(raid):
    # Three rating selects, one jump select, one button row fit Discord's
    # five action rows. Keep each page within one encounter.
    pages=[]
    offset=0
    for section,items in TEMPLATES[raid][1]:
        count=(len(items)+2)//3
        for part in range(count):
            indices=tuple(range(offset+part*3,offset+min(part*3+3,len(items))))
            pages.append((section,part+1,count,indices))
        offset+=len(items)
    return pages

def resume_page(raid,values):
    return next((index for index,(_,_,_,indices) in enumerate(evaluation_pages(raid))
                 if any(str(i) not in values for i in indices)),0)

def requested_raids(content):
    m=re.search(r"(?im)^[ \t]*(?:[-*][ \t]*)?(?:\*\*)?Raids?\s+You\s+Wish\s+to\s+Teach[ \t]*:[ \t]*(?:\*\*)?[ \t]*(?:\n[ \t]*)?([^\n]+)",content or "")
    if not m:
        return []
    answer=m.group(1).casefold().strip()
    if re.search(r"\b(?:not|no|except|excluding)\b",answer):
        return []
    raids=[]
    if re.search(r"\b(?:tob|hmt|hmtob|tobhm|theat(?:re|er)\s+of\s+blood)\b",answer):
        raids.append("tob")
    if re.search(r"\b(?:cox|cmcox|coxcm|chambers(?:\s+of\s+xeric)?|cm)\b",answer):
        raids.append("cox")
    return raids

def tally(raid, values):
    items=criteria(raid)
    if set(values)!={str(i) for i in range(len(items))}:
        return None
    if any(v not in RATINGS or (v=="na" and not items[int(i)][2]) for i,v in values.items()):
        return None
    count=sum(v!="na" for v in values.values())
    points=sum(float(v) for v in values.values() if v!="na")
    pct=points*100/count
    recommendation=DECISIONS[0] if points*100>=90*count else DECISIONS[1] if points*100>=80*count else DECISIONS[2]
    return points,count,pct,recommendation

def requires_elder_role(record):
    # Test previews and non-approvals never mutate Discord roles.
    return record["decision"] == "Approve" and record["details"].get("test") is False

async def grant_elder_role(channel, applicant_id, raid, evaluator_id):
    """Grant only the canonical Raid Elder role and confirm via a fresh read."""
    member=await channel.guild.fetch_member(applicant_id)
    if member.bot or is_staff(member):
        raise ValueError("Applicant is a bot or current staff member; role grant withheld")
    role=channel.guild.get_role(ROLE_IDS["raid elder"])
    if role is None:
        raise ValueError("Canonical Raid Elder role is missing")
    if role.id not in {r.id for r in member.roles}:
        me=channel.guild.me
        if not me or not me.guild_permissions.manage_roles or not role.is_assignable():
            raise ValueError("Novus Sync cannot manage the Raid Elder role; check role hierarchy and permissions")
        await member.add_roles(role,reason=f"Novus Raid Elder {raid} approval by {evaluator_id}")
        member=await channel.guild.fetch_member(applicant_id)
    if role.id not in {r.id for r in member.roles}:
        raise ValueError("Raid Elder role grant could not be verified")
    return role

def marker(raid):
    return "Raid Elder Trial Report | "+{"cox":"CoX","tob":"ToB"}[raid]

def rubric_marker_matches(footer,raid):
    return footer in (marker(raid),"Novus Sync | Raid Elder rubric | "+raid)

def rubric(raid):
    title,groups=TEMPLATES[raid]
    e=discord.Embed(title="NOVUS | Raid Elder Trial Report",color=0xFF626A,description=f"**{title}**\n\nIf selected for a trial teaching run, staff will evaluate you using these {len(criteria(raid))} criteria. N/A is available only where indicated.")
    for section,items in groups:
        e.add_field(name=section.upper(),value="\n".join("• "+item.rstrip("*")+(" (N/A allowed)" if item.endswith("*") else "") for item in items),inline=False)
    e.add_field(name="SCORING",value=scoring_for(raid),inline=False)
    e.set_footer(text=marker(raid))
    return e

def overview(raid):
    title,_=TEMPLATES[raid]
    e=discord.Embed(
        title="✦ Novus Raid Elder • Teaching Trial",
        color=0xFF626A,
        description=f"Thanks for your interest in teaching **{title}**!\n\n"
                    "Staff will review your application and, if selected, coordinate a trial teaching run. "
                    "You'll be evaluated on raid mechanics, role proficiency, communication and teaching ability.\n\n"
                    "You can review the full evaluation criteria and scoring below so you know what to expect.")
    guide = "[Theatre of Blood / Hard Mode Guide](https://discord.com/channels/1532817291048124466/1545859377586511964)" if raid=="tob" else "[Chambers of Xeric / CM Guide](https://discord.com/channels/1532817291048124466/1537471262962491464) (work in progress)"
    e.add_field(name="Resources",value=guide,inline=False)
    e.set_footer(text=marker(raid))
    return e

def eligible(channel):
    return isinstance(channel,discord.TextChannel) and channel.guild.id==GUILD_ID and channel.category_id==RAID_ELDER and not channel.permissions_for(channel.guild.default_role).view_channel

async def owner(channel,bot=None):
    if not eligible(channel):
        return None
    if native_ticket_marker(channel.topic):
        adapter=bot.get_cog("NativeTicketCog") if bot else None
        return await adapter.verified_owner(channel,"raid-elder") if adapter else None
    data=metadata(channel.topic)
    if not data:
        return None
    async for msg in channel.history(limit=30,oldest_first=True):
        # Custom-branded MEE6 uses a different bot identity. Require the same
        # verified private ticket metadata and original controls as ticket naming.
        if opening(msg) and 0 <= (msg.created_at-channel.created_at).total_seconds() <= 600:
            if not any(str(getattr(i,"label","")).strip().casefold()=="close" and not getattr(i,"disabled",True) for row in msg.components for i in row.children):
                return None
            member=channel.guild.get_member(data[2]) or await channel.guild.fetch_member(data[2])
            if not member.bot and channel.permissions_for(member).view_channel and channel.permissions_for(member).send_messages:
                return member
            return None
    return None

def record(channel,raid):
    with closing(reminder_db()) as conn:
        row=conn.execute("SELECT applicant,rubric_id,ratings,decision,report_id,details,attempt,scheduled_date,schedule_message_id FROM elder_eval WHERE channel_id=? AND raid=?",(channel,raid)).fetchone()
    if not row:
        return None
    return dict(applicant=row[0],rubric_id=row[1],ratings=json.loads(row[2]),decision=row[3],report_id=row[4],details=json.loads(row[5] or "{}"),attempt=row[6],scheduled_date=row[7],schedule_message_id=row[8])

def initialize_evaluation_db(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS elder_eval (channel_id INTEGER, raid TEXT, applicant INTEGER NOT NULL, rubric_id INTEGER NOT NULL, ratings TEXT NOT NULL DEFAULT '{}', decision TEXT, report_id INTEGER, details TEXT, attempt INTEGER NOT NULL DEFAULT 1, scheduled_date TEXT, schedule_message_id INTEGER, PRIMARY KEY(channel_id,raid))")
    columns={col[1] for col in conn.execute("PRAGMA table_info(elder_eval)")}
    for name,kind in (("attempt","INTEGER NOT NULL DEFAULT 1"),("scheduled_date","TEXT"),("schedule_message_id","INTEGER")):
        if name not in columns:
            conn.execute(f"ALTER TABLE elder_eval ADD COLUMN {name} {kind}")
    conn.execute("CREATE TABLE IF NOT EXISTS elder_eval_archive (channel_id INTEGER NOT NULL, raid TEXT NOT NULL, attempt INTEGER NOT NULL, snapshot TEXT NOT NULL, PRIMARY KEY(channel_id,raid,attempt))")

def today_et():
    return dt.datetime.now(ZoneInfo("America/New_York")).date()

def parse_trial_date(value, today=None):
    today=today or today_et()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}",value.strip()):
        raise ValueError("Use YYYY-MM-DD.")
    day=dt.date.fromisoformat(value.strip())
    if day<=today:
        raise ValueError("Choose a future date.")
    return day.isoformat()

def schedule_retrial(conn,channel,raid,attempt,date):
    row=conn.execute("SELECT applicant,rubric_id,ratings,decision,report_id,details,scheduled_date,schedule_message_id FROM elder_eval WHERE channel_id=? AND raid=? AND attempt=?",(channel,raid,attempt)).fetchone()
    if not row or row[3]!="Additional Trial" or not row[4]:
        return False
    snapshot=dict(zip(("applicant","rubric_id","ratings","decision","report_id","details","scheduled_date","schedule_message_id"),row))
    conn.execute("INSERT INTO elder_eval_archive VALUES (?,?,?,?)",(channel,raid,attempt,json.dumps(snapshot)))
    conn.execute("UPDATE elder_eval SET attempt=attempt+1,ratings='{}',decision=NULL,report_id=NULL,details=NULL,scheduled_date=?,schedule_message_id=NULL WHERE channel_id=? AND raid=? AND attempt=?",(date,channel,raid,attempt))
    return True

async def deny(i,message):
    if i.response.is_done():
        await i.followup.send(message,ephemeral=True)
    else:
        await i.response.send_message(message,ephemeral=True)

def final_staff(i):
    return eligible(i.channel) and isinstance(i.user,discord.Member) and is_staff(i.user)

def staff(i):
    if final_staff(i):
        return True
    if not eligible(i.channel) or not isinstance(i.user,discord.Member):
        return False
    # Existing Raid Elders can evaluate other applicants in native Elder tickets.
    identity=native_topic_identity(i.channel.topic)
    if not identity or identity[0]!="raid-elder":
        return False
    if not any(role.id==ROLE_IDS["raid elder"] for role in i.user.roles):
        return False
    if not i.channel.permissions_for(i.user).view_channel:
        return False
    # Use the persisted evaluation owner, not a nickname or supplied user ID.
    rows=[record(i.channel.id,raid) for raid in TEMPLATES]
    return any(row and row["applicant"]!=i.user.id for row in rows) and not any(row and row["applicant"]==i.user.id for row in rows)

def rubric_text(raid):
    title,groups=TEMPLATES[raid]
    blocks=[f"**{title}**\nStaff will evaluate you on {len(criteria(raid))} criteria. N/A is permitted only where indicated."]
    for section,items in groups:
        blocks.append("**"+section.upper()+"**\n"+"\n".join("• "+item.rstrip("*")+(" (N/A allowed)" if item.endswith("*") else "") for item in items))
    blocks.append("**SCORING**\n"+scoring_for(raid))
    return "\n\n".join(blocks)

class RubricPopup(discord.ui.Modal):
    def __init__(self,raid):
        super().__init__(title="NOVUS | Raid Elder Evaluation",timeout=600)
        content=rubric_text(raid)
        if len(content)>4000:
            raise ValueError("Rubric exceeds Discord modal text limit")
        self.add_item(discord.ui.TextDisplay(content=content))
    async def on_submit(self,i):
        await i.response.defer()

class Start(discord.ui.View):
    def __init__(self,cog,raid):
        super().__init__(timeout=None)
        self.cog,self.raid=cog,raid
        preview=discord.ui.Button(label="View Evaluation Criteria",style=discord.ButtonStyle.primary,custom_id="novus:elder:rubric:"+raid)
        preview.callback=self.preview
        self.add_item(preview)
        b=discord.ui.Button(label="Start / Resume Evaluation",style=discord.ButtonStyle.secondary,custom_id="novus:elder:start:"+raid)
        b.callback=self.start
        self.add_item(b)
    async def preview(self,i):
        if not eligible(i.channel):
            return await deny(i,"This is not an active Raid Elder ticket.")
        r=record(i.channel_id,self.raid)
        if not r or i.message.id!=r["rubric_id"] or (i.user.id!=r["applicant"] and not staff(i)):
            return await deny(i,"Only the applicant and staff can view this evaluation.")
        try:
            await i.response.send_modal(RubricPopup(self.raid))
        except (discord.HTTPException, ValueError, TypeError, AttributeError):
            logger.exception("Raid Elder rubric modal unavailable raid=%s",self.raid)
            await deny(i,"The pop-out could not open. Here are the evaluation criteria:")
            await i.followup.send(embed=rubric(self.raid),ephemeral=True)
    async def start(self,i):
        if not staff(i):
            return await deny(i,"Only Novus staff can evaluate applicants.")
        await i.response.defer(ephemeral=True)
        async with self.cog.lock:
            r=record(i.channel_id,self.raid)
            applicant=await owner(i.channel,self.cog.bot)
            if not r or not applicant or applicant.id!=r["applicant"] or i.message.id!=r["rubric_id"]:
                return await deny(i,"This is not an active Raid Elder evaluation.")
            if r["decision"]=="Additional Trial" and r["report_id"]:
                return await i.followup.send(f"Trial {r['attempt']} is complete. Select a date for the next trial; the previous report will be preserved.",view=ScheduleTrial(self.cog,self.raid,i.channel_id,i.user.id,r["attempt"]),ephemeral=True)
            if r["decision"]:
                return await deny(i,"This evaluation is already finalized. Staff can review the posted result.")
            v=Editor(self.cog,self.raid,i.channel_id,i.user.id,resume_page(self.raid,r['ratings']))
            await i.followup.send(embed=v.embed(),view=v,ephemeral=True)

class ScheduleTrial(discord.ui.View):
    def __init__(self,cog,raid,channel,user,attempt):
        super().__init__(timeout=300)
        self.cog,self.raid,self.channel,self.user,self.attempt=cog,raid,channel,user,attempt
        days=[today_et()+dt.timedelta(days=n) for n in range(1,15)]
        menu=discord.ui.Select(placeholder="Select next trial date (ET)",options=[
            discord.SelectOption(label=day.strftime("%A, %b %d"),value=day.isoformat()) for day in days
        ]+[discord.SelectOption(label="Other date",value="other")])
        menu.callback=self.choose
        self.menu=menu
        self.add_item(menu)
    async def interaction_check(self,i):
        if not staff(i) or i.channel_id!=self.channel or i.user.id!=self.user:
            await deny(i,"Only the initiating staff member can schedule this trial.")
            return False
        return True
    async def choose(self,i):
        value=self.menu.values[0]
        if value=="other":
            return await i.response.send_modal(CustomTrialDate(self))
        await self.confirm_date(i,value)
    async def confirm_date(self,i,value):
        try:
            date=parse_trial_date(value)
        except ValueError as exc:
            return await deny(i,str(exc))
        await i.response.send_message(f"Schedule Trial {self.attempt+1} for **{date} (ET)**? Coordinate the exact time with the applicant in this ticket.",view=ConfirmSchedule(self,date),ephemeral=True)

class CustomTrialDate(discord.ui.Modal,title="Schedule Additional Trial"):
    date=discord.ui.TextInput(label="Trial date (YYYY-MM-DD, ET)",max_length=10,placeholder="2026-12-15")
    def __init__(self,scheduler):
        super().__init__()
        self.scheduler=scheduler
    async def on_submit(self,i):
        if not await self.scheduler.interaction_check(i):
            return
        await self.scheduler.confirm_date(i,self.date.value)

class ConfirmSchedule(discord.ui.View):
    def __init__(self,scheduler,date):
        super().__init__(timeout=300)
        self.scheduler,self.date=scheduler,date
    @discord.ui.button(label="Confirm Trial Date",style=discord.ButtonStyle.success)
    async def confirm(self,i,button):
        s=self.scheduler
        if not await s.interaction_check(i):
            return
        await i.response.defer(ephemeral=True)
        async with s.cog.lock:
            r=record(s.channel,s.raid)
            applicant=await owner(i.channel,self.cog.bot)
            if not r or not applicant or applicant.id!=r["applicant"]:
                return await deny(i,"Ticket applicant could not be verified.")
            try:
                date=parse_trial_date(self.date)
            except ValueError as exc:
                return await deny(i,str(exc))
            with closing(reminder_db()) as conn,conn:
                started=schedule_retrial(conn,s.channel,s.raid,s.attempt,date)
            if not started:
                return await deny(i,"The trial has already been scheduled or is not eligible.")
            try:
                await s.cog.publish_schedule(i.channel,s.raid)
            except discord.HTTPException:
                logger.exception("Raid Elder schedule notice pending channel=%s raid=%s",s.channel,s.raid)
                await i.followup.send("Trial date saved. The ticket notice is pending and will be retried.",ephemeral=True)
                return
            await notice(i,True,"Additional trial scheduled. Previous report preserved. Use Start / Resume Evaluation when ready.",ephemeral=True)
            self.stop()
            s.stop()

class Editor(discord.ui.View):
    def __init__(self,cog,raid,channel,user,page):
        super().__init__(timeout=900)
        self.cog,self.raid,self.channel,self.user,self.page=cog,raid,channel,user,page
        self.items=criteria(raid)
        self.sections=evaluation_pages(raid)
        self.pages=len(self.sections)
        self.section,self.part,self.parts,self.indices=self.sections[page]
        current=record(channel,raid)
        self.values=current["ratings"]
        self.attempt=current["attempt"]
        for row,index in enumerate(self.indices):
            section,label,na=self.items[index]
            menu=discord.ui.Select(placeholder=f"{section}: {label}"[:100],row=row,options=[
                discord.SelectOption(label=title,value=value,emoji=discord.PartialEmoji.from_str(SYMBOLS[value]) if value!="na" else None,default=self.values.get(str(index))==value)
                for value,title in RATING_LABELS.items() if value!="na" or na])
            async def rate(i,idx=index,m=menu):
                async with self.cog.lock:
                    r=record(self.channel,self.raid)
                    if not r or r["decision"] or r["attempt"]!=self.attempt:
                        return await deny(i,"This evaluation is no longer active. Use Start / Resume Evaluation.")
                    values=r["ratings"]
                    values[str(idx)]=m.values[0]
                    with closing(reminder_db()) as conn,conn:
                        conn.execute("UPDATE elder_eval SET ratings=? WHERE channel_id=? AND raid=? AND decision IS NULL",(json.dumps(values),self.channel,self.raid))
                    await self.render(i,self.page)
            menu.callback=rate
            self.add_item(menu)
        options=[]
        for page_index,(section,part,parts,indices) in enumerate(self.sections):
            completed=sum(str(idx) in self.values for idx in indices)
            label=section+(f" ({part}/{parts})" if parts>1 else "")
            options.append(discord.SelectOption(label=label,value=str(page_index),
                description=f"{completed}/{len(indices)} rated",
                emoji=discord.PartialEmoji.from_str(check()) if completed==len(indices) else STATUS_WARNING if completed else None,
                default=page_index==page))
        jump=discord.ui.Select(placeholder="Jump to Encounter",row=3,options=options)
        async def jump_to(i):
            await self.render(i,int(jump.values[0]))
        jump.callback=jump_to
        self.add_item(jump)
        for label,delta in (("Previous",-1),("Next",1)):
            b=discord.ui.Button(label=label,row=4,style=discord.ButtonStyle.secondary,disabled=not 0<=page+delta<self.pages)
            async def nav(i,change=delta):
                await self.render(i,self.page+change)
            b.callback=nav
            self.add_item(b)
        b=discord.ui.Button(label="Review & Finalize",row=4,style=discord.ButtonStyle.success,disabled=tally(raid,self.values) is None)
        b.callback=self.finish
        self.add_item(b)
    async def interaction_check(self,i):
        if not staff(i) or i.user.id!=self.user or i.channel_id!=self.channel:
            await deny(i,"This is a private staff evaluation.")
            return False
        r=record(self.channel,self.raid)
        if not r or r["attempt"]!=self.attempt or r["decision"]:
            await deny(i,"This evaluation is no longer active. Use Start / Resume Evaluation.")
            return False
        return True
    def embed(self):
        section_indices=[idx for idx,(section,_,_) in enumerate(self.items) if section==self.section]
        section_done=sum(str(idx) in self.values for idx in section_indices)
        e=discord.Embed(title="NOVUS | Staff Evaluation",color=0xFF626A,
            description=f"**{TEMPLATES[self.raid][0]}** · Trial {self.attempt}\n**{self.section.upper()}** · Part {self.part}/{self.parts}\n"
                        f"Encounter: {section_done}/{len(section_indices)} rated · Overall: **{len(self.values)}/{len(self.items)}**\n"
                        "Progress saves automatically.")
        for index in self.indices:
            _,label,_=self.items[index]
            e.add_field(name=f"{index+1}. {label}",value=RATINGS.get(self.values.get(str(index)),"Not rated"),inline=False)
        score=tally(self.raid,self.values)
        if score:
            e.add_field(name="Calculated recommendation",value=f"{score[0]:g}/{score[1]} · {score[2]:.2f}% · {score[3]}",inline=False)
        return e
    async def render(self,i,page):
        v=Editor(self.cog,self.raid,self.channel,self.user,page)
        await i.response.edit_message(embed=v.embed(),view=v)
        self.stop()
    async def finish(self,i):
        r=record(self.channel,self.raid)
        score=tally(self.raid,r["ratings"]) if r and not r["decision"] and r["attempt"]==self.attempt else None
        if not score:
            return await deny(i,"Rate every criterion first.")
        await i.response.send_modal(Review(self.cog,self.raid,self.channel,r["ratings"],score,self.attempt))

class Review(discord.ui.Modal,title="Raid Elder Final Review"):
    role=discord.ui.TextInput(label="Role evaluated / KC / raid experience",max_length=200)
    raiders=discord.ui.TextInput(label="Raiders (names)",required=False,max_length=200)
    strengths=discord.ui.TextInput(label="Strengths",style=discord.TextStyle.paragraph,required=False,max_length=700)
    improvements=discord.ui.TextInput(label="Areas for improvement / encounter notes",style=discord.TextStyle.paragraph,required=False,max_length=900)
    decision=discord.ui.TextInput(label="Final decision (confirm or override)",max_length=40)
    def __init__(self,cog,raid,channel,values,score,attempt):
        super().__init__()
        self.cog,self.raid,self.channel,self.values,self.score=cog,raid,channel,values,score
        self.attempt=attempt
        self.decision.default=score[3]
    async def on_submit(self,i):
        if not final_staff(i) or i.channel_id!=self.channel:
            return await deny(i,"Council or moderation staff must finalize evaluations.")
        r=record(self.channel,self.raid)
        if not r or r["attempt"]!=self.attempt or r["decision"] or r["ratings"]!=self.values:
            return await deny(i,"Evaluation changed. Resume and review again.")
        decision=next((d for d in DECISIONS if d.casefold()==self.decision.value.strip().casefold()),None)
        if not decision:
            return await deny(i,"Use Approve, Additional Trial, or Do Not Approve.")
        if decision=="Approve" and self.score[3]!="Approve":
            return await deny(i,"Approval requires a score of at least 90%.")
        if decision!=self.score[3] and not self.improvements.value.strip():
            return await deny(i,"Explain the overridden recommendation in the improvement notes.")
        details={"role":self.role.value,"raiders":self.raiders.value,"strengths":self.strengths.value,"improvements":self.improvements.value,"evaluator":i.user.id}
        await i.response.send_message(f"**{self.score[2]:.2f}%** · {decision}\nConfirm to publish the completed report and, if approved, the acceptance message.",view=Confirm(self.cog,self.raid,self.channel,i.user.id,self.values,decision,details,self.attempt),ephemeral=True)

class Confirm(discord.ui.View):
    def __init__(self,cog,raid,channel,user,values,decision,details,attempt):
        super().__init__(timeout=600)
        self.cog,self.raid,self.channel,self.user,self.values,self.decision,self.details=cog,raid,channel,user,values,decision,details
        self.attempt=attempt
    @discord.ui.button(label="Confirm Final Decision",style=discord.ButtonStyle.success)
    async def confirm(self,i,button):
        if not final_staff(i) or i.channel_id!=self.channel or i.user.id!=self.user:
            return await deny(i,"Only the authorized reviewing staff member can confirm.")
        await i.response.defer(ephemeral=True)
        async with self.cog.lock:
            r=record(self.channel,self.raid)
            applicant=await owner(i.channel,self.cog.bot)
            if not r or r["decision"] or r["attempt"]!=self.attempt or r["ratings"]!=self.values or not applicant or applicant.id!=r["applicant"]:
                return await deny(i,"Evaluation changed or ticket closed. Resume and review again.")
            native=native_ticket_marker(i.channel.topic)
            test=is_staff(applicant) or native
            if native:
                adapter=self.cog.bot.get_cog("NativeTicketCog")
                ticket=await asyncio.to_thread(adapter.store.by_channel,i.channel.id) if adapter else None
                if not ticket or ticket.kind!="raid-elder" or ticket.owner_id!=applicant.id:
                    return await deny(i,"Native application identity is unavailable.")
                if await asyncio.to_thread(adapter.store.is_public_ticket,ticket.number):
                    verified=await adapter.production_ticket_owner(i.channel,"raid-elder")
                    reviewer=await i.guild.fetch_member(i.user.id)
                    if not verified or verified.id!=applicant.id or not is_staff(reviewer) or reviewer.id==applicant.id:
                        return await deny(i,"Production approval requires a different authorized staff reviewer.")
                    test=False
            details=dict(self.details,test=test)
            with closing(reminder_db()) as conn,conn:
                conn.execute("UPDATE elder_eval SET decision=?,details=? WHERE channel_id=? AND raid=? AND decision IS NULL",(self.decision,json.dumps(details),self.channel,self.raid))
            try:
                await self.cog.publish(i.channel,self.raid)
            except (discord.HTTPException, ValueError):
                logger.exception("Raid Elder decision saved; publication pending channel=%s raid=%s",self.channel,self.raid)
                await i.followup.send("Decision saved, but role assignment or publication could not be verified. Check bot permissions and role hierarchy. Sync will retry while the ticket remains open.",ephemeral=True)
                self.stop()
                return
            await notice(i,True,("Final decision recorded, Raid Elder role verified, and report published." if self.decision=="Approve" else "Final decision recorded and report published.") if not details["test"] else "Test decision recorded and test report published. No actual approval or role change.",ephemeral=True)
            if i.message and i.message.flags.ephemeral:
                start_logged_task(_dismiss_private(i.message),name="elder-final-confirm-dismiss")
            self.stop()

class ElderCog(commands.Cog):
    def __init__(self,bot):
        self.bot=bot
        self.lock=asyncio.Lock()
        self.upgraded=set()
        with closing(reminder_db()) as conn,conn:
            initialize_evaluation_db(conn)
        for raid in TEMPLATES:
            bot.add_view(Start(self,raid))
        self.recover.start()
    def cog_unload(self):
        self.recover.cancel()
    async def deliver(self,channel,raid,applicant):
        r=record(channel.id,raid)
        if r:
            # Upgrade the original long rubric in place, without losing scores.
            if r["decision"]:
                return
            if (channel.id,raid) not in self.upgraded:
                try:
                    old=await channel.fetch_message(r["rubric_id"])
                    if old.author.id==self.bot.user.id and any(rubric_marker_matches(e.footer.text,raid) for e in old.embeds):
                        if any(e.to_dict()!=overview(raid).to_dict() for e in old.embeds):
                            await old.edit(embed=overview(raid),view=Start(self,raid))
                        self.upgraded.add((channel.id,raid))
                except discord.NotFound:
                    pass
            return
        msg=None
        async for m in channel.history(limit=100):
            if m.author.id==self.bot.user.id and any(rubric_marker_matches(e.footer.text,raid) for e in m.embeds):
                msg=m
                break
        if not msg:
            msg=await channel.send(embed=overview(raid),view=Start(self,raid),allowed_mentions=discord.AllowedMentions.none())
        elif any(e.to_dict()!=overview(raid).to_dict() for e in msg.embeds):
            await msg.edit(embed=overview(raid),view=Start(self,raid))
        self.upgraded.add((channel.id,raid))
        with closing(reminder_db()) as conn,conn:
            conn.execute("INSERT OR IGNORE INTO elder_eval(channel_id,raid,applicant,rubric_id) VALUES (?,?,?,?)",(channel.id,raid,applicant.id,msg.id))
        logger.info("Raid Elder rubric delivered channel=%s raid=%s",channel.id,raid)
    async def publish_schedule(self,channel,raid):
        r=record(channel.id,raid)
        if not r or not r["scheduled_date"] or r["schedule_message_id"]:
            return
        tag=f"Raid Elder Trial Schedule | {raid.upper()} | Trial {r['attempt']}"
        existing=None
        async for msg in channel.history(limit=100):
            if msg.author.id==self.bot.user.id and any(e.footer.text==tag for e in msg.embeds):
                existing=msg
                break
        if not existing:
            day=dt.date.fromisoformat(r["scheduled_date"]).strftime("%A, %B %d, %Y")
            e=discord.Embed(title="✦ Novus Raid Elder • Additional Trial",color=0xF0B232,
                description=f"**{TEMPLATES[raid][0]}** · Trial {r['attempt']}\n**Date:** {day} (ET)\n\nPlease coordinate the exact time with staff in this ticket. Your previous evaluation remains available for reference.")
            e.set_footer(text=tag)
            existing=await channel.send(embed=e,allowed_mentions=discord.AllowedMentions.none())
        with closing(reminder_db()) as conn,conn:
            conn.execute("UPDATE elder_eval SET schedule_message_id=? WHERE channel_id=? AND raid=? AND attempt=?",(existing.id,channel.id,raid,r["attempt"]))
        logger.info("Raid Elder trial scheduled channel=%s raid=%s attempt=%s date=%s",channel.id,raid,r["attempt"],r["scheduled_date"])

    async def publish(self,channel,raid):
        r=record(channel.id,raid)
        if not r or not r["decision"] or r["report_id"]:
            return
        score=tally(raid,r["ratings"])
        d=r["details"]
        if native_ticket_marker(channel.topic) and d.get("test") is not True:
            adapter=self.bot.get_cog("NativeTicketCog")
            verified=await adapter.production_ticket_owner(channel,"raid-elder") if adapter else None
            reviewer=await channel.guild.fetch_member(d["evaluator"])
            if not verified or verified.id!=r["applicant"] or not is_staff(reviewer) or reviewer.id==verified.id:
                raise ValueError("Native production evaluation authorization unavailable")
        if r["decision"]=="Approve":
            if not score or score[3]!="Approve" or not isinstance(d.get("test"),bool):
                raise ValueError("Approval score or test status could not be validated")
            if requires_elder_role(r):
                applicant=await owner(channel,self.bot)
                if not applicant or applicant.id!=r["applicant"]:
                    raise ValueError("Ticket applicant could not be verified for role grant")
                await grant_elder_role(channel,r["applicant"],raid,d["evaluator"])
                logger.info("Raid Elder role verified channel=%s applicant=%s raid=%s",channel.id,r["applicant"],raid)
        prefix="TEST | " if d.get("test") else ""
        tag=f"Novus Sync | Elder result | {channel.id}:{raid}" + (f":{r['attempt']}" if r["attempt"]>1 else "")
        existing=None
        async for m in channel.history(limit=100):
            if m.author.id==self.bot.user.id and any(e.footer.text==tag for e in m.embeds):
                existing=m
                break
        if not existing:
            e=discord.Embed(title="NOVUS | "+prefix+"Raid Elder Trial Result",color=0x248046 if r["decision"]=="Approve" else 0xF0B232 if r["decision"]=="Additional Trial" else 0xFF626A,
                description=f"**{TEMPLATES[raid][0]}** · Trial {r['attempt']}\nApplicant: <@{r['applicant']}>\nEvaluator: <@{d['evaluator']}>\nRole / KC: {d['role']}\nRaiders: {d['raiders'] or 'Not specified'}\n\n**{score[0]:g}/{score[1]} · {score[2]:.2f}%**\nCalculated recommendation: {score[3]}\n**Final decision: {r['decision']}**")
            index=0
            for section,items in TEMPLATES[raid][1]:
                lines=[]
                for item in items:
                    lines.append(SYMBOLS[r["ratings"][str(index)]]+" "+item.rstrip("*"))
                    index+=1
                e.add_field(name=section.upper(),value="\n".join(lines),inline=False)
            if d.get("strengths","").strip():
                e.add_field(name="Strengths",value=d["strengths"],inline=False)
            if d.get("improvements","").strip():
                e.add_field(name="Areas for improvement / notes",value=d["improvements"],inline=False)
            e.add_field(name="Next Step",value={"Approve":"Keep your teaching aligned with the Novus raid guides.","Additional Trial":"Review the areas for improvement and coordinate the next teaching run with staff.","Do Not Approve":"Review staff feedback and discuss future opportunities in this ticket."}[r["decision"]],inline=False)
            e.set_footer(text=tag)
            embeds=[e]
            if r["decision"]=="Approve":
                embeds.append(discord.Embed(title="NOVUS | "+prefix+"Raid Elder Application Accepted",description=("**Test preview only.**\n\n" if d.get("test") else "")+APPROVAL,color=0x248046))
            if sum(len(embed) for embed in embeds)>6000:
                # Keep a single, idempotent publication with the complete
                # assessment attached if Discord's combined embed limit is exceeded.
                import io
                lines=[e.title,e.description]
                for field in e.fields:
                    lines.extend((field.name,field.value))
                attachment=discord.File(io.BytesIO("\n\n".join(lines).replace(check(),"✓").encode("utf-8")),filename=f"raid-elder-{raid}-report.txt")
                summary=discord.Embed(title=e.title,color=e.color,description=e.description)
                summary.add_field(name="Full evaluation",value="All ratings and staff notes are in the attached report.",inline=False)
                summary.set_footer(text=tag)
                existing=await channel.send(embeds=[summary,*embeds[1:]],file=attachment,allowed_mentions=discord.AllowedMentions.none())
            else:
                existing=await channel.send(embeds=embeds,allowed_mentions=discord.AllowedMentions.none())
        with closing(reminder_db()) as conn,conn:
            conn.execute("UPDATE elder_eval SET report_id=? WHERE channel_id=? AND raid=?",(existing.id,channel.id,raid))
        logger.info("Raid Elder result published channel=%s raid=%s decision=%s test=%s",channel.id,raid,r["decision"],d.get("test"))
    async def scan(self,channel,message=None):
        if not eligible(channel):
            return
        async with self.lock:
            applicant=await owner(channel,self.bot)
            if not applicant:
                if message:
                    logger.info("Raid Elder application detected but ticket opener not verified channel=%s",channel.id)
                return
            if native_ticket_marker(channel.topic):
                adapter=self.bot.get_cog("NativeTicketCog")
                verified,answers=await adapter.verified_form(channel,"raid-elder") if adapter else (None,None)
                if not verified or verified.id!=applicant.id or not answers:
                    return
                # Reuse existing parser and rubrics only; unrecognized formats
                # require manual staff coordination. Never infer a new rubric.
                for raid in requested_raids("Raids You Wish to Teach: "+answers[0].replace("\n"," ")):
                    await self.deliver(channel,raid,applicant)
            else:
                if message:
                    messages=[message]
                else:
                    messages=[m async for m in channel.history(limit=80)]
                for m in messages:
                    if m.author.id==applicant.id and not m.author.bot:
                        for raid in requested_raids(m.content):
                            await self.deliver(channel,raid,applicant)
            for raid in TEMPLATES:
                await self.publish_schedule(channel,raid)
                await self.publish(channel,raid)
    @commands.Cog.listener()
    async def on_message(self,m):
        if not m.author.bot and eligible(m.channel) and requested_raids(m.content):
            try:
                await self.scan(m.channel,m)
            except Exception:
                logger.exception("Raid Elder delivery failed channel=%s",m.channel.id)
    @commands.Cog.listener()
    async def on_message_edit(self,before,after):
        await self.on_message(after)
    @tasks.loop(minutes=3)
    async def recover(self):
        guild=self.bot.get_guild(GUILD_ID)
        if guild:
            for channel in guild.text_channels:
                if eligible(channel):
                    try:
                        await self.scan(channel)
                    except Exception:
                        logger.exception("Raid Elder recovery failed channel=%s",channel.id)
    @recover.before_loop
    async def ready(self):
        await self.bot.wait_until_ready()
        logger.info("Raid Elder listener ready message_content=%s",self.bot.intents.message_content)

async def setup(bot):
    await bot.add_cog(ElderCog(bot))
