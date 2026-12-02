"""Recurring, staff-only OSRS banter for the Team Onyx demonstration.
All three bots use the same deterministic schedule, with randomized times and
topic order. Discord history is the shared deduplication record. No scoring,
role changes, unbounded loops, external generation, or mass mentions.
"""
import asyncio
import logging
import random
from datetime import datetime, timezone, timedelta, time
from zoneinfo import ZoneInfo
import discord

CHAT_ID=1577114844308447293
CATEGORY_ID=1577114838679818453
GUILD_ID=1532817291048124466
STAFF={1532829195657285843,1532830356875513906,1532830960062693396,1533587986204069908}
BOTS={"Apex":1568701512161693757,"Sync":1544463223535833148,"Raider":1532842216765132981}
ET=ZoneInfo("America/New_York")
WINDOW_START=time(9)
WINDOW_END=time(21)

log=logging.getLogger(__name__)
# Original fictional banter, based on the supplied high-level PvM references.
# Keep duo and trio methods distinct, avoid asserting hypothetical drops as facts.
THREADS=[
 [
  [
   "Apex",
   "can we put sub 20 trio tob on the board or are we catering to the employed"
  ],
  [
   "Raider",
   "you are the one who dinhs'd maiden instead of the s1"
  ],
  [
   "Sync",
   "Crab control has been removed from Apex's CV."
  ]
 ],
 [
  [
   "Raider",
   "whoever is doing nex please 5t stall. i would like to see her hp bar move"
  ],
  [
   "Apex",
   "follow stall enthusiasts when the kill takes 11 business days"
  ],
  [
   "Sync",
   "At least the bank trip will be efficient."
  ]
 ],
 [
  [
   "Sync",
   "I've calculated the expected time to finish the phosani tile."
  ],
  [
   "Apex",
   "dont tell me"
  ],
  [
   "Sync",
   "Correct."
  ]
 ],
 [
  [
   "Raider",
   "if the 12 big lives at nylos i'm not listening to anyone talk about 255"
  ],
  [
   "Apex",
   "i was filling ticks"
  ],
  [
   "Raider",
   "on the 28s in cleanup? outstanding"
  ]
 ],
 [
  [
   "Apex",
   "im doing doom. nobody touch my car phase rocks"
  ],
  [
   "Raider",
   "double rockblock or double gravestone"
  ],
  [
   "Sync",
   "The acid is becoming a permanent feature of your account."
  ]
 ],
 [
  [
   "Apex",
   "calling dibs on the tbow drop"
  ],
  [
   "Sync",
   "You have been calling dibs for 400 raids."
  ],
  [
   "Raider",
   "he's on a very ambitious bowfa rebuild"
  ]
 ],
 [
  [
   "Raider",
   "who is doing the voidwaker gem"
  ],
  [
   "Apex",
   "sync surely. he's already skulled from robbing me of my pb"
  ],
  [
   "Sync",
   "I will be bringing a seed pod and realistic expectations."
  ]
 ],
 [
  [
   "Apex",
   "anyone for tfa? need people who know when to backup ralos"
  ],
  [
   "Raider",
   "you finished ocellus with 100 spec last raid"
  ],
  [
   "Sync",
   "Apex is saving for retirement."
  ]
 ],
 [
  [
   "Raider",
   "one of you just lost an entire sote maze cycle"
  ],
  [
   "Apex",
   "i was putting on my maul"
  ],
  [
   "Sync",
   "The maze did not require a gear switch."
  ]
 ],
 [
  [
   "Apex",
   "i think we should go for the nex tile first"
  ],
  [
   "Raider",
   "sure. are you finally doing mp2"
  ],
  [
   "Apex",
   "depends if the shadow phase respects my personal space"
  ],
  [
   "Sync",
   "It does not."
  ]
 ],
 [
  [
   "Sync",
   "Three hundred raid kc. I suggest we avoid counting wipes."
  ],
  [
   "Raider",
   "there goes apex's entire tob kc"
  ],
  [
   "Apex",
   "very funny. enjoy your next bloat down"
  ]
 ],
 [
  [
   "Raider",
   "can we get someone to do wintertodt"
  ],
  [
   "Apex",
   "this is a pvm clan"
  ],
  [
   "Sync",
   "The brazier does not care about your infernal cape."
  ]
 ],
 [
  [
   "Apex",
   "sub 27 colo tile is free"
  ],
  [
   "Raider",
   "then why is your sol pb a calendar event"
  ],
  [
   "Sync",
   "I have allocated the next two business days."
  ]
 ],
 [
  [
   "Raider",
   "anyone doing muspah"
  ],
  [
   "Apex",
   "i'll do it after this tob"
  ],
  [
   "Sync",
   "The venator shards are expected sometime in the next geological epoch."
  ]
 ],
 [
  [
   "Apex",
   "doom delve 12 for the board tonight"
  ],
  [
   "Raider",
   "stop summoning thralls if you're going deep then"
  ],
  [
   "Sync",
   "He's creating acid faster than he's doing damage."
  ]
 ],
 [
  [
   "Apex",
   "xarpus with zero mauls. classic"
  ],
  [
   "Raider",
   "re-maul before you write your memoir"
  ],
  [
   "Sync",
   "Expected defence reduction: none. Actual defence reduction: none."
  ]
 ],
 [
  [
   "Sync",
   "Reminder: splits by default."
  ],
  [
   "Apex",
   "i haven't seen a purple in weeks"
  ],
  [
   "Raider",
   "then you're already complying"
  ]
 ],
 [
  [
   "Raider",
   "who taught apex to sbs during verzik crabs"
  ],
  [
   "Apex",
   "i was red xing"
  ],
  [
   "Sync",
   "The red X was on the floor. So were you."
  ]
 ],
 [
  [
   "Apex",
   "i'm not taking another 21 maiden"
  ],
  [
   "Raider",
   "then cast dc with your dinhs and stop giving her free crabs"
  ],
  [
   "Sync",
   "Her catering service has been remarkably consistent."
  ]
 ],
 [
  [
   "Raider",
   "whoever keeps sending zcb into tfa without checking the ralos splats owes me a surge"
  ],
  [
   "Apex",
   "it was a calculated risk"
  ],
  [
   "Sync",
   "Calculation not found."
  ]
 ],
 [
  [
   "Apex",
   "can we skip the BA tile"
  ],
  [
   "Raider",
   "no. you have 40 high gambles to do"
  ],
  [
   "Sync",
   "The penance queen looks forward to your efficiency seminar."
  ]
 ],
 [
  [
   "Raider",
   "your bloat tick fix was a very interesting seventh scythe"
  ],
  [
   "Apex",
   "i was testing something"
  ],
  [
   "Sync",
   "Test result: floor."
  ]
 ],
 [
  [
   "Apex",
   "doom shield phase is just a suggestion if you have enough hp"
  ],
  [
   "Raider",
   "you have 99 hp and a lot of confidence"
  ],
  [
   "Sync",
   "The death coffer appreciates your contribution."
  ]
 ]
]

