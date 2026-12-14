"""Prospective, point-in-time eligibility observations. Never backdate membership.

A snapshot proves the source state at its observation time only. Gaps between
observations do not prove uninterrupted membership or account ownership.
"""
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from novus_roles import GUILD_ID
from ranking_registry import GROUP_ID

MAX_ROWS=1000
RETENTION_SECONDS=366*86400

def positive(value):
    return type(value) is int and 0<value<=2**63-1

def normalize_observation(snapshot):
    if (not isinstance(snapshot,dict) or snapshot.get("schema_version")!=2
            or snapshot.get("guild_id")!=GUILD_ID or snapshot.get("group_id")!=GROUP_ID
            or snapshot.get("complete") is not True or not positive(snapshot.get("generated_at"))):
        raise ValueError("Complete current membership required")
    members=snapshot["active_discord_ids"]
    trials=snapshot["trial_discord_ids"]
    if (not isinstance(members,list) or not isinstance(trials,list)
            or len(members)+len(trials)>MAX_ROWS or any(not positive(did) for did in members+trials)
            or len(set(members+trials))!=len(members)+len(trials)):
        raise ValueError("Ambiguous membership observation")
    states={did:"member" for did in members}|{did:"trial" for did in trials}
    links=snapshot["links"]
    if not isinstance(links,list) or len(links)>MAX_ROWS:
        raise ValueError("Bounded linked accounts required")
    normalized=[]
    seen=set()
    primary={}
    for row in links:
        did,wid,is_primary=(row[k] for k in ("discord_id","wom_id","primary"))
        if not positive(wid) or did not in states or wid in seen or type(is_primary) is not bool:
            raise ValueError("Ambiguous linked account")
        seen.add(wid)
        if is_primary:
            if did in primary:
                raise ValueError("Multiple primary accounts")
            primary[did]=wid
        normalized.append([did,wid,is_primary,states[did]])
    if set(primary)!=set(states):
        raise ValueError("Missing primary account")
    return {"observed_at":snapshot["generated_at"],"links":sorted(normalized)}

def record_observation(db_path,snapshot,*,now):
    record=normalize_observation(snapshot)
    at=record["observed_at"]
    if not positive(now) or not 0<=now-at<=120:
        raise ValueError("Stale eligibility observation")
    raw=json.dumps(record,sort_keys=True,separators=(",",":"),allow_nan=False)
    digest=hashlib.sha256(raw.encode()).hexdigest()
    path=Path(db_path)
    if path.is_symlink():
        raise ValueError("Unexpected observation database symlink")
    with closing(sqlite3.connect(path,timeout=5)) as db,db:
        db.execute("""CREATE TABLE IF NOT EXISTS cp_membership_observations(
            observed_at INTEGER PRIMARY KEY,digest TEXT NOT NULL,record_json TEXT NOT NULL)""")
        previous=db.execute("SELECT digest,record_json FROM cp_membership_observations WHERE observed_at=?",(at,)).fetchone()
        if previous:
            if previous!=(digest,raw):
                raise ValueError("Conflicting eligibility observation")
            return "unchanged"
        latest=db.execute("SELECT MAX(observed_at) FROM cp_membership_observations").fetchone()[0]
        if latest is not None and at<latest:
            raise ValueError("Out-of-order eligibility observation")
        # Limit capture cadence; never write a synthetic observation for a gap.
        if latest is not None and at-latest<60:
            return "throttled"
        db.execute("INSERT INTO cp_membership_observations VALUES (?,?,?)",(at,digest,raw))
        # Observations support reconciliation; retain a bounded window.
        # Committed award evidence must be retained separately before expiry.
        db.execute("DELETE FROM cp_membership_observations WHERE observed_at<?",(now-RETENTION_SECONDS,))
        return "recorded"

def exact_observation(db_path,at):
    """Retrieve only an exact recorded point in time, never interpolate."""
    if not positive(at):
        raise ValueError("Exact observation time required")
    uri=Path(db_path).resolve().as_uri()+"?mode=ro"
    with closing(sqlite3.connect(uri,uri=True,timeout=5)) as db:
        row=db.execute("SELECT digest,record_json FROM cp_membership_observations WHERE observed_at=?",(at,)).fetchone()
    if row is None:
        return None
    digest,raw=row
    if hashlib.sha256(raw.encode()).hexdigest()!=digest:
        raise ValueError("Observation integrity mismatch")
    value=json.loads(raw)
    if value["observed_at"]!=at:
        raise ValueError("Observation timestamp mismatch")
    return value
