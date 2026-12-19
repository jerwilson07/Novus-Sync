"""Trial deadline management; full membership always uses the existing application."""
import asyncio
import datetime as dt
import logging
import re
from contextlib import closing

import discord
from novus_artwork import novus_icon_url
from novus_brand_palette import BLUE
from discord.ext import commands, tasks

import trial_lifecycle as store
from novus_roles import ROLE_IDS, GUILD_ID, MOD_CHAT_ID, STAFF_IDS
from novus_logging import check, STATUS_WARNING, STATUS_X, notice
from cogs.trial_kc_eligibility_cog import episode, trial_deadline
from cogs.trial_progress_cog import LINK, REVIEW_LINK
from cogs.vouches_cog import is_trial, get_vouches, REQUIRED_VOUCHES
from cogs.trial_reminder_actions import TrialActionView, action_marker, recommendation, progress_summary, open_ticket

logger = logging.getLogger("WOMBot")
FOOTER = "Novus Sync - Trial Management"
from trial_policy import PATHWAY_NAMES as PATHS, pathway_guidance, TRIAL_HUB_URL
STAFF_MENTIONS = (ROLE_IDS["council"],ROLE_IDS["moderator"],ROLE_IDS["trial moderator"])

def utcnow():
    return dt.datetime.now(dt.timezone.utc)

def conclusion_response(req):
    if not req:
        return None
    if req["response"]:
        return f"{req['response']} • Review closed."
    if req["state"]=="sent":
        return "No response received before conclusion."
    if req["state"]=="blocked":
        return "Status request could not be delivered. Review closed."
    return "Response delivery unconfirmed. Review closed."

def conclusion_reason(row,req):
    """Only use staff-entered or recorded facts; never invent a reason."""
    saved=row["conclusion_reason"] if "conclusion_reason" in row.keys() else None
    if saved:
        return saved
    reasons=[]
    if row["eligible"]==0:
        reasons.append("The requirements for your selected trial pathway were not met at the time of review.")
    if req and req["state"]=="sent" and not req["response"]:
        reasons.append("No response was received to the trial status request before staff concluded your trial.")
    return " ".join(reasons) or "Staff concluded your trial after review. Please contact staff for clarification."

def conclusion_summary(row,req):
    detail="Trial concluded"
    if row["eligible"]==0:
        detail+="; requirements not met at review"
    if req and req["state"]=="sent" and not req["response"]:
        detail+="; no response to status request"
    return f"{STATUS_X} <@{row['member_id']}> | {detail}."

def deadline_tag(deadline):
    return f"<t:{int(deadline.timestamp())}:f>"

def staff(member):
    return any(r.id in STAFF_IDS for r in getattr(member,"roles",()))


def vouch_count(guild_id,member_id,start,deadline,now):
    current=episode(member_id)
    if not current or not start or not deadline:
        return None
    return len(get_vouches(guild_id,member_id,(current["episode_id"],start,deadline),now))

def personalized_instruction(pathway,line,ready,due,count=None):
    """Use only verified progress; never imply a missing-data value is zero."""
    if pathway=="raidtrial" and count is not None:
        if count>=REQUIRED_VOUCHES:
            return (f"\n{check()} **{count}/{REQUIRED_VOUCHES} vouches received.** Your vouch requirement is met. Use the existing application for staff review.",True)
        remaining=REQUIRED_VOUCHES-count
        word="vouch" if remaining==1 else "vouches"
        action=(" Contact staff about an extension before earning further vouches." if due else
                " Continue raiding with Novus members who can submit a vouch using `/vouch` after observing your performance.")
        return (f"\n**{count}/{REQUIRED_VOUCHES} required vouches received.** You need **{remaining} more {word}** to fulfill your Raid Trial requirements."+action+"\nOnce complete, apply for staff review. `!trial` Guide • `/vouch` Member vouches.",False)
    if pathway=="rpp" and ready:
        if line and "Automated RPP benchmarks met" in line:
            return ("\n"+check()+" RPP KC and CA requirements met. Use your application for final staff approval. `/rpp` My progress • `!trial` Requirements.",True)
        if line and "Standard KC requirements met" in line:
            return ("\n"+check()+" Standard KC requirements are met. You may apply for alternate-pathway consideration; RPP remains a separate KC and CA pathway.",True)
    if ready:
        return ("\n"+check()+" Your progress is ready for staff review. Use the existing application to continue.",True)
    if pathway=="kc" and line:
        match=re.search(r"\*\*([\d,]+)/([\d,]+) raid KC\*\*",line)
        if match:
            total,target=(int(x.replace(",","")) for x in match.groups())
            if total<target:
                return (f"\n**{total:,}/{target:,} raid KC** completed; **{target-total:,} remaining** toward your current KC pathway. Use `!reqs` to review alternate requirements."+(" Contact staff about an extension." if due else ""),False)
    if pathway=="rpp" and line:
        details=[]
        match=re.search(r"\*\*(\d+)/(\d+) required CAs\*\*",line)
        if match:
            done,total=map(int,match.groups())
            details.append(f"**{done}/{total} required CAs confirmed**")
        else:
            details.append("RuneProfile CA progress needs verification.")
        for boss,kc,low,high in re.findall(rf"(?m)^(?:▫️|✖️|{re.escape(STATUS_X)}|{re.escape(STATUS_WARNING)}|{re.escape(check())}) ([^:\n]+): (\d+|\?)/(\d+)(?:-(\d+))? KC",line):
            if kc=="?":
                details.append(f"{boss}: KC unverified")
            elif int(kc)<int(low):
                details.append(f"{boss}: {int(low)-int(kc)} more KC to minimum")
            elif high and int(kc)<int(high):
                details.append(f"{boss}: {kc}/{low}-{high} KC")
        return ("\n"+"\n".join(details)+"\nUse `/rpp` for your progress and `!trial` for requirements."+(" Contact staff about an extension." if due else ""),False)
    return ("\n"+STATUS_WARNING+" Current progress could not be verified. Staff will review your progress and contact you about next steps.",False)

def midpoint_due(pathway,start,deadline,now):
    """One bounded check around the original trial midpoint; extensions do not restart it."""
    if not start or not deadline or pathway not in PATHS:
        return False
    base=trial_deadline(start,pathway)
    if not base or base<=start:
        return False
    midpoint=start+(base-start)/2
    return midpoint<=now<midpoint+dt.timedelta(hours=48) and deadline-now>dt.timedelta(hours=48)


def final_week_due(deadline,now):
    """Catch up within the final week, but defer to the 24-hour reminder."""
    return bool(deadline and dt.timedelta(hours=24)<deadline-now<=dt.timedelta(days=7))