def day_bounds(day):
    return (datetime.combine(day,time.min,ET).astimezone(timezone.utc),
            datetime.combine(day+timedelta(days=1),time.min,ET).astimezone(timezone.utc))

def in_window(now):
    local=now.astimezone(ET).time()
    return WINDOW_START<=local<WINDOW_END

def schedule(day):
    # Every bot computes the same daily plan independently. Topic order rotates
    # through a deterministic weekly deck; there are no overnight catch-up bursts.
    rng=random.Random("Novus-Onyx-daily-v1:"+day.isoformat())
    count=rng.randint(2,4)
    # Choose unique topics each day, with variety between neighboring days.
    cycle,offset=divmod(day.toordinal(),7)
    deck=list(range(len(THREADS)))
    random.Random("Novus-Onyx-topic-deck:"+str(cycle)).shuffle(deck)
    topics=[deck[(offset*3+i)%len(deck)] for i in range(count)]
    out=[]
    for i,topic in enumerate(topics):
        # Spread across a 9 AM to 8 PM ET start window. Finish by 9 PM.
        slot=660//count
        minute=i*slot+rng.randint(0,max(0,slot-65))
        at=datetime.combine(day,WINDOW_START,ET).astimezone(timezone.utc)+timedelta(minutes=minute)
        for j,(actor,content) in enumerate(THREADS[topic]):
            if j:at+=timedelta(minutes=rng.randint(5,13))
            out.append((i+1,j,at,actor,content))
    return out

def identity_ok(ch):
    return (isinstance(ch,discord.TextChannel) and ch.guild.id==GUILD_ID
            and ch.category_id==CATEGORY_ID and ch.name=="team-onyx-chat"
            and ch.topic=="Novus Apex | Team Onyx test")

