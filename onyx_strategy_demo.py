"""One-time, scripted mock Team Onyx conversation. No scoring or role changes."""
import asyncio
import logging
import discord

CHAT_ID=1577114844308447293
CATEGORY_ID=1577114838679818453
GUILD_ID=1532817291048124466
STAFF={1532829195657285843,1532830356875513906,1532830960062693396,1533587986204069908}
STEPS=[["Apex","**Team Onyx | Mock strategy session**\nAlright, 145 imaginary points on the board. Voidwaker and Muspah next. I've already opened a spreadsheet about it. Nobody panic."],["Sync","I've checked the imaginary roster. Ten players, zero excuses. Please submit your proof or Apex will start auditing you in your sleep."],["Raider","I'll organize the raid teams. Six-man 450 ToA, anyone? And no, 'one quick raid' at 2 AM is not a recognized time commitment."],["Apex","I've identified a serious strategic problem: tile 17 is Barbarian Assault. My official recommendation is to pretend we cannot read."],["Sync","Roclave's Hell has been noted. In this mock strategy, zero volunteers have signed up. Remarkable consistency."],["Raider","Fine. We'll go for purples instead. If someone gets spooned a megarare on day one, I expect an immediate apology to the rest of us."]]
log=logging.getLogger(__name__)

async def run_demo(bot,actor):
    if getattr(bot,"_onyx_strategy_demo_started",False):
        return
    bot._onyx_strategy_demo_started=True
    try:
        ch=await bot.fetch_channel(CHAT_ID)
        if not isinstance(ch,discord.TextChannel) or ch.guild.id!=GUILD_ID or ch.category_id!=CATEGORY_ID or ch.name!="team-onyx-chat" or ch.topic!="Novus Apex | Team Onyx test":
            raise RuntimeError("Unexpected Team Onyx chat identity")
        if ch.permissions_for(ch.guild.default_role).view_channel or any(ch.permissions_for(role).view_channel for role in ch.guild.roles if role.id not in STAFF and not role.permissions.administrator and not role.is_bot_managed()):
            raise RuntimeError("Team Onyx chat is not private")
        me=ch.guild.me
        if not me or not all(getattr(ch.permissions_for(me),p) for p in ("view_channel","send_messages","read_message_history")):
            raise RuntimeError("Bot lacks access to the private test chat")
        # Script only: no event listeners, no user input, no unbounded bot replies.
        for _ in range(120):
            seen=set()
            async for msg in ch.history(limit=100):
                if not msg.author.bot or msg.webhook_id:
                    continue
                for idx,(sender,content) in enumerate(STEPS):
                    if msg.content==content and msg.author.name.casefold()==("Novus "+sender).casefold():
                        seen.add(idx)
            if all(idx in seen for idx,(sender,_) in enumerate(STEPS) if sender==actor):
                log.info("Onyx mock strategy complete actor=%s",actor)
                return
            next_idx=next((idx for idx in range(len(STEPS)) if idx not in seen),None)
            if next_idx is not None and STEPS[next_idx][0]==actor:
                await ch.send(STEPS[next_idx][1],allowed_mentions=discord.AllowedMentions.none())
                log.info("Onyx mock strategy message sent actor=%s step=%s",actor,next_idx+1)
            await asyncio.sleep(5)
        log.warning("Onyx mock strategy stopped after bounded wait actor=%s",actor)
    except Exception:
        log.exception("Onyx mock strategy not completed actor=%s",actor)
