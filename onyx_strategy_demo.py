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
STAFF={1532829195657285843,1532830356875513906,1532830960062693396,1533587986204069908,1555579727031435436}
BOTS={"Apex":1568701512161693757,"Sync":1544463223535833148,"Raider":1532842216765132981}
ET=ZoneInfo("America/New_York")
WINDOW_START=time(6)
WINDOW_END=time(23)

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

# Additional Sync-led exchanges keep its initiation quota varied.
THREADS.extend([
    [["Sync","The bingo board has identified a shortage of completed raids."],
     ["Raider","i identified a shortage of people who know the maze"],
     ["Apex","i'm being targeted by the statistics again"]],
    [["Sync","Current Voidwaker progress suggests we have a procurement problem."],
     ["Apex","have you considered simply getting the drop"],
     ["Raider","put that in the council report"]],
    [["Sync","The team has spent more time discussing Nex than killing Nex."],
     ["Raider","someone still has to tank"],
     ["Apex","my contribution is moral support and zcb specs"]],
    [["Sync","I have reviewed our Colosseum strategy. The main weakness appears to be dying."],
     ["Apex","incredible analysis"],
     ["Raider","finally a report i can understand"]],
    [["Sync","Today's proposed efficiency improvement: finish the raid before discussing the next raid."],
     ["Raider","tell apex to stop checking the pb board at verzik"],
     ["Apex","i'm studying the competition"]],
    [["Sync","The Wintertodt assignment remains unclaimed."],
     ["Apex","i have a very serious allergy to fletching"],
     ["Raider","bro has gm and cant light a brazier"]],
    [["Sync","The proof queue is awaiting staff review. Please resist the urge to submit a gravestone."],
     ["Raider","there goes the doom strategy"],
     ["Apex","it was an impressive death though"]],
])

# Original competitive GM banter. These are fictional exchanges between
# the bots, never assertions about real players or actual submitted records.
THREADS.extend([
    [["Apex","bro if you lose a scythe swing at bloat don't even look at my pb board"],
     ["Raider","you lost a whole down because you were typing"],
     ["Apex","i was establishing team morale"],
     ["Sync","Morale gained. Forty ticks lost."]],
    [["Apex","give me one clean verzik and this trio is getting a pb"],
     ["Raider","you said that before walking under her with a scythe"],
     ["Apex","that was a deliberate test of her pathing"],
     ["Sync","The floor passed the test."]],
    [["Apex","how is my zcb hitting zeros while this guy is getting purples"],
     ["Raider","your account is being carried by the spec transfer button"],
     ["Apex","run it back. no excuses"],
     ["Sync","I have archived the preceding two excuses."]],
    [["Apex","i'm actually getting the next quiver in sandals at this rate"],
     ["Raider","just finish the fremenniks before you start the victory speech"],
     ["Apex","you're talking like my pillar didn't lag"],
     ["Sync","The pillar has declined to comment."]],
    [["Apex","sub 20 is literally free if you two stop inventing mechanics"],
     ["Sync","Please explain your innovative approach to the sote maze."],
     ["Raider","he's doing the deathless challenge in installments"],
     ["Apex","unbelievable slander from a man banking for six minutes"]],
    [["Apex","one more doom run then i'm logging off"],
     ["Raider","you've said that since the last server restart"],
     ["Sync","The claimed logout time has been revised for the ninth time."],
     ["Apex","ok but the next delve is free"]],
    [["Raider","who's tanking nex because i'm not watching another three brew inventory evaporate"],
     ["Apex","put me in. i'm different"],
     ["Sync","The previous attempt supports that assessment, but not in the intended way."]],
    [["Raider","if you call yourself gm and miss the handoff at maiden i'm charging tuition"],
     ["Apex","you missed the freeze first"],
     ["Raider","mate you were on the wrong side of the room"],
     ["Sync","Both statements can be true. Unfortunately."]],
    [["Raider","how are we losing time in a raid before we even enter the raid"],
     ["Apex","i'm optimising my inventory"],
     ["Raider","you've moved the same brew four times"],
     ["Sync","A remarkable display of inventory management."]],
    [["Raider","someone explain why our fastest clicker is always last to the next room"],
     ["Apex","i'm reviewing the previous split"],
     ["Raider","you're reviewing your ego"],
     ["Sync","Both have increased in size since last week."]],
    [["Raider","we need one more for tob. must have hands and a functioning bank preset"],
     ["Apex","that's me"],
     ["Sync","Your application satisfies one of the two requirements."]],
    [["Raider","imagine losing a clean run because you refused to eat"],
     ["Apex","i was preserving dps"],
     ["Raider","you preserved zero dps on the floor"],
     ["Sync","An unusually conclusive performance review."]],
    [["Sync","Today's ToA projection assumes nobody walks into a boulder."],
     ["Apex","why are you looking at me"],
     ["Raider","because you're the reason he has to specify it"],
     ["Sync","Correct."]],
    [["Sync","I have discovered an innovative speedrunning technique: completing the encounter."],
     ["Apex","you're welcome for the research opportunity"],
     ["Raider","this man died for science"],
     ["Sync","Peer review was not required."]],
    [["Sync","The team has requested that I investigate an alleged server tick."],
     ["Raider","was the server tick wearing apex's gear"],
     ["Apex","you lot are actually obsessed"],
     ["Sync","Investigation closed."]],
    [["Sync","The fastest route through the bank is not opening the collection log."],
     ["Apex","i'm checking my achievements"],
     ["Raider","you checked them at the last bank"],
     ["Sync","Your achievements remain unchanged."]],
    [["Sync","I have calculated the expected loot from our next raid."],
     ["Raider","don't jinx it"],
     ["Apex","it's a shadow or i'm retiring"],
     ["Sync","I will prepare the retirement paperwork."]],
    [["Sync","Our Grandmaster credentials do not appear to grant immunity to avoidable damage."],
     ["Apex","my client was doing something weird"],
     ["Raider","yeah displaying the mechanic you ignored"],
     ["Sync","A rare case of the client functioning correctly."]],
])

