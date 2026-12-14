"""Native self-service notification roles. Only export-confirmed opt-in IDs."""
import asyncio
import logging
import uuid
import discord
from discord.ext import commands
from novus_emojis import emoji_parts
from novus_brand_palette import BLUE
from novus_channels import CREATE_LFG_CHANNEL, LEGACY_ASSIGN_ROLES_CHANNEL, EVENTS_CHANNEL_ID
from novus_roles import GUILD_ID, ROLE_IDS, STAFF_IDS
from cogs import event_subscriptions_cog as defaults

log = logging.getLogger(__name__)
LEGACY_CHANNEL = LEGACY_ASSIGN_ROLES_CHANNEL
LFG = CREATE_LFG_CHANNEL
CHANNEL = LFG
LFG_POLICY_MESSAGE = 1577131968452100147
VERIFIED_LFG_NOTIFICATION_MESSAGE = 1581928282176094249
LFG_POLICY_COPY = "**All PvM is split by default.**\n\nFFA requires unanimous agreement before the activity begins, including Ironmen.\n\nThe requesting player must retain proof of agreement."
EVENTS = EVENTS_CHANNEL_ID
CYAN = BLUE
ACCESS = frozenset({ROLE_IDS[n] for n in ("verified","clan friend","member","trial member")} | STAFF_IDS)
# Label, role ID, emoji name, emoji ID (export 2026-12-13).
GROUPS = {
    "raids": ("Raid Notifications", "Choose which raids you want LFG pings for.", (
        ("CoX",1532960380312358963,*emoji_parts("cox")),
        ("CoX CM",1532960649800323193,*emoji_parts("cox_cm")),
        ("ToB",1532960893720072445,*emoji_parts("tob")),
        ("ToB HM",1532960944244789480,*emoji_parts("tob_hm")),
        ("ToA",1532960736437862521,*emoji_parts("toa")),
        ("ToA EM",1532960792150802472,*emoji_parts("toa_em")),
        ("TFA",1561778089141342318,*emoji_parts("tfa")),
    )),
    "pvm": ("PvM Notifications", "Choose which bosses you want LFG pings for.", (
        ("Nightmare",1533161814324543739,*emoji_parts("nightmare")),
        ("Wildy Content",1533161862617760004,*emoji_parts("wildy_content")),
        ("GWD",1533161884318961927,*emoji_parts("gwd")),
        ("Nex",1533161954875801862,*emoji_parts("nex")),
        ("Corp",1533162313350250677,*emoji_parts("corp")),
        ("Huey",1533162332606173415,*emoji_parts("huey")),
        ("Yama",1533162351447118038,*emoji_parts("yama")),
        ("Royal Titans",1534735773297803354,*emoji_parts("royal_titans")),
    )),
    "community": ("Community Notifications", "Choose clan events and Combat Achievement notifications.", (
        ("Events",1541481222113329192,"🎉",None),
        ("Combat Achievements",1533234266648084682,*emoji_parts("zukhelm")),
    )),
}

def allowed(member):
    return member.guild.id == GUILD_ID and not member.bot and bool(ACCESS & {r.id for r in member.roles})

def role_map(guild, key):
    result = {}
    for label, rid, _, _ in GROUPS[key][2]:
        role = guild.get_role(rid)
        if (role is None or role.managed or role.name != label or guild.me is None
            or not guild.me.guild_permissions.manage_roles or role >= guild.me.top_role
            or role.permissions.value != 0):
            raise ValueError("Notification role configuration unavailable")
        result[rid] = role
    return result

def delta(current, chosen, permitted):
    current, chosen, permitted = set(current), set(chosen), set(permitted)
    if not chosen <= permitted:
        raise ValueError("Unexpected role selection")
    return chosen-current, (current & permitted)-chosen

def custom_id(key):
    return "novus:notification:open:"+key

def is_native_panel(message, bot_id, key):
    return (message.author.id == bot_id and not getattr(message,"webhook_id",None)
        and len(message.embeds)==1 and message.embeds[0].title == "✦ "+GROUPS[key][0]
        and {getattr(child,"custom_id",None) for row in message.components for child in row.children} == {custom_id(key)})

