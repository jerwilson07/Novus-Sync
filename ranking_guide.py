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
    """Member-facing copy only: all CP values and criteria come from policy."""
    icons=icons or {}
    from ranking_guide_sprites import achievement_icon
    def marked(icon,name):
        return f"{icon} {name}" if icon else name
    def rank_label(key):
        return marked(icons.get(key,EMOJIS.get(key,"")),label(key))
    def with_achievement_icon(key,name):
        return marked(icons.get(key,achievement_icon(key)),name)
    def source_heading(src,name):
        return marked(icons.get(src,EMOJIS.get(src,"")),name)
    def section(name,lines):
        return "**"+name+"**\n"+"\n".join(lines)
    def points(value):
        return f"**{value:,} CP**"

    drop,trial,community,pb=policy["drop"],policy["trial_membership"],policy["community"],policy["pb"]
    intro="\n\n".join((
        "**Your rank**\nClan Points (CP) + verified tenure determine progression. Use **/rank** to view your CP, rank and next requirements.",
        "**Achievement credit**\nRuneProfile is recommended, not required. Use **/rank → Submit Achievement** for manual proof. Verified primary accounts only; no credit until verified.",
        f"**Trials**\nComplete your pathway + {points(trial['trial_points_required'])} earned during trial + staff approval. Cosmetics and retroactive CP do not count. Approved CP and tenure carry forward without deduction.",
        "**Tenure**\nConfirmed departure pauses tenure. Return within 48 hours to restore earned tenure (time away excluded); after 48 hours, tenure restarts at rejoin. Verified RSN changes preserve tenure.",
        "Staff and separate achievement ranks are independent of membership progression.",
    ))
    if preview:intro=PREVIEW_BANNER+intro

    normal=[];prestige=[]
    raid_labels={"cox_cm":"CoX CM","tob_hm":"ToB HM","toa_expert":"ToA Expert","tfa":"TFA"}
    raid_art={"cox_cm":"cox_cm","tob_hm":"tob_hm","toa_expert":"toa","tfa":"tfa"}
    def raid_label(key):
        return marked(icons.get(raid_art.get(key,key),EMOJIS.get(raid_art.get(key,key),"")),raid_labels.get(key,label(key)))
    prestige_gates=[r for r in policy["rank_gates"] if r.get("minimum_raid_kc")]
    shared_raid_keys=tuple(prestige_gates[0]["minimum_raid_kc"]) if prestige_gates else ()
    shared_raid_display=bool(shared_raid_keys) and all(tuple(r["minimum_raid_kc"])==shared_raid_keys and len(set(r["minimum_raid_kc"].values()))==1 for r in prestige_gates)
    for row in policy["rank_gates"]:
        line=f"**{rank_label(row['rank'])}** · {row['months']} mo · {points(row['points'])}"
        if row.get("minimum_ca_tier") or row.get("minimum_raid_kc") or row.get("approval")=="staff":
            requirements=[]
            if row.get("minimum_ca_tier"):
                ca=row["minimum_ca_tier"]
                requirements.append(with_achievement_icon(ca+" ca",label(ca)+" CA"))
            kc=row.get("minimum_raid_kc",{})
            if kc:
                requirements.append(f"{next(iter(kc.values()))} KC each" if shared_raid_display else " · ".join(f"{raid_label(k)} {v}" for k,v in kc.items()))
            if row.get("approval")=="staff":requirements.append("Staff approval")
            prestige.append(line+("\n"+ " · ".join(requirements) if requirements else ""))
        else:
            normal.append(line)
    skills=[]
    for row in policy["skill_gates"]:
        achievement=row["achievement"]
        skills.append(f"**{rank_label(row['rank'])}** · {row['months']} mo · {points(row['points'])} · {label(achievement)}")
    rank_sections=[section("Membership ranks",normal)]
    if prestige:
        if shared_raid_display:prestige.insert(0," · ".join(raid_label(k) for k in shared_raid_keys))
        rank_sections.append(section("Prestige ranks",prestige))
    rank_sections.append(section("Separate achievement ranks",skills))
    rank_sections.append(f"{rank_label('raid_elder')} · Staff-approved mentor role.")
    ranks="\n\n".join(rank_sections)

    # Group by content and eligibility, never infer retroactivity from a category.
    # Unrecognized future rewards still render, with eligibility from the policy.
    groups=(
        ("Combat achievements",("master ca","grandmaster ca")),
        ("Capes, Quiver & Jad",("infernal cape","dizana's quiver","jalrek-jad")),
        (source_heading("toa","Tombs of Amascut"),("fang ornament kit","masori crafting kit","menaphite ornament kit","ancient remnant","remnant of akkha","remnant of ba-ba","remnant of kephri","remnant of zebak")),
        ("Other cosmetics",("blorva","radiant oathplate","ancient fabric")),
        (source_heading("cox","Chambers of Xeric"),("twisted ancestral kit","metamorphic dust")),
        (source_heading("tob","Theatre of Blood"),("sanguine ornament kit","holy ornament kit","sanguine dust")),
        ("Pets",("pvm pet","skilling pet")),
    )
    fixed_points=policy["fixed_points"]
    retro=set(policy["transition"]["retroactive_achievement_keys"])
    grouped={key for _,keys in groups for key in keys}
    groups+= (("Other rewards",tuple(k for k in fixed_points if k not in grouped)),)
    fixed=[]
    for title,eligible_keys in (("Retroactive at launch",retro),("New completions only",set(fixed_points)-retro)):
        blocks=[f"**{title}**"]
        for name,keys in groups:
            rows=[f"{with_achievement_icon(k,label(k))} · {points(fixed_points[k])}" for k in keys if k in eligible_keys and k in fixed_points]
            if rows:blocks.append(f"*{name}*\n"+"\n".join(rows))
        if len(blocks)>1:fixed.append("\n\n".join(blocks))
    fixed.append("Kits/upgrades count once. Master + Grandmaster CA stack. Eligible new pets may repeat; no historical pets/drops.")
    fixed="\n\n".join(fixed)

    b=community["bingo"];t=community["special_events"]
    comm="\n\n".join((
        section("Weekly competitions",[
            f"Boss of the Week · {points(community['botw_participation'])} participation / {points(community['botw_winner'])} winner",
            f"Raid of the Week · {points(community['rotw_participation'])} participation / {points(community['rotw_winner'])} winner",
            f"Minimum: {community['competition_minimum_kc']['standard_boss']} boss KC / {community['competition_minimum_kc']['raid']} raid KC. Winner and participation do not stack.",
        ]),
        section("Community contributions",[
            f"Group/standard event · {points(community['standard_event_attendance'])}",
            f"Event host · {points(community['event_host'])}",
            f"Learner raid teacher · {points(community['learner_raid_teacher'])}",
            f"Successful recruitment · {points(community['successful_recruitment'])}",
            f"Server boost · {points(community['server_boost'])} (max {community['server_boost_cap_per_member_month']} CP/mo)",
            f"Member of the Month · {points(community['member_of_month'])}",
        ]),
        section(marked(icons.get("pb1",EMOJIS.get("pb1","")),"Personal best improvements"),[
            " · ".join(f"#{n} {points(v)}" for n,v in pb["placement_points"].items()),
            "Personal improvements only; place at approval. Keep earned CP if overtaken.",
        ]),
        section("Special events (when held)",[
            f"Bingo · Participation {points(b['participation'])} / 3rd {points(b['third'])} / 2nd {points(b['second'])} / 1st {points(b['first'])}",
            f"MVP bonus · {points(b['mvp_bonus'])}",
            f"Tournament · Participation {points(t['tournament_participation'])} / winner {points(t['tournament_winner'])}",
            "Placement rewards do not stack.",
        ]),
        "Verified participation and applicable approval required. Other special-event rewards require Council approval. Ordinary boss/raid KC earns no CP.",
    ))

    valuation="\n\n".join((
        f"**{drop['gp_per_point']//1000000}M GP = 1 CP**\n{drop['minimum_points']} CP minimum · {drop['maximum_points_per_person_per_drop']} CP cap per eligible member, per drop.",
        section("Drop eligibility",[
            "• Recipient must be an eligible clan member; FFA excluded.",
            "• Duo: both clan members. Team of 3+: at least two.",
            "• Split by total party size; only eligible clan members earn CP.",
            f"• Dink preferred; manual proof within {drop['manual_window_days']} days. Missing encounter, party or price evidence requires review.",
        ]),
        section("Valuation",[
            "Use the higher of verified Wiki value or listed floor. Round each individual share half up.",
            "Floors are GP values, not guaranteed CP; megarares use market value.",
        ]),
        section("Examples",[
            "180M / 3 clan members → **60 CP each**",
            "200M / 3 clan + 2 guests → **40 CP per clan member**",
            "400M solo → **250 CP** (cap)",
        ]),
        section("Special valuations",[
            with_achievement_icon("vestiges","DT2 vestiges")+": ring value minus 5M",
            with_achievement_icon("soulreaper axe components","Soulreaper components")+": axe value ÷ 4",
            with_achievement_icon("mokhaiotl cloth","Mokhaiotl cloth")+": derived completed-gear value",
            "All retain their listed floor.",
        ]),
    ))

    def floors(src):
        lines=[f"{with_achievement_icon(item,label(item))} · **{v}M GP**" for item,v in policy["minimum_gp_millions"][src].items()]
        if src in MEGAS and MEGAS[src].lower() in policy["megarares"]:
            lines.append(f"{with_achievement_icon(MEGAS[src].lower(),label(MEGAS[src]))} · **Market value**")
        return "\n".join(lines)
    sections=(intro,ranks,fixed,comm,valuation)+tuple(floors(k) for k in SOURCES)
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
    from ranking_guide_sprites import npc_icon
    for src,embed in zip(SOURCES,emojis[5:]):
        sprite=npc_icon(src)
        if sprite:
            embed.set_thumbnail(url=f"https://cdn.discordapp.com/emojis/{sprite.rsplit(':',1)[-1].rstrip('>')}.png")
        elif src in EMOJI_DATA:
            embed.set_thumbnail(url=f"https://cdn.discordapp.com/emojis/{EMOJI_DATA[src][1]}.png")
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
