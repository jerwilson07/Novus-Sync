"""Private, bounded OSRS banter for the Team Onyx demonstration.
All three bots use the same deterministic schedule, with randomized times and
topic order. Discord history is the shared deduplication record. No scoring,
role changes, unbounded loops, external generation, or mass mentions.
"""
import asyncio
import logging
import random
from datetime import datetime, timezone, timedelta
import discord

CHAT_ID=1577114844308447293
CATEGORY_ID=1577114838679818453
GUILD_ID=1532817291048124466
STAFF={1532829195657285843,1532830356875513906,1532830960062693396,1533587986204069908}
BOTS={"Apex":1568701512161693757,"Sync":1544463223535833148,"Raider":1532842216765132981}
START=datetime(2026,12,1,6,17,tzinfo=timezone.utc)
END=datetime(2026,12,2,0,0,tzinfo=timezone.utc)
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

def schedule():
    # A few brief conversations spread across the local workday.
    # No replay of the already posted overnight preview.
    rng=random.Random("Novus-Onyx-2026-12-01-casual-v4")
    topics=rng.sample(range(len(THREADS)),5)
    out=[]
    reply_rng=random.Random("Novus-Onyx-2026-12-01-reply-spacing-v1")
    for i,topic in enumerate(topics):
        at=datetime(2026,12,1,13,30,tzinfo=timezone.utc)+timedelta(minutes=i*125+rng.randint(0,50))
        for j,(actor,content) in enumerate(THREADS[topic]):
            if j:
                rng.randint(30,105)  # Preserve original topic start times.
                at+=timedelta(minutes=reply_rng.randint(8,24))
            out.append((i+1,j,at,actor,content))
    return out

async def run_demo(bot,actor):
    if getattr(bot,"_onyx_strategy_demo_started",False):return
    bot._onyx_strategy_demo_started=True
    try:
        if datetime.now(timezone.utc)>=END:return
        if bot.user is None or bot.user.id!=BOTS.get(actor):raise RuntimeError("Unexpected bot identity for Onyx banter")
        ch=await bot.fetch_channel(CHAT_ID)
        if not isinstance(ch,discord.TextChannel) or ch.guild.id!=GUILD_ID or ch.category_id!=CATEGORY_ID or ch.name!="team-onyx-chat" or ch.topic!="Novus Apex | Team Onyx test":
            raise RuntimeError("Unexpected Onyx chat identity")
        def safe(channel):
            return not channel.permissions_for(channel.guild.default_role).view_channel and not any(channel.permissions_for(role).view_channel for role in channel.guild.roles if role.id not in STAFF and not role.permissions.administrator and not role.is_bot_managed()) and not any(getattr(ow,"view_channel",None) is True for target,ow in channel.overwrites.items() if isinstance(target,discord.Member) and target.id not in BOTS.values())
        if not safe(ch):raise RuntimeError("Onyx demo chat is not staff-only")
        me=ch.guild.me
        if not me or not all(getattr(ch.permissions_for(me),p) for p in ("view_channel","send_messages","read_message_history")):raise RuntimeError("Bot lacks access to Onyx chat")
        await register_reactions(bot,actor,safe)
        plan=schedule()
        for i,j,when,sender,content in plan:
            if sender!=actor:continue
            now=datetime.now(timezone.utc)
            if now>=END:return
            # Do not replay missed workday slots after a restart; allow initial preview
            # to run once even if deployments take a few minutes.
            grace=timedelta(minutes=20 if i==0 else 5)
            if now>when+grace:continue
            if now<when:await asyncio.sleep((when-now).total_seconds())
            if datetime.now(timezone.utc)>=END:return
            # Refetch and validate permissions before every message. History is shared
            # across bots and survives deployments, so no duplicate bursts on restart.
            ch=await bot.fetch_channel(CHAT_ID)
            if ch.guild.id!=GUILD_ID or ch.category_id!=CATEGORY_ID or ch.name!="team-onyx-chat" or not safe(ch):return
            own=None; previous=None; seen={}
            prior=next(((a,c) for x,y,_,a,c in plan if x==i and y==j-1),None)
            async for msg in ch.history(limit=250,after=START):
                if msg.webhook_id or msg.author.id not in BOTS.values():continue
                seen[(msg.author.id,msg.content)]=msg
            own=seen.get((BOTS[actor],content))
            if own:continue
            if prior:
                previous=seen.get((BOTS[prior[0]],prior[1]))
                # A late deployment may mean the previous speaker hasn't started.
                # Wait at most two minutes, then skip instead of sending orphan replies.
                for _ in range(12):
                    if previous:break
                    await asyncio.sleep(10)
                    async for msg in ch.history(limit=100,after=START):
                        if msg.author.id==BOTS[prior[0]] and msg.content==prior[1] and not msg.webhook_id:
                            previous=msg;break
                if previous is None:continue
                if datetime.now(timezone.utc)>=END:return
                # Preserve natural spacing even after a delayed deployment.
                elapsed=(datetime.now(timezone.utc)-previous.created_at).total_seconds()
                if elapsed<480:await asyncio.sleep(480-elapsed)
                if datetime.now(timezone.utc)>=END:return
                ch=await bot.fetch_channel(CHAT_ID)
                if ch.guild.id!=GUILD_ID or ch.category_id!=CATEGORY_ID or ch.name!="team-onyx-chat" or not safe(ch):return
                await previous.reply(content,mention_author=False,allowed_mentions=discord.AllowedMentions.none())
            else:
                await ch.send(content,allowed_mentions=discord.AllowedMentions.none())
            log.info("Onyx GM banter sent actor=%s exchange=%s turn=%s",actor,i+1,j+1)
        log.info("Onyx GM banter finished actor=%s",actor)
    except asyncio.CancelledError:raise
    except Exception:log.exception("Onyx GM banter stopped actor=%s",actor)

