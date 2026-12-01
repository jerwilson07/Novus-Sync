"""Trial deadline management; full membership always uses the existing application."""
import asyncio
import datetime as dt
import logging
import re
from contextlib import closing

import discord
from discord.ext import commands, tasks

import trial_lifecycle as store
from novus_roles import ROLE_IDS, GUILD_ID, MOD_CHAT_ID, APPLICATION_CATEGORY_ID, STAFF_IDS
from novus_logging import check, STATUS_WARNING, STATUS_X, notice
from cogs.trial_kc_eligibility_cog import episode, trial_deadline
from cogs.trial_progress_cog import LINK, REVIEW_LINK
from cogs.vouches_cog import is_trial, get_vouches, REQUIRED_VOUCHES

logger = logging.getLogger("WOMBot")
FOOTER = "Novus Sync - Trial Management"
PATHS = {"raidtrial":"Raid Trial", "kc":"KC Progression", "rpp":"Raid Prep Program"}
STAFF_MENTIONS = (ROLE_IDS["council"],ROLE_IDS["moderator"],ROLE_IDS["trial moderator"])

def utcnow():
    return dt.datetime.now(dt.timezone.utc)

def deadline_tag(deadline):
    return f"<t:{int(deadline.timestamp())}:f>"

def staff(member):
    return any(r.id in STAFF_IDS for r in getattr(member,"roles",()))


def vouch_count(guild_id,member_id,start,deadline,now):
    if not start or not deadline:
        return None
    vouchers=set()
    for record in get_vouches(guild_id,member_id):
        try:
            when=dt.datetime.fromisoformat(record[3].replace("Z","+00:00"))
            if start<=when<=min(deadline,now):
                vouchers.add(record[0])
        except (TypeError,ValueError,AttributeError):
            continue
    return len(vouchers)

def personalized_instruction(pathway,line,ready,due,count=None):
    """Use only verified progress; never imply a missing-data value is zero."""
    if pathway=="raidtrial" and count is not None:
        if count>=REQUIRED_VOUCHES:
            return (f"\n{check()} **{count}/{REQUIRED_VOUCHES} vouches received.** Your vouch requirement is met. Use the existing application for staff review.",True)
        remaining=REQUIRED_VOUCHES-count
        word="vouch" if remaining==1 else "vouches"
        action=(" Contact staff about an extension before earning further vouches." if due else
                " Continue raiding with Novus members who can submit a vouch using `/vouch` after observing your performance.")
        return (f"\n**{count}/{REQUIRED_VOUCHES} required vouches received.** You need **{remaining} more {word}** to fulfill your Raid Trial requirements."+action+"\nOnce complete, use the existing membership application for staff review.",False)
    if pathway=="rpp" and ready:
        if line and "Automated RPP benchmarks met" in line:
            return ("\n"+check()+" Automated RPP KC and CA benchmarks are met. Submit mentor/recorded proof with your application for staff review.",True)
        if line and "Standard KC requirements met" in line:
            return ("\n"+check()+" Standard KC requirements are met. You may apply for alternate-pathway consideration; RPP itself still requires mentor/recorded proof.",True)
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
        for boss,kc,low,high in re.findall(r"(?m)^(?:▫️|✖️|⚠️|<a:neoncheck:1575270636455076010>) ([^:\n]+): (\d+|\?)/(\d+)(?:-(\d+))? KC",line):
            if kc=="?":
                details.append(f"{boss}: KC unverified")
            elif int(kc)<int(low):
                details.append(f"{boss}: {int(low)-int(kc)} more KC to minimum")
            elif high and int(kc)<int(high):
                details.append(f"{boss}: {kc}/{low}-{high} KC (mentor review)")
        return ("\n"+"\n".join(details)+"\nMentor/recorded proof is still required. Use `!rpp` to review your remaining objectives."+(" Contact staff about an extension." if due else ""),False)
    return ("\n"+STATUS_WARNING+" Current progress could not be verified. Staff will review your progress and contact you about next steps.",False)