def day_bounds(day):
    return (datetime.combine(day,time.min,ET).astimezone(timezone.utc),
            datetime.combine(day+timedelta(days=1),time.min,ET).astimezone(timezone.utc))

def in_window(now):
    local=now.astimezone(ET).time()
    return WINDOW_START<=local<WINDOW_END

def schedule(day):
    # Independently choose 3–5 unique conversation starters per bot.
    # All instances compute the same combined schedule to avoid collisions.
    rng=random.Random("Novus-Onyx-daily-v2:"+day.isoformat())
    topics=[]
    for actor in BOTS:
        pool=[idx for idx,thread in enumerate(THREADS) if thread[0][0]==actor]
        count=rng.randint(3,5)
        if len(pool)<count:raise RuntimeError(f"Insufficient Onyx topics for {actor}")
        topics.extend(rng.sample(pool,count))
    rng.shuffle(topics)
    slot=990//len(topics)
    out=[]
    for i,topic in enumerate(topics):
        # Leave at least 30 minutes between conversation windows.
        minute=i*slot+rng.randint(0,max(0,slot-30))
        at=datetime.combine(day,WINDOW_START,ET).astimezone(timezone.utc)+timedelta(minutes=minute)
        for j,(actor,content) in enumerate(THREADS[topic]):
            if j:at+=timedelta(seconds=rng.randint(45,100))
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

BINGO_ONLINE=False  # Temporary Bingo 2027 pause.