# Human-directed replies are deliberately narrow, lighthearted and time-bounded.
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
    async def respond(message,catchup=False):
        if (datetime.now(timezone.utc)>=END or message.author.bot or message.webhook_id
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
                if now>=END or now-message.created_at>timedelta(minutes=15):
                    return
                # Shared Discord history deduplicates across restarts and bot accounts.
                recent=[]
                async for m in ch.history(limit=250,after=START):
                    if m.author.id in BOTS.values() and not m.webhook_id:
                        recent.append(m)
                if any(m.reference and m.reference.message_id==message.id for m in recent):
                    return
                replies=[m for m in recent if reactive_text(m.content)]
                if len(replies)>=6 or any(now-m.created_at<timedelta(minutes=10) for m in replies):
                    return
                # One bot is assigned to each trigger; no bot-on-bot loops.
                # Avoid piling on immediately after a scripted exchange.
                if not catchup and any(now-m.created_at<timedelta(minutes=2) for m in recent):
                    return
                if not catchup:
                    await asyncio.sleep(random.uniform(4,12))
                    if datetime.now(timezone.utc)>=END:return
                    # Recheck shared cooldown just before sending.
                    async for m in ch.history(limit=40):
                        if m.author.id in BOTS.values() and not m.webhook_id:
                            if m.reference and m.reference.message_id==message.id:return
                            if reactive_text(m.content) and datetime.now(timezone.utc)-m.created_at<timedelta(minutes=10):return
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
    # Council specifically approved the recent sentience joke; recover only
    # that single prompt on initial deployment, never replay other chat.
    if actor=="Apex":
        try:
            ch=await bot.fetch_channel(CHAT_ID)
            if ch.guild.id==GUILD_ID and ch.category_id==CATEGORY_ID and safe(ch):
                async for message in ch.history(limit=40,after=datetime.now(timezone.utc)-timedelta(minutes=15)):
                    if not message.author.bot and "this discord is gaining sentience" in message.content.casefold():
                        await respond(message,catchup=True)
                        break
        except Exception:
            log.exception("Onyx sentience catchup unavailable")
