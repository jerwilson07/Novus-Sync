"""Private aggregate Council reports; read-only Discord/WOM analytics."""
import asyncio
import io
import datetime as dt
import json
import math
import logging
import sqlite3
import statistics
from collections import Counter, defaultdict
from contextlib import closing
from zoneinfo import ZoneInfo
from urllib.parse import urlparse, unquote

import discord
from discord.ext import commands, tasks
from common import has_novus_member_role, has_non_clan_role, find_primary_wom_membership
from cogs.tasks_cog import build_wom_headers, get_membership_joined_at, report_member_label
from novus_roles import canonical_role_names, MOD_CHAT_ID, STAFF_IDS
from cogs.application_cog import GUILD, TEST_CHANNEL, RAIDS, PATHWAYS

logger = logging.getLogger("WOMBot")
CHANNEL = 1532825723511767246
COUNCIL = {1532829195657285843,1532830356875513906}
ET = ZoneInfo("America/New_York")
UTC = dt.timezone.utc
RANKS = ["squire","duellist","inquisitor","expert","knight","paladin"]
STAFF_REPORT_RANKS = ((1532829195657285843,"founder"),(1532830356875513906,"council"),(1532830960062693396,"moderator"),(1533587986204069908,"trial moderator"))
DIARY = {"challenger","vanguard","paragon"}
BOSSES = set("""abyssal_sire alchemical_hydra amoxliatl araxxor artio barrows_chests brutus bryophyta callisto calvarion cerberus chambers_of_xeric chambers_of_xeric_challenge_mode chaos_elemental chaos_fanatic commander_zilyana corporeal_beast crazy_archaeologist dagannoth_prime dagannoth_rex dagannoth_supreme deranged_archaeologist doom_of_mokhaiotl duke_sucellus general_graardor giant_mole grotesque_guardians hespori kalphite_queen king_black_dragon kraken kreearra kril_tsutsaroth lunar_chests mad_angel maggot_king mimic nex nightmare phosanis_nightmare obor phantom_muspah sarachnis scorpia scurrius shellbane_gryphon skotizo sol_heredit spindel tempoross the_gauntlet the_corrupted_gauntlet the_fractured_archive the_hueycoatl the_leviathan the_royal_titans the_whisperer theatre_of_blood theatre_of_blood_hard_mode thermonuclear_smoke_devil tombs_of_amascut tombs_of_amascut_expert tzkal_zuk tztok_jad vardorvis venenatis vetion vorkath wintertodt yama zalcano zulrah""".split())
RAID_METRICS = dict(RAIDS + (("ToA Normal","tombs_of_amascut"),))
PVM_SCORE_VERSION="ehb70-kc30-max-v2"
EHB_WEIGHT=70
KC_WEIGHT=30
PVM_LEADER_TITLE="Top 10 PvMers • Activity Score"
RAID_FAMILIES = {
    "CoX": ("chambers_of_xeric","chambers_of_xeric_challenge_mode"),
    "TFA": ("the_fractured_archive",),
    "ToB": ("theatre_of_blood","theatre_of_blood_hard_mode"),
    "ToA": ("tombs_of_amascut","tombs_of_amascut_expert"),
}

def raid_family_gains(kc,observed):
    """Sum observed variant gains without treating missing families as zero."""
    return {name:sum(kc.get(metric,0) for metric in variants if metric in observed)
            if any(metric in observed for metric in variants) else None
            for name,variants in RAID_FAMILIES.items()}

def now():
    return dt.datetime.now(UTC)
def stamp(value):
    return value.astimezone(UTC).isoformat()
def parse(value):
    try:
        result=dt.datetime.fromisoformat(str(value).replace("Z","+00:00"))
        return result if result.tzinfo else result.replace(tzinfo=UTC)
    except (ValueError,TypeError):
        return None
def db():
    return sqlite3.connect("wom_multi.db",timeout=15)
def query(sql,args=()):
    with closing(db()) as conn:
        return conn.execute(sql,args).fetchall()
def init():
    with closing(db()) as conn,conn:
        conn.execute("CREATE TABLE IF NOT EXISTS council_analytics_meta (key TEXT PRIMARY KEY,value TEXT NOT NULL)")
        conn.execute("INSERT OR IGNORE INTO council_analytics_meta VALUES ('started_at',?)",(stamp(now()),))
        conn.execute("CREATE TABLE IF NOT EXISTS council_roster_snapshots (captured_at TEXT PRIMARY KEY, roster_json TEXT NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS council_member_events (event_id INTEGER PRIMARY KEY AUTOINCREMENT, member_id INTEGER NOT NULL, occurred_at TEXT NOT NULL, event TEXT NOT NULL, detail TEXT)")
        conn.execute("CREATE TABLE IF NOT EXISTS council_application_origins (channel_id INTEGER PRIMARY KEY, applicant_id INTEGER, origin TEXT NOT NULL, recorded_at TEXT NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS council_monthly_reports (report_key TEXT PRIMARY KEY, message_id INTEGER NOT NULL, metrics_json TEXT NOT NULL, sent_at TEXT NOT NULL)")
def roles(member):
    return canonical_role_names(member)
def full(member):
    return bool(member and not member.bot and has_novus_member_role(member))
def rank(member):
    names=roles(member)
    return next((r for r in reversed(RANKS) if r in names),None)

def reporting_rank(member):
    """Report a real tenure or staff role; never invent a tenure rank."""
    tenure=rank(member)
    if tenure:
        return tenure
    ids={r.id for r in member.roles}
    return next((label for role_id,label in STAFF_REPORT_RANKS if role_id in ids),"member")

def report_rank_pairs(counts):
    extras=[label for _,label in STAFF_REPORT_RANKS]+["member"]
    return [(r.title(),counts.get(r,0)) for r in RANKS]+[(r.title(),counts[r]) for r in extras if counts.get(r,0)]
def month_start(value):
    return value.astimezone(ET).replace(day=1,hour=0,minute=0,second=0,microsecond=0)
def previous_month(value):
    return month_start(value-dt.timedelta(days=1))
def pct(n,d):
    return f"{100*n/d:.1f}% ({n}/{d})" if d else "Not measurable"
def started():
    return parse(query("SELECT value FROM council_analytics_meta WHERE key='started_at'")[0][0])
def events(start,end):
    return query("SELECT member_id,occurred_at,event,detail FROM council_member_events WHERE occurred_at>=? AND occurred_at<?",(stamp(start),stamp(end)))
def snapshot_near(target):
    rows=query("SELECT captured_at,roster_json FROM council_roster_snapshots WHERE captured_at<=? ORDER BY captured_at DESC LIMIT 1",(stamp(target),))
    if not rows or (target-parse(rows[0][0])).total_seconds()>3600*2:
        return None
    return set(json.loads(rows[0][1]))
def coverage_ok(start,end):
    if started()>start:
        return False
    times=[parse(r[0]) for r in query("SELECT captured_at FROM council_roster_snapshots WHERE captured_at>=? AND captured_at<=? ORDER BY captured_at",(stamp(start-dt.timedelta(hours=2)),stamp(end)))]
    times=[t for t in times if t]
    if not times or (times[0]-start).total_seconds()>7200 or (end-times[-1]).total_seconds()>7200:
        return False
    return all((b-a).total_seconds()<=7200 for a,b in zip(times,times[1:]))
def monthly_series(rows, key, metrics, limit=12):
    """Calendar-aligned history; missing periods and missing coverage stay null."""
    history={}
    for month,raw in rows:
        try:
            dt.datetime.strptime(month,"%Y-%m")
            value=json.loads(raw)
            if isinstance(value,dict):
                history[month]=value
        except (ValueError,TypeError):
            continue
    history[key]=metrics
    try:
        cursor=dt.datetime.strptime(key,"%Y-%m").replace(tzinfo=ET)
    except ValueError:
        return []
    result=[]
    for _ in range(limit):
        month=cursor.strftime("%Y-%m")
        result.append((month,history.get(month,{})))
        cursor=previous_month(cursor)
    result.reverse()
    while result and not result[0][1]:
        result.pop(0)
    return result

def observed_rate(n,d):
    return 100*n/d if d else None

CA_TIERS=("Below Easy","Easy","Medium","Hard","Elite","Master","Grandmaster")

def rank_correlation(pairs):
    """Spearman with average tied ranks, descriptive only."""
    if len(pairs)<10:
        return None
    def ranks(values):
        order=sorted(range(len(values)),key=values.__getitem__)
        out=[0.0]*len(values)
        i=0
        while i<len(order):
            j=i+1
            while j<len(order) and values[order[j]]==values[order[i]]:
                j+=1
            for k in order[i:j]:
                out[k]=(i+j+1)/2
            i=j
        return out
    x,y=zip(*pairs)
    try:
        return statistics.correlation(ranks(x),ranks(y))
    except statistics.StatisticsError:
        return None