def panel(key):
    title, _, rows = GROUPS[key]
    description = (f"Choose your notifications for **<#{LFG}>**." if key != "community"
                   else f"Choose your notifications for **<#{EVENTS}>** and Combat Achievements.")
    labels = [f"{f'<:{name}:{eid}>' if eid else name} {label}" for label, _, name, eid in rows]
    lines = ["  ·  ".join(labels[i:i+2]) for i in range(0,len(labels),2)]
    return discord.Embed(title="✦ "+title, color=CYAN,
        description=description+"\n\n"+"\n".join(lines))

def emoji_for(guild, name, eid):
    if eid is None:
        return name
    emoji = guild.get_emoji(eid)
    return emoji if emoji and emoji.available and emoji.name==name else None

class PrivateSelect(discord.ui.Select):
    def __init__(self,cog,key,member):
        self.cog,self.key,self.member_id = cog,key,member.id
        current={r.id for r in member.roles}
        self.initial=current & {row[1] for row in GROUPS[key][2]}
        options=[discord.SelectOption(label=label,value=str(rid),default=rid in current,
                    emoji=emoji_for(member.guild,name,eid))
                 for label,rid,name,eid in GROUPS[key][2]]
        super().__init__(placeholder="Select all notifications you want",min_values=0,
                         max_values=len(options),options=options)

    async def callback(self,i):
        if i.user.id != self.member_id or i.guild_id != GUILD_ID or i.channel_id != self.cog.active_channel:
            return await i.response.send_message("This selection is not available to you.",ephemeral=True)
        await i.response.defer(ephemeral=True,thinking=True)
        try:
            async with self.cog.lock:
                event_cog=self.cog.bot.get_cog("EventSubscriptions")
                if self.key=="community":
                    if event_cog is None:
                        raise ValueError("Event preference service unavailable")
                    async with event_cog.lock:
                        await self.update_roles(i,save_events=True)
                else:
                    await self.update_roles(i)
            await i.followup.send("Your notification roles are updated.",ephemeral=True)
            self.view.stop()
        except (ValueError,discord.HTTPException):
            log.exception("Notification preference update incomplete")
            await i.followup.send("Could not verify all changes. Reopen the menu to check your current roles.",ephemeral=True)

    async def update_roles(self,i,save_events=False):
        fresh=await i.guild.fetch_member(i.user.id)
        if not allowed(fresh):
            raise ValueError("Membership required")
        roles=role_map(i.guild,self.key)
        current={r.id for r in fresh.roles}
        if current & set(roles) != self.initial:
            raise ValueError("Roles changed since menu opened")
        selected={int(value) for value in self.values}
        add,remove=delta(current,selected,roles)
        await self.apply(i,fresh,roles,add,remove,selected)
        if save_events:
            defaults.record(fresh.id,"user-enabled" if defaults.EVENTS_ROLE_ID in selected else "user-disabled")

    async def apply(self,i,member,roles,add,remove,selected):
        if add:
            await member.add_roles(*(roles[r] for r in sorted(add)),reason="Novus notification preferences")
        if remove:
            await member.remove_roles(*(roles[r] for r in sorted(remove)),reason="Novus notification preferences")
        confirmed=await i.guild.fetch_member(member.id)
        if {r.id for r in confirmed.roles} & set(roles) != selected:
            raise ValueError("Role readback mismatch")

class PublicView(discord.ui.View):
    def __init__(self,cog,key):
        super().__init__(timeout=None)
        self.cog,self.key=cog,key
        button=discord.ui.Button(label={"raids":"Choose raids","pvm":"Choose bosses","community":"Choose notifications"}[key],
            custom_id=custom_id(key),style=discord.ButtonStyle.secondary)
        button.callback=self.open
        self.add_item(button)

    async def open(self,i):
        if i.guild_id != GUILD_ID or i.channel_id != self.cog.active_channel:
            return await i.response.send_message(f"Use <#{LFG}> to manage notifications.",ephemeral=True)
        try:
            fresh=await i.guild.fetch_member(i.user.id)
            if not allowed(fresh):
                raise ValueError("Membership required")
            role_map(i.guild,self.key)
            view=discord.ui.View(timeout=180)
            view.add_item(PrivateSelect(self.cog,self.key,fresh))
            await i.response.send_message("Your current choices are preselected. Select all the notifications you want; unselect any you no longer want.",
                view=view,ephemeral=True)
        except (ValueError,discord.HTTPException):
            await i.response.send_message("Notification selection is currently unavailable.",ephemeral=True)

