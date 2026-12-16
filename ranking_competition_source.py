"""Read-only, opt-in export of existing finalized BOTW/ROTW results.

Reuse the published winner workflow's canonical WOM parser, and require the
current complete detail to agree with the previously announced winner.
This is not proof of historical membership or authorization to grant CP.
"""
import datetime as dt
import sqlite3
from pathlib import Path
from cogs.weekly_prize_claims import GROUP,DB,kind,ranked_players,winning_player,parse_time,is_raid

def published_claims(*,now,launch_at,db_path=DB,limit=8):
    if type(limit) is not int or not 1<=limit<=8 or launch_at.tzinfo is None or now.tzinfo is None:
        raise ValueError("Explicit competition window required")
    from contextlib import closing
    uri=Path(db_path).resolve().as_uri()+"?mode=ro"
    with closing(sqlite3.connect(uri,uri=True,timeout=5)) as conn:
        conn.row_factory=sqlite3.Row
        rows=conn.execute("""SELECT c.* FROM weekly_prize_claims c
            JOIN weekly_winner_announcements a
              ON c.competition_id=a.boss_id OR c.competition_id=a.raid_id
            WHERE c.dm_state='sent' AND a.state='sent' AND a.message_id IS NOT NULL
            ORDER BY c.end_at DESC,c.competition_id DESC LIMIT 32""").fetchall()
        return [dict(r) for r in rows if launch_at<=parse_time(r["end_at"])<=now][:limit]

def verified_result(claim,detail,*,now):
    cid=claim["competition_id"]
    category=claim["kind"]
    end=parse_time(claim["end_at"])
    if (type(cid) is not int or cid<=0 or category not in ("BOTW","ROTW")
            or claim["dm_state"]!="sent" or detail.get("id")!=cid
            or kind(detail)!=category or parse_time(detail["endsAt"])!=end or end>now
            or winning_player(detail)!=(claim["gain"],claim["player_id"],claim["rsn"])):
        raise ValueError("Published competition no longer agrees with WOM detail")
    metrics=[m["metric"] for m in detail.get("metrics") or [{"metric":detail.get("metric")}]]
    if (len(set(metrics))!=len(metrics) or
            any(not isinstance(m,str) or not m or len(m)>100 for m in metrics)
            or (category=="ROTW" and not all(is_raid(m) for m in metrics))
            or (category=="BOTW" and (len(metrics)!=1 or any(is_raid(m) for m in metrics)))):
        raise ValueError("Ambiguous weekly competition metric")
    # The existing parser returns positive gains. Zero-gain participants
    # cannot qualify; duplicate stable IDs would make the result ambiguous.
    all_ids=[p["playerId"] for p in detail["participations"]]
    if any(type(wid) is not int or wid<=0 for wid in all_ids) or len(all_ids)!=len(set(all_ids)):
        raise ValueError("Invalid or duplicate participant IDs")
    ranked_metric="total" if len(metrics)>1 else metrics[0]
    for participant in detail["participations"]:
        if participant["player"]["id"]!=participant["playerId"]:
            raise ValueError("Mismatched participant identity")
        values=[d["values"]["gained"] for d in participant["deltas"] if d["metric"]==ranked_metric]
        if len(values)!=1 or type(values[0]) not in (int,float) or not float(values[0]).is_integer() or values[0]<0:
            raise ValueError("Unverified participant gain")
    ranked=ranked_players(detail)
    return {"competition_id":cid,"activity":category.lower(),"ended_at":end.isoformat(),
            "metrics":metrics,"participants":[[wid,gain] for gain,wid,_ in ranked],
            "winner_wom_ids":[claim["player_id"]],"participant_count":detail["participantCount"],
            "complete":True}

async def fetch_published_results(cog,*,now,launch_at):
    """Bounded reads only; do not write claims, post winners or mutate WOM."""
    import asyncio
    claims=await asyncio.to_thread(published_claims,now=now,launch_at=launch_at)
    sem=asyncio.Semaphore(2)
    async def fetch(claim):
        try:
            async with sem:
                detail=await asyncio.wait_for(cog.get(f"/competitions/{claim['competition_id']}"),timeout=6)
            return verified_result(claim,detail,now=now)
        except (ValueError,KeyError,TypeError,asyncio.TimeoutError):
            return None
    rows=await asyncio.gather(*(fetch(claim) for claim in claims))
    results=[row for row in rows if row is not None]
    return {"schema_version":1,"group_id":GROUP,"generated_at":int(now.timestamp()),
            "results":results,"coverage_complete":len(results)==len(claims)}