def runeprofile_metrics(rows, primary_owners, account_gains, covered_accounts, start, end, raid_gains=None, raid_covered=None):
    """One verified main per member; no alt mixing or unknown-to-zero conversions."""
    history=defaultdict(list)
    for wid,rsn,checked,updated,tier,points,obtained,total,status,tasks in rows:
        t=parse(checked)
        if wid in primary_owners and t and t<=end:
            history[wid].append((t,tier,points,obtained,total,status,tasks))
    tiers=Counter()
    pairs=[]
    raid_pairs=[]
    collection_pairs=[]
    cohort=defaultdict(list)
    clogs=[]
    task_counts=[]
    point_counts=[]
    ca_deltas=[]
    clog_deltas=[]
    task_deltas=[]
    promotions=0
    comparable=0
    for wid,records in history.items():
        records.sort()
        # Latest observation must be recent; CA and collection coverage differ.
        latest=records[-1]
        if end-latest[0]>dt.timedelta(days=7):
            continue
        t,tier,points,obtained,total,status,tasks=latest
        if type(obtained) is int and type(total) is int and 0<=obtained<=total and total>0:
            clogs.append((obtained,total))
            if wid in covered_accounts:
                collection_pairs.append((obtained/total,account_gains.get(wid,0)))
        if status=="tracked" and type(points) is int and points>0 and (tier is None or tier in CA_TIERS):
            tier=tier or "Below Easy"
            tiers[tier]+=1
            point_counts.append(points)
            if type(tasks) is int:
                task_counts.append(tasks)
            if wid in covered_accounts:
                gain=account_gains.get(wid,0)
                pairs.append((points,gain))
                cohort[tier].append(gain)
            if raid_gains is not None and wid in (raid_covered or set()):
                raid_pairs.append((points,raid_gains.get(wid,0)))
        period=[r for r in records if start<=r[0]<=end]
        if len(period)<2:
            continue
        a,b=period[0],period[-1]
        if a[5]==b[5]=="tracked" and type(a[2]) is int and type(b[2]) is int and b[2]>=a[2]:
            ca_deltas.append(b[2]-a[2])
            comparable+=1
            if (a[1] or "Below Easy") in CA_TIERS and (b[1] or "Below Easy") in CA_TIERS and CA_TIERS.index(b[1] or "Below Easy")>CA_TIERS.index(a[1] or "Below Easy"):
                promotions+=1
        if type(a[3]) is int and type(b[3]) is int and a[4]==b[4] and b[3]>=a[3]:
            clog_deltas.append(b[3]-a[3])
        if a[5]==b[5]=="tracked" and type(a[6]) is int and type(b[6]) is int and b[6]>=a[6]:
            task_deltas.append(b[6]-a[6])
    return {"main_count":len(primary_owners),"ca_count":len(point_counts),"tiers":dict(tiers),
        "median_points":statistics.median(point_counts) if point_counts else None,
        "task_count":len(task_counts),"tasks_total":sum(task_counts) if task_counts else None,
        "clog_count":len(clogs),"clog_total":sum(a for a,b in clogs) if clogs else None,
        "clog_possible":sum(b for a,b in clogs) if clogs else None,
        "paired":len(pairs),"rho":rank_correlation(pairs),"raid_paired":len(raid_pairs),"raid_rho":rank_correlation(raid_pairs),"clog_paired":len(collection_pairs),"clog_rho":rank_correlation(collection_pairs),
        "tier_activity":{k:{"n":len(v),"engaged":sum(x>0 for x in v),"median_kc":statistics.median(v)} for k,v in cohort.items()},
        "ca_delta":sum(ca_deltas) if ca_deltas else None,"ca_delta_n":len(ca_deltas),
        "clog_delta":sum(clog_deltas) if clog_deltas else None,"clog_delta_n":len(clog_deltas),
        "task_delta":sum(task_deltas) if task_deltas else None,"task_delta_n":len(task_deltas),
        "tier_advances":promotions if comparable else None}

def record(member,event,detail=None):
    with closing(db()) as conn,conn:
        conn.execute("INSERT INTO council_member_events(member_id,occurred_at,event,detail) VALUES (?,?,?,?)",(member,stamp(now()),event,detail))

