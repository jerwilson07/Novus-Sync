"""Canonical dropdown rendering from the versioned Novus ranking policy snapshot."""
import os,json,hashlib,re
from pathlib import Path
from datetime import datetime,timezone
from zoneinfo import ZoneInfo
from novus_channels import GUILD_ID
from novus_brand_palette import CHAMPAGNE
from novus_emojis import EMOJIS,EMOJI_DATA
DROP_CHANNEL_ID=1532827868155871342
GUIDE_TOPIC="Novus maintained clan points reference | ranking-guide-v1"
PUBLISHED_GUIDE_ID=None
class GuidePublicationError(ValueError): pass
TRIAL_CP_TEXT="Complete your pathway, earn **300 eligible trial CP**, and obtain staff approval. Cosmetics and retroactive achievements do not count toward the trial requirement. Approved CP and tenure carry forward."
PREVIEW_BANNER="**Effective January 1, 2027**\n\n"
SOURCE_LABELS={"cox":"Chambers of Xeric","tob":"Theatre of Blood","toa":"Tombs of Amascut","tfa":"The Fractured Archive",
    "nightmare":"Nightmare / Phosani","yama":"Yama","dt2":"Desert Treasure II","colosseum":"Fortis Colosseum","nex":"Nex","doom":"Doom of Mokhaiotl"}
RAIDS=("cox","tob","toa","tfa")
SOURCES=RAIDS+("nightmare","yama","dt2","colosseum","nex","doom")
TITLES=("Ranking System","Rank Progression","Achievements & Cosmetics","Community & Personal Bests","Drop Valuation")+tuple(SOURCE_LABELS[k] for k in SOURCES)
MEGAS=dict(zip(RAIDS,("Twisted bow","Scythe of Vitur","Tumeken's shadow","Obligator")))

def label(key):
    name=key.replace("_"," ").title()
    name=re.sub(r"(?<=')S\b","s",name)
    name=re.sub(r"(?<!^)(?<=\s)(Of|The|And)\b",lambda m:m.group(1).lower(),name)
    return {"Pvm Pet":"PvM Pet","Master Ca":"Master CA","Grandmaster Ca":"Grandmaster CA","Jalrek-Jad":"JalRek-Jad"}.get(name,name)