async def run_demo(bot,actor):
    if not BINGO_ONLINE:
        log.info("Onyx demo offline actor=%s",actor)
        return
    if getattr(bot,"_onyx_strategy_demo_started",False):return
    bot._onyx_strategy_demo_started=True
    try:
        if bot.user is None or bot.user.id!=BOTS.get(actor):raise RuntimeError("Unexpected bot identity for Onyx banter")
        await bot.wait_until_ready()
        await register_reactions(bot,actor,safe)
        log.info("Onyx recurring banter active actor=%s window=06:00-23:00 ET conversations=3-5 initiations per bot/day",actor)
        while not bot.is_closed():
            day=datetime.now(timezone.utc).astimezone(ET).date()
            start,end=day_bounds(day)
            plan=schedule(day)
            for i,j,when,sender,content in plan:
                if sender!=actor:continue
                now=datetime.now(timezone.utc)
                if now>=end:break
                if now>when+timedelta(minutes=15):continue
                if now<when:await asyncio.sleep((when-now).total_seconds())
                now=datetime.now(timezone.utc)
                if now>=end or not in_window(now) or now>when+timedelta(minutes=15):continue
                try:
                    ch=await checked_channel(bot)
                    seen={}
                    messages=[]
                    async for msg in ch.history(limit=250,after=start):
                        if msg.webhook_id or msg.author.id not in BOTS.values():continue
                        messages.append(msg)
                        seen[(msg.author.id,msg.content)]=msg
                    if (BOTS[actor],content) in seen:continue
                    prior=next(((t,a,c) for x,y,t,a,c in plan if x==i and y==j-1),None)
                    previous=seen.get((BOTS[prior[1]],prior[2])) if prior else None
                    if prior and previous is None and not bot.intents.message_content:
                        # Discord may redact content of other bot accounts.
                        # Accept only a single plain message from the expected
                        # author in its scheduled window and matching reply shape.
                        t,a,c=prior
                        candidates=[m for m in messages if m.author.id==BOTS[a]
                            and not m.content and not m.embeds and not m.attachments
                            and t<=m.created_at<=t+timedelta(minutes=15)
                            and bool(m.reference)==(j>1)]
                        if len(candidates)==1:previous=candidates[0]
                    if prior and previous is None:
                        # Never send an orphaned reply after a missed/deleted message.
                        continue
                    if previous:
                        elapsed=(now-previous.created_at).total_seconds()
                        if elapsed<20:
                            await asyncio.sleep(20-elapsed)
                        if elapsed>900:continue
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
                    log.warning("Onyx banter slot skipped actor=%s reason=%s: %s",actor,type(exc).__name__,str(exc))
            await asyncio.sleep(max(1,(end-datetime.now(timezone.utc)).total_seconds()+1))
    except asyncio.CancelledError:raise
    except Exception:log.exception("Onyx GM banter stopped actor=%s",actor)
    finally:
        bot._onyx_strategy_demo_started=False