class CouncilAnalyticsCog(commands.Cog):
    def __init__(self,bot):
        self.bot=bot
        self.last_snapshot=None
        self._november_repair_lock=asyncio.Lock()
        self.tick.start()
        self.november_leader_repair.start()
    def cog_unload(self):
        self.tick.cancel()
        self.november_leader_repair.cancel()
    def council_channel(self,guild):
        channel=guild.get_channel(CHANNEL)
        if not isinstance(channel,discord.TextChannel) or channel.name.casefold()!="council-chat" or channel.permissions_for(guild.default_role).view_channel:
            return None
        for role in guild.roles:
            if role.id not in COUNCIL and not role.is_bot_managed() and not role.permissions.administrator and channel.permissions_for(role).view_channel:
                return None
        for target,overwrite in channel.overwrites.items():
            if isinstance(target,discord.Member) and not target.bot and overwrite.view_channel is True and not any(r.id in COUNCIL for r in target.roles) and not target.guild_permissions.administrator:
                return None
        return channel
    def mod_highlight_channel(self,guild):
        channel=guild.get_channel(MOD_CHAT_ID)
        if (not isinstance(channel,discord.TextChannel) or channel.name.casefold()!="mod-chat"
                or not guild.chunked or not guild.me or channel.permissions_for(guild.default_role).view_channel):
            return None
        perms=channel.permissions_for(guild.me)
        if not (perms.view_channel and perms.send_messages and perms.embed_links and perms.read_message_history):
            return None
        for member in guild.members:
            if not member.bot and not member.guild_permissions.administrator and not any(r.id in STAFF_IDS for r in member.roles) and channel.permissions_for(member).view_channel:
                return None
        return channel

    def roster(self,guild):
        return {m.id:m for m in guild.members if full(m)}
    def capture(self,guild):
        t=now()
        if self.last_snapshot and (t-self.last_snapshot).total_seconds()<14*60:
            return
        if not guild.chunked:
            return
        with closing(db()) as conn,conn:
            conn.execute("INSERT OR IGNORE INTO council_roster_snapshots VALUES (?,?)",(stamp(t),json.dumps(sorted(self.roster(guild)))))
        self.last_snapshot=t
    @commands.Cog.listener()
    async def on_member_update(self,before,after):
        if after.guild.id!=GUILD or after.bot:
            return
        try:
            b,a=full(before),full(after)
            if b!=a:
                record(after.id,"joined" if a else "departed")
            if a and b:
                old,new=rank(before),rank(after)
                if old and new and RANKS.index(new)>RANKS.index(old):
                    record(after.id,"promotion",new)
                for role in (roles(after)-roles(before))&DIARY:
                    record(after.id,"diary",role)
        except Exception:
            logger.exception("Council analytics member event failed")
    @commands.Cog.listener()
    async def on_member_remove(self,member):
        if member.guild.id==GUILD and full(member):
            try:
                record(member.id,"departed","server departure")
            except Exception:
                logger.exception("Council analytics departure failed")
    @commands.Cog.listener()
    async def on_member_join(self,member):
        if member.guild.id==GUILD and full(member):
            try:
                record(member.id,"joined","server join")
            except Exception:
                logger.exception("Council analytics join failed")
    async def wom(self,group_id,endpoint="",params=None):
        try:
            async with self.bot.http_session.get(f"https://api.wiseoldman.net/v2/groups/{group_id}"+endpoint,params=params,headers=build_wom_headers(),timeout=60) as response:
                if response.status!=200:
                    logger.warning("Council WOM %s status=%s",endpoint,response.status)
                    return None
                return await response.json()
        except Exception:
            logger.exception("Council WOM request failed %s",endpoint)
            return None
    async def activity(self,group,start,end):
        result=[]
        seen=set()
        complete=False
        for page in range(100):
            rows=await self.wom(group,"/activity",{"limit":50,"offset":page*50})
            if not isinstance(rows,list):
                break
            if not rows:
                complete=True
                break
            dates=[]
            for row in rows:
                if not isinstance(row,dict):
                    continue
                when=parse(row.get("createdAt"))
                if not when:
                    continue
                dates.append(when)
                key=(row.get("playerId"),row.get("type"),row.get("role"),row.get("createdAt"))
                if key not in seen and start<=when<end:
                    seen.add(key)
                    result.append(row)
            if dates and min(dates)<start:
                complete=True
                break
            if len(rows)<50:
                complete=True
                break
            await asyncio.sleep(0.2)
        return Counter(r.get("type") for r in result),complete
    def recruitment(self,start,end):
        rows=query("""SELECT r.channel_id,r.applicant_id,r.message_id,o.origin,a.pathway,a.approved_at
            FROM application_kc_reports r
            LEFT JOIN council_application_origins o ON o.channel_id=r.channel_id AND o.applicant_id=r.applicant_id
            LEFT JOIN application_final_approvals a ON a.channel_id=r.channel_id AND a.message_id=r.message_id
            WHERE r.channel_id!=? AND r.applicant_id IS NOT NULL""",(TEST_CHANNEL,))
        opened=approved=converted=unknown=0
        pathways=Counter()
        for channel,applicant,message,origin,pathway,approved_at in rows:
            created=discord.utils.snowflake_time(message)
            approval=parse(approved_at)
            in_window=start<=created<end
            approval_window=bool(approval and start<=approval<end)
            if origin not in ("new","trial"):
                if origin is None and (in_window or approval_window):
                    unknown+=1
                continue
            if in_window:
                opened+=1
                if approval and approval<end:
                    converted+=1
            if approval_window:
                approved+=1
                pathways[pathway]+=1
        return opened,approved,converted,pathways,unknown
    def recruitment_detail(self,start,end):
        rows=query("""SELECT r.applicant_id,r.message_id,o.origin,a.pathway,a.approved_at
            FROM application_kc_reports r
            JOIN council_application_origins o ON o.channel_id=r.channel_id AND o.applicant_id=r.applicant_id
            LEFT JOIN application_final_approvals a ON a.channel_id=r.channel_id AND a.message_id=r.message_id
            WHERE r.channel_id!=? AND r.applicant_id IS NOT NULL AND o.origin IN ('new','trial')""",(TEST_CHANNEL,))
        durations=[]
        # One earliest recorded approval per person, never count repeat applications twice.
        first={}
        for member,message,origin,pathway,approved_at in rows:
            when=parse(approved_at)
            if not when or when>=end:
                continue
            opened=discord.utils.snowflake_time(message)
            if start<=when<end and when>=opened:
                durations.append((when-opened).total_seconds()/3600)
            if member not in first or when<first[member][0]:
                first[member]=(when,pathway)
        # Point-in-time roster retention for first recorded approvals whose horizon
        # matured this period. No inference for missing snapshots or pretracking approvals.
        outcomes={}
        path_outcomes={}
        for days in (30,60,90):
            n=d=0
            by_path=defaultdict(lambda:[0,0])
            for member,(when,pathway) in first.items():
                horizon=when+dt.timedelta(days=days)
                if when<started() or not start<=horizon<end:
                    continue
                roster=snapshot_near(horizon)
                if roster is None:
                    continue
                retained=int(member in roster)
                n+=retained;d+=1
                if pathway in PATHWAYS:
                    by_path[pathway][0]+=retained;by_path[pathway][1]+=1
            outcomes[str(days)]={"retained":n,"measured":d,"rate":observed_rate(n,d)}
            path_outcomes[str(days)]={p:{"retained":v[0],"measured":v[1],"rate":observed_rate(*v)} for p,v in by_path.items()}
        return {"approval_hours":statistics.median(durations) if durations else None,
                "approval_sample":len(durations),"cohort_retention":outcomes,"pathway_retention":path_outcomes}
    def trial_stats(self,start,end):
        rows=query("SELECT discord_id,started_at,entry_source,ended_at,outcome FROM trial_analytics_episodes WHERE guild_id=?",(GUILD,))
        approvals=query("""SELECT r.applicant_id,a.pathway,a.approved_at FROM application_final_approvals a
            JOIN application_kc_reports r ON r.channel_id=a.channel_id AND r.message_id=a.message_id
            WHERE r.applicant_id IS NOT NULL AND r.channel_id!=?""",(TEST_CHANNEL,))
        by_member=defaultdict(list)
        for member,pathway,t in approvals:
            when=parse(t)
            if when:
                by_member[member].append((when,pathway))
        active=new=late=passed=other=unknown=departed=0
        durations=[]
        for member,began,source,ended,outcome in rows:
            b,e=parse(began),parse(ended)
            if not b or b>=end:
                continue
            if not e or e>=end:
                active+=1
            if start<=b<end:
                if source=="role_event":
                    new+=1
                else:
                    late+=1
            if not e or not start<=e<end:
                continue
            matches=[p for t,p in by_member[member] if b<=t and abs((t-e).total_seconds())<=900]
            if outcome in ("passed","promoted_unconfirmed"):
                if matches and matches[-1]=="raidtrial":
                    passed+=1
                    if source=="role_event":
                        durations.append((e-b).total_seconds()/86400)
                elif matches:
                    other+=1
                else:
                    unknown+=1
            else:
                departed+=1
        vouches=sum(1 for (v,) in query("SELECT created_at FROM trial_vouches WHERE guild_id=?",(GUILD,)) if parse(v) and start<=parse(v)<end)
        return active,new,late,passed,other,unknown,departed,vouches,durations
    async def build(self,guild,start,end,key,lifetime=False,preview=False):
        members=self.roster(guild)
        trial_now=sum(1 for m in guild.members if not m.bot and not has_non_clan_role(m) and "trial member" in roles(m))
        configs=query("SELECT group_id FROM guild_configs WHERE guild_id=?",(GUILD,))
        group_id=configs[0][0] if configs else None
        group=await self.wom(group_id) if group_id else None
        if not isinstance(group,dict) or not isinstance(group.get("memberships"),list) or not group["memberships"]:
            raise RuntimeError("WOM roster unavailable; report not posted")
        roster=group["memberships"]
        group_created=parse(group.get("createdAt"))
        joined_dates=[get_membership_joined_at(m) for m in roster]
        joined_dates=[t for t in joined_dates if t and t<=end]
        dates=[t for t in [group_created]+joined_dates if t and t<=end]
        if lifetime:
            if not dates:
                raise RuntimeError("No verified lifetime start date")
            start=min(dates)
        links=query("SELECT discord_id,rsn,wom_id FROM links WHERE guild_id=?",(GUILD,))
        alts=query("SELECT discord_id,rsn,wom_id FROM alt_links WHERE guild_id=?",(GUILD,))
        owners={}
        tenures=[]
        linked=set()
        for member,rsn,pid in links:
            if member not in members:
                continue
            match=find_primary_wom_membership(rsn,pid,roster)
            if not match:
                continue
            player=match.get("player",{}).get("id")
            if player is None:
                continue
            linked.add(member)
            owners[player]=member
            joined=get_membership_joined_at(match)
            if joined and joined<=now():
                tenures.append((now()-joined).days)
        primary_owners=dict(owners)
        for member,rsn,pid in alts:
            if member not in linked:
                continue
            match=find_primary_wom_membership(rsn,pid,roster)
            if match and match.get("player",{}).get("id") is not None:
                owners.setdefault(match["player"]["id"],member)
        gains=await self.wom(group_id,"/bulk-gained",{"startDate":stamp(start),"endDate":stamp(end)})
        account_activity,activity_complete=await self.activity(group_id,start,end)
        if not isinstance(gains,list) or not activity_complete:
            raise RuntimeError("Council WOM queries incomplete; report deferred")
        ev=events(start,end)
        kinds=Counter(e[2] for e in ev)
        promo=Counter(e[3] for e in ev if e[2]=="promotion")
        diary=Counter(e[3] for e in ev if e[2]=="diary")
        start_set=snapshot_near(start)
        end_set=set(members) if lifetime or preview else snapshot_near(end)
        complete=coverage_ok(start,end) and start_set is not None and end_set is not None
        opened,approved,converted,paths,unknown_apps=self.recruitment(start,end)
        active,new,late,passed,other,unknown,departed,vouches,durations=self.trial_stats(start,end)
        kc=Counter()
        observed=set()
        active_players=set()
        covered_accounts=set()
        first=Counter()
        member_gains=Counter()
        account_gains=Counter()
        account_raid_gains=Counter()
        raid_covered=set()
        if isinstance(gains,list):
            seen=set()
            for entry in gains:
                if not isinstance(entry,dict):
                    continue
                pid=entry.get("player",{}).get("id")
                if pid not in owners or pid in seen:
                    continue
                a,b=parse(entry.get("startDate")),parse(entry.get("endDate"))
                if not a or not b or a>=b:
                    continue
                seen.add(pid)
                for metric in entry.get("data",[]):
                    if not isinstance(metric,dict):
                        continue
                    name=metric.get("metric")
                    x,y,g=metric.get("start"),metric.get("end"),metric.get("gained")
                    if name not in BOSSES or type(x) is not int or type(y) is not int or type(g) is not int or min(x,y)<0 or g<0:
                        continue
                    observed.add(name)
                    covered_accounts.add(pid)
                    if name in RAID_METRICS.values():
                        raid_covered.add(pid)
                        account_raid_gains[pid]+=g
                    kc[name]+=g
                    if g>0:
                        active_players.add(owners[pid])
                        member_gains[owners[pid]]+=g
                        account_gains[pid]+=g
                    if name in ("tzkal_zuk","sol_heredit") and x==0 and y>=1:
                        first[name]+=1
        member_raid_gains=Counter()
        for pid,gain in account_raid_gains.items():
            member_raid_gains[owners[pid]]+=gain
        measured_members={owners[p] for p in covered_accounts}
        rp_rows=[]
        if query("SELECT 1 FROM sqlite_master WHERE type='table' AND name='runeprofile_observations'"):
            rp_rows=query("SELECT wom_id,rsn,checked_at,profile_updated_at,tier,points,collection_obtained,collection_total,status,completed_tasks FROM runeprofile_observations")
        rp=runeprofile_metrics(rp_rows,primary_owners,account_gains,covered_accounts,start,end,account_raid_gains,raid_covered)
        if query("SELECT 1 FROM sqlite_master WHERE type='table' AND name='runeprofile_ca_awards'"):
            rp["role_awards"]=dict(Counter(tier for wid,tier in query("SELECT wom_id,tier FROM runeprofile_ca_awards WHERE awarded_at>=? AND awarded_at<?",(stamp(start),stamp(end))) if wid in primary_owners))
        else:
            rp["role_awards"]={}
        rank_counts=Counter(reporting_rank(m) for m in members.values())
        label=lambda t:t.astimezone(ET).strftime("%b %d, %Y")
        # End is exclusive for the calendar report.
        period=f"{label(start)} to {label(end if lifetime else end-dt.timedelta(seconds=1))}"
        report_date=end.astimezone(ET)
        review_label=f"{start.astimezone(ET):%B %Y} Review"
        title=("✦ Monthly Novus Report | Lifetime Edition" if lifetime else
               f"✦ Monthly Novus Report | {start.astimezone(ET):%B %Y}" if preview else
               f"✦ {report_date:%B} {report_date.day} Council Report | {review_label}")
        embed=discord.Embed(title=title,description=f"**{period}**\n{'Earliest verified WOM/clan records to date.' if lifetime else 'Previous calendar month.'}\nCouncil only • Aggregate metrics",color=discord.Color.blurple(),timestamp=now())
        if preview:
            embed.title += " | Preview"
        embed.set_thumbnail(url=(guild.icon or self.bot.user.display_avatar).url)
        def field(name,value):
            embed.add_field(name=name,value=value[:1024],inline=False)
        membership=f"**Full Members:** {len(members)} • **Trial Members:** {trial_now}\n**WOM accounts:** {len(roster)} • **Linked full members:** {len(linked)}"
        membership+="\n**Period-end full members:** "+(str(len(end_set)) if end_set is not None else "Unavailable")
        membership+=f"\n**Observed member joins / departures:** {kinds['joined']} / {kinds['departed']}"+("" if complete else " (partial history)")
        membership+=f"\n**Net member growth:** {len(end_set)-len(start_set):+d}" if complete else "\n**Net member growth:** baseline establishing"
        membership+=f"\n**WOM account joins / leaves:** {account_activity['joined']} / {account_activity['left']}"+("" if activity_complete else " (partial)")
        field("Membership Overview",membership)
        retention=(f"**Period retention:** {pct(len(start_set&end_set),len(start_set))}" if complete else "**Period retention:** baseline establishing")
        if tenures:
            retention+=f"\n**Current in-game stint:** mean {statistics.mean(tenures):.0f}d • median {statistics.median(tenures):.0f}d ({len(tenures)} known)"
        else:
            retention+="\n**Current stint:** unavailable"
        for days in (30,60,90):
            target=end-dt.timedelta(days=days)
            base=snapshot_near(target)
            value=pct(len(base&end_set),len(base)) if base is not None and end_set is not None and coverage_ok(target,end) else "Baseline establishing"
            retention+=f"\n**{days}-day roster retention:** {value}"
        field("Member Retention",retention)
        recruitment=f"**Classified applications / approvals:** {opened} / {approved}\n**Application cohort approved by cutoff:** {pct(converted,opened)}\n**Historical unclassified tickets excluded:** {unknown_apps}\n"
        recruitment+="\n".join(f"{PATHWAYS[p]}: {paths[p]}" for p in PATHWAYS)
        recruitment+="\nStaff tests/existing members excluded where known; manual approvals not included."
        field("Recruitment",recruitment)
        t=f"**Active tracked trials at cutoff:** {active}\n**New / late-observed trials:** {new} / {late}\n**Vouch-based / other-path graduations:** {passed} / {other}\n**Unclassified graduations:** {unknown}\n**Closed without graduation:** {departed} (reason unknown)\n**Vouches recorded:** {vouches}\n**Confirmed vouch graduation share of classified closures:** {pct(passed,passed+other+departed) if passed+other+departed and not unknown else 'Not yet measurable'}"
        t+="\n**Median confirmed trial duration:** "+(f"{statistics.median(durations):.1f} days" if durations else "Not yet measurable")
        field("Raid Trial Analytics",t)
        family_gains=raid_family_gains(kc,observed)
        raid_total=sum(v for v in family_gains.values() if v is not None)
        if covered_accounts:
            p=f"**Observed raid gains:** {raid_total:,} KC\n"+"\n".join(f"{name}: {value:,}" if value is not None else f"{name}: N/A" for name,value in family_gains.items())
            top=[(m,n) for m,n in kc.most_common() if m not in RAID_METRICS.values() and n>0][:5]
            if top:
                p+="\n**Top non-raid bosses:** "+", ".join(f"{m.replace('_',' ').title()} {n:,}" for m,n in top)
            p+="\nCurrent linked in-clan accounts; gains can predate joining."
        else:
            p="WOM gains unavailable or insufficient comparable snapshots."
        field("PvM Activity",p)
        field("Member Achievements",f"**Observed first-KC transitions (0 to 1+):** Inferno {first['tzkal_zuk']:,} / Colosseum {first['sol_heredit']:,}" if covered_accounts else "**First-KC transitions:** unavailable")
        last=embed.fields[-1].value
        embed.set_field_at(len(embed.fields)-1,name="Member Achievements",value=last+f"\n**PvM Diary role awards:** {sum(diary.values())} observed\n**Approved PBs:** Separate bot data unavailable\nFirst-KC counts are lower bounds, not a complete achievement history.",inline=False)
        field("Tenure Progression",f"**Observed promotions:** {sum(promo.values())}"+("" if complete else " (partial history)")+"\n**Current ranks:** "+" • ".join(f"{label} {count}" for label,count in report_rank_pairs(rank_counts))+(f"\nMember-only roles to review: {rank_counts['member']}" if rank_counts["member"] else ""))
        engagement=(f"**Members with positive boss/raid gains:** {pct(len(active_players),len(measured_members))}\n**No positive observed gains:** {len(measured_members-active_players)}\n**No comparable data:** {len(set(members)-measured_members)}\n**Account coverage:** {len(covered_accounts)}/{len(owners)} linked accounts" if covered_accounts else "WOM gain coverage unavailable.")
        field("Member Engagement",engagement)
        metrics={"full":len(end_set) if end_set is not None else None,"raid_kc":raid_total if covered_accounts else None,"activity_members":len(active_players) if covered_accounts else None,"measured":len(measured_members),"coverage_accounts":len(covered_accounts),"owners":len(owners),"joins":kinds["joined"] if complete else None,"departures":kinds["departed"] if complete else None,"approved":approved if complete else None,"trial_passed":passed if complete and not unknown else None}
        if not lifetime and not preview:
            metrics.update(weighted_pvm_leaders(gains,owners,limit=10))
            metrics["top_raiders"]=top_gain_members(member_raid_gains,limit=10)
        detail=self.recruitment_detail(start,end) if not lifetime else {}
        metrics.update({"recruitment_approval_rate":observed_rate(converted,opened) if complete else None,
                        "approval_hours":detail.get("approval_hours") if complete else None,
                        "approval_sample":detail.get("approval_sample",0),
                        "pvm_engagement_rate":observed_rate(len(active_players),len(measured_members)) if covered_accounts else None,
                        "pvm_top10_share":observed_rate(sum(v for _,v in member_gains.most_common(10)),sum(member_gains.values())) if covered_accounts else None,
                        "roster_retention_rate":observed_rate(len(start_set&end_set),len(start_set)) if complete else None,
                        "cohort_retention":detail.get("cohort_retention",{}),
                        "pathway_retention":detail.get("pathway_retention",{})})
        metrics.update({"rp_ca_count":rp["ca_count"] or None,"rp_median_points":rp["median_points"],"rp_clog_count":rp["clog_count"] or None,
                        "rp_ca_delta":rp["ca_delta"],"rp_clog_delta":rp["clog_delta"],"rp_task_delta":rp["task_delta"],"rp_paired":rp["paired"] or None,
                        "rp_ca_delta_n":rp["ca_delta_n"],"rp_clog_delta_n":rp["clog_delta_n"],"rp_task_delta_n":rp["task_delta_n"]})
        for horizon,outcome in detail.get("cohort_retention",{}).items():
            metrics["new_retention_"+horizon]=outcome["rate"]
        # Only comparable calendar months, never the lifetime aggregate.
        trend=monthly_series(query("SELECT report_key,metrics_json FROM council_monthly_reports WHERE report_key LIKE '____-__' AND report_key<? ORDER BY report_key",(key,)),key,metrics) if not lifetime and not preview else []
        previous_key=previous_month(start).strftime("%Y-%m") if not lifetime and not preview else None
        prior=query("SELECT metrics_json FROM council_monthly_reports WHERE report_key=?",(previous_key,)) if previous_key else []
        if prior:
            old=json.loads(prior[0][0])
            comparisons=[]
            for key_,title in (("full","Full members"),("raid_kc","Observed raid KC"),("joins","Member joins"),("departures","Member departures"),("approved","Classified approvals"),("trial_passed","Confirmed raid trial graduations")):
                a,b=metrics.get(key_),old.get(key_)
                comparisons.append(f"{title}: {a-b:+,}" if a is not None and b is not None else f"{title}: not comparable")
            comparisons.append("PvM totals reflect each report's available account coverage, not a fixed cohort.")
            field("Month-over-Month Comparison","\n".join(comparisons))
        else:
            field("Month-over-Month Comparison","Baseline report. Regular monthly comparisons begin once two complete comparable reports exist.")
        field("Data Coverage",f"Prospective roster tracking began {label(started())}. Historical member events and trial outcomes are incomplete. WOM gains cover current linked full-member accounts only; departed accounts and unranked metrics are not reconstructed. Current headcounts/ranks are as of report generation.")
        embed.set_footer(text="Novus Sync - Council Report")
        if len(embed)>5900:
            raise RuntimeError("Council report exceeds embed budget")
        chart_data={
            "period":period,"lifetime":lifetime,"preview":preview,"full":len(members),"trial":trial_now,
            "wom":len(roster),"linked":len(linked),"tenures":tenures,
            "joins":kinds["joined"],"departures":kinds["departed"],"complete":complete,
            "wom_joins":account_activity["joined"],"wom_leaves":account_activity["left"],"wom_complete":activity_complete,
            "retention":(100*len(start_set&end_set)/len(start_set)) if complete and start_set else None,
            "opened":opened,"approved":approved,"converted":converted,"unknown_apps":unknown_apps,
            "paths":dict(paths),"active":active,"new":new,"late":late,"passed":passed,"other":other,
            "unknown":unknown,"departed":departed,"vouches":vouches,
            "duration":statistics.median(durations) if durations else None,
            "raids":family_gains,"raid_modes":{label:kc[metric] if metric in observed else None for label,metric in RAID_METRICS.items()},
            "bosses":{m.replace("_"," ").title():n for m,n in kc.most_common() if m not in RAID_METRICS.values() and n>0},
            "first":dict(first),"diary":sum(diary.values()),"promotions":dict(promo),
            "ranks":dict(rank_counts),"engaged":len(active_players),"measured":len(measured_members),
            "unmeasured":len(set(members)-measured_members),"covered":len(covered_accounts),"owners":len(owners),
            "prior":json.loads(prior[0][0]) if prior else None,"metrics":metrics,"trend":trend,"runeprofile":rp
        }
        return embed,metrics,chart_data

    @staticmethod
    def report_matches(message,key,title):
        return any(e.footer.text==f"Novus Analytics • Council only • {key}" or
                   (e.footer.text=="Novus Sync - Council Report" and e.title==title)
                   for e in message.embeds)

    async def deliver(self,guild,channel,start,end,key,lifetime=False,preview=False):
        saved=query("SELECT message_id,sent_at FROM council_monthly_reports WHERE report_key=?",(key,))
        if saved:
            # Persisted reports are fixed historical baselines; do not rewrite every cycle.
            return
        if not lifetime and not preview:
            day=now().astimezone(ET).date().isoformat()
            if not query("SELECT value FROM bot_stats WHERE key=?", (f"daily_sync_complete:{GUILD}:{day}",)):
                logger.info("Council monthly report deferred pending verified daily staff sync")
                return
        # Durable recovery: a successful Discord send before a DB commit is
        # recognized by the exact bot-owned footer, never sent twice.
        report_date=end.astimezone(ET)
        title=("✦ Monthly Novus Report | Lifetime Edition" if lifetime else
               f"✦ Monthly Novus Report | {start.astimezone(ET):%B %Y} | Preview" if preview else
               f"✦ {report_date:%B} {report_date.day} Council Report | {start.astimezone(ET):%B %Y} Review")
        async for message in channel.history(limit=500):
            if message.author.id==self.bot.user.id and self.report_matches(message,key,title):
                with closing(db()) as conn,conn:
                    conn.execute("INSERT OR IGNORE INTO council_monthly_reports VALUES (?,?,?,?)",(key,message.id,"{}",stamp(message.created_at)))
                logger.info("Council report recovered key=%s message=%s",key,message.id)
                return
        embed,metrics,chart_data=await self.build(guild,start,end,key,lifetime,preview=preview)
        images=await asyncio.to_thread(render_dashboards,chart_data)
        embed,chart_embeds,files=dashboard_message(embed,images,chart_data,guild=guild)
        if self.council_channel(guild)!=channel:
            raise RuntimeError("Council channel privacy changed")
        message=await channel.send(embeds=[embed]+chart_embeds,files=files,allowed_mentions=discord.AllowedMentions.none())
        logger.info("Council report posted key=%s channel=%s message=%s metrics=%s",key,channel.id,message.id,json.dumps(metrics,sort_keys=True))
        with closing(db()) as conn,conn:
            conn.execute("INSERT OR IGNORE INTO council_monthly_reports VALUES (?,?,?,?)",(key,message.id,json.dumps(metrics),stamp(now())))
    async def revise_preview(self,guild,channel):
        key="preview-2026-11-28-council"
        revision="preview-v3-runeprofile-2026-11-28"
        if query("SELECT value FROM council_analytics_meta WHERE key=?",(revision,)):
            return
        saved=query("SELECT message_id,sent_at FROM council_monthly_reports WHERE report_key=?",(key,))
        if not saved:
            return
        message=await channel.fetch_message(saved[0][0])
        title="✦ Monthly Novus Report | November 2026 | Preview"
        if message.author.id!=self.bot.user.id or not self.report_matches(message,key,title):
            raise RuntimeError("Council preview identity mismatch")
        end=now()
        embed,metrics,data=await self.build(guild,month_start(end),end,key,preview=True)
        images=await asyncio.to_thread(render_dashboards,data)
        embed,cards,files=dashboard_message(embed,images,data,guild=guild)
        if self.council_channel(guild)!=channel:
            raise RuntimeError("Council privacy changed")
        try:
            await message.edit(embeds=[embed]+cards,attachments=files,allowed_mentions=discord.AllowedMentions.none())
            confirmed=await channel.fetch_message(message.id)
            if not self.report_matches(confirmed,key,title) or len(confirmed.embeds)!=len(cards)+1 or sum(bool(e.image.url) for e in confirmed.embeds)!=len(files):
                raise RuntimeError("Council preview readback mismatch")
            with closing(db()) as conn,conn:
                conn.execute("UPDATE council_monthly_reports SET metrics_json=? WHERE report_key=?",(json.dumps(metrics),key))
                conn.execute("INSERT OR IGNORE INTO council_analytics_meta VALUES (?,?)",(revision,str(message.id)))
            logger.info("Council preview revised in place message=%s dashboards=%s rp_coverage=%s paired=%s",message.id,len(files),data["runeprofile"]["ca_count"],data["runeprofile"]["paired"])
        finally:
            for file in files:file.close()

    async def remove_november_key_context(self,guild,channel):
        """Repair image bindings while removing the text-only context card."""
        key="2026-11"
        revision="repair-dashboard-images-2026-12-01-v2"
        if query("SELECT value FROM council_analytics_meta WHERE key=?",(revision,)):
            return
        saved=query("SELECT message_id FROM council_monthly_reports WHERE report_key=?",(key,))
        if not saved:
            return
        message=await channel.fetch_message(saved[0][0])
        title="✦ December 1 Council Report | November 2026 Review"
        if message.author.id!=self.bot.user.id or not self.report_matches(message,key,title):
            raise RuntimeError("Council report identity mismatch")
        if self.council_channel(guild)!=channel:
            raise RuntimeError("Council privacy changed")
        summary=next((e.copy() for e in message.embeds if e.title==title),None)
        if summary is None:
            raise RuntimeError("Original report summary unavailable")
        original=[a for a in message.attachments if a.filename.startswith("novus-") and a.filename.endswith(".png")]
        files=[]
        cards=[]
        try:
            # Re-upload the exact original dashboard bytes instead of reusing
            # fetched embeds whose image URL may be stale or stripped by Discord.
            if original:
                for attachment in original:
                    data=await attachment.read()
                    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
                        raise RuntimeError("Original dashboard is not a PNG")
                    files.append(discord.File(io.BytesIO(data),filename=attachment.filename))
                    cards.append(discord.Embed(color=discord.Color.blurple()).set_image(url="attachment://"+attachment.filename))
            else:
                # If Discord discarded the files, rebuild the same historical
                # reporting window, preserving the original summary and metrics.
                end=dt.datetime(2026,12,1,tzinfo=ET)
                rebuilt,_,data=await self.build(guild,previous_month(end),end,key)
                images=await asyncio.to_thread(render_dashboards,data)
                _,cards,files=dashboard_message(rebuilt,images,data,guild=guild)
                logger.warning("Original dashboard files missing; regenerated November reporting window")
            if not cards or len(cards)!=len(files):
                raise RuntimeError("Dashboard image count mismatch")
            if self.council_channel(guild)!=channel:
                raise RuntimeError("Council privacy changed")
            filenames=[f.filename for f in files]
            await message.edit(embeds=[summary]+cards,attachments=files,allowed_mentions=discord.AllowedMentions.none())
            confirmed=await channel.fetch_message(message.id)
            actual=[e.image.url for e in confirmed.embeds[1:]]
            if (not self.report_matches(confirmed,key,title)
                    or len(actual)!=len(cards)
                    or any(not u or not str(u).startswith("https://") for u in actual)
                    or [a.filename for a in confirmed.attachments]!=filenames
                    or any(e.title=="Key context" for e in confirmed.embeds)):
                raise RuntimeError("Council dashboard image readback mismatch")
            with closing(db()) as conn,conn:
                conn.execute("INSERT OR IGNORE INTO council_analytics_meta VALUES (?,?)",(revision,str(message.id)))
            logger.info("Council dashboard images repaired in place message=%s images=%s",message.id,len(cards))
        finally:
            for file in files:
                file.close()

    async def monthly_leader_data(self,guild,start,end):
        """Fetch only WOM roster and calendar gains, not unrelated report metrics."""
        configs=query("SELECT group_id FROM guild_configs WHERE guild_id=?",(GUILD,))
        if not configs:
            raise RuntimeError("Council WOM group unavailable")
        group_id=configs[0][0]
        group=await self.wom(group_id)
        if not isinstance(group,dict) or not isinstance(group.get("memberships"),list) or not group["memberships"]:
            raise RuntimeError("Council leaderboard WOM roster unavailable")
        roster=group["memberships"]
        members=self.roster(guild)
        owners={}
        linked=set()
        for member,rsn,pid in query("SELECT discord_id,rsn,wom_id FROM links WHERE guild_id=?",(GUILD,)):
            if member not in members:
                continue
            match=find_primary_wom_membership(rsn,pid,roster)
            player=match.get("player",{}).get("id") if match else None
            if player is not None:
                owners[player]=member
                linked.add(member)
        for member,rsn,pid in query("SELECT discord_id,rsn,wom_id FROM alt_links WHERE guild_id=?",(GUILD,)):
            if member not in linked:
                continue
            match=find_primary_wom_membership(rsn,pid,roster)
            player=match.get("player",{}).get("id") if match else None
            if player is not None:
                owners.setdefault(player,member)
        gains=await self.wom(group_id,"/bulk-gained",{"startDate":stamp(start),"endDate":stamp(end)})
        if not isinstance(gains,list):
            raise RuntimeError("Council leaderboard WOM monthly gains unavailable")
        seen=set()
        covered=set()
        pvm=Counter()
        raids=Counter()
        for entry in gains:
            if not isinstance(entry,dict):
                continue
            pid=entry.get("player",{}).get("id")
            if pid not in owners or pid in seen:
                continue
            a,b=parse(entry.get("startDate")),parse(entry.get("endDate"))
            if not a or not b or a>=b:
                continue
            seen.add(pid)
            for metric in entry.get("data",[]):
                if not isinstance(metric,dict):
                    continue
                name=metric.get("metric")
                x,y,g=(metric.get(k) for k in ("start","end","gained"))
                if name not in BOSSES or any(type(v) is not int or v<0 for v in (x,y,g)):
                    continue
                covered.add(pid)
                if g:
                    pvm[owners[pid]]+=g
                    if name in RAID_METRICS.values():
                        raids[owners[pid]]+=g
        if not covered or not pvm:
            raise RuntimeError("Council leaderboard has no comparable positive WOM data")
        rankings=weighted_pvm_leaders(gains,owners,limit=10)
        if not rankings["pvm_score_covered_accounts"]:
            raise RuntimeError("Council leaderboard EHB gains unavailable; preserving previous report")
        return {**rankings,"top_raiders":top_gain_members(raids,limit=10),
                "coverage_accounts":len(covered),"owners":len(owners)}

    async def recover_november_dashboard_files(self,message):
        """Recover existing chart PNGs from Discord attachments or image CDN."""
        allowed_hosts={"cdn.discordapp.com","media.discordapp.net","cdn.discordapp.net"}
        def chart_name(url):
            name=unquote(urlparse(str(url or "")).path.rsplit("/",1)[-1])
            if name.startswith("novus-") and name.endswith(".png"):
                return name
            return None
        def safe_image_url(url):
            u=urlparse(str(url or ""))
            return (u.scheme=="https" and u.hostname in allowed_hosts and
                    not u.username and not u.password and u.path.startswith("/attachments/"))
        attachments={a.filename:a for a in message.attachments}
        chart_embeds=[e for e in message.embeds if e.image.url or e.image.proxy_url]
        if not chart_embeds:
            named=[a for a in message.attachments if a.filename.startswith("novus-") and a.filename.endswith(".png")]
            if not named:
                raise RuntimeError("Original dashboard images unavailable")
            chart_embeds=[]
            result=[]
            for a in named:
                data=await a.read()
                if not data.startswith(b"\x89PNG\r\n\x1a\n"):
                    raise RuntimeError("Council dashboard attachment is not a PNG")
                result.append((a.filename,data))
            return result
        # Council confirmed the simplified report has these three charts in
        # this order. Use the filename when available, otherwise this known
        # layout only when all three image cards exist.
        fallback_names=("novus-roster-v3.png","novus-pvm-v3.png","novus-runeprofile-v3.png")
        result=[]
        for index,embed in enumerate(chart_embeds):
            urls=[str(u) for u in (embed.image.url,embed.image.proxy_url) if u]
            filename=next((n for u in urls if (n:=chart_name(u))),None)
            if filename is None and len(chart_embeds)==3:
                filename=fallback_names[index]
            if filename is None:
                raise RuntimeError("Dashboard image identity unavailable")
            if filename in {name for name,_ in result}:
                raise RuntimeError("Duplicate dashboard image identity")
            attachment=attachments.get(filename)
            if attachment is None:
                # Discord may rename an uploaded file. Match its URL path.
                paths={urlparse(u).path for u in urls if safe_image_url(u)}
                attachment=next((a for a in message.attachments if urlparse(str(a.url)).path in paths),None)
            data=None
            if attachment is not None:
                try:
                    data=await attachment.read()
                except discord.HTTPException:
                    logger.warning("Council attachment read failed; attempting embedded image")
            if not data or not data.startswith(b"\x89PNG\r\n\x1a\n"):
                for url in urls:
                    if not safe_image_url(url):
                        continue
                    try:
                        async with self.bot.http_session.get(url,timeout=30,allow_redirects=False) as response:
                            if response.status!=200:
                                continue
                            buf=bytearray()
                            async for chunk in response.content.iter_chunked(65536):
                                buf.extend(chunk)
                                if len(buf)>10*1024*1024:
                                    raise RuntimeError("Council dashboard image exceeds recovery limit")
                            if buf.startswith(b"\x89PNG\r\n\x1a\n"):
                                data=bytes(buf)
                                break
                    except Exception:
                        logger.warning("Council embedded chart CDN recovery failed")
            if not data or not data.startswith(b"\x89PNG\r\n\x1a\n"):
                raise RuntimeError("Original dashboard image download unavailable")
            result.append((filename,data))
        return result

    async def backfill_monthly_pvm_leaders(self,guild,channel):
        """Add November leaders retroactively without altering original totals/charts."""
        key="2026-11"
        revision="november-weighted-pvm-leaders-v7-2026-12-02"
        if getattr(self,"_november_leaders_confirmed",False):
            return
        saved=query("SELECT message_id,metrics_json FROM council_monthly_reports WHERE report_key=?",(key,))
        if not saved:
            raise RuntimeError("Monthly report record missing")
        message=await channel.fetch_message(saved[0][0])
        title="✦ December 1 Council Report | November 2026 Review"
        if message.author.id!=self.bot.user.id or not self.report_matches(message,key,title) or self.council_channel(guild)!=channel:
            raise RuntimeError("Council report identity/privacy mismatch")
        summary=next((e.copy() for e in message.embeds if e.title==title or (e.footer.text=="Novus Sync - Council Report" and e.title)),None)
        if summary is None:
            raise RuntimeError("Monthly report summary missing")

        end=dt.datetime(2026,12,1,tzinfo=ET)
        old=json.loads(saved[0][1])
        if old.get("pvm_score_version")==PVM_SCORE_VERSION and old.get("pvm_score_covered_accounts") and "top_raiders" in old and old.get("leader_rank_limit")==10 and (old.get("top_pvm_coverage") or old.get("coverage_accounts")):
            coverage=old.get("top_pvm_coverage",{})
            rankings={**old,"coverage_accounts":coverage.get("accounts",old.get("coverage_accounts",0)),"owners":coverage.get("owners",old.get("owners",0))}
        else:
            rankings=await self.monthly_leader_data(guild,previous_month(end),end)
        if not rankings.get("coverage_accounts"):
            raise RuntimeError("No comparable monthly WOM account coverage")
        remove_monthly_pvm_fields(summary)
        leader=monthly_pvm_card(rankings,backfill=True,guild=guild)
        if leader is None:
            raise RuntimeError("No positive monthly PvM gains")
        # Preserve computed rankings even if a Discord edit or readback fails.
        old.update({k:rankings[k] for k in ("top_pvmers","top_raiders","pvm_score_version","pvm_score_covered_accounts","pvm_score_covered_members")})
        old["leader_rank_limit"]=10
        old["top_pvm_coverage"]={"accounts":rankings["coverage_accounts"],"owners":rankings["owners"],"backfilled":True}
        with closing(db()) as conn,conn:
            conn.execute("UPDATE council_monthly_reports SET metrics_json=? WHERE report_key=?",(json.dumps(old),key))
        files=[]
        cards=[]
        try:
            for filename,data in await self.recover_november_dashboard_files(message):
                files.append(discord.File(io.BytesIO(data),filename=filename))
                cards.append(discord.Embed(color=discord.Color.blurple()).set_image(url="attachment://"+filename))
            if self.council_channel(guild)!=channel:
                raise RuntimeError("Council channel privacy changed")
            filenames=[f.filename for f in files]
            if not any(f.filename.startswith("novus-pvm-") for f in files):
                raise RuntimeError("PvM dashboard attachment missing")
            ordered=place_monthly_pvm_card(cards,files,leader)
            # A revision marker alone cannot prove that later edits preserved the card.
            def layout_ok(msg):
                current=list(msg.embeds)
                return (len(current)==len(ordered)+1
                    and [e.title for e in current[1:]]==[e.title for e in ordered]
                    and any(e.title=="Monthly PvM Leaders" and [(f.name,f.value) for f in e.fields]==[(f.name,f.value) for f in leader.fields] for e in current)
                    and not any(f.name in ("Top PvMers • Monthly KC","Top 10 PvMers • Monthly KC gained",PVM_LEADER_TITLE,"Top Raiders • Monthly KC","Top 10 Raiders • Monthly KC","Monthly PvM coverage") for f in current[0].fields)
                    and sum(bool(e.image.url) for e in current[1:])==len(cards))
            if not layout_ok(message):
                await message.edit(embeds=[summary]+ordered,attachments=files,allowed_mentions=discord.AllowedMentions.none())
            confirmed=await channel.fetch_message(message.id)
            if (not self.report_matches(confirmed,key,title)
                    or len(confirmed.embeds)!=len(ordered)+1
                    or sum(bool(e.image.url) for e in confirmed.embeds[1:])!=len(cards)
                    or [e.title for e in confirmed.embeds[1:]]!=[e.title for e in ordered]
                    or [(f.name,f.value) for e in confirmed.embeds if e.title=="Monthly PvM Leaders" for f in e.fields]!=[(f.name,f.value) for f in leader.fields]
                    or any(not str(e.image.url).startswith("https://") for e in confirmed.embeds[1:] if e.title!="Monthly PvM Leaders")
                    or any(e.title=="Key context" for e in confirmed.embeds)
                    or [(f.name,f.value) for f in confirmed.embeds[0].fields]!=[(f.name,f.value) for f in summary.fields]):
                raise RuntimeError("Monthly PvM leaderboard readback mismatch")
            old=json.loads(saved[0][1])
            old.update({k:rankings[k] for k in ("top_pvmers","top_raiders","pvm_score_version","pvm_score_covered_accounts","pvm_score_covered_members")})
            old["leader_rank_limit"]=10
            old["top_pvm_coverage"]={"accounts":rankings["coverage_accounts"],"owners":rankings["owners"],"backfilled":True}
            with closing(db()) as conn,conn:
                conn.execute("UPDATE council_monthly_reports SET metrics_json=? WHERE report_key=?",(json.dumps(old),key))
                conn.execute("INSERT OR IGNORE INTO council_analytics_meta VALUES (?,?)",(revision,str(message.id)))
            await self.publish_november_leader_highlight(guild,rankings)
            self._november_leaders_confirmed=True
            # Remove only this bot’s obsolete repair notices after success.
            for diagnostic_key,diagnostic_id in query("SELECT key,value FROM council_analytics_meta WHERE key LIKE 'november-pvm-diagnostic-%'"):
                try:
                    diagnostic=await channel.fetch_message(int(diagnostic_id))
                    if diagnostic.author.id==self.bot.user.id and diagnostic.content.startswith("November PvM leaderboard recovery:"):
                        await diagnostic.delete()
                except discord.HTTPException:
                    pass
            logger.info("November PvM leaders added message=%s pvm=%s raids=%s",message.id,rankings["top_pvmers"],rankings["top_raiders"])
        finally:
            for file in files:
                file.close()

    async def publish_november_leader_highlight(self,guild,rankings):
        """One requested mod-chat highlight. Never recreate the deleted Council highlight."""
        channel=self.mod_highlight_channel(guild)
        if channel is None:
            raise RuntimeError("Mod-chat highlight privacy or permissions unavailable")
        key="november-2026-pvm-leader-highlight-mod-chat"
        title="✦ November 2026 | PvM Leaders"
        footer="Novus Sync - PvM Highlights • November 2026"
        if not rankings.get("top_pvmers") or not rankings.get("top_raiders"):
            raise RuntimeError("November highlight requires both verified rankings")
        embed=monthly_pvm_card(rankings,guild=guild)
        embed.title=title
        embed.description="Monthly activity rankings"
        embed.set_footer(text=footer)
        saved=query("SELECT value FROM council_analytics_meta WHERE key=?",(key,))
        def owned(msg):
            return (msg.author.id==self.bot.user.id and len(msg.embeds)==1 and
                    msg.embeds[0].title==title and msg.embeds[0].footer.text==footer)
        msg=None
        if saved:
            try:
                msg=await channel.fetch_message(int(saved[0][0]))
            except discord.NotFound:
                # A confirmed post intentionally removed by staff must not be recreated.
                return
            if msg and not owned(msg):
                raise RuntimeError("Mod-chat highlight identity mismatch")
        if msg is None:
            async for candidate in channel.history(limit=100):
                if owned(candidate):
                    msg=candidate
                    break
        if self.mod_highlight_channel(guild)!=channel:
            raise RuntimeError("Mod-chat highlight privacy changed")
        if msg is None:
            msg=await channel.send(embed=embed,allowed_mentions=discord.AllowedMentions.none())
        elif msg.embeds[0].to_dict()!=embed.to_dict():
            msg=await msg.edit(embed=embed,allowed_mentions=discord.AllowedMentions.none())
        confirmed=await channel.fetch_message(msg.id)
        if (not owned(confirmed) or
            [(f.name,f.value) for f in confirmed.embeds[0].fields]!=[(f.name,f.value) for f in embed.fields] or
            confirmed.embeds[0].description!=embed.description):
            raise RuntimeError("Mod-chat highlight readback mismatch")
        with closing(db()) as conn,conn:
            conn.execute("INSERT OR REPLACE INTO council_analytics_meta VALUES (?,?)",(key,str(confirmed.id)))
        logger.info("Verified November mod-chat PvM highlight message=%s",confirmed.id)

    async def revise_november_membership_dashboard(self,guild,channel):
        """Revise Membership and Member progression and omit Recruitment & trials."""
        key="2026-11"
        revision="november-simplified-no-recruitment-2026-12-01"
        if query("SELECT value FROM council_analytics_meta WHERE key=?",(revision,)):
            return
        saved=query("SELECT message_id FROM council_monthly_reports WHERE report_key=?",(key,))
        if not saved:
            return
        message=await channel.fetch_message(saved[0][0])
        title="✦ December 1 Council Report | November 2026 Review"
        if message.author.id!=self.bot.user.id or not self.report_matches(message,key,title) or self.council_channel(guild)!=channel:
            raise RuntimeError("Council report identity/privacy mismatch")
        summary=next((e.copy() for e in message.embeds if e.title==title),None)
        original=[a for a in message.attachments if a.filename.startswith("novus-") and a.filename.endswith(".png")]
        if summary is None or not original:
            return
        if not any(a.filename.startswith(("novus-roster-","novus-progression-","novus-recruitment-v")) for a in original):
            return
        end=dt.datetime(2026,12,1,tzinfo=ET)
        _,_,data=await self.build(guild,previous_month(end),end,key)
        images=await asyncio.to_thread(render_dashboards,data)
        replacements={name:buf for name,buf in images if name in ("roster","progression")}
        files=[]
        cards=[]
        try:
            for attachment in original:
                if attachment.filename.startswith("novus-recruitment-v"):
                    continue
                if attachment.filename.startswith(("novus-roster-","novus-progression-")):
                    name="roster" if attachment.filename.startswith("novus-roster-") else "progression"
                    replacement=replacements.get(name)
                    if replacement is None:
                        continue
                    replacement.seek(0)
                    content=replacement.read()
                else:
                    content=await attachment.read()
                if not content.startswith(b"\x89PNG\r\n\x1a\n"):
                    raise RuntimeError("Dashboard is not a PNG")
                files.append(discord.File(io.BytesIO(content),filename=attachment.filename))
                cards.append(discord.Embed(color=discord.Color.blurple()).set_image(url="attachment://"+attachment.filename))
            if not cards or self.council_channel(guild)!=channel:
                return
            filenames=[f.filename for f in files]
            leader=next((e.copy() for e in message.embeds if e.title=="Monthly PvM Leaders"),None)
            ordered=place_monthly_pvm_card(cards,files,leader)
            await message.edit(embeds=[summary]+ordered,attachments=files,allowed_mentions=discord.AllowedMentions.none())
            confirmed=await channel.fetch_message(message.id)
            if (not self.report_matches(confirmed,key,title)
                    or len(confirmed.embeds)!=len(ordered)+1
                    or sum(bool(e.image.url) for e in confirmed.embeds[1:])!=len(cards)
                    or [e.title for e in confirmed.embeds[1:]]!=[e.title for e in ordered]
                    or [a.filename for a in confirmed.attachments]!=filenames
                    or [(f.name,f.value) for f in confirmed.embeds[0].fields]!=[(f.name,f.value) for f in summary.fields]):
                raise RuntimeError("Membership dashboard revision readback mismatch")
            with closing(db()) as conn,conn:
                conn.execute("INSERT OR IGNORE INTO council_analytics_meta VALUES (?,?)",(revision,str(message.id)))
            logger.info("November membership and progression dashboards simplified message=%s",message.id)
        finally:
            for file in files:
                file.close()
            for _,buf in images:
                buf.close()

    @tasks.loop(minutes=5)
    async def november_leader_repair(self):
        if getattr(self,"_november_leaders_confirmed",False):
            self.november_leader_repair.stop()
            return
        async with self._november_repair_lock:
            guild=self.bot.get_guild(GUILD)
            if not guild:
                return
            try:
                if not guild.chunked:
                    await guild.chunk(cache=True)
                channel=self.council_channel(guild)
                if channel is None or not guild.chunked:
                    logger.warning("Council leaderboard repair blocked by privacy or incomplete member cache")
                    return
                # Each legacy migration is isolated. Its failure must never stop
                # the independent leaderboard update.
                for migration in (self.remove_november_key_context,self.revise_november_membership_dashboard):
                    try:
                        await migration(guild,channel)
                    except Exception:
                        logger.exception("Council legacy report migration failed; continuing leaderboard recovery")
                try:
                    await self.backfill_monthly_pvm_leaders(guild,channel)
                except Exception as exc:
                    logger.exception("November leaderboard independent recovery failed")
                    # One private diagnostic per failure category, not a new report.
                    # Never expose exception text (which may contain sensitive data).
                    category=(str(exc) if isinstance(exc,RuntimeError) and str(exc) in {
                        "Monthly report record missing","Monthly report summary missing",
                        "Original dashboard attachments unavailable","Original dashboard images unavailable","Original dashboard image download unavailable","Dashboard image identity unavailable","Duplicate dashboard image identity","Council leaderboard WOM group unavailable",
                        "Council WOM group unavailable","Council leaderboard WOM roster unavailable",
                        "Council leaderboard WOM monthly gains unavailable",
                        "Council leaderboard has no comparable positive WOM data",
                        "No comparable monthly WOM account coverage","No positive monthly PvM gains",
                        "PvM dashboard attachment missing","Monthly PvM leaderboard readback mismatch",
                        "Council report identity/privacy mismatch","Council channel privacy changed",
                        "Council dashboard attachment is not a PNG"
                    } else type(exc).__name__)
                    if self.council_channel(guild)!=channel:
                        return
                    key="november-pvm-diagnostic-v3:"+category
                    if not query("SELECT value FROM council_analytics_meta WHERE key=?",(key,)):
                        text=f"November PvM leaderboard recovery: **{category}**. Existing Council report preserved."
                        msg=None
                        async for candidate in channel.history(limit=50):
                            if candidate.author.id==self.bot.user.id and candidate.content==text:
                                msg=candidate
                                break
                        if msg is None:
                            msg=await channel.send(text,allowed_mentions=discord.AllowedMentions.none())
                        with closing(db()) as conn,conn:
                            conn.execute("INSERT OR IGNORE INTO council_analytics_meta VALUES (?,?)",(key,str(msg.id)))
                if getattr(self,"_november_leaders_confirmed",False):
                    self.november_leader_repair.stop()
            except Exception:
                logger.exception("November leaderboard repair worker failed")

    @november_leader_repair.before_loop
    async def before_november_leader_repair(self):
        await self.bot.wait_until_ready()
        await asyncio.sleep(35)

    @tasks.loop(minutes=15)
    async def tick(self):
        try:
            guild=self.bot.get_guild(GUILD)
            if not guild:
                return
            if not guild.chunked:
                await guild.chunk(cache=True)
            if not guild.chunked:
                return
            self.capture(guild)
            channel=self.council_channel(guild)
            if channel is None:
                logger.warning("Council analytics skipped: council-only channel not verified")
                return
            t=now()
            # One-time Council-requested example; excluded from official calendar history.
            if t.astimezone(ET).date()==dt.date(2026,11,28):
                try:
                    await self.deliver(guild,channel,month_start(t),t,"preview-2026-11-28-council",preview=True)
                    await self.revise_preview(guild,channel)
                except Exception:
                    logger.exception("Council requested preview failed")
            await self.deliver(guild,channel,None,t,"lifetime-baseline-2026",lifetime=True)
            local=t.astimezone(ET)
            boundary=month_start(local)
            if boundary>=dt.datetime(2026,12,1,tzinfo=ET) and local>=boundary.replace(hour=12):
                start=previous_month(boundary)
                await self.deliver(guild,channel,start,boundary,start.strftime("%Y-%m"))
            # The report repair worker owns these message edits so they cannot race.
            # New monthly delivery remains independent.
        except Exception:
            logger.exception("Council analytics report cycle failed")
    @tick.before_loop
    async def before_tick(self):
        await self.bot.wait_until_ready()
        await asyncio.sleep(25)