TITLE = "✦ Notification Preferences"
PUBLIC_INTRO = "Customize your notifications for raids, PvM, clan events and Combat Achievements."
PREFIX = "novus:notification:v2:"
PREFS = PREFIX+"preferences"
ALL_IDS = frozenset(row[1] for _,_,rows in GROUPS.values() for row in rows)
GROUP_LABELS = {"raids":"Raids", "pvm":"PvM", "community":"Community"}
# Keep related raid modes adjacent, with short rows suitable for mobile.
ROW_SIZES = {"raids":(2,2,2,1), "pvm":(3,3,2), "community":(2,)}

def all_roles(guild):
    return {rid:role for key in GROUPS for rid,role in role_map(guild,key).items()}

def nested_ids(parts):
    for part in parts:
        cid=getattr(part,"custom_id",None)
        if cid:
            yield cid
        yield from nested_ids(getattr(part,"children",()) or ())

def is_unified_panel(message,bot_id):
    if message.author.id!=bot_id or getattr(message,"webhook_id",None) or message.embeds:
        return False
    ids=list(nested_ids(message.components))
    expected={PREFIX+str(rid) for rid in ALL_IDS}|{PREFS}
    return len(ids)==len(expected) and set(ids)==expected and any(
        (getattr(child,"content","") or "").split("\n",1)[0]=="## "+TITLE
        for part in message.components for child in getattr(part,"children",()))

def button_layout(parts):
    """Compare row grouping and button styles independent of Discord component IDs."""
    result=[]
    for part in parts:
        children=getattr(part,"children",()) or ()
        buttons=tuple((getattr(child,"custom_id",None),int(child.style.value))
                      for child in children if getattr(child,"custom_id",None))
        if buttons:
            result.append(buttons)
        else:
            result.extend(button_layout(children))
    return result

def panel_text(parts):
    """Read authored text independent of Discord-generated component identifiers."""
    result=[]
    for part in parts:
        content=getattr(part,"content",None)
        if isinstance(content,str):
            result.append(content)
        result.extend(panel_text(getattr(part,"children",()) or ()))
    return result

def current_emoji(guild,name,eid):
    if eid is None:
        return name
    emoji=emoji_for(guild,name,eid)
    if emoji:
        return emoji
    # A replacement upload may change the ID, but not the emoji name.
    matches=[e for e in guild.emojis if e.available and e.name.casefold()==name.casefold()]
    return matches[0] if len(matches)==1 else None

class NotificationPanel(discord.ui.LayoutView):
    def __init__(self,cog,guild,*,member=None):
        private=member is not None
        super().__init__(timeout=180 if private else None)
        self.cog=cog
        self.member_id=member.id if private else None
        active={r.id for r in member.roles}&ALL_IDS if private else set()
        prefix=PREFIX+("private:"+uuid.uuid4().hex[:12]+":" if private else "")
        box=discord.ui.Container(accent_colour=CYAN)
        box.add_item(discord.ui.TextDisplay(
            "## "+("✦ My Preferences" if private else TITLE)+"\n"+
            (f"**{len(active)} of {len(ALL_IDS)} enabled**" if private else
             PUBLIC_INTRO)))
        for key,(_,_,rows) in GROUPS.items():
            if key=="pvm":
                rows=sorted(rows,key=lambda item:item[0].casefold())
            box.add_item(discord.ui.Separator())
            box.add_item(discord.ui.TextDisplay("**"+GROUP_LABELS[key]+"**"))
            pos=0
            for count in ROW_SIZES[key]:
                row=discord.ui.ActionRow()
                for label,rid,name,eid in rows[pos:pos+count]:
                    button=discord.ui.Button(label=label,emoji=current_emoji(guild,name,eid),
                        style=discord.ButtonStyle.success if rid in active else discord.ButtonStyle.secondary,
                        custom_id=prefix+str(rid))
                    async def toggle(i,target=rid):
                        await self.change(i,target)
                    button.callback=toggle
                    row.add_item(button)
                box.add_item(row)
                pos+=count
        box.add_item(discord.ui.Separator())
        row=discord.ui.ActionRow()
        if private:
            for label,target in (("Enable all","enable"),("Disable all","disable")):
                button=discord.ui.Button(label=label,style=discord.ButtonStyle.danger if target=="disable" else discord.ButtonStyle.secondary,
                    custom_id=prefix+target)
                async def bulk(i,action=target):
                    await self.change(i,action)
                button.callback=bulk
                row.add_item(button)
        else:
            button=discord.ui.Button(label="My Preferences",emoji="⚙️",
                style=discord.ButtonStyle.primary,custom_id=PREFS)
            button.callback=self.open
            row.add_item(button)
        box.add_item(row)
        if not private:
            box.add_item(discord.ui.TextDisplay("-# Select an activity to toggle its notifications."))
        self.add_item(box)
        if self.total_children_count>40:
            raise ValueError("Notification panel exceeds Discord component limit")

    def valid(self,i):
        return (i.guild_id==GUILD_ID and i.channel_id==self.cog.active_channel and
                (self.member_id is None or i.user.id==self.member_id))

    async def open(self,i):
        if not self.valid(i):
            return await i.response.send_message(f"Use <#{LFG}> to manage notifications.",ephemeral=True)
        await i.response.defer(ephemeral=True,thinking=True)
        try:
            member=await i.guild.fetch_member(i.user.id)
            if not allowed(member):
                raise ValueError("Membership required")
            all_roles(i.guild)
            await i.edit_original_response(view=NotificationPanel(self.cog,i.guild,member=member))
        except Exception:
            log.exception("Notification preferences unavailable")
            await i.edit_original_response(content="Notification preferences are currently unavailable.")

    async def change(self,i,target):
        if not self.valid(i) or (target in ("enable","disable") and self.member_id is None):
            return await i.response.send_message("This control is not available to you.",ephemeral=True)
        private=self.member_id is not None
        await i.response.defer(ephemeral=not private,thinking=not private)
        try:
            member,changed=await self.cog.change_roles(i,target)
            if private:
                await i.edit_original_response(view=NotificationPanel(self.cog,i.guild,member=member))
                self.stop()
            else:
                await i.edit_original_response(content=changed)
        except Exception:
            log.exception("Notification preference change incomplete")
            if private:
                await i.followup.send("Could not verify the change. Reopen My Preferences to check your roles.",ephemeral=True)
            else:
                await i.edit_original_response(content="Could not verify the change. Check My Preferences.")