class ReviewView(discord.ui.View):
    def __init__(self, cog, url=None, disabled=False):
        super().__init__(timeout=None)
        self.cog = cog
        self.extend.disabled = self.conclude.disabled = disabled
        if url and url!=LINK:
            extend,conclude=self.extend,self.conclude
            self.remove_item(extend)
            self.remove_item(conclude)
            self.add_item(discord.ui.Button(label="Review Application",url=url,row=0))
            self.add_item(extend)
            self.add_item(conclude)

    @discord.ui.button(label="Extend Trial",style=discord.ButtonStyle.secondary,custom_id="novus:trial:lifecycle:extend:v1",row=0)
    async def extend(self, interaction, button):
        await self.cog.open_choice(interaction,"extend")

    @discord.ui.button(label="Conclude Trial",style=discord.ButtonStyle.danger,custom_id="novus:trial:lifecycle:conclude:v1",row=0)
    async def conclude(self, interaction, button):
        await self.cog.open_choice(interaction,"conclude")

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
        store.init()
        with closing(store.db()) as c,c:
            c.execute('CREATE TABLE IF NOT EXISTS trial_personal_reminders (episode_id INTEGER NOT NULL, reminder_key TEXT NOT NULL, status TEXT NOT NULL, PRIMARY KEY(episode_id,reminder_key))')
        self.scan.start()

    def cog_unload(self):
        self.scan.cancel()

    async def application_url(self,guild,member):
        """Use an existing, still-open applicant ticket; never create a parallel ticket."""
        from cogs.application_cog import TEST_CHANNEL, REPORT_TITLES
        current=episode(member.id)
        eid=current["episode_id"] if current else None
        with closing(store.db()) as c:
            rows=c.execute("""SELECT r.channel_id,r.message_id FROM application_kc_reports r
                LEFT JOIN application_final_approvals a ON a.channel_id=r.channel_id AND a.message_id=r.message_id
                LEFT JOIN application_trial_offers o ON o.channel_id=r.channel_id AND o.report_id=r.message_id
                WHERE r.applicant_id=? AND r.channel_id!=? AND a.channel_id IS NULL
                ORDER BY CASE WHEN o.episode_id=? THEN 0 ELSE 1 END,r.message_id DESC""",(member.id,TEST_CHANNEL,eid)).fetchall()
        for row in rows:
            channel=guild.get_channel(row[0])
            if isinstance(channel,discord.TextChannel) and channel.category_id==APPLICATION_CATEGORY_ID and channel.permissions_for(member).view_channel:
                try:
                    report=await channel.fetch_message(row[1])
                except discord.HTTPException:
                    continue
                if report.author.id==self.bot.user.id and report.embeds and report.embeds[0].title in REPORT_TITLES:
                    return report.jump_url
        return LINK

    async def dm_view(self,guild,member):
        view=discord.ui.View(timeout=None)
        url=await self.application_url(guild,member)
        view.add_item(discord.ui.Button(label="Open Application" if url!=LINK else "Apply for Full Membership",url=url))
        return view

    async def dm(self,member,text,*,application=False,since=None):
        try:
            channel=await member.create_dm()
            # Recover a sent DM if the process restarted before recording it.
            # The deadline/decision timestamp prevents suppressing a future trial.
            try:
                async for message in channel.history(limit=50,after=since):
                    if message.author.id==self.bot.user.id and message.content==text:
                        return "sent"
            except discord.HTTPException:
                pass
            view=await self.dm_view(member.guild,member) if application else None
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
        text=("Choose how long to extend this trial. Existing progress is preserved." if mode=="extend"
              else "Conclude this trial? This removes Trial Member access, retains Verified and preserves trial history.")
        await interaction.response.send_message(text,view=DecisionView(self,interaction.message.id,interaction.user.id,mode),ephemeral=True)

    async def decide(self,interaction,message_id,action):
        if interaction.guild_id!=GUILD_ID or interaction.channel_id!=MOD_CHAT_ID or not staff(interaction.user):
            await notice(interaction,False,"Only Novus staff may manage trial decisions.",ephemeral=True)
            return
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
                pathway,start,deadline=await tc.trial_timing(guild,member)
                if not deadline or store.stamp(deadline)!=row["deadline"] or pathway!=row["pathway"] or deadline>utcnow():
                    raise ValueError("The trial deadline changed. Use the current review.")
                if action in (3,7):
                    new=store.extend(row,trial_deadline(start,pathway),utcnow(),action,interaction.user.id)
                    response=f"{check()} Trial extended to {deadline_tag(new)}."
                elif action=="conclude":
                    trial_role=guild.get_role(ROLE_IDS["trial member"])
                    if trial_role is None:
                        raise ValueError("Trial Member role unavailable.")
                    # Use the same per-member role lock as /approve; never remove a
                    # full member's roles or change the verified status.
                    async with verify.lock(member):
                        async with analytics.lock(member.id):
                            member=await guild.fetch_member(member.id)
                            current=episode(member.id)
                            if not current or current["episode_id"]!=row["episode_id"] or not is_trial(member) or any(r.id==ROLE_IDS["member"] for r in member.roles):
                                raise ValueError("Member roles changed; no trial role was removed.")
                            await member.remove_roles(trial_role,reason=f"Trial concluded by {interaction.user.id}")
                            member=await guild.fetch_member(member.id)
                            if is_trial(member):
                                raise RuntimeError("Trial role removal not confirmed")
                            from cogs.trial_analytics_cog import close_episode
                            close_episode(current,"concluded",f"staff:{interaction.user.id}")
                            store.patch(row,decision="concluded",actor=interaction.user.id,decided_at=store.stamp(utcnow()))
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
                await self.refresh_report()
            except Exception:
                logger.exception("Trial decision recorded; delivery will be retried")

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
        embed.set_thumbnail(url=(guild.icon or self.bot.user.display_avatar).url)
        return embed

    async def post_review(self,guild,member,row,line):
        channel=guild.get_channel(MOD_CHAT_ID)
        if not isinstance(channel,discord.TextChannel):
            return
        embed=self.review_embed(guild,member,row,line)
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
        url=await self.application_url(guild,member)
        msg=await channel.send(" ".join(r.mention for r in roles),embed=embed,
                               view=ReviewView(self,url),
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
            c.execute("CREATE TABLE IF NOT EXISTS trial_staff_layout_revisions (message_id INTEGER PRIMARY KEY)")
            if c.execute("SELECT 1 FROM trial_staff_layout_revisions WHERE message_id=?",(row["staff_message"],)).fetchone():
                return
        message=await channel.fetch_message(row["staff_message"])
        if message.author.id!=self.bot.user.id or not message.embeds:
            return
        embed=message.embeds[0].copy()
        if (embed.footer.text!=FOOTER or embed.description!=member.mention
                or embed.title not in (f"{STATUS_WARNING} Trial Expired",f"{STATUS_WARNING} Trial Expiring")):
            return
        url=await self.application_url(guild,member)
        embed.title=f"{STATUS_WARNING} Trial Expiring"
        for i in reversed(range(len(embed.fields))):
            if embed.fields[i].name=="Application" and "No open application ticket found" in embed.fields[i].value:
                embed.remove_field(i)
        await message.edit(embed=embed,view=ReviewView(self,url),allowed_mentions=discord.AllowedMentions.none())
        confirmed=await channel.fetch_message(message.id)
        if (not confirmed.embeds or confirmed.embeds[0].title!=embed.title
                or any(getattr(button,"url",None)==LINK for action_row in confirmed.components for button in action_row.children)):
            raise RuntimeError("Trial review layout readback mismatch")
        with closing(store.db()) as c,c:
            c.execute("INSERT OR IGNORE INTO trial_staff_layout_revisions VALUES (?)",(message.id,))
        logger.info("Trial staff review layout updated message=%s",message.id)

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
            status=await self.dm(member,text,since=store.parse(row["decided_at"])-dt.timedelta(seconds=1)) if text else "not_required"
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
        embed=msg.embeds[0].copy()
        names={"extended":"Trial Extended","concluded":"Trial Concluded","approved":"Membership Approved","ended":"Trial Closed","superseded":"Trial Review Superseded"}
        embed.title=f"{check() if decision in ('extended','approved') else STATUS_X} {names[decision]}"
        embed.color=discord.Color.green() if decision in ("extended","approved") else discord.Color.dark_grey()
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
        # Preserve the original application mapping on the resolved review.
        url=next((getattr(component,"url",None) for row_components in msg.components for component in row_components.children if getattr(component,"url",None)),LINK)
        await msg.edit(embed=embed,view=ReviewView(self,url,disabled=True),allowed_mentions=discord.AllowedMentions.none())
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
        # Raid Trial vouch checks are local. WOM/RPP eligibility is checked
        # hourly; deadline events always get a fresh report entry.
        previous=self.last_eligibility.get(eid)
        need_progress=pathway=="raidtrial" or previous is None or now-previous>=dt.timedelta(hours=1) or (soon and not due and not row["reminder"]) or (due and (not row["expired_dm"] or not row["staff_message"]))
        line=None
        if need_progress:
            try:
                _,line,_,_=await progress.entry(tc,guild,member,now)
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
                status=await self.dm(member,text,application=True,since=dt.datetime(2026,12,1,tzinfo=dt.timezone.utc))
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
            status=await self.dm(member,f"**{STATUS_WARNING} Novus Trial Ending Soon**\nYour {PATHS[pathway]} ends {deadline_tag(deadline)}."+instruction,application=(ready or pathway=="raidtrial"),since=deadline-dt.timedelta(hours=24,minutes=1))
            if status:
                store.patch(row,reminder=status)
                await record_personal(status)
                store.mark_dirty()
        if due:
            if not row["expired_dm"]:
                status=await self.dm(member,f"**{STATUS_WARNING} Novus Trial Expired**\nYour {PATHS[pathway]} ended {deadline_tag(deadline)}. Your trial access remains active while staff review your progress."+instruction,application=(ready or pathway=="raidtrial"),since=deadline-dt.timedelta(minutes=1))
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

    @tasks.loop(minutes=10)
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
