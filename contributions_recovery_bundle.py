"""Bounded encrypted SQLite checkpoint exchange; no live restore or database writes."""
import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
import time
import zipfile
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

MAGIC = b"NOVUSREC1"
MAX_BYTES = 512 * 1024 * 1024
CHUNK = 1024 * 1024
RESERVE = 64 * 1024 * 1024
LIMIT = 4
GUILD_ID = 1532817291048124466
GROUP_ID = 25802
DBS = {
    "sync": {"wom_multi.db": {"links", "alt_links", "guild_configs"}},
    "apex": {"review.sqlite3": {"reviewed_points", "reviewed_submissions", "reviewed_proposals", "reviewed_unlock_acquisitions"},
             "manual_achievements.sqlite3": {"manual_achievement_claims"}},
}
# The live prelaunch ledger uses base tables; the future migration adds a
# derived current-points view. Backups must support both schemas.
APEX_REVIEW_COLUMNS = {
    "reviewed_points": {"event_key","discord_id","category","direction","points","revision","occurred_at","policy_version"},
    "reviewed_proposals": {"event_key","revision","evidence_ref"},
    "reviewed_unlock_acquisitions": {"event_key","revision","acquired_at","evidence_ref"},
    "reviewed_submissions": {"event_key","state","revision"},
}
ROLE_FILE = "rank-role-snapshot.json"
ROLE_IDS = (1532834507705684170,1533599400427913236,1533600455861469205,
            1533600535309975675,1533600636313145505,1533600723273781438,
            1581963954723356773,1581964662847836160,1581964748151324762)
ROLE_NAMES = ("squire","duellist","inquisitor","expert","knight","paladin",
              "templar","sovereign","ascendant")

def canonical(value):
    return json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=False,
                      allow_nan=False).encode("utf-8")

