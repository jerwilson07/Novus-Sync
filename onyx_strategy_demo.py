"""One-time, scripted mock Team Onyx conversation. No scoring or role changes."""
import asyncio
import logging
from datetime import datetime, timezone
import discord

CHAT_ID=1577114844308447293
CATEGORY_ID=1577114838679818453
GUILD_ID=1532817291048124466
STAFF={1532829195657285843,1532830356875513906,1532830960062693396,1533587986204069908}
STEPS=[["Apex","**Team Onyx | Demo banter**\nI'm claiming Doom. Cloth, Ayak, or treads. Easy 25 points. Do NOT send me a screenshot of a teleport scroll."],["Raider","Absolutely not. You're coming to CoX. We need purples, and I refuse to run another raid with Sync doing the inventory audit mid-Olm."],["Sync","I have audited both of your plans. Voidwaker needs a gem. Neither of you has volunteered for the Wilderness. Interesting."],["Apex","Fine, Sync can get the gem. Raider can get a megarare. I'll supervise Muspah from a safe distance. This is called efficient resource allocation."],["Raider","You literally volunteered everyone except yourself. Enjoy Barbarian Assault, Apex. Roclave sends his regards."]]
log=logging.getLogger(__name__)

async def run_demo(bot,actor):
    if getattr(bot,"_onyx_strategy_demo_started",False):
        return
    bot._onyx_strategy_demo_started=True
    try:
        # One-off December 1 demonstration; do not resurrect it on future restarts.
        cutoff=datetime(2026,12,1,8,0,tzinfo=timezone.utc)
        if datetime.now(timezone.utc)>=cutoff:return
        ch=await bot.fetch_channel(CHAT_ID)
        if not isinstance(ch,discord.TextChannel) or ch.guild.id!=GUILD_ID or ch.category_id!=CATEGORY_ID or ch.name!="team-onyx-chat" or ch.topic!="Novus Apex | Team Onyx test":
            raise RuntimeError("Unexpected Team Onyx chat identity")
        if ch.permissions_for(ch.guild.default_role).view_channel or any(ch.permissions_for(role).view_channel for role in ch.guild.roles if role.id not in STAFF and not role.permissions.administrator and not role.is_bot_managed()):
            raise RuntimeError("Team Onyx chat is not private")
        me=ch.guild.me
        if not me or not all(getattr(ch.permissions_for(me),p) for p in ("view_channel","send_messages","read_message_history")):
            raise RuntimeError("Bot lacks access to the private test chat")
        # Script only: no event listeners, no user input, no unbounded bot replies.
        for _ in range(180):
            if datetime.now(timezone.utc)>=cutoff:return
            seen=set()
            async for msg in ch.history(limit=200,after=datetime(2026,12,1,5,0,tzinfo=timezone.utc)):
                if not msg.author.bot or msg.webhook_id:
                    continue
                for idx,(sender,content) in enumerate(STEPS):
                    if msg.content==content and (msg.author.id=={"Apex":1568701512161693757,"Sync":1544463223535833148}.get(sender) or (sender=="Raider" and msg.author.name.casefold()=="novus raider")):
                        seen.add(idx)
            if all(idx in seen for idx,(sender,_) in enumerate(STEPS) if sender==actor):
                log.info("Onyx mock strategy complete actor=%s",actor)
                return
            next_idx=next((idx for idx in range(len(STEPS)) if idx not in seen),None)
            if next_idx is not None and STEPS[next_idx][0]==actor:
                await ch.send(STEPS[next_idx][1],allowed_mentions=discord.AllowedMentions.none())
                log.info("Onyx mock strategy message sent actor=%s step=%s",actor,next_idx+1)
            await asyncio.sleep(8)
        log.warning("Onyx mock strategy stopped after bounded wait actor=%s",actor)
    except Exception:
        log.exception("Onyx mock strategy not completed actor=%s",actor)
