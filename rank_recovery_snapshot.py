"""Council-only rollback inventory for the fixed Novus clan role catalogue.

No role writes, no usernames, no message content. Digest covers the exact
complete Discord enumeration and the relevant role assignments; it is not
an off-volume recovery attestation or a WOM tenure calculation.
"""
import hashlib
import json
from datetime import datetime, timezone, timedelta
from novus_roles import ROLE_IDS, CP_TENURE_NAMES, GUILD_ID

TRACKED_NAMES = CP_TENURE_NAMES + ("member", "trial member", "clan friend",
                                   "founder", "council", "moderator", "trial moderator")
TRACKED = {name: ROLE_IDS[name] for name in TRACKED_NAMES}
RANK_IDS = {ROLE_IDS[name] for name in CP_TENURE_NAMES}

def digest(document):
    return hashlib.sha256(json.dumps(document,sort_keys=True,separators=(",",":"),
                                     ensure_ascii=False,allow_nan=False).encode("utf-8")).hexdigest()

def build_snapshot(guild_id, member_count, members, roles, *, now=None):
    if guild_id!=GUILD_ID or type(member_count) is not int or member_count<=0:
        raise ValueError("Complete Novus Discord enumeration required")
    role_map={}
    for role in roles:
        if role.id in role_map:
            raise ValueError("Duplicate Discord role")
        role_map[role.id]=role
    if not set(TRACKED.values())<=role_map.keys():
        raise ValueError("Canonical recovery role missing")
    if any(role_map[rid].managed for rid in RANK_IDS):
        raise ValueError("Unexpected managed rank role")
    seen=set()
    assignments=[]
    for member in members:
        if type(member.id) is not int or member.id<=0 or member.id in seen:
            raise ValueError("Duplicate or invalid Discord roster member")
        seen.add(member.id)
        ids=[r.id for r in member.roles]
        if len(ids)!=len(set(ids)) or not set(ids)<=role_map.keys():
            raise ValueError("Member role inventory changed; retry")
        tracked=sorted(set(ids)&set(TRACKED.values()))
        if tracked:
            assignments.append({"discord_id":str(member.id),"bot":bool(member.bot),
                                "role_ids":[str(rid) for rid in tracked]})
    if len(seen)!=member_count:
        raise ValueError("Incomplete Discord member enumeration")
    doc={"schema_version":1,"guild_id":str(guild_id),
         "captured_at":(now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat(),
         "fetched_members":member_count,
         "catalogue":{name:{"id":str(rid),"name":role_map[rid].name,
                            "position":role_map[rid].position,"managed":bool(role_map[rid].managed)}
                      for name,rid in TRACKED.items()},
         "assignments":sorted(assignments,key=lambda row:int(row["discord_id"]))}
    return {"snapshot":doc,"sha256":digest(doc)}

def verify_snapshot(wrapper, *, now=None):
    """Verify integrity, completeness claims and age, not storage provenance."""
    if not isinstance(wrapper,dict) or set(wrapper)!={"snapshot","sha256"}:
        raise ValueError("Missing role snapshot")
    doc=wrapper["snapshot"]
    if (not isinstance(doc,dict) or set(doc)!={"schema_version","guild_id","captured_at",
            "fetched_members","catalogue","assignments"} or doc["schema_version"]!=1
            or doc["guild_id"]!=str(GUILD_ID) or digest(doc)!=wrapper["sha256"]):
        raise ValueError("Invalid role snapshot digest or scope")
    captured=datetime.fromisoformat(doc["captured_at"])
    now=now or datetime.now(timezone.utc)
    if captured.tzinfo is None or not timedelta(0)<=now-captured<=timedelta(hours=24):
        raise ValueError("Stale role snapshot")
    cat=doc["catalogue"]
    if not isinstance(cat,dict) or set(cat)!=set(TRACKED):
        raise ValueError("Recovery role catalogue incomplete")
    for name,rid in TRACKED.items():
        row=cat[name]
        if (not isinstance(row,dict) or set(row)!={"id","name","position","managed"}
                or row["id"]!=str(rid) or type(row["position"]) is not int
                or not isinstance(row["name"],str) or type(row["managed"]) is not bool
                or (rid in RANK_IDS and row["managed"])):
            raise ValueError("Invalid recovery role catalogue")
    members=doc["fetched_members"]
    assignments=doc["assignments"]
    if type(members) is not int or members<=0 or not isinstance(assignments,list) or len(assignments)>members:
        raise ValueError("Invalid recovery role coverage")
    last=0
    tracked=set(str(rid) for rid in TRACKED.values())
    for row in assignments:
        if not isinstance(row,dict) or set(row)!={"discord_id","bot","role_ids"}:
            raise ValueError("Invalid role assignment")
        did=row["discord_id"]
        ids=row["role_ids"]
        if (not isinstance(did,str) or not did.isascii() or not did.isdecimal()
                or str(int(did))!=did or int(did)<=last or type(row["bot"]) is not bool
                or not isinstance(ids,list) or not ids or any(not isinstance(x,str) or x not in tracked for x in ids)
                or ids!=sorted(set(ids),key=int)):
            raise ValueError("Invalid role assignment order or catalogue")
        last=int(did)
    return {"sha256":wrapper["sha256"],"fetched_members":members,"tracked_members":len(assignments),
            "role_integrity_verified":True,"off_volume_provenance_verified":False}