def trial_notice_embed(kind,pathway,deadline,progress="",ready=False,*,logo=None,marker=None):
    """Consistent member-facing card with contextual resources and next actions."""
    titles={"midpoint":"Novus Trial | Midpoint Check",
            "week":"Novus Trial | Final Week",
            "soon":f"{STATUS_WARNING} Novus Trial • Ending Soon",
            "expired":f"{STATUS_WARNING} Novus Trial • Deadline Passed",
            "status":"Novus Trial | Status Update",
            "extended":f"{check()} Novus Trial • Extended",
            "concluded":f"{STATUS_X} Novus Trial • Concluded",
            "approved":f"{check()} Novus Membership • Approved"}
    descriptions={
        "midpoint":"Here’s where you stand halfway through your trial. Need help? Reach out to staff or a mentor.",
        "week":"You are in the final week of your trial. Here is your current progress.",
        "soon":"Your trial deadline is approaching.",
        "expired":"Trial access remains active while staff review your progress.",
        "status":"Are you still interested in completing your trial? Staff will review your response.",
        "extended":"Your existing progress is preserved.",
        "concluded":"Trial Member access removed. Verified status is unchanged.",
        "approved":"Welcome to full membership!",
    }
    color=0xEAC17B if kind in ("week","soon","expired") else BLUE
    embed=discord.Embed(title=titles[kind],description=descriptions[kind],color=color)
    if pathway in PATHS and kind!="approved":
        embed.add_field(name="Pathway",value=PATHS[pathway],inline=True)
    if deadline and kind not in ("concluded","approved"):
        embed.add_field(name="Deadline",value=f"{deadline_tag(deadline)}\n<t:{int(deadline.timestamp())}:R>",inline=True)
    if progress:
        # Guidance is displayed once, separately from the progress summary.
        summary=re.sub(r" Use `/rpp` for your progress and `!trial` for requirements\.| Use `!reqs` to review alternate requirements\.| `!trial` Guide • `/vouch` Member vouches\.| `/rpp` My progress • `!trial` Requirements\.","",progress.strip())
        embed.add_field(name="Progress",value=summary[:1024],inline=False)
    if kind in ("midpoint","week","soon","expired","status","extended"):
        if not progress:
            embed.add_field(name="Next Step",value="Review your current progress in the trial hub. Complete any remaining requirements before the deadline.",inline=False)
        embed.add_field(name="Useful Commands",value=pathway_guidance(pathway,active=True),inline=False)
    elif kind=="concluded":
        embed.add_field(name="Next Step",value="Contact staff with questions. `!reqs` Membership requirements.",inline=False)
    if logo:
        embed.set_thumbnail(url=logo)
    embed.set_footer(text=marker or FOOTER)
    return embed

class ReviewView(discord.ui.View):
    def __init__(self, cog, disabled=False, requested=False):
        super().__init__(timeout=None)
        self.cog = cog
        self.extend.disabled = self.conclude.disabled = disabled
        self.request_status.disabled = disabled or requested

    @discord.ui.button(label="Request Status Update",style=discord.ButtonStyle.primary,custom_id="novus:trial:status:request:v1",row=0)
    async def request_status(self,interaction,button):
        await self.cog.request_status(interaction)

    @discord.ui.button(label="Extend Trial",style=discord.ButtonStyle.secondary,custom_id="novus:trial:lifecycle:extend:v1",row=1)
    async def extend(self, interaction, button):
        await self.cog.open_choice(interaction,"extend")

    @discord.ui.button(label="Conclude Trial",style=discord.ButtonStyle.danger,custom_id="novus:trial:lifecycle:conclude:v1",row=1)
    async def conclude(self, interaction, button):
        await self.cog.open_choice(interaction,"conclude")

class StatusResponseView(discord.ui.View):
    def __init__(self,cog,disabled=False):
        super().__init__(timeout=None)
        self.cog=cog
        for child in self.children:
            child.disabled=disabled
        self.add_item(discord.ui.Button(label="Trial Member Hub",url=TRIAL_HUB_URL,row=1))
        self.add_item(discord.ui.Button(label="Apply for Full Membership",url=LINK,row=1))

    @discord.ui.button(label="Still Interested",style=discord.ButtonStyle.success,custom_id="novus:trial:status:interested:v1",row=0)
    async def interested(self,interaction,button):
        await self.cog.record_status_response(interaction,"Still Interested")

    @discord.ui.button(label="Request Extension",style=discord.ButtonStyle.primary,custom_id="novus:trial:status:extension:v1",row=0)
    async def extension(self,interaction,button):
        await self.cog.record_status_response(interaction,"Request Extension")

    @discord.ui.button(label="Withdraw Application",style=discord.ButtonStyle.secondary,custom_id="novus:trial:status:withdraw:v1",row=0)
    async def withdraw(self,interaction,button):
        await self.cog.record_status_response(interaction,"Withdraw Application")

class ConclusionReasonModal(discord.ui.Modal,title="NOVUS | Conclude Trial"):
    def __init__(self,cog,message_id,actor_id,default):
        super().__init__(timeout=300)
        self.cog,self.message_id,self.actor_id=cog,message_id,actor_id
        self.reason=discord.ui.TextInput(label="Reason (sent to trial member)",
            style=discord.TextStyle.paragraph,required=True,min_length=5,max_length=500,
            default=default,placeholder="Explain why their trial is being concluded.")
        self.add_item(self.reason)

    async def on_submit(self,interaction):
        if interaction.user.id!=self.actor_id:
            return await notice(interaction,False,"Only the initiating staff member may conclude this trial.",ephemeral=True)
        await self.cog.decide(interaction,self.message_id,"conclude",reason=self.reason.value)


class DecisionView(discord.ui.View):
    def __init__(self,cog,message_id,actor_id,mode):
        super().__init__(timeout=120)
        self.cog,self.message_id,self.actor_id=cog,message_id,actor_id
        for label,action,style in (
            [("Extend 3 days",3,discord.ButtonStyle.primary),("Extend 7 days",7,discord.ButtonStyle.primary)]
            if mode=="extend" else [("Confirm conclusion","conclude",discord.ButtonStyle.danger)]
        ):
            button=discord.ui.Button(label=label,style=style)
            async def callback(interaction, selected=action):
                if interaction.user.id!=self.actor_id:
                    await notice(interaction,False,"Only the staff member who opened this confirmation may use it.",ephemeral=True)
                    return
                await self.cog.decide(interaction,self.message_id,selected)
                self.stop()
            button.callback=callback
            self.add_item(button)