def render(policy,*,preview=False,icons=None):
    icons=icons or {}
    def rank_label(key):return (icons.get(key,EMOJIS.get(key,''))+' '+label(key)).strip()
    from ranking_guide_sprites import achievement_icon
    def with_achievement_icon(key,name):return (icons.get(key,achievement_icon(key))+' '+name).strip()
    """Exact published requirements; no unverified automatic CP promises."""
    drop,trial,community,pb=policy["drop"],policy["trial_membership"],policy["community"],policy["pb"]
    intro=(f"**Clan Points (CP)** reward verified achievements and contributions. Use **/rank** to see your current rank, tenure, CP and next requirements.\n\n"
        "Sync RuneProfile for automatic achievement detection, or submit proof privately through **/rank → Submit Achievement**. Only the verified primary account qualifies. Unverified achievements earn no credit until verified.\n\n"
        f"**Trials:** Complete your assigned pathway, earn {trial['trial_points_required']:,} eligible CP during the current trial, and obtain staff approval. Cosmetics and retroactive achievements do not count toward the trial requirement. Approved CP and tenure carry forward; graduation does not spend CP.\n\n"
        "**Tenure:** A confirmed departure resets tenure. Rejoining within 48 hours restores the previous eligible tenure, excluding time outside Novus. After 48 hours, tenure starts from the latest rejoin. Confirmed name changes are not departures.\n\n"
        "Rank placement requires both verified tenure and CP. Staff and separately earned skill ranks are independent of membership progression.")
    if preview:intro=PREVIEW_BANNER+intro
    ranks=[]
    raid_labels={"cox_cm":"CoX CM","tob_hm":"ToB HM","toa_expert":"ToA Expert","tfa":"TFA"}
    for row in policy["rank_gates"]:
        line=f"**{rank_label(row['rank'])}** · {row['months']} mo · {row['points']:,} CP"
        if row.get("minimum_ca_tier"):
            line+="\n"+label(row["minimum_ca_tier"])+" CA · "+", ".join(f"{raid_labels[k]} {v}" for k,v in row["minimum_raid_kc"].items())+" · Staff approval"
        ranks.append(line)
    ranks.append("\n**Separate achievement ranks**")
    for row in policy["skill_gates"]:
        ranks.append(f"{rank_label(row['rank'])} · {row['months']} mo · {row['points']:,} CP · "+label(row["achievement"]))
    ranks.append("Raid Elder is a separate staff-approved mentor role.")
    fixed=[]
    retro=set(policy["transition"]["retroactive_achievement_keys"])
    for key,points in policy["fixed_points"].items():
        fixed.append(f"{with_achievement_icon(key,label(key))} · **{points:,} CP**"+(" · Retroactive" if key in retro else ""))
    fixed.append("\nRetroactive credit is limited to the marked verified one-time achievements. Master and Grandmaster CA rewards stack. Kits earn credit once; eligible new pet drops may repeat. Historical pets and drops do not earn launch credit.")
    comm=[f"Boss/Raid of the Week participation · **{community['botw_participation']} / {community['rotw_participation']} CP**",
          f"Boss/Raid of the Week winner · **{community['botw_winner']} / {community['rotw_winner']} CP**",
          f"Minimum participation: {community['competition_minimum_kc']['standard_boss']} boss KC or {community['competition_minimum_kc']['raid']} raid KC; winner credit does not stack with participation.",
          f"Group/standard event attendance · **{community['standard_event_attendance']} CP**",
          f"Event host · **{community['event_host']} CP**","Learner raid teacher · **"+str(community["learner_raid_teacher"])+" CP**",
          f"Successful recruitment · **{community['successful_recruitment']} CP**",
          f"Server boost · **{community['server_boost']} CP** (monthly cap {community['server_boost_cap_per_member_month']})",
          f"Member of the Month · **{community['member_of_month']} CP**",
          "Council may approve variable special-event rewards based on documented contributions. Event rewards require verified participation and applicable approval. No CP for ordinary boss or raid KC.",
          "\n**Personal best improvements**",
          " · ".join(f"#{n}: {v} CP" for n,v in pb["placement_points"].items()),"Eligible personal improvements only; placement is measured at approval and earned CP is retained if overtaken."]
    # Do not promise retired event formats; their configured awards apply only
    # if an authorized competition is actually held.
    b=community["bingo"];t=community["special_events"]
    comm.extend(["\n**Special events (when held)**",f"Bingo participation {b['participation']} CP · third {b['third']} · second {b['second']} · first {b['first']} · MVP bonus {b['mvp_bonus']}. Placement rewards do not stack.",
        f"Tournament participation {t['tournament_participation']} CP · winner {t['tournament_winner']} CP; no stacking. Other special events require Council approval."])
    valuation=(f"**{drop['gp_per_point']:,} GP = 1 CP** · minimum {drop['minimum_points']} CP after individual split · maximum {drop['maximum_points_per_person_per_drop']} CP per eligible person per drop.\n\n"
        "Use the verified effective GP value (the greater of the current Wiki quote and the listed floor), split by actual party size, then round each eligible share half up. Both players must be clan members in a duo; parties of three or more require at least two clan members. The drop must be received by an eligible clan member; only eligible clan members receive CP. FFA is ineligible. Missing encounter, party or price evidence is held for review, not guessed. Dink is preferred; manual proof is available when needed.\n\n"
        "Floors below are minimum **GP values in millions**, not guaranteed individual CP. Megarares use verified market valuation. DT2 vestiges use ring value less 5M; Soulreaper components use one quarter of the axe value; Mokhaiotl cloth uses derived value from the completed gear. All retain their listed floor.\n\n**Worked examples**\n• 180M drop, 3 eligible clan members: 60 CP each.\n• 200M drop, 3 clan members + 2 guests: 40 CP per eligible clan member.\n• 400M solo drop: 250 CP (capped).")

    def floors(src):
        lines=[f"{with_achievement_icon(item,label(item))} · **{v}M GP**" for item,v in policy["minimum_gp_millions"][src].items()]
        if src in MEGAS and MEGAS[src].lower() in policy["megarares"]:
            lines.append(f"{with_achievement_icon(MEGAS[src].lower(),label(MEGAS[src]))} · Market value")
        return "\n".join(lines)
    sections=(intro,"\n".join(ranks),"\n".join(fixed),"\n".join(comm),valuation)+tuple(floors(k) for k in SOURCES)
    result=[(("NOVUS | "+t) if i==0 else t,body) for i,(t,body) in enumerate(zip(TITLES,sections))]
    if any(len(body)>4096 for _,body in result):raise GuidePublicationError("Ranking guide section exceeds Discord limits")
    return result

