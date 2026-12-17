"""Bounded, attachment-preserving archive builder for native tickets.

No Discord writes or deletion in this module. Reject incomplete snapshots.
"""
import asyncio
import hashlib
import logging
import discord
import io
import json
import zipfile
from urllib.parse import parse_qsl, urlsplit
from PIL import Image

MAX_MESSAGES=2000
MAX_SOURCE_BYTES=24*1024*1024
log=logging.getLogger(__name__)

class AttachmentUnavailable(ValueError):
    """The preflight failed before any archive state or permissions changed."""

def original_image_identity(message, attachment):
    """Only consider the untransformed Discord CDN resource for a still image."""
    mime=(getattr(attachment,"content_type",None) or "").split(";",1)[0].strip().lower()
    width,height=getattr(attachment,"width",None),getattr(attachment,"height",None)
    formats={"image/png":"PNG","image/jpeg":"JPEG","image/webp":"WEBP","image/gif":"GIF"}
    suffix=getattr(attachment,"filename","").lower().rsplit(".",1)[-1]
    if (mime not in formats and (mime not in ("","application/octet-stream") or suffix not in ("png","jpg","jpeg","webp","gif"))):
        return None
    if (width is not None or height is not None) and (not isinstance(width,int) or not isinstance(height,int)
            or width<=0 or height<=0 or width*height>16000000):
        return None
    try:
        url=urlsplit(str(attachment.url))
        channel_id=message.channel.id
        prefix=f"/attachments/{channel_id}/{attachment.id}/"
        if (url.scheme!="https" or url.netloc!="cdn.discordapp.com"
                or not url.path.startswith(prefix) or not url.path[len(prefix):]
                or "/" in url.path[len(prefix):] or url.fragment
                or any(key not in {"ex","is","hm"} for key,_ in parse_qsl(url.query,keep_blank_values=True))):
            return None
    except (AttributeError,ValueError):
        return None
    return (url.path,formats.get(mime),width,height)


def inspect_still_image(data):
    """Require fully decodable, bounded original CDN image bytes."""
    if len(data)>MAX_SOURCE_BYTES:
        return None
    try:
        with Image.open(io.BytesIO(data)) as image:
            fmt=image.format
            width,height=image.size
            if fmt not in ("PNG","JPEG","WEBP","GIF") or width*height>16000000 or getattr(image,"n_frames",1)!=1:
                return None
            # PNG can carry bytes after its final IEND chunk. Pillow verifies
            # chunk integrity; require the complete IEND marker as well.
            if fmt=="PNG" and b"\x00\x00\x00\x00IEND\xaeB\x60\x82" not in data:
                return None
            if fmt=="JPEG" and not data.endswith(b"\xff\xd9"):
                return None
            if fmt=="GIF" and not data.endswith(b";"):
                return None
            if fmt=="WEBP" and (len(data)<12 or data[:4]!=b"RIFF" or data[8:12]!=b"WEBP"
                               or int.from_bytes(data[4:8],"little")+8!=len(data)):
                return None
            image.verify()
        with Image.open(io.BytesIO(data)) as image:
            image.load()
        return (fmt,width,height)
    except (OSError,ValueError,SyntaxError,Image.DecompressionBombError):
        return None


def complete_still_image(data, identity):
    inspected=inspect_still_image(data)
    if inspected is None:
        return False
    _,_,width,height=identity
    # Discord can change encoding and report stale MIME metadata. Never use
    # a smaller image than the reported dimensions; require the original URL.
    return width is None or (inspected[1]==width and inspected[2]==height)


async def read_verified_attachment(message,attachment):
    # Prefer the exact advertised size. Discord sometimes re-encodes the
    # original CDN image without updating its attachment size metadata.
    # Accept that exceptional case only for a complete, full-resolution still
    # image served identically before and after refreshing the same attachment.
    current=attachment
    identity=original_image_identity(message,attachment)
    candidate=None
    refreshed=False
    for attempt in range(3):
        try:
            data=await asyncio.wait_for(current.read(),timeout=12)
            if len(data)==attachment.size:
                return data
            log.warning("Archive attachment size mismatch message=%s attachment=%s expected=%s received=%s attempt=%s",
                        message.id,attachment.id,attachment.size,len(data),attempt+1)
            inspected=await asyncio.to_thread(inspect_still_image,data) if len(data)>attachment.size else None
            if attempt==0:
                parsed=urlsplit(str(getattr(attachment,"url","")))
                expected_prefix=f"/attachments/{getattr(getattr(message,'channel',None),'id',None)}/{attachment.id}/"
                log.info("Archive image diagnostics message=%s attachment=%s mime=%r reported_dimensions=%sx%s original_host=%s path_matches=%s signed_only=%s complete_image=%s identity_valid=%s",
                         message.id,attachment.id,str(getattr(attachment,"content_type",None))[:64],
                         getattr(attachment,"width",None),getattr(attachment,"height",None),
                         parsed.netloc=="cdn.discordapp.com",parsed.path.startswith(expected_prefix),
                         all(k in {"ex","is","hm"} for k,_ in parse_qsl(parsed.query,keep_blank_values=True)),
                         inspected,identity is not None)
            if (len(data)>attachment.size and identity is not None
                    and original_image_identity(message,current)==identity
                    and inspected is not None
                    and (identity[2] is None or inspected[1:]==identity[2:])):
                checksum=digest(data)
                if refreshed and candidate==checksum:
                    log.info("Archive verified full-resolution CDN image despite stale size message=%s attachment=%s expected=%s received=%s",
                             message.id,attachment.id,attachment.size,len(data))
                    return data
                candidate=checksum
            else:
                candidate=None
        except (discord.HTTPException,TimeoutError,OSError) as exc:
            log.warning("Archive attachment read unavailable message=%s attachment=%s attempt=%s reason=%s",
                        message.id,attachment.id,attempt+1,type(exc).__name__)
            candidate=None
        if attempt==2:
            break
        await asyncio.sleep(0.25*(attempt+1))
        refreshed=False
        channel=getattr(message,"channel",None)
        if channel is not None and callable(getattr(channel,"fetch_message",None)):
            try:
                fresh=await asyncio.wait_for(channel.fetch_message(message.id),timeout=8)
                matches=[a for a in fresh.attachments if a.id==attachment.id]
                if (fresh.id!=message.id or len(matches)!=1 or matches[0].size!=attachment.size
                        or matches[0].filename!=attachment.filename):
                    raise AttachmentUnavailable("Attachment metadata changed; retry from fresh ticket history")
                current=matches[0]
                refreshed=True
            except (discord.HTTPException,TimeoutError,OSError):
                pass
    raise AttachmentUnavailable("Incomplete attachment; original bytes unavailable")