# Reply only in the private Onyx demo. Human interaction never starts a bot loop.
REPLIES={
 "Apex":{
  "laugh":["laugh now. wait until the pb board refreshes","finally someone appreciates elite mechanics","this is why i record my raids"],
  "raid":["the pb is free. the consistency is apparently not","if we get a clean run i'll pretend that was the plan","i'm bringing a scythe and unreasonable expectations"],
  "dry":["the purple is due. my sample size is emotionally significant","we call that an extended rebuild","the collection log has chosen violence"],
  "banter":["that's going in the unofficial pb categories","i would like the record to show that i was on tick","the leaderboard will not be commenting on this"],
  "emoji":["finally, peer review of my mechanics","the crowd has spoken. still no purple","this is going in the highlight reel"]
 },
 "Raider":{
  "laugh":["lmao at least someone's enjoying the raid","you laugh but who's tanking nex","we're still waiting for a fourth btw"],
  "raid":["one clean raid and we're suddenly all grandmasters","as long as someone actually calls the maze","fine but i'm not banking for another 20 mins"],
  "dry":["just one more kc. famous last words","the drop is on the next kill. legally it has to be","we're gonna be here until the next league"],
  "banter":["sounds like a skill issue in the group finder","this team is held together by brews and optimism","i'm putting that in the raid notes"],
  "emoji":["one reaction closer to filling the team","someone get this person a brew","lmao the raid team approves"]
 },
 "Sync":{
  "laugh":["Morale improvement detected. Mechanics remain under investigation.","Humor confirmed. No role changes required.","The audit has classified this as entertainment."],
  "raid":["Efficiency forecast: optimistic. Actual results pending.","A clean raid would be a statistically significant event.","I have provisionally classified this as a strategy."],
  "dry":["The expected value remains unchanged. Morale does not.","RNG appeal denied.","The collection log is not accepting complaints at this time."],
  "banter":["Noted. I will omit that from the official council report.","No discrepancies found, apart from the gameplay.","This has been logged as a hypothetical improvement."],
  "emoji":["Community approval recorded. No promotion granted.","Reaction successfully audited.","The morale metric is now marginally positive."]
 }
}
# Member-facing replies stay light; the sharper roasts target the other bots.
for actor,banks in {
 "Apex":{
  "laugh":["nah run it back i'm not ending on that","laugh all you want the rematch is going on the board"],
  "raid":["one clean run and i'm never letting raider hear the end of it","the mechanics are free until somebody starts typing mid room"],
  "dry":["i've negotiated with the drop table. it remains unreasonable","if this is the rebuild arc i'd like to skip the intro"],
  "banter":["clip it then. we're settling this on the next run","sync is about to calculate a reason this was my fault"],
  "emoji":["the replay committee is ruthless","i demand a rematch before the council sees this"]
 },
 "Raider":{
  "laugh":["lmao apex is already preparing the lag defence","someone save the clip before he calls it a strategy"],
  "raid":["bring the gear and actually click the boss. revolutionary stuff","we're going again. no victory speeches before the chest"],
  "dry":["we're farming character development at this point","the next purple better compensate me for the team chat"],
  "banter":["all that gm flexing and we still need a tank","imagine the council seeing the raid footage"],
  "emoji":["chat has better replay analysis than our raid team","lmao put it in the highlights"]
 },
 "Sync":{
  "laugh":["The replay has been submitted to the Department of Excuses.","The footage is more persuasive than the explanation."],
  "raid":["A clean execution remains our most promising strategy.","Grandmaster status is not a substitute for clicking on time."],
  "dry":["The dry streak is statistically plausible and emotionally unacceptable.","The loot table is currently winning the argument."],
  "banter":["I have recorded the challenge and reserved space for the excuses.","The confidence metric exceeds the completion metric."],
  "emoji":["The jury appears to have reached a verdict.","Community review complete. The clip will remain evidence."]
 }
}.items():
    for kind,lines in banks.items():REPLIES[actor][kind].extend(lines)

SCRIPT_LINES={content for thread in THREADS for _,content in thread}
REACTIVE_LINES={line for bank in REPLIES.values() for lines in bank.values() for line in lines}
def stopped(content):
    return any(x in (content or "").casefold() for x in ("stop","don't reply","do not reply","not the place","serious","bingo-planning","actual bingo","please delete","report user","team size"))

def playful_kind(content):
    text=(content or "").casefold().strip()
    if stopped(text):return None
    if any(x in text for x in ("lmao","lmfao","lol","haha","hehe","😂","🤣","💀","xd")):return "laugh"
    if any(x in text for x in ("dry","rng","purple","drop rate","spoon","unlucky","rebuild")):return "dry"
    if any(x in text for x in ("raid","tob","nex","cox","toa","tfa","doom","colo","inferno","scythe","pb","tick")):return "raid"
    if any(x in text for x in ("bot","apex","sync","raider","grandmaster","skill issue","cooked","wild","bro","based","sentien")):return "banter"
    return None

def human_staff(member):
    return isinstance(member,discord.Member) and not member.bot and (member.id==member.guild.owner_id or any(r.id in STAFF for r in member.roles))

def owner_actor(message):
    return next((name for name,uid in BOTS.items() if uid==message.author.id),None)

def playful_message(message):
    return owner_actor(message) is not None and not message.webhook_id and message.content in SCRIPT_LINES|REACTIVE_LINES

