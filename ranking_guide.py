"""Canonical dropdown rendering from the versioned Novus ranking policy snapshot."""
import os,json,hashlib,re
from pathlib import Path
from datetime import datetime,timezone
from zoneinfo import ZoneInfo
from novus_channels import GUILD_ID
from novus_brand_palette import CHAMPAGNE
from novus_emojis import EMOJIS,EMOJI_DATA
DROP_CHANNEL_ID=1532827868155871342
LEGACY_GUIDE_TOPIC="Novus maintained clan points reference | ranking-guide-v1"
GUIDE_TOPIC="Novus Points reference | ranking-guide-v1"
PUBLISHED_GUIDE_ID=None
class GuidePublicationError(ValueError): pass
TRIAL_CP_TEXT="Complete your pathway, earn **300 eligible trial NP**, and obtain staff approval. Cosmetics and retroactive achievements do not count toward the trial requirement. Approved NP and tenure carry forward."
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
    """Member-facing copy only: all NP values and criteria come from policy."""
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
        return f"`{value:,} NP`"

    drop,trial,community,pb=policy["drop"],policy["trial_membership"],policy["community"],policy["pb"]
    intro="\n\n".join((
        "**Novus Points (NP) + tenure**\nUse **/rank** for progress or achievement proof.\nRuneProfile recommended, not required; verified primary accounts only.",
        f"**Trials**\nPathway + {points(trial['trial_points_required'])} during trial + staff approval.\nCosmetics/retroactive NP excluded; earned NP and tenure carry over.",
        "**Tenure**\nReturn within `48 hours`: keep earned tenure, excluding time away. After 48 hours: reset.\nVerified RSN changes preserve tenure.",
    ))
    if preview:intro=PREVIEW_BANNER+intro

    normal=[];prestige=[]
    raid_labels={"cox_cm":"CoX CM","tob_hm":"ToB HM","toa_expert":"ToA Expert","tfa":"TFA"}
    raid_art={"cox_cm":"cox_cm","tob_hm":"tob_hm","toa_expert":"toa_em","tfa":"tfa"}
    def raid_label(key):
        return marked(icons.get(raid_art.get(key,key),EMOJIS.get(raid_art.get(key,key),"")),raid_labels.get(key,label(key)))
    prestige_gates=[r for r in policy["rank_gates"] if r.get("minimum_raid_kc")]
    shared_raid_keys=tuple(prestige_gates[0]["minimum_raid_kc"]) if prestige_gates else ()
    shared_raid_display=bool(shared_raid_keys) and all(tuple(r["minimum_raid_kc"])==shared_raid_keys and len(set(r["minimum_raid_kc"].values()))==1 for r in prestige_gates)
    prestige_rows=[r for r in policy["rank_gates"] if r.get("minimum_ca_tier") or r.get("minimum_raid_kc") or r.get("approval")=="staff"]
    shared_approval=bool(prestige_rows) and all(r.get("approval")=="staff" for r in prestige_rows)
    for row in policy["rank_gates"]:
        line=f"**{rank_label(row['rank'])}** · `{row['months']} mo` · {points(row['points'])}"
        if row in prestige_rows:
            requirements=[]
            if row.get("minimum_ca_tier"):
                ca=row["minimum_ca_tier"]
                requirements.append(with_achievement_icon(ca+" ca",label(ca)+" CA"))
            kc=row.get("minimum_raid_kc",{})
            if kc:
                requirements.append(f"`{next(iter(kc.values()))} KC` each" if shared_raid_display else " · ".join(f"{raid_label(k)} `{v} KC`" for k,v in kc.items()))
            if row.get("approval")=="staff" and not shared_approval:requirements.append("Staff approval")
            prestige.append(line+("\n"+ " · ".join(requirements) if requirements else ""))
        else:
            normal.append(line)
    skill_rows=policy["skill_gates"]
    shared_months=skill_rows[0]["months"] if skill_rows and len({r["months"] for r in skill_rows})==1 else None
    skills=[]
    for row in skill_rows:
        achievement=row["achievement"]
        # These are Novus PvM Diary challenges, not in-game achievement diaries.
        achievement_text={"diary_4":"`4` Diary tasks","diary_7":"`7` Diary tasks","diary_10":"`10` Diary tasks"}.get(achievement,label(achievement))
        tenure=f"`{row['months']} mo` · " if shared_months is None else ""
        skills.append(f"**{rank_label(row['rank'])}** · {tenure}{points(row['points'])} · {achievement_text}")
    rank_sections=[section("Membership ranks",normal)]
    if prestige:
        preface=[]
        if shared_approval:preface.append("Staff approval required.")
        if shared_raid_display:
            # Two short rows keep the fourth raid icon together with its label on mobile.
            preface.extend(" · ".join(raid_label(k) for k in shared_raid_keys[i:i+2]) for i in range(0,len(shared_raid_keys),2))
        rank_sections.append(section("Prestige ranks",preface+([""] if preface else [])+prestige))
    skill_title="Achievement ranks"
    if shared_months is not None:skills.insert(0,f"`{shared_months} mo` minimum · PvM Diary / CA")
    rank_sections.append(section(skill_title,skills))
    rank_sections.append(f"{rank_label('raid_elder')} · Staff-approved mentor.")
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
    fixed.append("Kits: once. Master + Grandmaster CA stack. New pets may repeat; no historical pets/drops.")
    fixed="\n\n".join(fixed)

    b=community["bingo"];t=community["special_events"]
    weekly=[]
    if (community["botw_participation"],community["botw_winner"])==(community["rotw_participation"],community["rotw_winner"]):
        weekly.append(f"Participation {points(community['botw_participation'])} · Winner {points(community['botw_winner'])}")
    else:
        weekly.extend(f"{name} · {points(community[prefix+'_participation'])} / {points(community[prefix+'_winner'])}" for name,prefix in (("Boss","botw"),("Raid","rotw")))
        weekly.append("Participation / winner")
    weekly.append(f"Min. `{community['competition_minimum_kc']['standard_boss']}` boss KC / `{community['competition_minimum_kc']['raid']}` raid KC. Winner replaces participation.")
    boost=community["server_boost"]
    boost_cap=community["server_boost_cap_per_member_month"]
    boost_label=f"{points(boost)} (once/mo)" if boost==boost_cap else f"{points(boost)} (max {boost_cap} NP/mo)"
    # Give equal adjacent placements one label, and keep the placement list on
    # two short lines rather than allowing Discord to wrap a number alone.
    placement=list(pb["placement_points"].items())
    placement_groups=[]
    for n,v in placement:
        if placement_groups and v==placement_groups[-1][1] and int(n)==int(placement_groups[-1][0][-1])+1:
            placement_groups[-1][0].append(n)
        else:
            placement_groups.append(([n],v))
    placement_labels=[f"{'/'.join('#'+n for n in ns)} `{v:,}`" for ns,v in placement_groups]
    comm="\n\n".join((
        section("Boss & Raid of the Week",weekly),
        section("Community",[
            f"Event attendance · {points(community['standard_event_attendance'])}",
            f"Event host · {points(community['event_host'])}",
            f"Learner raids taught · {points(community['learner_raid_teacher'])}",
            f"Successful recruit · {points(community['successful_recruitment'])}",
            f"Server boost · {boost_label}",
            f"Member of the Month · {points(community['member_of_month'])}",
        ]),
        section(marked(icons.get("pb1",EMOJIS.get("pb1","")),"PB improvements (NP)"),[
            *(" · ".join(placement_labels[i:i+3]) for i in range(0,len(placement_labels),3)),
            "Placement at approval; keep NP if overtaken.",
        ]),
        section("Special events (NP)",[
            f"Bingo · `{b['participation']:,}` participation",
            f"1st `{b['first']:,}` · 2nd `{b['second']:,}` · 3rd `{b['third']:,}`",
            f"MVP bonus · `{b['mvp_bonus']:,}`",
            f"Tournament · `{t['tournament_participation']:,}` participation / `{t['tournament_winner']:,}` win",
            "No placement stacking. Other events: Council approval.",
        ]),
        "Verified participation; approval where required. Ordinary KC earns no NP.",
    ))

    valuation="\n\n".join((
        f"`{drop['gp_per_point']//1000000}M GP = 1 NP`\n`{drop['minimum_points']} NP` min · `{drop['maximum_points_per_person_per_drop']} NP` cap per member/drop.",
        section("Eligibility",[
            "• Clan recipient only; no FFA.",
            "• Duo: both clan. Teams of 3+: at least 2 clan.",
            "• Split by total party size; clan members earn NP.",
            f"• Dink preferred; manual proof within `{drop['manual_window_days']} days`.",
        ]),
        "**Floor values**\nHigher of verified Wiki value or listed floor. Megarares use market value. Floors below are in millions of GP.",
        "**Example**\n`200M` / 5 players (3 clan) → `40 NP` each for clan members.",
    ))

    def floors(src):
        lines=[]
        notes={"vestiges":"Ring value minus 5M","soulreaper axe components":"Axe value ÷ 4","mokhaiotl cloth":"Value derived from completed gear"}
        for item,v in policy["minimum_gp_millions"][src].items():
            lines.append(f"{with_achievement_icon(item,label(item))} · `{v}M`")
            if item in notes:
                lines.append(f"*{notes[item]}; floor applies.*")
        if src in MEGAS and MEGAS[src].lower() in policy["megarares"]:
            lines.append(f"{with_achievement_icon(MEGAS[src].lower(),label(MEGAS[src]))} · `Market value`")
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
    if channel and channel.topic in (GUIDE_TOPIC,LEGACY_GUIDE_TOPIC):
        policy,_=guide_policy()
        drop=policy["drop"]
        return channel,[discord.Embed(title="NOVUS | Ranking System",description=f"**Novus Points + tenure** determine rank progression. Use `/rank` for personal progress and achievement submissions.\n\n{drop['gp_per_point']//1000000}M GP = 1 NP · {drop['maximum_points_per_person_per_drop']} NP cap per eligible player per drop.\n\n**[Full ranking guide](https://discord.com/channels/{guild.id}/{channel.id})**",color=CHAMPAGNE)]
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
    return f"**Ranking System:** Use `/rank` for NP, tenure, rank progression and achievement submissions. Select **Ranking System** in Explore Novus or see {destination}."
