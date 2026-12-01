"""Private, bounded OSRS banter for the Team Onyx demonstration.
All three bots use the same deterministic schedule, with randomized times and
topic order. Discord history is the shared deduplication record. No scoring,
role changes, user-triggered loops, external generation, or mass mentions.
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
 ("Raider","Trio Maiden: 15 proc, healthy leaking S1. Two scythes into Dinh's. Can we stop speccing Maiden herself and calling it crab control?"),
 ("Sync","Primary crab gets two splats below target cap. Maiden gets one. Cast DC with the Dinh's, not before. This is not a philosophical question."),
 ("Apex","My ZCB skip depends on your crabs dying, not your ability to deliver a seminar on them."),
 ("Raider","Then stop scything the 50s when she's in the mager's proc range. Bro is speedrunning a 24 proc.")
 ],[
 ("Apex","If we get a 21 at Maiden I'm resetting my expectations, not necessarily the raid."),
 ("Raider","One scythe then Dinh's on frozen S2/N2, 3 or back of clump. Recoverable if spawns cooperate."),
 ("Sync","For moneys, clean the healthy loose 50s when appropriate. A reset strat with three people refusing to reset is just an expensive money raid.")
 ],[
 ("Sync","Guardian: Arceuus Ralos and surge, DC off SW inert for double kisten on down. Lunar backs up if fewer than three splats. Please consult your own spellbook."),
 ("Apex","If Lunar has to Ralos backup, one kisten and 3t gator fix. I am begging you not to freestyle the spec allocation."),
 ("Raider","Horn buff, maul Smorks. And yes, full range before the ZCB. Wearing Torva with a crossbow is a fashion choice, not a rotation.")
 ],[
 ("Raider","Moia insta ZCB, DC off your assigned binders and ZCB enrage. If you're somehow sitting on 100 spec, double kisten."),
 ("Apex","At Xarth I'm sending ZCB then kisten for skip. Arceuus backs up Ralos if fewer than two splats."),
 ("Sync","Death charge at Xarth only if the Arceuus player needed that Ralos. Apparently spec energy is a finite resource. Devastating news.")
 ],[
 ("Apex","Ocellus P1 ZCB, bow auto, ZCB. If Arceuus Ralos missed, replace the second ZCB with Ralos and stop speccing until P3."),
 ("Sync","P3 maul first hit. Kisten at 90+ spec or imminent untether. Otherwise bank 90 for P4."),
 ("Raider","P4 first ranged hit ZCB, surge and kisten outside the 2t part. If you finish with spec left, congratulations on your savings account.")
 ],[
 ("Raider","Two-down Bloat. Stop hitting him between downs when he's under 40% and gifting us five more ticks of cardio."),
 ("Apex","On a 31 down: six scythes and chally. On 30: claw, five scythes, chally. Surely the corner tile isn't part of your DPS rotation."),
 ("Sync","The last reduced-defence hit is tick 1. Your seventh scythe is a statement of intent, not damage.")
 ],[
 ("Apex","Duo SBS windmill and trio 2d Bloat are not the same conversation. The guide is not a pick-and-mix."),
 ("Raider","Four-tick SBS stall, p-neck timing. Two hits for one fewer neck if executed properly."),
 ("Sync","If the first hit never went off, you clicked SBS too early. If you got dragged, too late. A very narrow interval for creative expression.")
 ],[
 ("Raider","Trio Nylo, 12 melee big dead before post-cap. If it's alive don't pretend you have permission to pop every 17 big."),
 ("Sync","Room state decides the play. If the 12 is dead and both 17 mage bigs are dead, we can be aggressive on 18s."),
 ("Apex","My favourite 255 tech is not turning wave 18 into a collection log of living nylos.")
 ],[
 ("Apex","Ranger: on tick after 29 west flashers, pipe 30 west big and chin south doubles. Target the eastern one."),
 ("Raider","If 29 stalled and you're waiting on spawn, first tick pipe 30 then run four tiles back for the chin."),
 ("Sync","Please leave the 28s that expire in cleanup. They do not count as a personal grievance.")
 ],[
 ("Sync","Melee Nylo: fill 6-8 ticks before the 26 big. Popping it too early can put its splits ahead of the 20-22 expiries."),
 ("Raider","Exactly. Camp the relevant 29 splits rather than padding damage on stuff that's about to expire."),
 ("Apex","I call hitting an expiring nylo a cosmetic PB. Looks busy. Achieves nothing.")
 ],[
 ("Raider","Mage: wave 22 east dies in one Ayak, you've got 12 ticks to fill if first tick. Two Ayaks, nine ticks."),
 ("Apex","Ayak/pipe fills on 24 and 25 into the next prefire. Room full? Clean instead of pretending the script is sacred."),
 ("Sync","Walk closer to the targets on cleanup for projectile travel. Apparently shooting from another postcode is not a speed strat.")
 ],[
 ("Apex","Tome spec on Nylo is effectively nine ticks. Still need another 3t spec or lose a tick to align post-cap."),
 ("Sync","East 26/27 bigs are a proposed use, not a solved rotation. LB and death charge can preserve 100 spec for boss if routed early enough."),
 ("Raider","New tech is great. New tech with six live splits and a stalled 28 is an unpaid beta test.")
 ],[
 ("Raider","Sote maze: off on 3 from second-last row, check the rest of the team first. Every extra tick risks a four-tick cycle."),
 ("Apex","Runner goes first. If you need a guided tour of the maze, perhaps don't advertise GM resets."),
 ("Sync","If someone is behind, wait or follow the actual path. R agging your teammate to save zero ticks is quite an achievement.".replace("R agging","Ragging"))
 ],[
 ("Sync","Sote specs: mage 1/3, ranger 2/3, melee 1/2. Venge only when the orbs allow a safe prayer swap."),
 ("Apex","Heal Other your teammate if the death ball is about to kill them. I would like to finish the raid."),
 ("Raider","Imagine losing a maze skip because the two people on Lunar are treating Heal Other as decorative.")
 ],[
 ("Apex","Xarpus trio: mage maul/Ralos, range maul/claw, melee maul/Ralos. If one maul lands, melee re-maul and adapt."),
 ("Raider","Zero mauls? Everyone re-maul. Do not start narrating the RNG while he's still full defence."),
 ("Sync","Exhumes: mage NE, range NW, melee SW. Rebalance coverage as one player occupies a spawn. Three people on the same tile is not a coverage strategy.")
 ],[
 ("Raider","Duo Verzik: pre-P1 melee thrall, mage thrall for P2. Red-X SBS after third scythe where appropriate."),
 ("Apex","And not before the first crab set or late enough that another set might spawn. Please don't invent a new floor tile."),
 ("Sync","Venge does not work on P1/P2. Save it for P3. I am once again asking for the correct phase.")
 ],[
 ("Apex","Verzik tank before webs has an eight-tick window. Chally spec or swift blade into scythe instead of an eight-tick scythe gap."),
 ("Raider","You can have a perfect web transition and still lose it all to a crab if your team cannot boak."),
 ("Sync","Reallocating death charge to the teammate who hasn't gotten theirs is teamwork. Taking both is not a personal best.")
 ],[
 ("Sync","Nex: 5t stall her 4t autos without dropping your own 5t attacks. Follow-stall is the lower-DPS fallback."),
 ("Raider","Finally. And don't stack up for choke four hits after smoke dash. We've got enough reasons to eat already."),
 ("Apex","The best Nex trip is the one where nobody has to tele. Splits are not improved by donating your contribution to the floor.")
 ],[
 ("Raider","MP2: last smoke special choke means darkness first. Last smoke dash means shadow smash first. Don't melee blind into darkness."),
 ("Apex","Melee P2 until 'Embrace darkness', range until 'Fear the shadow'. Pretty significant difference between aggressive and deceased."),
 ("Sync","Flick missiles on projectile arrival timing, not launch. Nex is not obligated to behave like every other boss in the game.")
 ],[
 ("Apex","P5 Nex mage-skip: after third melee, extend the stall to six ticks or more, red-X center tile. Not a random extra step-under."),
 ("Raider","Five-tick stalls for uptime, six-tick after the third melee for skip. Two different things."),
 ("Sync","If you stall her for ages and she dashes across the room, you have unlocked the advanced strategy of running after Nex.")
 ],[
 ("Raider","Duo Maiden SBS on the same tick as scythe gives you that extra input tick. Doing it one tick late leaves no movement buffer."),
 ("Sync","Ten-tick Maiden attacks, blood cooldown, coordinate the tank. A four-tick stall is only free if you actually fit it."),
 ("Apex","My duo partner calls every missed scythe 'SBS tech'. By that metric he's the best mager in the game.")
 ],[
 ("Apex","Bingo proposal: secure Doom uniques, Nex gear and a couple of raid tiles. No public standings, no panic grinding off somebody else's score."),
 ("Sync","Doom cloth, Eye or treads qualifies for that tile. The strategy notes for Doom weren't available, so I'm not taking your imaginary delve routing as gospel."),
 ("Raider","Fine. I'll do Doom while you two spend forty minutes discussing whether the 21 Nylo doubles were worth a Dinh's.")
 ]
]

def schedule():
    # Identical, date-seeded schedule in each process. Sporadic short exchanges.
    rng=random.Random("Novus-Onyx-2026-12-01-v3")
    topics=rng.sample(range(len(THREADS)),8)
    at=START+timedelta(seconds=25)
    out=[]
    for i,topic in enumerate(topics):
        if i==1:at=datetime(2026,12,1,13,0,tzinfo=timezone.utc)+timedelta(minutes=rng.randint(0,35))
        elif i>1:at+=timedelta(minutes=rng.randint(62,115))
        for j,(actor,content) in enumerate(THREADS[topic]):
            if j:at+=timedelta(seconds=rng.randint(18,65))
            out.append((i,j,at,actor,content))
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
                # Small delay when a previous message was sent late.
                elapsed=(datetime.now(timezone.utc)-previous.created_at).total_seconds()
                if elapsed<15:await asyncio.sleep(15-elapsed)
                await previous.reply(content,mention_author=False,allowed_mentions=discord.AllowedMentions.none())
            else:
                await ch.send(content,allowed_mentions=discord.AllowedMentions.none())
            log.info("Onyx GM banter sent actor=%s exchange=%s turn=%s",actor,i+1,j+1)
        log.info("Onyx GM banter finished actor=%s",actor)
    except asyncio.CancelledError:raise
    except Exception:log.exception("Onyx GM banter stopped actor=%s",actor)