def digest(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for block in iter(lambda: f.read(CHUNK), b""):
            h.update(block)
    return h.hexdigest()

def scope_valid(scope, source):
    if source not in DBS or not isinstance(scope,str) or not re.fullmatch(r"[0-9a-f]{64}",scope):
        raise ValueError("Pinned recovery scope required")

def configuration(env):
    if env.get("NOVUS_RECOVERY_EXCHANGE_ENABLED") != "true":
        return None
    scope = env.get("NOVUS_RECOVERY_SCOPE","")
    scope_valid(scope,"sync")
    token = env.get("NOVUS_RECOVERY_TOKEN","")
    key = env.get("NOVUS_RECOVERY_KEY","")
    for name,value in (("NOVUS_RECOVERY_TOKEN",token),("NOVUS_RECOVERY_KEY",key)):
        if not re.fullmatch(r"[0-9a-f]{64}",value) or any(
            value==other for k,other in env.items() if k!=name):
            raise ValueError("Dedicated recovery encryption and transport credentials required")
    return scope,token,bytes.fromhex(key)

def directory(root,direction,*,require_mount=True):
    root=Path(root)
    if (not root.is_absolute() or root.is_symlink() or not root.is_dir()
            or (require_mount and not os.path.ismount(root)) or direction not in ("incoming","outgoing")):
        raise ValueError("Independent persistent recovery volume required")
    base=root/"novus-recovery"
    base.mkdir(mode=0o700,exist_ok=True)
    if base.is_symlink() or not base.is_dir():
        raise ValueError("Unsafe recovery directory")
    out=base/direction
    out.mkdir(mode=0o700,exist_ok=True)
    if out.is_symlink() or not out.is_dir():
        raise ValueError("Unsafe recovery direction")
    return out

def target_for(directory,source,scope):
    scope_valid(scope,source)
    return Path(directory)/(source+"-"+scope+".nrb")

def capacity(directory,target):
    if target.exists() or target.is_symlink():
        if target.is_symlink() or not target.is_file():
            raise ValueError("Unsafe recovery file")
        return
    if len(list(Path(directory).glob("*.nrb")))>=LIMIT:
        raise ValueError("Recovery retention capacity reached; explicit review required")

def space(directory,required):
    if type(required) is not int or required<0 or shutil.disk_usage(directory).free<required+RESERVE:
        raise OSError("Insufficient recovery storage headroom")

def file_size(path):
    path=Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError("Required recovery file unavailable")
    size=path.stat().st_size
    if not 0<size<=MAX_BYTES:
        raise ValueError("Invalid recovery file size")
    return size

def copy_db(src,dst,source,name):
    file_size(src)
    wal=src.with_name(src.name+"-wal")
    if wal.is_symlink():
        raise ValueError("Unsafe source WAL")
    deadline=time.monotonic()+90
    def progress(*_):
        if time.monotonic()>deadline:
            raise TimeoutError("SQLite backup deadline")
    with closing(sqlite3.connect(src.resolve().as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
        with closing(sqlite3.connect(dst,timeout=5)) as copy:
            db.backup(copy,pages=128,sleep=.05,progress=progress)
            copy.execute("PRAGMA journal_mode=DELETE")
    os.chmod(dst,0o600)
    validate_db(dst,source,name)

def validate_db(path,source,name):
    file_size(path)
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro&immutable=1",uri=True,timeout=5)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        if db.execute("PRAGMA integrity_check").fetchall()!=[("ok",)]:
            raise ValueError("Recovered SQLite integrity failed")
        objects={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
        if not DBS[source][name]<=objects:
            raise ValueError("Recovered database schema mismatch")
        if source=="apex" and name=="review.sqlite3":
            for table,columns in APEX_REVIEW_COLUMNS.items():
                actual={r[1] for r in db.execute("PRAGMA table_info("+table+")")}
                if not columns<=actual:
                    raise ValueError("Recovered database schema mismatch")
        if source=="sync":
            if db.execute("SELECT group_id FROM guild_configs WHERE guild_id=?",(GUILD_ID,)).fetchall()!=[(GROUP_ID,)]:
                raise ValueError("Recovered WOM guild scope mismatch")

def validate_role(value):
    if not isinstance(value,dict) or set(value)!={"snapshot","sha256"}:
        raise ValueError("Role snapshot missing")
    doc=value["snapshot"]
    if (not isinstance(doc,dict) or doc.get("guild_id")!=str(GUILD_ID)
            or doc.get("schema_version")!=1 or hashlib.sha256(canonical(doc)).hexdigest()!=value["sha256"]):
        raise ValueError("Role inventory digest or guild mismatch")
    cat=doc.get("catalogue",{})
    if not isinstance(cat,dict) or any(cat.get(n,{}).get("id")!=str(rid)
                for n,rid in zip(ROLE_NAMES,ROLE_IDS)):
        raise ValueError("Nine pinned rank roles required")
    rows=doc.get("assignments")
    count=doc.get("fetched_members")
    if not isinstance(rows,list) or type(count) is not int or count<=0 or len(rows)>count:
        raise ValueError("Incomplete Discord role inventory")
    return value["sha256"]

def expected(source):
    return set(DBS[source]) | ({ROLE_FILE} if source=="sync" else set())

def aad(source,scope,nonce):
    return MAGIC+b"\x00"+source.encode()+b"\x00"+scope.encode()+nonce

def encrypt(archive,out,key,source,scope):
    nonce=os.urandom(12)
    enc=Cipher(algorithms.AES(key),modes.GCM(nonce)).encryptor()
    enc.authenticate_additional_data(aad(source,scope,nonce))
    with archive.open("rb") as src, out.open("xb") as dst:
        os.fchmod(dst.fileno(),0o600)
        dst.write(MAGIC+nonce)
        for block in iter(lambda:src.read(CHUNK),b""):
            dst.write(enc.update(block))
        dst.write(enc.finalize())
        dst.write(enc.tag)
        dst.flush()
        os.fsync(dst.fileno())

def decrypt(bundle,archive,key,source,scope):
    n=file_size(bundle)
    overhead=len(MAGIC)+12+16
    if n<=overhead:
        raise ValueError("Invalid encrypted recovery format")
    with bundle.open("rb") as src:
        if src.read(len(MAGIC))!=MAGIC:
            raise ValueError("Invalid encrypted recovery magic")
        nonce=src.read(12)
        src.seek(-16,os.SEEK_END)
        tag=src.read(16)
        src.seek(len(MAGIC)+12)
        dec=Cipher(algorithms.AES(key),modes.GCM(nonce,tag)).decryptor()
        dec.authenticate_additional_data(aad(source,scope,nonce))
        remaining=n-overhead
        with archive.open("xb") as dst:
            os.fchmod(dst.fileno(),0o600)
            while remaining:
                block=src.read(min(CHUNK,remaining))
                if not block:
                    raise ValueError("Truncated encrypted recovery")
                remaining-=len(block)
                dst.write(dec.update(block))
            # No parsing or SQLite access until authentication succeeds.
            dst.write(dec.finalize())

def verify(bundle,key,source,scope):
    """Verify retained ciphertext against scope and restore isolated SQLite copies."""
    scope_valid(scope,source)
    bundle=Path(bundle)
    n=file_size(bundle)
    space(bundle.parent,2*n)
    with tempfile.TemporaryDirectory(prefix=".verify-",dir=bundle.parent) as temp:
        root=Path(temp)
        archive=root/"checkpoint.zip"
        decrypt(bundle,archive,key,source,scope)
        with zipfile.ZipFile(archive) as zip:
            infos=zip.infolist()
            names={i.filename for i in infos}
            if (len(infos)!=len(names) or names!=expected(source)|{"manifest.json"}
                    or any(i.compress_type!=zipfile.ZIP_STORED or i.file_size<=0 for i in infos)
                    or sum(i.file_size for i in infos)>MAX_BYTES
                    or zip.getinfo("manifest.json").file_size>16384):
                raise ValueError("Unexpected recovery archive inventory")
            meta=json.loads(zip.read("manifest.json"))
            if (not isinstance(meta,dict) or set(meta)!={"schema","source","scope","created_at","files"}
                    or meta["schema"]!=1 or meta["source"]!=source or meta["scope"]!=scope
                    or not isinstance(meta["files"],dict) or set(meta["files"])!=expected(source)):
                raise ValueError("Recovery manifest mismatch")
            if datetime.fromisoformat(meta["created_at"]).tzinfo is None:
                raise ValueError("Invalid checkpoint time")
            role_sha=None
            # Never use extract()/extractall(); exact static names only.
            for name in sorted(expected(source)):
                info=zip.getinfo(name)
                item=meta["files"][name]
                if (not isinstance(item,dict) or set(item)!={"bytes","sha256"}
                        or item["bytes"]!=info.file_size or not re.fullmatch(r"[0-9a-f]{64}",item["sha256"])):
                    raise ValueError("Invalid recovery manifest file")
                restored=root/name
                with zip.open(name) as src, restored.open("xb") as dst:
                    os.fchmod(dst.fileno(),0o600)
                    shutil.copyfileobj(src,dst,CHUNK)
                if file_size(restored)!=info.file_size or digest(restored)!=item["sha256"]:
                    raise ValueError("Recovered file digest mismatch")
                if name==ROLE_FILE:
                    if info.file_size>1024*1024:
                        raise ValueError("Oversize role inventory")
                    role_sha=validate_role(json.loads(restored.read_bytes()))
                else:
                    validate_db(restored,source,name)
                restored.unlink()
    return {"source":source,"scope":scope,"sha256":digest(bundle),"bytes":n,
            "sqlite_verified":len(DBS[source]),"isolated_restore_verified":True,
            "role_snapshot_sha256":role_sha,"created_at":meta["created_at"]}

def publish(tmp,target):
    # Atomic, non-replacing; a prior verified receipt remains recoverable.
    os.link(tmp,target,follow_symlinks=False)
    fd=os.open(target.parent,os.O_RDONLY|os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)

def create(directory, sources, key, source, scope, *, role_snapshot=None):
    """Build once for a pinned scope. Repeated runs verify, never replace."""
    directory=Path(directory)
    target=target_for(directory,source,scope)
    capacity(directory,target)
    if target.exists():
        return target,verify(target,key,source,scope)
    if set(sources)!=set(DBS[source]):
        raise ValueError("Exact recovery databases required")
    estimate=0
    for name,path in sources.items():
        path=Path(path)
        try:
            size=file_size(path)
        except ValueError as exc:
            raise ValueError(name+": "+str(exc)) from exc
        wal=path.with_name(path.name+"-wal")
        estimate+=size+(wal.stat().st_size if wal.is_file() else 0)
    if estimate>MAX_BYTES-2*CHUNK:
        raise ValueError("Recovery database scope exceeds transfer bound")
    space(directory,4*estimate)
    with tempfile.TemporaryDirectory(prefix=".create-",dir=directory) as temp:
        root=Path(temp)
        files={}
        for name,path in sources.items():
            saved=root/name
            try:
                copy_db(Path(path),saved,source,name)
            except ValueError as exc:
                raise ValueError(name+": "+str(exc)) from exc
            files[name]=saved
        if source=="sync":
            validate_role(role_snapshot)
            path=root/ROLE_FILE
            path.write_bytes(canonical(role_snapshot))
            os.chmod(path,0o600)
            files[ROLE_FILE]=path
        meta={"schema":1,"source":source,"scope":scope,"created_at":datetime.now(timezone.utc).isoformat(),
              "files":{name:{"bytes":file_size(p),"sha256":digest(p)} for name,p in files.items()}}
        if sum(x["bytes"] for x in meta["files"].values())>MAX_BYTES-CHUNK:
            raise ValueError("Recovery archive exceeds size bound")
        archive=root/"checkpoint.zip"
        with zipfile.ZipFile(archive,"x",compression=zipfile.ZIP_STORED) as zip:
            for name,path in files.items():
                zip.write(path,arcname=name)
            zip.writestr("manifest.json",canonical(meta))
        encrypted=root/"checkpoint.nrb"
        encrypt(archive,encrypted,key,source,scope)
        result=verify(encrypted,key,source,scope)
        publish(encrypted,target)
    return target,result

def retain(staged,directory,key,source,scope):
    """Verify received bytes, persist them atomically, then rehearse from retained file."""
    staged=Path(staged)
    target=target_for(directory,source,scope)
    capacity(directory,target)
    received=verify(staged,key,source,scope)
    if target.exists():
        previous=verify(target,key,source,scope)
        if previous!=received:
            raise ValueError("Conflicting immutable recovery scope")
        return previous
    publish(staged,target)
    return verify(target,key,source,scope)