class NotificationRoles(commands.Cog):
    def __init__(self,bot):
        self.bot=bot
        self.lock=asyncio.Lock()
        self.publish_lock=asyncio.Lock()
        self.active_channel=LEGACY_CHANNEL
        self.views=[]
    async def cog_load(self):
        # Legacy buttons remain functional until their verified replacement is posted.
        for key in GROUPS:
            view=PublicView(self,key)
            self.bot.add_view(view)
            self.views.append(view)

    def cog_unload(self):
        for view in self.views:
            view.stop()

    async def change_roles(self,i,target):
        if i.guild_id!=GUILD_ID or i.channel_id!=self.active_channel:
            raise ValueError("Wrong destination")
        if target not in ("enable","disable") and target not in ALL_IDS:
            raise ValueError("Unknown role")
        async with self.lock:
            event_cog=self.bot.get_cog("EventSubscriptions")
            if event_cog is None:
                raise ValueError("Event preference service unavailable")
            async with event_cog.lock:
                fresh=await i.guild.fetch_member(i.user.id)
                if not allowed(fresh):
                    raise ValueError("Membership required")
                roles=all_roles(i.guild)
                current={r.id for r in fresh.roles}&ALL_IDS
                if target=="enable":
                    selected=set(ALL_IDS)
                elif target=="disable":
                    selected=set()
                else:
                    selected=current^{target}
                add,remove=delta(current,selected,roles)
                # Only targeted allowlisted roles are mutated; never replace full member roles.
                if add:
                    await fresh.add_roles(*(roles[r] for r in sorted(add)),reason="Novus notification preferences")
                if remove:
                    await fresh.remove_roles(*(roles[r] for r in sorted(remove)),reason="Novus notification preferences")
                confirmed=await i.guild.fetch_member(fresh.id)
                if {r.id for r in confirmed.roles}&ALL_IDS != selected:
                    raise ValueError("Role readback mismatch")
                if target in ("enable","disable",defaults.EVENTS_ROLE_ID):
                    defaults.record(fresh.id,"user-enabled" if defaults.EVENTS_ROLE_ID in selected else "user-disabled")
                message=(f"**{roles[target].name}** notifications "+("enabled." if target in selected else "disabled.")
                    if target in ALL_IDS else "All notification roles "+("enabled." if selected else "disabled."))
                return confirmed,message

    async def publish_in(self,guild,channel,*,after=0):
        if not isinstance(channel,discord.TextChannel) or channel.guild.id!=GUILD_ID or channel.id not in (CHANNEL,LEGACY_CHANNEL):
            raise ValueError("Notification panel destination mismatch")
        all_roles(guild)
        perms=channel.permissions_for(guild.me)
        if not all(getattr(perms,p,False) for p in ("view_channel","read_message_history","send_messages")):
            raise ValueError("Notification panel permissions unavailable")
        # Scan exact bot-owned identities; never touch MEE6 or member messages.
        found=[]
        legacy=[]
        async for msg in channel.history(limit=None):
            if is_unified_panel(msg,self.bot.user.id):
                found.append(msg)
            elif any(is_native_panel(msg,self.bot.user.id,key) for key in GROUPS):
                legacy.append(msg)
        if len(found)>1 or (found and found[0].id<=after):
            raise ValueError("Duplicate or out-of-order unified panels; staff review required")
        if not self._unified_registered:
            view=NotificationPanel(self,guild)
            self.bot.add_view(view)
            self.views.append(view)
            self._unified_registered=True
        else:
            view=NotificationPanel(self,guild)
        if found:
            confirmed=await channel.fetch_message(found[0].id)
            if not is_unified_panel(confirmed,self.bot.user.id):
                raise ValueError("Existing unified panel identity changed")
            expected=button_layout(view.children)
            if (button_layout(confirmed.components)!=expected
                    or panel_text(confirmed.components)!=panel_text(view.children)):
                await confirmed.edit(view=view,allowed_mentions=discord.AllowedMentions.none())
                confirmed=await channel.fetch_message(confirmed.id)
                if (not is_unified_panel(confirmed,self.bot.user.id) or button_layout(confirmed.components)!=expected
                        or panel_text(confirmed.components)!=panel_text(view.children)):
                    raise ValueError("Updated notification layout readback failed")
                log.info("Novus notification layout refined in place message=%s",confirmed.id)
        else:
            sent=await channel.send(view=view,silent=True,allowed_mentions=discord.AllowedMentions.none())
            confirmed=await channel.fetch_message(sent.id)
            if (not is_unified_panel(confirmed,self.bot.user.id) or confirmed.id<=after
                    or button_layout(confirmed.components)!=button_layout(view.children)
                    or panel_text(confirmed.components)!=panel_text(view.children)):
                raise ValueError("Unified panel readback failed; existing panels retained")
        log.info("Unified Novus notification panel verified channel=%s message=%s",channel.id,confirmed.id)
        for old in legacy:
            try:
                latest=await channel.fetch_message(old.id)
                if any(is_native_panel(latest,self.bot.user.id,key) for key in GROUPS):
                    await latest.delete()
            except discord.NotFound:
                continue
        log.info("Unified notification panel migration complete; old native panels=%s",len(legacy))
        return confirmed

    async def publish(self,guild):
        """Maintain the verified unified panel; recover the former migration if needed."""
        source=None
        try:
            source=await guild.fetch_channel(LEGACY_CHANNEL)
        except discord.NotFound:
            pass
        if source is not None and (not isinstance(source,discord.TextChannel) or source.guild.id!=GUILD_ID):
            raise ValueError("Legacy notification channel identity mismatch")
        try:
            channel=await guild.fetch_channel(CHANNEL)
            if not isinstance(channel,discord.TextChannel) or channel.guild.id!=GUILD_ID:
                raise ValueError("Create LFG destination mismatch")
            policy=None
            if source is None:
                # The initial consolidation is already verified. Keep this exact
                # panel in place while Raider reorders its own messages beneath it.
                existing=await channel.fetch_message(VERIFIED_LFG_NOTIFICATION_MESSAGE)
                if not is_unified_panel(existing,self.bot.user.id):
                    raise ValueError("Verified LFG notification identity mismatch")
            else:
                policy=await channel.fetch_message(LFG_POLICY_MESSAGE)
                if (not policy.author.bot or policy.author.id==self.bot.user.id or policy.webhook_id
                        or len(policy.embeds)!=1 or policy.components
                        or policy.embeds[0].title!="NOVUS | Split Policy"
                        or policy.embeds[0].description!=LFG_POLICY_COPY):
                    raise ValueError("Revised split policy not verified")
                lfg=[]
                async for msg in channel.history(limit=100):
                    if (msg.id<policy.id and msg.author.id==policy.author.id and not msg.webhook_id
                            and len(msg.embeds)==1 and msg.embeds[0].title=="NOVUS | Looking for Group"
                            and set(nested_ids(msg.components))=={"create_raid","create_boss"}):
                        lfg.append(msg)
                if len(lfg)!=1:
                    raise ValueError("Create LFG panel order unavailable")
            def can_read(ch,member):
                p=ch.permissions_for(member)
                return p.view_channel and p.read_message_history
            for rid in ACCESS:
                role=guild.get_role(rid)
                if role is None:
                    raise ValueError("Notification access role missing")
                if source is not None and can_read(source,role) and not can_read(channel,role):
                    raise ValueError("Create LFG would restrict an existing notification access role")
            if source is not None:
                if not guild.chunked:
                    await guild.chunk()
                if not guild.chunked:
                    raise ValueError("Member access verification unavailable")
                if any(allowed(m) and can_read(source,m) and not can_read(channel,m) for m in guild.members):
                    raise ValueError("Create LFG would restrict existing notification access")
            for rid in defaults.ELIGIBLE:
                if not can_read(channel,guild.get_role(rid)):
                    raise ValueError("Full or trial member access unavailable")
            old=[]
            if source is not None:
                async for msg in source.history(limit=None):
                    if is_unified_panel(msg,self.bot.user.id) or any(is_native_panel(msg,self.bot.user.id,k) for k in GROUPS):
                        old.append(msg)
            if sum(is_unified_panel(m,self.bot.user.id) for m in old)>1:
                raise ValueError("Ambiguous legacy unified panel")
            confirmed=await self.publish_in(guild,channel,after=policy.id if policy else 0)
            if source is None and confirmed.id!=VERIFIED_LFG_NOTIFICATION_MESSAGE:
                raise ValueError("Unexpected LFG notification message replacement")
            if any(m.pinned for m in old) and not confirmed.pinned:
                await confirmed.pin(reason="Preserve notification panel pin after LFG consolidation")
                confirmed=await channel.fetch_message(confirmed.id)
                if not confirmed.pinned or not is_unified_panel(confirmed,self.bot.user.id):
                    raise ValueError("Notification pin readback failed")
            self.active_channel=CHANNEL
            log.info("Create LFG notification binding verified channel=%s message=%s",CHANNEL,confirmed.id)
            for old_message in old:
                try:
                    latest=await source.fetch_message(old_message.id)
                    if is_unified_panel(latest,self.bot.user.id) or any(is_native_panel(latest,self.bot.user.id,k) for k in GROUPS):
                        await latest.delete()
                except discord.NotFound:
                    continue
                except discord.HTTPException:
                    log.warning("Legacy notification cleanup incomplete message=%s",old_message.id,exc_info=True)
            # Council-authorized retirement of this exact channel only, after
            # destination, access, preferences and the live panel are verified.
            if source is not None:
                events=self.bot.get_cog("EventSubscriptions")
                fresh=await channel.fetch_message(confirmed.id)
                if (source.id!=LEGACY_CHANNEL or source.guild.id!=GUILD_ID
                        or not source.name.endswith("assign-roles")
                        or not source.permissions_for(guild.me).manage_channels
                        or not is_unified_panel(fresh,self.bot.user.id)
                        or fresh.id<=policy.id
                        or not events or not await events.ensure_panel_in(guild,CHANNEL)):
                    log.warning("Assign Roles retirement withheld: verification incomplete")
                else:
                    await source.delete(reason="Council-approved consolidation of notification preferences into Create LFG")
                    try:
                        await guild.fetch_channel(LEGACY_CHANNEL)
                    except discord.NotFound:
                        log.info("Assign Roles channel retirement verified channel=%s destination=%s",LEGACY_CHANNEL,CHANNEL)
                    else:
                        log.warning("Assign Roles retirement could not be verified")
        except Exception:
            log.exception("Create LFG notification migration withheld")
            if self.active_channel!=CHANNEL and source is not None:
                await self.publish_in(guild,source)
            return
        events=self.bot.get_cog("EventSubscriptions")
        if events and not events.ready and not events.running:
            await events.on_ready()

    @commands.Cog.listener()
    async def on_ready(self):
        async with self.publish_lock:
            try:
                guild=self.bot.get_guild(GUILD_ID)
                if guild:
                    await self.publish(guild)
            except Exception:
                log.exception("Native notification role panel publication incomplete")

    _unified_registered=False

async def setup(bot):
    await bot.add_cog(NotificationRoles(bot))