def guide_channel(guild):
    if getattr(guild,"id",None)!=GUILD_ID:return None
    return next((c for c in getattr(guild,"text_channels",()) if c.id==DROP_CHANNEL_ID),None)

def guide_policy(env=None,now=None):
    env=os.environ if env is None else env
    now=now or datetime.now(timezone.utc)
    if env.get("CP_RANK_GUIDE_ENABLED")=="true":
        policy=json.loads(env["CP_MIGRATION_APPROVED_POLICY_JSON"])
        digest=hashlib.sha256(json.dumps(policy,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()
        start=datetime.fromisoformat(env["CP_LAUNCH_AT"])
        if (digest!=env["CP_MIGRATION_APPROVED_POLICY_DIGEST"] or policy.get("approved") is not True
            or policy["transition"].get("unverified_achievement_credit")!="verified_only"
            or start.tzinfo is None or start<datetime(2027,1,1,tzinfo=ZoneInfo("America/Detroit")) or now<start):
            raise ValueError("Approved launch guide not yet available")
        return policy,False
    policy=json.loads(Path(__file__).with_name("contributions_member_guide_preview.json").read_text())
    if policy.get("approved") is not False or any(policy.get("activation",{}).values()):
        raise ValueError("Expected read-only guide")
    return policy,True

async def build_guide(guild):
    import discord
    if getattr(guild,"id",None)!=GUILD_ID:raise ValueError("Wrong guild")
    policy,preview=guide_policy()
    available={key:str(e) for e in getattr(guild,"emojis",()) if getattr(e,"available",True) for key in (e.name.casefold(),e.name.casefold().replace("_"," "))}
    emojis=[discord.Embed(title=t,description=b,color=CHAMPAGNE) for t,b in render(policy,preview=preview,icons=available)]
    for src,embed in zip(SOURCES,emojis[5:]):
        if src in EMOJI_DATA:embed.set_thumbnail(url=f"https://cdn.discordapp.com/emojis/{EMOJI_DATA[src][1]}.png")
    from ranking_guide_sprites import achievement_icon
    for src,embed in zip(SOURCES,emojis[5:]):
        if src not in EMOJI_DATA:
            sprite=achievement_icon(src)
            if sprite:embed.set_thumbnail(url=f"https://cdn.discordapp.com/emojis/{sprite.rsplit(':',1)[-1].rstrip('>')}.png")
    return emojis

async def read_guide(guild):
    import discord
    channel=guild.get_channel(PUBLISHED_GUIDE_ID) if PUBLISHED_GUIDE_ID else None
    if channel and channel.topic==GUIDE_TOPIC:
        policy,_=guide_policy()
        drop=policy["drop"]
        return channel,[discord.Embed(title="NOVUS | Ranking System",description=f"**Clan Points + tenure** determine rank progression. Use `/rank` for personal progress and achievement submissions.\n\n{drop['gp_per_point']//1000000}M GP = 1 CP · {drop['maximum_points_per_person_per_drop']} CP cap per eligible player per drop.\n\n**[Full ranking guide](https://discord.com/channels/{guild.id}/{channel.id})**",color=CHAMPAGNE)]
    return guide_channel(guild),await build_guide(guild)

def embed_batches(embeds):
    """Respect Discord's 6000-character and 10-embed per message limits."""
    batch=[];size=0
    for embed in embeds:
        amount=len(embed)
        if amount>6000:raise ValueError("Oversize ranking guide")
        if batch and (size+amount>5900 or len(batch)==10):
            yield batch
            batch=[];size=0
        batch.append(embed);size+=amount
    if batch:yield batch

def welcome_rank_line(guild):
    channel=guide_channel(guild)
    if channel is None:return ""
    target=guild.get_channel(PUBLISHED_GUIDE_ID) if PUBLISHED_GUIDE_ID else None
    destination=f"<#{target.id}>" if target else f"the pinned reference in <#{channel.id}>"
    return f"**Ranking System:** Use `/rank` for CP, tenure, rank progression and achievement submissions. Select **Ranking System** in Explore Novus or see {destination}."