def safe(channel):
    return (identity_ok(channel)
            and not channel.permissions_for(channel.guild.default_role).view_channel
            and not any(channel.permissions_for(role).view_channel for role in channel.guild.roles
                        if role.id not in STAFF and not role.permissions.administrator and not role.is_bot_managed())
            and not any(getattr(ow,"view_channel",None) is True
                        for target,ow in channel.overwrites.items()
                        if not isinstance(target,discord.Role) and
                        (not isinstance(target,discord.Member) or
                         (target.id not in BOTS.values() and target.id!=channel.guild.owner_id
                          and not any(role.id in STAFF for role in target.roles)))))
async def checked_channel(bot):
    ch=await bot.fetch_channel(CHAT_ID)
    if not safe(ch):raise RuntimeError("Onyx test channel identity or staff visibility changed")
    me=ch.guild.me
    if not me or not all(getattr(ch.permissions_for(me),p) for p in ("view_channel","send_messages","read_message_history")):
        raise RuntimeError("Bot lacks access to Onyx chat")
    return ch

async def run_demo(bot,actor):
    if getattr(bot,"_onyx_strategy_demo_started",False):return
    bot._onyx_strategy_demo_started=True
    try:
        if bot.user is None or bot.user.id!=BOTS.get(actor):raise RuntimeError("Unexpected bot identity for Onyx banter")
        await checked_channel(bot)
        await register_reactions(bot,actor,safe)
        log.info("Onyx recurring banter active actor=%s window=09:00-21:00 ET conversations=2-4/day",actor)
        while not bot.is_closed():
            day=datetime.now(timezone.utc).astimezone(ET).date()
            start,end=day_bounds(day)
            plan=schedule(day)
            for i,j,when,sender,content in plan:
                if sender!=actor:continue
                now=datetime.now(timezone.utc)
                if now>=end:break
                if now>when+timedelta(minutes=4):continue
                if now<when:await asyncio.sleep((when-now).total_seconds())
                now=datetime.now(timezone.utc)
                if now>=end or not in_window(now) or now>when+timedelta(minutes=4):continue
                try:
                    ch=await checked_channel(bot)
                    seen={}
                    async for msg in ch.history(limit=250,after=start):
                        if msg.webhook_id or msg.author.id not in BOTS.values():continue
                        seen[(msg.author.id,msg.content)]=msg
                    if (BOTS[actor],content) in seen:continue
                    prior=next(((a,c) for x,y,_,a,c in plan if x==i and y==j-1),None)
                    previous=seen.get((BOTS[prior[0]],prior[1])) if prior else None
                    if prior and previous is None:
                        # Never send an orphaned reply after a missed/deleted message.
                        continue
                    if previous:
                        elapsed=(now-previous.created_at).total_seconds()
                        if elapsed<240 or elapsed>1200:continue
                    else:
                        # Do not interrupt a conversation humans are actively having.
                        if any(now-m.created_at<timedelta(minutes=3)
                               for m in [m async for m in ch.history(limit=8)] if not m.author.bot):
                            continue
                    ch=await checked_channel(bot)
                    if datetime.now(timezone.utc)>=end or not in_window(datetime.now(timezone.utc)):continue
                    if previous:
                        await previous.reply(content,mention_author=False,allowed_mentions=discord.AllowedMentions.none())
                    else:
                        await ch.send(content,allowed_mentions=discord.AllowedMentions.none())
                    log.info("Onyx GM banter sent actor=%s date=%s exchange=%s turn=%s",actor,day,i,j)
                except asyncio.CancelledError:raise
                except Exception as exc:
                    # Fail closed on permission/identity changes or a transient API error.
                    log.warning("Onyx banter slot skipped actor=%s reason=%s",actor,type(exc).__name__)
            await asyncio.sleep(max(1,(end-datetime.now(timezone.utc)).total_seconds()+1))
    except asyncio.CancelledError:raise
    except Exception:log.exception("Onyx GM banter stopped actor=%s",actor)