def render_dashboards(d):
    """Only render panels backed by observations. Layout height follows data."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import math
    BG="#10151f"; PANEL="#192231"; FG="#f0f4fc"; MUTED="#a5b2c5"
    BLUE="#8197fa"; GREEN="#4ad6a1"; GOLD="#e7bb68"; RED="#e8828a"
    images=[]
    def bar(title,pairs,color=BLUE,share=False):
        pairs=[(k,v) for k,v in pairs if v is not None]
        if not pairs:
            return None
        return ("bar",title,pairs,color,share)
    def trend(title,series,percent=False):
        history=d.get("trend",[])
        series=[(key,label,color) for key,label,color in series if sum(row.get(key) is not None for _,row in history)>=2]
        return ("trend",title,series,percent,False) if series else None
    def board(name,title,subtitle,panels,footer):
        panels=[p for p in panels if p is not None]
        if not panels:
            return
        heights=[max(1.35,.43*len(p[2])+.45) if p[0]=="bar" else 2.5 for p in panels]
        height=1.85+sum(heights)+.45*(len(panels)-1)
        fig,axs=plt.subplots(len(panels),1,figsize=(8.5,height),facecolor=BG,squeeze=False,
            gridspec_kw={"height_ratios":heights})
        fig.subplots_adjust(left=.29,right=.87,bottom=.58/height,top=1-1.25/height,hspace=.55)
        fig.text(.045,1-.18/height,"NOVUS / COUNCIL ANALYTICS",color=GREEN,fontsize=13,weight="bold",va="top")
        fig.text(.045,1-.42/height,title,color=FG,fontsize=26,weight="bold",va="top")
        fig.text(.045,1-.83/height,d["period"]+" • "+subtitle,color=MUTED,fontsize=11,va="top")
        for ax,p in zip(axs[:,0],panels):
            kind,heading,items,color,share=p
            ax.set_facecolor(PANEL)
            ax.set_title(heading,loc="left",color=FG,fontsize=15,weight="bold",pad=8)
            for sp in ax.spines.values():sp.set_visible(False)
            ax.tick_params(colors=MUTED,labelsize=12,length=0,pad=6)
            if kind=="bar":
                labels,values=zip(*items)
                maximum=max([abs(v) for v in values]+[1])
                total=sum(values)
                ax.barh(range(len(values)),values,color=color,height=.64)
                ax.set_yticks(range(len(labels)),labels=labels)
                ax.invert_yaxis()
                ax.set_xlim(min(0,min(values)*1.4),maximum*1.48)
                ax.set_xticks([])
                for i,v in enumerate(values):
                    label=f"{v:,.0f}"+(f" ({100*v/total:.1f}%)" if share and total>0 else "")
                    ax.text(v+maximum*.025 if v>=0 else v-maximum*.025,i,label,color=FG,fontsize=12,weight="bold",va="center",ha="left" if v>=0 else "right")
            else:
                history=d["trend"]; xs=list(range(len(history)))
                for key,label,line_color in items:
                    ax.plot(xs,[row.get(key) if row.get(key) is not None else math.nan for _,row in history],color=line_color,marker="o",linewidth=2,label=label)
                ax.set_xticks(xs,[dt.datetime.strptime(m,"%Y-%m").strftime("%b %y") for m,_ in history],fontsize=9)
                ax.grid(axis="y",alpha=.15,color=MUTED)
                if color:
                    from matplotlib.ticker import PercentFormatter
                    ax.set_ylim(0,105);ax.yaxis.set_major_formatter(PercentFormatter(xmax=100))
                else:ax.set_ylim(bottom=0)
                if len(items)>1:ax.legend(loc="best",facecolor=PANEL,labelcolor=FG,fontsize=9)
        fig.text(.045,.12/height,footer,color=MUTED,fontsize=9,va="bottom")
        buf=io.BytesIO()
        fig.savefig(buf,format="png",dpi=140,facecolor=BG)
        plt.close(fig);buf.seek(0)
        images.append((name,buf))
    board("roster","Membership","Account movement",[
        bar("WOM account movements",[("Joined",d["wom_joins"]),("Left",d["wom_leaves"])],GREEN) if d["wom_complete"] or d["wom_joins"] or d["wom_leaves"] else None,
        ],"Account movement counts are not unique member joins or departures.")
    board("pvm","PvM activity","Observed WOM kill-count gains",[
        bar("Raid KC gained (all modes)",sorted(d["raids"].items(),key=lambda x:-(x[1] or 0)),GREEN,True),
        bar("Top non-raid bosses",list(d["bosses"].items())[:5]),
        bar("Member PvM engagement",[("Positive gains",d["engaged"]),("No positive gains",d["measured"]-d["engaged"]),("No comparable data",d["unmeasured"])],GREEN) if d["covered"] else None,
        ],f'{d["covered"]}/{d["owners"]} linked accounts measured; current accounts only.')
    rp=d.get("runeprofile",{})
    board("runeprofile","Combat achievements","RuneProfile × WOM • verified main accounts",[
        bar("Current CA tiers",[(tier,rp["tiers"].get(tier,0)) for tier in CA_TIERS],GREEN) if rp.get("ca_count") else None,
        bar("Median boss/raid KC by CA tier",[(f'{tier} (n={rp["tier_activity"][tier]["n"]})',rp["tier_activity"][tier]["median_kc"]) for tier in CA_TIERS if tier in rp.get("tier_activity",{})],BLUE),
        ],"Tier/activity associations are descriptive, not causal; current verified mains only.")
    first=d["first"]
    board("progression","Member progression","Observed achievements and promotions",[
        bar("First KC transitions",[("Inferno",first.get("tzkal_zuk") or None),("Colosseum",first.get("sol_heredit") or None)],GREEN),
        bar("Tenure promotions",[(r.title(),d["promotions"].get(r,0) if d["complete"] else d["promotions"].get(r)) for r in RANKS[1:]],BLUE) if d["complete"] or any(d["promotions"].values()) else None,
        ],"First KC transitions are lower bounds; promotions reflect observed records.")
    if not d["lifetime"]:
        board("recruitment-trends","Recruitment trends","Comparable calendar months",[
            trend("Full-member roster",[("full","Full members",GREEN)]),
            trend("Application approval rate",[("recruitment_approval_rate","Approved",BLUE)],True),
            trend("Median time to approval (hours)",[("approval_hours","Hours",GOLD)]),
            trend("New member retention",[("new_retention_30","30-day",GREEN),("new_retention_60","60-day",BLUE),("new_retention_90","90-day",GOLD)],True),
            ],"Only comparable months are charted; missing periods remain gaps.")
        board("engagement-trends","Engagement & CA trends","Comparable calendar months",[
            trend("PvM engagement",[("pvm_engagement_rate","Engagement",GREEN),("pvm_top10_share","Top 10 share",GOLD)],True),
            trend("Observed raid KC gained",[("raid_kc","Raid KC",BLUE)]),
            trend("Median CA points",[("rp_median_points","CA points",GREEN)]),
            ],"WOM and RuneProfile coverage can vary between months.")
    return images

def weighted_pvm_leaders(gains,owners,limit=10):
    """Use monthly KC and EHB from the same observed account window.
    Aggregate linked accounts once per member, never substitute zero for missing EHB.
    Incomplete linked account observations are excluded from the composite only.
    """
    account_rows={}
    duplicates=set()
    for entry in gains if isinstance(gains,list) else []:
        if not isinstance(entry,dict):
            continue
        pid=(entry.get("player") or {}).get("id")
        if pid not in owners:
            continue
        if pid in account_rows:
            duplicates.add(pid)
            continue
        account_rows[pid]=entry
    kc=Counter()
    ehb=defaultdict(float)
    observed=set()
    for pid,entry in account_rows.items():
        if pid in duplicates:
            continue
        a,b=parse(entry.get("startDate")),parse(entry.get("endDate"))
        if not a or not b or a>=b:
            continue
        rows=entry.get("data")
        if not isinstance(rows,list):
            continue
        kills={}
        hours=[]
        for metric in rows:
            if not isinstance(metric,dict):
                continue
            name=metric.get("metric")
            x,y,g=(metric.get(k) for k in ("start","end","gained"))
            if name=="ehb":
                if all(type(v) in (int,float) and math.isfinite(v) and v>=0 for v in (x,y,g)):
                    hours.append(float(g))
            elif name in BOSSES and all(type(v) is int and v>=0 for v in (x,y,g)):
                kills[name]=g
        if len(hours)!=1 or not kills:
            continue
        owner=owners[pid]
        observed.add(pid)
        kc[owner]+=sum(kills.values())
        ehb[owner]+=hours[0]
    # Exclude incomplete owners, so partial alts cannot produce misleading ranks.
    complete={owner for owner in set(owners.values()) if all(pid in observed for pid,o in owners.items() if o==owner)}
    positive=[owner for owner in complete if kc[owner]>0 or ehb[owner]>0]
    max_kc=max((kc[o] for o in positive),default=0)
    max_ehb=max((ehb[o] for o in positive),default=0)
    # Missing positive EHB is not a reason to silently switch to KC ranking.
    ranked=[]
    if max_ehb>0:
        for owner in positive:
            score=round(EHB_WEIGHT*ehb[owner]/max_ehb+(KC_WEIGHT*kc[owner]/max_kc if max_kc else 0),2)
            ranked.append({"member_id":owner,"kc":kc[owner],"ehb":round(ehb[owner],2),"score":score})
        ranked.sort(key=lambda row:(-row["score"],-row["ehb"],-row["kc"],row["member_id"]))
        cutoff=ranked[min(limit,len(ranked))-1]["score"] if ranked and limit>0 else None
        ranked=[row for row in ranked if cutoff is not None and row["score"]>=cutoff]
    return {"top_pvmers":ranked,"pvm_score_version":PVM_SCORE_VERSION,
            "pvm_score_covered_accounts":sum(owners[p] in complete for p in observed),
            "pvm_score_covered_members":len(complete)}

def top_gain_members(gains,limit=3):
    """Rank positive monthly gains, including all members tied at the cutoff."""
    ordered=sorted(((member,kc) for member,kc in gains.items() if kc>0),key=lambda item:(-item[1],item[0]))
    cutoff=ordered[min(limit,len(ordered))-1][1] if ordered else None
    return [{"member_id":member,"kc":kc} for member,kc in ordered if kc>=cutoff] if cutoff is not None else []

def remove_monthly_pvm_fields(embed):
    for i in reversed(range(len(embed.fields))):
        if embed.fields[i].name in ("Top PvMers • Monthly KC","Top 10 PvMers • Monthly KC gained",PVM_LEADER_TITLE,"Top Raiders • Monthly KC","Top 10 Raiders • Monthly KC","Monthly PvM coverage"):
            embed.remove_field(i)

def monthly_pvm_card(metrics,backfill=False,guild=None):
    embed=discord.Embed(title="Monthly PvM Leaders",color=discord.Color.blurple())
    weighted=metrics.get("pvm_score_version")==PVM_SCORE_VERSION
    def lines(rows,composite=False):
        result=[]
        last=None
        rank=0
        for i,row in enumerate(rows):
            value=row["score"] if composite else row["kc"]
            if value!=last:
                rank=i+1
                last=value
            name=report_member_label(guild,row["member_id"]) if guild is not None else f"<@{row['member_id']}>"
            if composite:
                result.append(f"**{rank}.** {name} • **{row['score']:.2f}** • {row['ehb']:,.1f} EHB • {row['kc']:,} KC")
            else:
                result.append(f"**{rank}.** {name} • **{row['kc']:,} KC**")
        value="\n".join(result)
        return value if len(value)<=1024 else value[:1000].rsplit("\n",1)[0]+"\nAdditional tied members not shown."
    for field,key in (((PVM_LEADER_TITLE if weighted else "Top 10 PvMers • Monthly KC gained"),"top_pvmers"),("Top 10 Raiders • Monthly KC","top_raiders")):
        rows=metrics.get(key,[])
        if rows or (weighted and key=="top_pvmers"):
            value=lines(rows,weighted and key=="top_pvmers") if rows else "No comparable positive EHB gains available."
            if weighted and key=="top_pvmers":
                note=f"\n-# {EHB_WEIGHT}% EHB • {KC_WEIGHT}% KC | Monthly leader-relative score"
                if len(value)+len(note)<=1022:
                    value+=note
            # Add visible breathing room without an extra empty field.
            if key=="top_pvmers" and metrics.get("top_raiders") and len(value)<=1022:
                value+="\n\u2800"
            embed.add_field(name=field,value=value,inline=False)
    return embed if embed.fields else None

def place_monthly_pvm_card(cards,files,leader):
    if leader is None:
        return cards
    index=next((i for i,f in enumerate(files) if f.filename.startswith("novus-pvm-")),len(cards))
    return cards[:index]+[leader]+cards[index:]

def dashboard_message(embed,images,d,guild=None):
    rp=d.get("runeprofile",{})
    m=d["metrics"]
    embed.clear_fields()
    embed.description=f'**{d["period"]}**\nCurrent snapshot: **{d["full"]}** full members • **{d["trial"]}** trial members • **{d["wom"]}** WOM accounts\n'+("Month-to-date preview (not final)" if d.get("preview") else "Lifetime baseline" if d["lifetime"] else "Previous calendar month")+" • Council only"
    if m.get("raid_kc") is not None:embed.add_field(name="Raid KC gained",value=f'{m["raid_kc"]:,}',inline=True)
    if m.get("pvm_engagement_rate") is not None:embed.add_field(name="PvM engagement",value=f'{m["pvm_engagement_rate"]:.1f}% ({d["engaged"]}/{d["measured"]})',inline=True)
    if m.get("pvm_top10_share") is not None:embed.add_field(name="Top 10 share of gains",value=f'{m["pvm_top10_share"]:.1f}%',inline=True)
    if rp.get("ca_count"):embed.add_field(name="Verified CA profiles",value=f'{rp["ca_count"]}/{rp["main_count"]}',inline=True)
    leader=monthly_pvm_card(m,guild=guild) if not d["lifetime"] and not d.get("preview") else None
    charts=[];files=[]
    for name,img in images:
        filename=f"novus-{name}-v3.png"
        card=discord.Embed(color=discord.Color.blurple()).set_image(url="attachment://"+filename)
        charts.append(card)
        files.append(discord.File(img,filename=filename))
    return embed,place_monthly_pvm_card(charts,files,leader),files

async def setup(bot):
    init()
    await bot.add_cog(CouncilAnalyticsCog(bot))