class TrialLifecycleCog(commands.Cog):
    def __init__(self,bot):
        self.bot=bot
        self.lock=asyncio.Lock()
        self.last_eligibility={}
        self.reminder_ticket_lock=asyncio.Lock()
        store.init()
        with closing(store.db()) as c,c:
            c.execute('CREATE TABLE IF NOT EXISTS trial_personal_reminders (episode_id INTEGER NOT NULL, reminder_key TEXT NOT NULL, status TEXT NOT NULL, PRIMARY KEY(episode_id,reminder_key))')
        with closing(store.db()) as c,c:
            c.execute("""CREATE TABLE IF NOT EXISTS trial_status_requests (
                staff_message INTEGER PRIMARY KEY, member_id INTEGER NOT NULL,
                episode_id INTEGER NOT NULL, deadline TEXT NOT NULL, requested_by INTEGER NOT NULL,
                requested_at TEXT NOT NULL, dm_message INTEGER UNIQUE, state TEXT NOT NULL,
                response TEXT, responded_at TEXT, dirty INTEGER NOT NULL DEFAULT 1)""")
        self.scan.start()

    def cog_unload(self):
        self.scan.cancel()

    async def dm_view(self,guild,member,*,enhanced=False):
        if enhanced:
            return TrialActionView(self)
        view=discord.ui.View(timeout=None)
        view.add_item(discord.ui.Button(label="Trial Member Hub",url=TRIAL_HUB_URL))
        view.add_item(discord.ui.Button(label="Apply for Full Membership",url=LINK))
        return view

    async def open_reminder_ticket(self,interaction,kind):
        await open_ticket(self,interaction,kind)

    async def enhanced_notice(self,kind,guild,member,tc,pathway,deadline,instruction,ready,count,marker,now):
        from cogs.trial_progress_cog import fresh
        payload=None
        try:
            payload=await tc.wom_payload(member)
            app=self.bot.get_cog("ApplicationCog")
            if payload and fresh(payload,now) and app:
                payload=await app.application_ca_evidence(payload.get("name") or "",payload,include_qualified=True)
        except Exception:
            logger.exception("Trial recommendation data unavailable member=%s",member.id)
        try:
            instruction=progress_summary(pathway,payload,now,count) or instruction
            advice=recommendation(pathway,payload,now,ready=ready,count=count)
        except Exception:
            logger.exception("Trial recommendation rendering failed member=%s",member.id)
            advice="Ask staff to review your options if you need more time."
        card=trial_notice_embed(kind,pathway,deadline,instruction,ready,
            logo=novus_icon_url(guild),marker=marker)
        from trial_cp_notice import add_trial_cp_notice,notice_enabled,PENDING_STATES
        if notice_enabled():
            current=episode(member.id)
            state=await add_trial_cp_notice(card,self.bot,guild,member,current["episode_id"] if current else None)
            if state in PENDING_STATES:
                advice="Complete the remaining verified Clan Points requirement before graduation; contact staff if you need more time."
        card.add_field(name="Recommendation",value=advice,inline=False)
        card.add_field(name="Need more time or a different pathway?",value="Use the button below to request an extension or discuss switching pathways with staff.",inline=False)
        return card

    async def upgrade_week_dm(self,member,card,deadline):
        """Edit a previously delivered final-week reminder only; never resend it."""
        try:
            channel=await member.create_dm()
            async for message in channel.history(limit=50,after=deadline-dt.timedelta(days=7,minutes=1)):
                if message.author.id!=self.bot.user.id or not message.embeds:
                    continue
                if message.embeds[0].footer.text!=card.footer.text:
                    continue
                await message.edit(embed=card,view=TrialActionView(self),allowed_mentions=discord.AllowedMentions.none())
                return "updated"
            return "not_found"
        except discord.Forbidden:
            return "blocked"
        except discord.HTTPException:
            logger.exception("Trial final-week DM refresh failed member=%s",member.id)
            return None

    async def dm(self,member,text,*,application=False,since=None,embed=None):
        enhanced=bool(action_marker(embed) and any(field.name=="Recommendation" for field in embed.fields))
        try:
            channel=await member.create_dm()
            # Recover a sent DM if the process restarted before recording it.
            # The deadline/decision timestamp prevents suppressing a future trial.
            try:
                async for message in channel.history(limit=50,after=since):
                    if message.author.id==self.bot.user.id and (message.content==text or (embed and message.embeds and message.embeds[0].footer.text==embed.footer.text and message.embeds[0].title==embed.title)):
                        if enhanced:
                            await message.edit(content=None,embed=embed,view=TrialActionView(self),allowed_mentions=discord.AllowedMentions.none())
                        else:
                            if embed and not message.embeds:
                                await message.edit(content=None,embed=embed,view=await self.dm_view(member.guild,member) if application else None,allowed_mentions=discord.AllowedMentions.none())
                            if application and not any(getattr(button,"url",None)==LINK for action_row in message.components for button in action_row.children):
                                await message.edit(view=await self.dm_view(member.guild,member),allowed_mentions=discord.AllowedMentions.none())
                        return "sent"
            except discord.HTTPException:
                pass
            view=await self.dm_view(member.guild,member,enhanced=enhanced) if application else None
            if embed:
                await channel.send(embed=embed,view=view,allowed_mentions=discord.AllowedMentions.none())
            else:
                await channel.send(text,view=view,allowed_mentions=discord.AllowedMentions.none())
            return "sent"
        except discord.Forbidden:
            logger.info("Trial lifecycle DM blocked member=%s",member.id)
            return "blocked"
        except discord.HTTPException:
            logger.exception("Trial lifecycle DM failed member=%s",member.id)
            return None

    async def open_choice(self,interaction,mode):
        row=store.by_message(interaction.message.id) if interaction.message else None
        if interaction.guild_id!=GUILD_ID or interaction.channel_id!=MOD_CHAT_ID or not staff(interaction.user) or not row or row["decision"]:
            await notice(interaction,False,"This trial review is unavailable or has already been resolved.",ephemeral=True)
            return
        if mode=="conclude":
            default=conclusion_reason(row,self.status_request_row(interaction.message.id))
            if default.startswith("Staff concluded"):
                default=None
            return await interaction.response.send_modal(ConclusionReasonModal(self,interaction.message.id,interaction.user.id,default))
        await interaction.response.send_message("Choose how long to extend this trial. Existing progress is preserved.",view=DecisionView(self,interaction.message.id,interaction.user.id,mode),ephemeral=True)

    async def decide(self,interaction,message_id,action,*,reason=None):
        if interaction.guild_id!=GUILD_ID or interaction.channel_id!=MOD_CHAT_ID or not staff(interaction.user):
            await notice(interaction,False,"Only Novus staff may manage trial decisions.",ephemeral=True)
            return
        if action=="conclude":
            reason=reason.strip() if isinstance(reason,str) else ""
            if not 5<=len(reason)<=500:
                return await notice(interaction,False,"Enter a member-facing conclusion reason (5–500 characters).",ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        async with self.lock:
            row=store.by_message(message_id)
            if not row or row["decision"] or row["member_id"]==interaction.user.id:
                await notice(interaction,True,"This trial review is no longer active.",ephemeral=True)
                return
            guild=interaction.guild
            tc=self.bot.get_cog("TrialKCEligibilityCog")
            verify=self.bot.get_cog("VerifyCog")
            analytics=self.bot.get_cog("TrialAnalyticsCog")
            try:
                member=await guild.fetch_member(row["member_id"])
                current=episode(member.id)
                if not tc or not verify or not analytics or not current or current["episode_id"]!=row["episode_id"] or not is_trial(member):
                    raise ValueError("The member's active trial no longer matches this review.")
                # Both decisions share the role-transition and analytics locks.
                # A stale review must not extend or conclude a graduated trial.
                async with verify.lock(member):
                    async with analytics.lock(member.id):
                        member=await guild.fetch_member(member.id)
                        current=episode(member.id)
                        if (member.bot or not current or current["episode_id"]!=row["episode_id"]
                                or not is_trial(member) or any(r.id==ROLE_IDS["member"] for r in member.roles)):
                            raise ValueError("Member roles changed; no trial decision was recorded.")
                        pathway,start,deadline=await tc.trial_timing(guild,member)
                        if not deadline or store.stamp(deadline)!=row["deadline"] or pathway!=row["pathway"] or deadline>utcnow():
                            raise ValueError("The trial deadline changed. Use the current review.")
                        # The interaction snapshot can predate a staff demotion.
                        # Recheck after timing I/O, immediately before mutation.
                        actor=await guild.fetch_member(interaction.user.id)
                        if actor.id!=interaction.user.id or actor.bot or not staff(actor) or actor.id==member.id:
                            raise ValueError("Staff authorization changed. No trial decision was recorded.")
                        if action in (3,7):
                            new=store.extend(row,trial_deadline(start,pathway),utcnow(),action,actor.id)
                            response=f"{check()} Trial extended to {deadline_tag(new)}."
                        elif action=="conclude":
                            trial_role=guild.get_role(ROLE_IDS["trial member"])
                            if trial_role is None:
                                raise ValueError("Trial Member role unavailable.")
                            await member.remove_roles(trial_role,reason=f"Trial concluded by {actor.id}")
                            member=await guild.fetch_member(member.id)
                            if is_trial(member):
                                raise RuntimeError("Trial role removal not confirmed")
                            from cogs.trial_analytics_cog import close_episode
                            close_episode(current,"concluded",f"staff:{actor.id}")
                            store.patch(row,decision="concluded",actor=actor.id,decided_at=store.stamp(utcnow()),conclusion_reason=reason)
                            store.mark_dirty()
                            response=f"{check()} Trial concluded. Verified and other roles preserved."
                        else:
                            raise ValueError("Unknown trial action.")
                await notice(interaction,True,response,ephemeral=True)
            except ValueError as exc:
                await notice(interaction,True,str(exc),ephemeral=True)
                return
            except Exception:
                logger.exception("Trial decision failed episode=%s",row["episode_id"])
                await notice(interaction,True,"The decision could not be fully confirmed. Check current roles before retrying.",ephemeral=True)
                return
            try:
                await self.finish_decision(guild,store.by_message(message_id),member)
            except Exception:
                logger.exception("Trial decision recorded; delivery will be retried")
            finally:
                try:
                    await self.refresh_report()
                except Exception:
                    logger.exception("Trial decision report refresh pending retry")

    async def refresh_report(self):
        version=store.pending_refresh()
        progress=self.bot.get_cog("TrialProgressCog")
        if version is not None and progress and await progress.publish(force=True):
            store.clear_refresh(version)

    def review_embed(self,guild,member,row,progress_line):
        deadline=store.parse(row["deadline"])
        embed=discord.Embed(title=f"{STATUS_WARNING} Trial Expiring",description=member.mention,
                            color=discord.Color.gold(),timestamp=utcnow())
        embed.add_field(name="Pathway",value=PATHS[row["pathway"]],inline=True)
        embed.add_field(name="Deadline",value=deadline_tag(deadline),inline=True)
        lines=progress_line.splitlines()[1:]
        summary="\n".join(l for l in lines if not l.startswith("-#") and REVIEW_LINK not in l)
        embed.add_field(name="Progress",value=(summary or "Progress awaiting verification")[:1024],inline=False)
        embed.add_field(name="Status",value="Awaiting staff review. Full membership must be approved in the application ticket.",inline=False)
        if row["expired_dm"]=="blocked":
            embed.add_field(name="DM",value=f"{STATUS_X} Member has DMs disabled",inline=False)
        embed.set_footer(text=FOOTER)
        embed.set_thumbnail(url=novus_icon_url(guild))
        return embed

    async def add_deadline_cp_review(self,embed,guild,member,row):
        from trial_cp_notice import add_trial_cp_notice,notice_enabled,deadline_review_status
        if not notice_enabled() or row["decision"]:
            return
        deadline=store.parse(row["deadline"])
        if deadline>utcnow():
            return
        state=await add_trial_cp_notice(embed,self.bot,guild,member,row["episode_id"],
            include_lifetime=False,review_deadline=int(deadline.timestamp()))
        if state is not None:
            for i,field in enumerate(embed.fields):
                if field.name=="Status":
                    embed.set_field_at(i,name="Status",value=deadline_review_status(state,row["eligible"]==1),inline=False)
                    break

    async def refresh_deadline_cp_review(self,guild,member,row):
        """Update the existing private review, only if verified visible content changed."""
        from trial_cp_notice import notice_enabled,notice_content_key
        if not notice_enabled() or not row["staff_message"] or row["decision"]:
            return
        channel=guild.get_channel(MOD_CHAT_ID)
        if not isinstance(channel,discord.TextChannel) or channel.permissions_for(guild.default_role).view_channel:
            return
        msg=await channel.fetch_message(row["staff_message"])
        if msg.author.id!=self.bot.user.id or not msg.embeds:
            return
        old=msg.embeds[0]
        if (old.footer.text!=FOOTER or old.description!=member.mention
                or old.title not in (f"{STATUS_WARNING} Trial Expired",f"{STATUS_WARNING} Trial Expiring")
                or not any(f.name=="Deadline" and f.value==deadline_tag(store.parse(row["deadline"])) for f in old.fields)):
            return
        embed=old.copy()
        await self.add_deadline_cp_review(embed,guild,member,row)
        if notice_content_key(old)!=notice_content_key(embed):
            await msg.edit(embed=embed,allowed_mentions=discord.AllowedMentions.none())

    async def post_review(self,guild,member,row,line):
        channel=guild.get_channel(MOD_CHAT_ID)
        if not isinstance(channel,discord.TextChannel):
            return
        embed=self.review_embed(guild,member,row,line)
        from trial_cp_notice import notice_enabled
        if notice_enabled() and not channel.permissions_for(guild.default_role).view_channel:
            await self.add_deadline_cp_review(embed,guild,member,row)
        # Recover an already delivered review after a crash between send and
        # SQLite commit. Deadline and member together identify this review.
        async for msg in channel.history(limit=100):
            if msg.author.id!=self.bot.user.id or not msg.embeds:
                continue
            old=msg.embeds[0]
            if old.title in (embed.title,f"{STATUS_WARNING} Trial Expired") and old.description==embed.description and old.footer.text==FOOTER and any(f.name=="Deadline" and f.value==deadline_tag(store.parse(row["deadline"])) for f in old.fields):
                store.patch(row,staff_message=msg.id)
                return
        roles=[guild.get_role(r) for r in STAFF_MENTIONS]
        roles=[r for r in roles if r]
        msg=await channel.send(" ".join(r.mention for r in roles),embed=embed,
                               view=ReviewView(self),
                               allowed_mentions=discord.AllowedMentions(roles=roles,users=False,everyone=False))
        store.patch(row,staff_message=msg.id)
        logger.info("Trial expiration review delivered episode=%s member=%s message=%s",row["episode_id"],member.id,msg.id)

    async def refresh_staff_review_layout(self,guild,member,row):
        """Update existing open review in place; no additional staff ping."""
        if not row["staff_message"] or row["decision"]:
            return
        channel=guild.get_channel(MOD_CHAT_ID)
        if not isinstance(channel,discord.TextChannel) or channel.permissions_for(guild.default_role).view_channel:
            return
        with closing(store.db()) as c,c:
            c.execute("CREATE TABLE IF NOT EXISTS trial_staff_layout_revisions_v3 (message_id INTEGER PRIMARY KEY)")
            if c.execute("SELECT 1 FROM trial_staff_layout_revisions_v3 WHERE message_id=?",(row["staff_message"],)).fetchone():
                return
        message=await channel.fetch_message(row["staff_message"])
        if message.author.id!=self.bot.user.id or not message.embeds:
            return
        embed=message.embeds[0].copy()
        if (embed.footer.text!=FOOTER or embed.description!=member.mention
                or embed.title not in (f"{STATUS_WARNING} Trial Expired",f"{STATUS_WARNING} Trial Expiring")):
            return
        embed.title=f"{STATUS_WARNING} Trial Expiring"
        for i in reversed(range(len(embed.fields))):
            if embed.fields[i].name=="Application":
                embed.remove_field(i)
        req=self.status_request_row(message.id)
        await message.edit(embed=embed,view=ReviewView(self,requested=bool(req and req["state"] in ("sent","blocked"))),allowed_mentions=discord.AllowedMentions.none())
        confirmed=await channel.fetch_message(message.id)
        if (not confirmed.embeds or confirmed.embeds[0].title!=embed.title
                or any(getattr(button,"url",None) for action_row in confirmed.components for button in action_row.children)):
            raise RuntimeError("Trial review layout readback mismatch")
        with closing(store.db()) as c,c:
            c.execute("INSERT OR IGNORE INTO trial_staff_layout_revisions_v3 VALUES (?)",(message.id,))
        logger.info("Trial staff review layout updated message=%s",message.id)

    def status_request_row(self,message_id):
        with closing(store.db()) as c:
            return c.execute("SELECT * FROM trial_status_requests WHERE staff_message=?",(message_id,)).fetchone()

    async def sync_status_request(self,guild,row):
        """Update only the existing staff alert; never ping again."""
        req=self.status_request_row(row["staff_message"]) if row["staff_message"] else None
        if not req or row["decision"] or not req["dirty"]:
            return
        channel=guild.get_channel(MOD_CHAT_ID)
        if not isinstance(channel,discord.TextChannel) or channel.permissions_for(guild.default_role).view_channel:
            return
        msg=await channel.fetch_message(row["staff_message"])
        if msg.author.id!=self.bot.user.id or not msg.embeds or msg.embeds[0].footer.text!=FOOTER:
            return
        embed=msg.embeds[0].copy()
        for i in reversed(range(len(embed.fields))):
            if embed.fields[i].name=="Member Response":
                embed.remove_field(i)
        if req["response"]:
            mark=check() if req["response"]=="Still Interested" else STATUS_WARNING if req["response"]=="Request Extension" else STATUS_X
            value=f"{mark} **{req['response']}** • <t:{int(store.parse(req['responded_at']).timestamp())}:R>\nAwaiting staff decision."
        elif req["state"]=="sent":
            value=f"{STATUS_WARNING} Awaiting response • requested <t:{int(store.parse(req['requested_at']).timestamp())}:R>"
        elif req["state"]=="blocked":
            value=f"{STATUS_X} DM unavailable. Staff may contact the member manually."
        else:
            value=f"{STATUS_WARNING} Delivery not confirmed. Retry if needed."
        embed.add_field(name="Member Response",value=value,inline=False)
        await msg.edit(embed=embed,view=ReviewView(self,requested=req["state"] in ("sent","blocked")),allowed_mentions=discord.AllowedMentions.none())
        confirmed=await channel.fetch_message(msg.id)
        if not confirmed.embeds or not any(f.name=="Member Response" and f.value==value for f in confirmed.embeds[0].fields):
            raise RuntimeError("Trial status readback mismatch")
        with closing(store.db()) as c,c:
            c.execute("UPDATE trial_status_requests SET dirty=0 WHERE staff_message=?",(msg.id,))

    async def request_status(self,interaction):
        if interaction.guild_id!=GUILD_ID or interaction.channel_id!=MOD_CHAT_ID or not staff(interaction.user) or not interaction.message:
            await notice(interaction,False,"Only Novus staff can request trial status.",ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        async with self.lock:
            row=store.by_message(interaction.message.id)
            if not row or row["decision"]:
                await interaction.followup.send("This trial review is no longer active.",ephemeral=True)
                return
            guild=interaction.guild
            tc=self.bot.get_cog("TrialKCEligibilityCog")
            progress=self.bot.get_cog("TrialProgressCog")
            try:
                member=await guild.fetch_member(row["member_id"])
                ep=episode(member.id)
                if not tc or not progress or not ep or ep["episode_id"]!=row["episode_id"] or not is_trial(member):
                    raise ValueError("The member's active trial no longer matches this review.")
                pathway,start,deadline=await tc.trial_timing(guild,member)
                if not deadline or pathway!=row["pathway"] or store.stamp(deadline)!=row["deadline"]:
                    raise ValueError("The member's trial deadline or pathway changed.")
                req=self.status_request_row(row["staff_message"])
                if req and req["state"] in ("sent","blocked"):
                    await interaction.followup.send("A status request has already been recorded for this trial review.",ephemeral=True)
                    return
                now=utcnow()
                if not req:
                    with closing(store.db()) as c,c:
                        c.execute("""INSERT INTO trial_status_requests
                            (staff_message,member_id,episode_id,deadline,requested_by,requested_at,state)
                            VALUES (?,?,?,?,?,?,'pending')""",
                            (row["staff_message"],member.id,row["episode_id"],row["deadline"],interaction.user.id,store.stamp(now)))
                    req=self.status_request_row(row["staff_message"])
                marker=f"{FOOTER} • Status request {row['staff_message']}"
                dm=await member.create_dm()
                existing=None
                # Recover a successful send interrupted before the database write.
                async for candidate in dm.history(limit=100,after=store.parse(req["requested_at"])-dt.timedelta(seconds=1)):
                    if candidate.author.id==self.bot.user.id and candidate.embeds and candidate.embeds[0].footer.text==marker:
                        existing=candidate
                        break
                if existing is None:
                    try:
                        _,line,_,_=await progress.entry(tc,guild,member,now)
                    except Exception:
                        logger.exception("Trial status request progress unavailable")
                        line=""
                    count=vouch_count(guild.id,member.id,start,deadline,now) if pathway=="raidtrial" else None
                    instruction,_=personalized_instruction(pathway,line,REVIEW_LINK in line,deadline<=now,count)
                    embed=trial_notice_embed("status",pathway,deadline,instruction,
                        logo=novus_icon_url(guild),marker=marker)
                    existing=await dm.send(embed=embed,view=StatusResponseView(self),allowed_mentions=discord.AllowedMentions.none())
                with closing(store.db()) as c,c:
                    c.execute("UPDATE trial_status_requests SET dm_message=?,state='sent',dirty=1 WHERE staff_message=?",(existing.id,row["staff_message"]))
                await self.sync_status_request(guild,row)
                await interaction.followup.send(f"{check()} Status request sent to {member.display_name}.",ephemeral=True)
            except discord.Forbidden:
                req=self.status_request_row(row["staff_message"])
                if req and req["state"]=="pending":
                    with closing(store.db()) as c,c:
                        c.execute("UPDATE trial_status_requests SET state='blocked',dirty=1 WHERE staff_message=?",(row["staff_message"],))
                await interaction.followup.send("Discord denied access or DM delivery. Check the original staff alert.",ephemeral=True)
            except ValueError as exc:
                await interaction.followup.send(str(exc),ephemeral=True)
            except Exception:
                logger.exception("Trial status request failed review=%s",row["staff_message"])
                await interaction.followup.send("Delivery or staff alert update could not be fully confirmed. Retry only if the status request is still available.",ephemeral=True)

    async def record_status_response(self,interaction,response):
        if interaction.guild_id is not None or not interaction.message:
            await interaction.response.send_message("Use the buttons in your private trial status message.")
            return
        await interaction.response.defer()
        async with self.lock:
            with closing(store.db()) as c:
                req=c.execute("SELECT * FROM trial_status_requests WHERE dm_message=? AND member_id=?",(interaction.message.id,interaction.user.id)).fetchone()
            if not req or req["state"]!="sent":
                await interaction.followup.send("This status request is unavailable.")
                return
            row=store.by_message(req["staff_message"])
            guild=self.bot.get_guild(GUILD_ID)
            tc=self.bot.get_cog("TrialKCEligibilityCog")
            try:
                if not guild or not tc or not row or row["decision"]:
                    raise ValueError("This trial review has already been resolved.")
                member=await guild.fetch_member(interaction.user.id)
                ep=episode(member.id)
                pathway,start,deadline=await tc.trial_timing(guild,member)
                if not is_trial(member) or not ep or ep["episode_id"]!=req["episode_id"] or not deadline or store.stamp(deadline)!=req["deadline"] or pathway!=row["pathway"]:
                    raise ValueError("This request no longer matches your active trial.")
                with closing(store.db()) as c,c:
                    changed=c.execute("UPDATE trial_status_requests SET response=?,responded_at=?,dirty=1 WHERE staff_message=? AND response IS NULL",
                        (response,store.stamp(utcnow()),req["staff_message"])).rowcount
                if not changed:
                    await interaction.followup.send("Your response has already been recorded.")
                    return
                await interaction.followup.send("Your response was recorded. Staff will review it; no roles or deadlines have changed.")
                try:
                    await interaction.message.edit(view=StatusResponseView(self,disabled=True))
                    await self.sync_status_request(guild,row)
                except discord.HTTPException:
                    logger.exception("Trial status response stored; visual update will retry")
            except ValueError as exc:
                await interaction.followup.send(str(exc))
            except discord.HTTPException:
                logger.exception("Trial status response validation failed")
                await interaction.followup.send("Your current trial could not be verified. Please contact staff.")

    async def followup(self,guild,row):
        channel=guild.get_channel(MOD_CHAT_ID)
        if not isinstance(channel,discord.TextChannel):
            return
        message=await channel.fetch_message(row["staff_message"])
        roles=[r for r in (guild.get_role(i) for i in STAFF_MENTIONS) if r]
        content=f"{STATUS_WARNING} Trial review still pending for <@{row['member_id']}>. "+" ".join(r.mention for r in roles)
        async for candidate in channel.history(limit=100,after=message):
            if candidate.author.id==self.bot.user.id and candidate.reference and candidate.reference.message_id==message.id and candidate.content==content:
                store.patch(row,followup=candidate.id)
                return
        sent=await message.reply(content,mention_author=False,allowed_mentions=discord.AllowedMentions(roles=roles,users=False,everyone=False,replied_user=False))
        store.patch(row,followup=sent.id)

    async def finalize_concluded_card(self,guild,row,msg,embed):
        """Edit only the original staff review; send one quiet, recoverable reply."""
        channel=msg.channel
        if (guild.id!=GUILD_ID or channel.id!=MOD_CHAT_ID
                or channel.permissions_for(guild.default_role).view_channel
                or msg.author.id!=self.bot.user.id or msg.id!=row["staff_message"]
                or row["decision"]!="concluded" or not msg.embeds
                or msg.embeds[0].footer.text!=FOOTER
                or msg.embeds[0].description!=f"<@{row['member_id']}>"):
            raise ValueError("Concluded review identity or privacy not verified")
        req=self.status_request_row(msg.id)
        reason=conclusion_reason(row,req)
        for i in reversed(range(len(embed.fields))):
            if embed.fields[i].name=="Reason":
                embed.remove_field(i)
        embed.add_field(name="Reason",value=reason,inline=False)
        value=conclusion_response(req)
        for i in reversed(range(len(embed.fields))):
            if embed.fields[i].name=="Member Response":
                embed.remove_field(i)
        if value:
            embed.add_field(name="Member Response",value=value,inline=False)
        if embed.to_dict()!=msg.embeds[0].to_dict() or msg.components:
            await msg.edit(embed=embed,view=None,allowed_mentions=discord.AllowedMentions.none())
        verified=await channel.fetch_message(msg.id)
        if (verified.author.id!=self.bot.user.id or not verified.embeds
                or verified.embeds[0].title!=embed.title or verified.components
                or [f.value for f in verified.embeds[0].fields if f.name=="Reason"]!=[reason]
                or [f.value for f in verified.embeds[0].fields if f.name=="Member Response"]!=([value] if value else [])):
            raise RuntimeError("Concluded card readback failed")
        if store.conclusion_notice(msg.id) is None:
            content=conclusion_summary(row,req)
            existing=None
            async for candidate in channel.history(limit=None,after=msg):
                if (candidate.author.id==self.bot.user.id and candidate.reference
                        and candidate.reference.message_id==msg.id and candidate.content==content):
                    existing=candidate
                    break
            if existing is None:
                existing=await msg.reply(content,mention_author=False,allowed_mentions=discord.AllowedMentions.none())
            confirmed=await channel.fetch_message(existing.id)
            if (confirmed.author.id!=self.bot.user.id or confirmed.content!=content
                    or not confirmed.reference or confirmed.reference.message_id!=msg.id):
                raise RuntimeError("Conclusion notice readback failed")
            store.record_conclusion_notice(msg.id,existing.id)
        logger.info("Trial conclusion card and staff notice verified message=%s",msg.id)

    async def repair_requested_conclusion(self,guild):
        # Exact Dec 10 KC review requested by Jeremy. No historical bulk repost.
        start=dt.datetime(2026,12,10,22,18,tzinfo=dt.timezone.utc)
        row=store.concluded_review(320989091690840064,534469721802670093,start,start+dt.timedelta(minutes=1))
        if not row or store.conclusion_notice(row["staff_message"]) is not None:
            return
        channel=guild.get_channel(MOD_CHAT_ID)
        if not isinstance(channel,discord.TextChannel):
            return
        msg=await channel.fetch_message(row["staff_message"])
        if not msg.embeds or msg.embeds[0].title!=f"{STATUS_X} Trial Concluded":
            raise ValueError("Requested review is not the concluded card")
        await self.finalize_concluded_card(guild,row,msg,msg.embeds[0].copy())
        store.mark_dirty()

    async def finish_decision(self,guild,row,member=None):
        decision=row["decision"]
        if not decision:
            return
        if decision=="superseded":
            store.patch(row,decision_dm="not_required")
        if member is None and decision!="superseded":
            try:
                member=await guild.fetch_member(row["member_id"])
            except discord.NotFound:
                store.patch(row,decision_dm="not_available")
        if not row["decision_dm"] and member is not None:
            if decision=="extended":
                text=f"**Novus Trial Extended**\nYour trial now ends {deadline_tag(store.parse(row['new_deadline']))}. Your existing progress is preserved."
            elif decision=="concluded":
                text="**Novus Trial Concluded**\nStaff have concluded your trial. Trial Member access has been removed; your Verified status is unchanged. Contact staff if you have questions."
            elif decision=="approved":
                text="**Novus Membership Approved**\nYour trial is complete. Welcome to full membership!"
            elif decision=="ended":
                text=None
            else:
                text=None
            card=None
            if text and decision in ("extended","concluded","approved"):
                deadline=store.parse(row["new_deadline"]) if row["new_deadline"] else None
                card=trial_notice_embed(decision,row["pathway"],deadline,
                    logo=novus_icon_url(guild),
                    marker=f"{FOOTER} • {decision} {row['episode_id']} {row['decided_at']}")
            if decision=="concluded" and card is not None:
                req=self.status_request_row(row["staff_message"]) if row["staff_message"] else None
                card.insert_field_at(1 if row["pathway"] in PATHS else 0,name="Reason",value=conclusion_reason(row,req),inline=False)
            status=await self.dm(member,text,application=decision=="extended",embed=card,since=store.parse(row["decided_at"])-dt.timedelta(seconds=1)) if text else "not_required"
            if status:
                store.patch(row,decision_dm=status)
        if row["staff_final"]:
            return
        if not row["staff_message"]:
            store.patch(row,staff_final=1)
            return
        channel=guild.get_channel(MOD_CHAT_ID)
        if not isinstance(channel,discord.TextChannel):
            return
        try:
            msg=await channel.fetch_message(row["staff_message"])
        except discord.NotFound:
            store.patch(row,staff_final=1)
            return
        if msg.author.id!=self.bot.user.id or not msg.embeds or msg.embeds[0].footer.text!=FOOTER:
            return
        import copy
        embed=discord.Embed.from_dict(copy.deepcopy(msg.embeds[0].to_dict()))
        names={"extended":"Trial Extended","concluded":"Trial Concluded","approved":"Membership Approved","ended":"Trial Closed","superseded":"Trial Review Superseded"}
        embed.title=f"{check() if decision in ('extended','approved') else STATUS_X} {names[decision]}"
        embed.color=BLUE
        embed.timestamp=store.parse(row["decided_at"])
        status=names[decision]
        if row["actor"]:
            status+=f" by <@{row['actor']}>"
        if row["new_deadline"]:
            status+=f"\nNew deadline: {deadline_tag(store.parse(row['new_deadline']))}"
        if decision=="concluded":
            status+="\nTrial role removed; Verified retained if present."
        for i,field in enumerate(embed.fields):
            if field.name=="Status":
                embed.set_field_at(i,name="Status",value=status,inline=False)
                break
        if decision=="concluded":
            await self.finalize_concluded_card(guild,row,msg,embed)
        else:
            await msg.edit(embed=embed,view=ReviewView(self,disabled=True),allowed_mentions=discord.AllowedMentions.none())
        store.patch(row,staff_final=1)

    async def scan_member(self,guild,tc,progress,member,now):
        current=episode(member.id)
        if not current:
            return
        pathway,start,deadline=await tc.trial_timing(guild,member)
        if pathway not in PATHS or not deadline:
            return
        eid=current["episode_id"]
        row=store.ensure_event(eid,member.id,pathway,deadline)
        if row["decision"]:
            return
        left=deadline-now
        due=left<=dt.timedelta(0)
        soon=left<=dt.timedelta(hours=24)
        # Check progress with the twice-daily deadline scan. Each notice
        # uses current evidence, with a persistent per-deadline delivery key.
        midpoint_pending=False
        if midpoint_due(pathway,start,deadline,now):
            with closing(store.db()) as c:
                midpoint_pending=not c.execute(
                    "SELECT 1 FROM trial_personal_reminders WHERE episode_id=? AND reminder_key=?",
                    (eid,"midpoint-v1")).fetchone()
        week_key=f"final-week-v1:{store.stamp(deadline)}"
        week_pending=False
        week_upgrade=False
        upgrade_key=f"final-week-actions-v1:{store.stamp(deadline)}"
        if final_week_due(deadline,now):
            with closing(store.db()) as c:
                week_record=c.execute("SELECT status FROM trial_personal_reminders WHERE episode_id=? AND reminder_key=?",(eid,week_key)).fetchone()
                midpoint_record=c.execute("SELECT status FROM trial_personal_reminders WHERE episode_id=? AND reminder_key='midpoint-v1'",(eid,)).fetchone()
                upgraded=c.execute("SELECT status FROM trial_personal_reminders WHERE episode_id=? AND reminder_key=?",(eid,upgrade_key)).fetchone()
            week_upgrade=bool(week_record and week_record[0]=="sent" and not upgraded)
            # A 14-day Raid Trial's original midpoint is its seven-day
            # checkpoint. Do not deliver two reminders for that same event.
            overlap=pathway=="raidtrial" and start and trial_deadline(start,pathway)==deadline
            covered=overlap and midpoint_record and midpoint_record[0] in ("sent","blocked")
            week_pending=not week_record and not covered
            if overlap:
                midpoint_pending=False
        previous=self.last_eligibility.get(eid)
        need_progress=week_pending or week_upgrade or midpoint_pending or pathway=="raidtrial" or previous is None or now-previous>=dt.timedelta(hours=12) or (soon and not due and not row["reminder"]) or (due and (not row["expired_dm"] or not row["staff_message"]))
        line=None
        if need_progress:
            try:
                from trial_cp_notice import notice_enabled
                # Deadline review requires pathway evidence independently of CP.
                options={"include_cp":False} if due and notice_enabled() else {}
                _,line,_,_=await progress.entry(tc,guild,member,now,**options)
                eligible=REVIEW_LINK in line
                if row["eligible"]!=int(eligible):
                    store.patch(row,eligible=int(eligible))
                    if eligible or row["eligible"] is not None:
                        store.mark_dirty()
                self.last_eligibility[eid]=now
            except Exception:
                logger.exception("Trial eligibility refresh failed member=%s",member.id)
        row=store.event(eid,deadline)
        ready=bool(row["eligible"])
        count=vouch_count(guild.id,member.id,start,deadline,now) if pathway=="raidtrial" else None
        instruction,ready=personalized_instruction(pathway,line,ready,due,count)
        if week_pending or week_upgrade:
            live=await guild.fetch_member(member.id)
            active=episode(member.id)
            live_path,live_start,live_deadline=await tc.trial_timing(guild,live)
            if (is_trial(live) and active and active["episode_id"]==eid
                    and live_path==pathway and live_start==start and live_deadline==deadline
                    and final_week_due(deadline,utcnow())):
                card=await self.enhanced_notice("week",guild,live,tc,pathway,deadline,instruction,
                    bool(line and REVIEW_LINK in line),count,
                    f"{FOOTER} • final week {eid} {int(deadline.timestamp())}",now)
                if week_upgrade:
                    status=await self.upgrade_week_dm(live,card,deadline)
                    if status:
                        with closing(store.db()) as c,c:
                            c.execute("INSERT OR IGNORE INTO trial_personal_reminders VALUES (?,?,?)",(eid,upgrade_key,status))
                        logger.info("Trial final-week DM refresh member=%s episode=%s status=%s",member.id,eid,status)
                else:
                    status=await self.dm(live,f"Novus Trial Final Week {eid} {store.stamp(deadline)}",
                        application=True,embed=card,since=deadline-dt.timedelta(days=7,minutes=1))
                    if status:
                        with closing(store.db()) as c,c:
                            c.execute("INSERT OR IGNORE INTO trial_personal_reminders VALUES (?,?,?)",(eid,week_key,status))
                            c.execute("INSERT OR IGNORE INTO trial_personal_reminders VALUES (?,?,?)",(eid,upgrade_key,status))
                            if overlap:
                                c.execute("INSERT OR IGNORE INTO trial_personal_reminders VALUES (?,?,?)",(eid,"midpoint-v1",status))
                        logger.info("Trial final-week check member=%s episode=%s status=%s",member.id,eid,status)
        if final_week_due(deadline,now):
            # Report the persisted delivery outcome, including catch-up and deduplicated notices.
            with closing(store.db()) as c:
                delivery=c.execute("SELECT status FROM trial_personal_reminders WHERE episode_id=? AND reminder_key=?",(eid,week_key)).fetchone()
            logger.info("Trial final-week delivery member=%s episode=%s status=%s",member.id,eid,delivery[0] if delivery else ("midpoint_covered" if covered else "pending"))
        if midpoint_pending and (line is not None or count is not None):
            status="not_needed" if ready else None
            if not ready:
                # Recheck membership, episode and pathway immediately before sending.
                live=await guild.fetch_member(member.id)
                active=episode(member.id)
                live_path,live_start,live_deadline=await tc.trial_timing(guild,live)
                if (is_trial(live) and active and active["episode_id"]==eid
                        and live_path==pathway and live_start==start and live_deadline==deadline
                        and midpoint_due(pathway,start,deadline,utcnow())):
                    card=trial_notice_embed("midpoint",pathway,deadline,instruction,
                        logo=novus_icon_url(guild),
                        marker=f"{FOOTER} • midpoint {eid}")
                    from trial_cp_notice import add_trial_cp_notice
                    await add_trial_cp_notice(card,self.bot,guild,live,eid)
                    status=await self.dm(live,f"Novus Trial Midpoint {eid}",application=True,embed=card,
                        since=start)
            if status:
                with closing(store.db()) as c,c:
                    c.execute("INSERT OR IGNORE INTO trial_personal_reminders VALUES (?,?,?)",
                        (eid,"midpoint-v1",status))
                logger.info("Trial midpoint check episode=%s status=%s",eid,status)
        # One Council-requested catch-up for Ivyssa, scoped to her active
        # episode today. Skip if a personalized deadline DM will be sent
        # by the normal flow on this scan.
        if (pathway=="raidtrial" and count is not None and count<REQUIRED_VOUCHES
                and now.astimezone(dt.timezone(dt.timedelta(hours=-5))).date()==dt.date(2026,12,1)
                and any(str(name).casefold()=="ivyssa" for name in (member.name,member.display_name))
                and len([m for m in guild.members if is_trial(m) and any(str(n).casefold()=="ivyssa" for n in (m.name,m.display_name))])==1):
            key="ivyssa-vouch-reminder-20261201"
            with closing(store.db()) as c:
                sent=c.execute("SELECT status FROM trial_personal_reminders WHERE episode_id=? AND reminder_key=?",(eid,key)).fetchone()
            normal_due=(soon and not due and not row["reminder"]) or (due and not row["expired_dm"])
            if not sent and not normal_due:
                text=f"**{STATUS_WARNING} Raid Trial Reminder**\nYour Raid Trial {'ended' if due else 'ends'} {deadline_tag(deadline)}."+instruction
                card=trial_notice_embed("expired" if due else "soon",pathway,deadline,instruction,ready,
                    logo=novus_icon_url(guild),marker=f"{FOOTER} • catchup {eid} {int(deadline.timestamp())}")
                status=await self.dm(member,text,application=True,embed=card,since=dt.datetime(2026,12,1,tzinfo=dt.timezone.utc))
                if status:
                    with closing(store.db()) as c,c:
                        c.execute("INSERT OR IGNORE INTO trial_personal_reminders VALUES (?,?,?)",(eid,key,status))
                    logger.info("Ivyssa personalized vouch reminder episode=%s count=%s status=%s",eid,count,status)
        # Persist the catch-up marker when the ordinary personalized DM is
        # delivered, so it cannot generate a second message next scan.
        async def record_personal(status):
            if not status or pathway!="raidtrial" or not any(str(n).casefold()=="ivyssa" for n in (member.name,member.display_name)):
                return
            with closing(store.db()) as c,c:
                c.execute("INSERT OR IGNORE INTO trial_personal_reminders VALUES (?,?,?)",(eid,"ivyssa-vouch-reminder-20261201",status))

        if soon and not due and not row["reminder"]:
            card=await self.enhanced_notice("soon",guild,member,tc,pathway,deadline,instruction,bool(line and REVIEW_LINK in line),count,
                f"{FOOTER} • soon {eid} {int(deadline.timestamp())}",now)
            status=await self.dm(member,f"**{STATUS_WARNING} Novus Trial Ending Soon**\nYour {PATHS[pathway]} ends {deadline_tag(deadline)}."+instruction,application=True,embed=card,since=deadline-dt.timedelta(hours=24,minutes=1))
            if status:
                store.patch(row,reminder=status)
                await record_personal(status)
                store.mark_dirty()
        if due:
            if not row["expired_dm"]:
                card=await self.enhanced_notice("expired",guild,member,tc,pathway,deadline,instruction,bool(line and REVIEW_LINK in line),count,
                    f"{FOOTER} • expired {eid} {int(deadline.timestamp())}",now)
                status=await self.dm(member,f"**{STATUS_WARNING} Novus Trial Expired**\nYour {PATHS[pathway]} ended {deadline_tag(deadline)}. Your trial access remains active while staff review your progress."+instruction,application=True,embed=card,since=deadline-dt.timedelta(minutes=1))
                if status:
                    store.patch(row,expired_dm=status)
                    await record_personal(status)
                    store.mark_dirty()
            row=store.event(eid,deadline)
            if not row["staff_message"]:
                await self.post_review(guild,member,row,line or "")
                store.mark_dirty()
            row=store.event(eid,deadline)
            if row["staff_message"]:
                await self.refresh_staff_review_layout(guild,member,row)
                await self.refresh_deadline_cp_review(guild,member,row)
                await self.sync_status_request(guild,row)
            if row["staff_message"] and not row["followup"] and now>=deadline+dt.timedelta(hours=48):
                # Give staff a full 48 hours from the actual review delivery,
                # including when this feature first discovers an old deadline.
                delivered=discord.utils.snowflake_time(row["staff_message"])
                if now>=delivered+dt.timedelta(hours=48):
                    await self.followup(guild,row)

    async def reconcile(self,guild,tc,now):
        for row in store.unfinished():
            try:
                if row["decision"]:
                    await self.finish_decision(guild,row)
                    continue
                with closing(store.db()) as c:
                    ep=c.execute("SELECT * FROM trial_analytics_episodes WHERE episode_id=?",(row["episode_id"],)).fetchone()
                if ep is None:
                    continue
                if ep["ended_at"]:
                    if ep["outcome"] in ("passed","promoted_unconfirmed"):
                        decision="approved"
                    elif ep["outcome"]=="concluded":
                        decision="concluded"
                    else:
                        decision="ended"
                    actor=None
                    if decision=="approved":
                        with closing(store.db()) as c:
                            approval=c.execute("""SELECT a.reviewer_id FROM application_trial_graduations g
                                JOIN application_final_approvals a ON a.channel_id=g.channel_id AND a.message_id=g.report_id
                                WHERE g.episode_id=?""",(row["episode_id"],)).fetchone()
                        actor=approval[0] if approval else None
                    store.patch(row,decision=decision,actor=actor,decided_at=ep["ended_at"])
                    store.mark_dirty()
                    await self.finish_decision(guild,store.event(row["episode_id"],store.parse(row["deadline"])))
                    continue
                member=guild.get_member(row["member_id"])
                if member and is_trial(member):
                    pathway,start,deadline=await tc.trial_timing(guild,member)
                    if deadline and (store.stamp(deadline)!=row["deadline"] or pathway!=row["pathway"]):
                        store.patch(row,decision="superseded",decided_at=store.stamp(now),decision_dm="not_required")
                        store.mark_dirty()
                        await self.finish_decision(guild,store.event(row["episode_id"],store.parse(row["deadline"])))
            except Exception:
                logger.exception("Trial review reconciliation failed episode=%s",row["episode_id"])

    @tasks.loop(hours=12)
    async def scan(self):
        async with self.lock:
            guild=self.bot.get_guild(GUILD_ID)
            tc=self.bot.get_cog("TrialKCEligibilityCog")
            progress=self.bot.get_cog("TrialProgressCog")
            if not guild or not tc or not progress:
                return
            try:
                if not guild.chunked:
                    await guild.chunk(cache=True)
                if not guild.chunked:
                    return
                role=guild.get_role(ROLE_IDS["trial member"])
                if role is None:
                    return
                now=utcnow()
                for cached in list(role.members):
                    if cached.bot:
                        continue
                    try:
                        member=await guild.fetch_member(cached.id)
                        if is_trial(member):
                            await self.scan_member(guild,tc,progress,member,now)
                    except Exception:
                        logger.exception("Trial lifecycle scan failed member=%s",cached.id)
                await self.reconcile(guild,tc,now)
                try:
                    await self.repair_requested_conclusion(guild)
                except Exception:
                    logger.exception("Requested trial conclusion card repair withheld")
                await self.refresh_report()
            except Exception:
                logger.exception("Trial lifecycle scan failed")

    @scan.before_loop
    async def ready(self):
        await self.bot.wait_until_ready()
        await asyncio.sleep(30)

    @commands.Cog.listener()
    async def on_member_update(self,before,after):
        if after.guild.id==GUILD_ID and not after.bot and is_trial(before)!=is_trial(after):
            store.mark_dirty()

async def setup(bot):
    cog=TrialLifecycleCog(bot)
    await bot.add_cog(cog)
    bot.add_view(ReviewView(cog))
    bot.add_view(StatusResponseView(cog))
    bot.add_view(TrialActionView(cog))