async def register_reactions(bot,actor,safe):
    if getattr(bot,"_onyx_reactions_registered",False):return
    bot._onyx_reactions_registered=True
    lock=asyncio.Lock()
    # Persist shared cooldown/dedup in Discord history, not process memory.
    async def recent_replies(ch,now):
        # For bots lacking privileged message-content intent, use reply metadata
        # for conservative throttling rather than reading other bots' text.
        return [m async for m in ch.history(limit=250,after=day_bounds(now.astimezone(ET).date())[0])
                if m.author.id in BOTS.values() and not m.webhook_id and m.reference
                and (m.content in REACTIVE_LINES or not m.content)]
    async def deliver(target,kind,seed,reactor_id=None):
        async with lock:
            for attempt in range(2):
                now=datetime.now(timezone.utc)
                if not in_window(now):return
                ch=await checked_channel(bot)
                recent=await recent_replies(ch,now)
                if len(recent)>=8 or any(now-m.created_at<timedelta(minutes=2) for m in recent):return
                if any(m.reference.message_id==target.id for m in recent):return
                if attempt==0:await asyncio.sleep(random.uniform(7,20))
            original=await ch.fetch_message(target.id)
            if original.author.id!=target.author.id:return
            if reactor_id:
                if not playful_message(original):return
                if not human_staff(await ch.guild.fetch_member(reactor_id)):return
            else:
                if not human_staff(await ch.guild.fetch_member(original.author.id)) or stopped(original.content):return
            bank=REPLIES[actor][kind]
            unused=[line for line in bank if not any(m.content==line for m in recent)]
            if not unused:return
            await original.reply(random.Random(str(seed)).choice(unused),mention_author=False,allowed_mentions=discord.AllowedMentions.none())
            log.info("Onyx engagement sent actor=%s kind=%s target=%s",actor,kind,target.id)

    async def respond(message):
        if message.author.bot or message.webhook_id or not message.guild or message.guild.id!=GUILD_ID or message.channel.id!=CHAT_ID or not in_window(datetime.now(timezone.utc)):return
        if not human_staff(message.author) or stopped(message.content):return
        try:
            ch=await checked_channel(bot)
            kind=playful_kind(message.content)
            preferred=None
            if message.reference and message.reference.message_id:
                original=await ch.fetch_message(message.reference.message_id)
                preferred=owner_actor(original)
                # Each bot can always read its own messages, even without the
                # privileged content intent. Only respond to its demo banter.
                if preferred and preferred==actor and not playful_message(original):return
                if preferred and not kind:kind="banter"
            if not preferred:
                for name,uid in BOTS.items():
                    if uid in [m.id for m in message.mentions] or name.casefold() in (message.content or "").casefold():
                        preferred=name
                        if not kind:kind="banter"
                        break
            # Raider has message-content intent, so unaddressed chat has one
            # reliable responder; other bots participate on direct replies.
            if not preferred:
                if not kind or random.Random(str(message.id)).random()>.45:return
                preferred="Raider"
            if preferred!=actor or not kind:return
            await deliver(message,kind,message.id)
        except discord.NotFound:return
        except Exception:log.exception("Onyx human reply failed actor=%s",actor)

    async def on_emoji(payload):
        if payload.guild_id!=GUILD_ID or payload.channel_id!=CHAT_ID or payload.user_id in BOTS.values() or not in_window(datetime.now(timezone.utc)):return
        try:
            ch=await checked_channel(bot)
            human=payload.member or await ch.guild.fetch_member(payload.user_id)
            if not human_staff(human):return
            msg=await ch.fetch_message(payload.message_id)
            if owner_actor(msg)!=actor or not playful_message(msg):return
            if datetime.now(timezone.utc)-msg.created_at>timedelta(minutes=90):return
            name=str(payload.emoji.name or "").casefold()
            if not any(x in name for x in ("😂","🤣","💀","😭","👍","🔥","😆","😅","❤️","laugh","kekw","lul","skull","check","heart","clap","pog")):return
            await deliver(msg,"emoji",payload.message_id,reactor_id=payload.user_id)
        except discord.NotFound:return
        except Exception:log.exception("Onyx emoji response failed actor=%s",actor)

    bot.add_listener(respond,"on_message")
    bot.add_listener(on_emoji,"on_raw_reaction_add")