def digest(data):
    return hashlib.sha256(data).hexdigest()

def snapshot_message(message):
    return {
        "id":message.id,"author_id":message.author.id,
        "author":str(message.author),"display_name":message.author.display_name,
        "created_at":message.created_at.isoformat(),
        "edited_at":message.edited_at.isoformat() if message.edited_at else None,
        "content":message.content,"type":str(message.type),
        "embeds":[embed.to_dict() for embed in message.embeds],
        "components":[component.to_dict() for component in message.components],
        "attachments":[{"id":a.id,"name":a.filename,"size":a.size,
            "content_type":a.content_type,"description":a.description}
            for a in message.attachments],
        "stickers":[{"id":s.id,"name":s.name,"url":str(s.url)} for s in message.stickers],
        "reference_id":message.reference.message_id if message.reference else None,
    }

async def history_snapshot(channel):
    messages=[m async for m in channel.history(limit=MAX_MESSAGES+1,oldest_first=True)]
    if len(messages)>MAX_MESSAGES:
        raise ValueError("Ticket exceeds automatic archive message limit")
    return messages,[snapshot_message(m) for m in messages]

async def archive_bytes(record, messages, snapshot, byte_limit):
    if byte_limit<=0 or len(messages)!=len(snapshot):
        raise ValueError("Invalid archive inputs")
    byte_limit=min(byte_limit,MAX_SOURCE_BYTES)
    if sum(a.size for m in messages for a in m.attachments)>byte_limit:
        raise ValueError("Attachments exceed archive limit")
    out=io.BytesIO()
    manifest={"ticket_number":record.number,"kind":record.kind,"owner_id":record.owner_id,
              "channel_id":record.channel_id,"messages":snapshot}
    with zipfile.ZipFile(out,"w",compression=zipfile.ZIP_DEFLATED) as z:
        actual_source_bytes=0
        for m,meta in zip(messages,snapshot):
            if len(m.attachments)!=len(meta["attachments"]):
                raise ValueError("Attachment snapshot changed")
            for a,item in zip(m.attachments,meta["attachments"]):
                if item.get("id")!=a.id or ("size" in item and item["size"]!=a.size):
                    raise ValueError("Attachment snapshot changed")
                data=await read_verified_attachment(m,a)
                actual_source_bytes+=len(data)
                if actual_source_bytes>byte_limit:
                    raise ValueError("Downloaded attachments exceed archive limit")
                # Never use attacker-controlled filenames as archive paths.
                path=f"attachments/{m.id}/{a.id}"
                z.writestr(path,data)
                item["archive_path"]=path
                item["sha256"]=digest(data)
                if len(data)!=a.size:
                    # Preserve both counts; the viewer verifies the retained
                    # data against its actual size and SHA-256.
                    item["discord_reported_size"]=a.size
                    item["size"]=len(data)
                    item["verification"]="verified_full_resolution_cdn_image"
                    inspected=await asyncio.to_thread(inspect_still_image,data)
                    if inspected is None:
                        raise AttachmentUnavailable("CDN image failed archive readback")
                    actual_type={"PNG":"image/png","JPEG":"image/jpeg","WEBP":"image/webp","GIF":"image/gif"}[inspected[0]]
                    if item.get("content_type")!=actual_type:
                        item["discord_reported_content_type"]=item.get("content_type")
                        item["content_type"]=actual_type
                    item["archive_dimensions"]=list(inspected[1:])
        z.writestr("transcript.json",json.dumps(manifest,ensure_ascii=False,indent=2))
        lines=[f"Novus ticket #{record.number} | {record.kind} | owner {record.owner_id}"]
        for m in snapshot:
            lines.extend(["",f"[{m['created_at']}] {m['display_name']} ({m['author_id']})",m["content"]])
            for e in m["embeds"]:
                lines.extend([str(e.get("title","")),str(e.get("description",""))])
                lines.extend(f"{f.get('name','')}: {f.get('value','')}" for f in e.get("fields",[]))
            lines.extend(f"Attachment: {a['name']} ({a['archive_path']})" for a in m["attachments"])
            for a in m["attachments"]:
                if "discord_reported_size" in a:
                    lines.append(f"  Discord reported {a['discord_reported_size']} bytes; verified full-resolution CDN image retained ({a['size']} bytes). Original upload byte identity not independently established.")
        z.writestr("transcript.txt","\n".join(lines))
    data=out.getvalue()
    if len(data)>byte_limit:
        raise ValueError("Complete archive exceeds upload limit")
    return data

