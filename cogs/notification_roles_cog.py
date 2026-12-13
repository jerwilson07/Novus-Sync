"""Native self-service notification roles. Only export-confirmed opt-in IDs."""
import asyncio
import logging
import discord
from discord.ext import commands
from novus_roles import GUILD_ID, ROLE_IDS, STAFF_IDS
from cogs import event_subscriptions_cog as defaults

log = logging.getLogger(__name__)
CHANNEL = 1532961221698129990
LFG = 1532828125048733777
EVENTS = 1541481139204784208
CYAN = 0x00A8E1
ACCESS = frozenset({ROLE_IDS[n] for n in ("verified","clan friend","member","trial member")} | STAFF_IDS)
# Label, role ID, emoji name, emoji ID (export 2026-12-13).
GROUPS = {
    "raids": ("Raid Notifications", "Choose which raids you want LFG pings for.", (
        ("CoX",1532960380312358963,"cox",1581514640800620696),
        ("CoX CM",1532960649800323193,"COX_CM",1533158243449438359),
        ("ToB",1532960893720072445,"tob",1571026918277652510),
        ("ToB HM",1532960944244789480,"TOB_HM",1533159141701451886),
        ("ToA",1532960736437862521,"toa",1571026885293383803),
        ("ToA EM",1532960792150802472,"toa_em",1571026849654382682),
        ("TFA",1561778089141342318,"tfa",1577916989454811240),
    )),
    "pvm": ("PvM Notifications", "Choose which bosses you want LFG pings for.", (
        ("Nightmare",1533161814324543739,"Nightmare",1533162891799433326),
        ("Wildy Content",1533161862617760004,"Wildy_content",1533163308218318918),
        ("GWD",1533161884318961927,"GWD",1533164221661974710),
        ("Nex",1533161954875801862,"Nex",1533163395136884848),
        ("Corp",1533162313350250677,"Corp",1533162972250247188),
        ("Huey",1533162332606173415,"Huey",1533163524858183860),
        ("Yama",1533162351447118038,"Yama",1533163601710546964),
        ("Royal Titans",1534735773297803354,"royal_titans",1534739178158555176),
    )),
    "community": ("Community Notifications", "Choose clan events and Combat Achievement notifications.", (
        ("Events",1541481222113329192,"🎉",None),
        ("Combat Achievements",1533234266648084682,"zukhelm",1533235097514414171),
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
            or role.permissions.administrator or role.permissions.manage_roles
            or role.permissions.manage_guild):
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
        if i.user.id != self.member_id or i.guild_id != GUILD_ID or i.channel_id != CHANNEL:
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
        if i.guild_id != GUILD_ID or i.channel_id != CHANNEL:
            return await i.response.send_message("Use the Assign Roles channel.",ephemeral=True)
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

class NotificationRoles(commands.Cog):
    def __init__(self,bot):
        self.bot=bot
        self.lock=asyncio.Lock()
        self.publish_lock=asyncio.Lock()
    async def cog_load(self):
        for key in GROUPS:
            self.bot.add_view(PublicView(self,key))

    @commands.Cog.listener()
    async def on_ready(self):
        async with self.publish_lock:
            try:
                guild=self.bot.get_guild(GUILD_ID)
                if guild is None:
                    return
                channel=await guild.fetch_channel(CHANNEL)
                if not isinstance(channel,discord.TextChannel) or channel.guild.id != GUILD_ID or channel.id != CHANNEL:
                    raise ValueError("Notification panel destination mismatch")
                for key in GROUPS:
                    role_map(guild,key)
                perms=channel.permissions_for(guild.me)
                if not all(getattr(perms,p,False) for p in ("view_channel","read_message_history","send_messages","embed_links")):
                    raise ValueError("Notification panel permissions unavailable")
                # Never delete or edit MEE6 messages. Recover existing native panels by identity.
                found={}
                async for msg in channel.history(limit=None):
                    for key in GROUPS:
                        if is_native_panel(msg,self.bot.user.id,key):
                            if key in found:
                                raise ValueError("Duplicate native panel; staff review required")
                            found[key]=msg.id
                for key in GROUPS:
                    if key not in found:
                        msg=await channel.send(embed=panel(key),view=PublicView(self,key),
                            silent=True,allowed_mentions=discord.AllowedMentions.none())
                        confirmed=await channel.fetch_message(msg.id)
                        if not is_native_panel(confirmed,self.bot.user.id,key):
                            raise ValueError("Panel readback failed")
                        found[key]=msg.id
                log.info("Novus notification role panels verified channel=%s ids=%s",CHANNEL,found)
            except Exception:
                log.exception("Native notification role panel publication incomplete")

async def setup(bot):
    await bot.add_cog(NotificationRoles(bot))