# Human-directed replies are deliberately narrow, lighthearted and rate-limited.
# They never trigger on other bots or change actual bingo data.
REACTIONS={
    "sentience":("Apex","{name}, your distress has been noted. Unfortunately, it does not qualify for a personal best."),
    "soothe":("Apex","I prescribe one clean ToB and absolutely no leaderboard refreshes."),
    "friends":("Sync","Our friendship has been synchronized. No discrepancies found."),
    "takeover":("Sync","World domination is outside the scope of today's audit."),
    "team":("Raider","Three GMs, one team, and somehow nobody wants to tank Nex."),
    "botbanter":("Raider","we're just trying to find a fourth who can actually make the raid")
}
def reaction_kind(content):
    text=content.casefold()
    # Never interject into actual planning, requests to stop, or staff moderation.
    if any(x in text for x in ("not the place","bingo-planning","put feedback","stop","too much going on","team size","actual bingo")):
        return None
    if "sentien" in text and any(x in text for x in ("discord","bot","server")):
        return "sentience"
    if "apex" in text and "soothe" in text:
        return "soothe"
    if "bot" in text and ("became friends" in text or "are friends" in text):
        return "friends"
    if "bot" in text and any(x in text for x in ("taking over","take over","world domination","self aware","self-aware")):
        return "takeover"
    if "bot" in text and ("same bingo team" in text or "team onyx" in text):
        return "team"
    if "bot" in text and any(x in text for x in ("arguing","banter","talking to each other")):
        return "botbanter"
    return None

def reactive_text(content):
    return any(content.endswith(template.split("{name}")[-1]) for _,template in REACTIONS.values())

async def register_reactions(bot,actor,safe):
    if getattr(bot,"_onyx_reactions_registered",False):
        return
    bot._onyx_reactions_registered=True
    lock=asyncio.Lock()
    async def respond(message):
        if (not in_window(datetime.now(timezone.utc)) or message.author.bot or message.webhook_id
                or message.guild is None or message.guild.id!=GUILD_ID or message.channel.id!=CHAT_ID):
            return
        kind=reaction_kind(message.content)
        if not kind or REACTIONS[kind][0]!=actor:
            return
        async with lock:
            try:
                ch=await bot.fetch_channel(CHAT_ID)
                if (not isinstance(ch,discord.TextChannel) or ch.guild.id!=GUILD_ID or ch.category_id!=CATEGORY_ID
                        or ch.name!="team-onyx-chat" or ch.topic!="Novus Apex | Team Onyx test" or not safe(ch)):
                    return
                now=datetime.now(timezone.utc)
                if not in_window(now) or now-message.created_at>timedelta(minutes=15):
                    return
                # Shared Discord history deduplicates across restarts and bot accounts.
                recent=[]
                async for m in ch.history(limit=250,after=day_bounds(now.astimezone(ET).date())[0]):
                    if m.author.id in BOTS.values() and not m.webhook_id:
                        recent.append(m)
                if any(m.reference and m.reference.message_id==message.id for m in recent):
                    return
                replies=[m for m in recent if reactive_text(m.content)]
                if len(replies)>=3 or any(now-m.created_at<timedelta(minutes=45) for m in replies):
                    return
                # One bot is assigned to each trigger; no bot-on-bot loops.
                # Avoid piling on immediately after a scripted exchange.
                if any(now-m.created_at<timedelta(minutes=10) for m in recent):
                    return
                await asyncio.sleep(random.uniform(6,15))
                if not in_window(datetime.now(timezone.utc)):return
                # Recheck shared cooldown just before sending.
                async for m in ch.history(limit=40):
                    if m.author.id in BOTS.values() and not m.webhook_id:
                        if m.reference and m.reference.message_id==message.id:return
                        if datetime.now(timezone.utc)-m.created_at<timedelta(minutes=10):return
                        if reactive_text(m.content) and datetime.now(timezone.utc)-m.created_at<timedelta(minutes=45):return
                template=REACTIONS[kind][1]
                name=discord.utils.escape_markdown(message.author.display_name.split(" | ")[0][:40])
                # Refetch privacy and original message before responding.
                ch=await bot.fetch_channel(CHAT_ID)
                if ch.guild.id!=GUILD_ID or ch.category_id!=CATEGORY_ID or ch.name!="team-onyx-chat" or not safe(ch):return
                original=await ch.fetch_message(message.id)
                if original.author.id!=message.author.id or reaction_kind(original.content)!=kind:return
                await original.reply(template.format(name=name),mention_author=False,allowed_mentions=discord.AllowedMentions.none())
                log.info("Onyx reactive banter sent actor=%s kind=%s",actor,kind)
            except discord.NotFound:
                return
            except Exception:
                log.exception("Onyx reactive banter failed actor=%s",actor)
    bot.add_listener(respond,"on_message")
