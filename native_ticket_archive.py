"""Bounded, attachment-preserving archive builder for native tickets.

No Discord writes or deletion in this module. Reject incomplete snapshots.
"""
import hashlib
import io
import json
import zipfile

MAX_MESSAGES=2000
MAX_SOURCE_BYTES=24*1024*1024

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
        for m,meta in zip(messages,snapshot):
            for a,item in zip(m.attachments,meta["attachments"]):
                data=await a.read()
                if len(data)!=a.size:
                    raise ValueError("Incomplete attachment")
                # Never use attacker-controlled filenames as archive paths.
                path=f"attachments/{m.id}/{a.id}"
                z.writestr(path,data)
                item["archive_path"]=path
                item["sha256"]=digest(data)
        z.writestr("transcript.json",json.dumps(manifest,ensure_ascii=False,indent=2))
        lines=[f"Novus ticket #{record.number} | {record.kind} | owner {record.owner_id}"]
        for m in snapshot:
            lines.extend(["",f"[{m['created_at']}] {m['display_name']} ({m['author_id']})",m["content"]])
            for e in m["embeds"]:
                lines.extend([str(e.get("title","")),str(e.get("description",""))])
                lines.extend(f"{f.get('name','')}: {f.get('value','')}" for f in e.get("fields",[]))
            lines.extend(f"Attachment: {a['name']} ({a['archive_path']})" for a in m["attachments"])
        z.writestr("transcript.txt","\n".join(lines))
    data=out.getvalue()
    if len(data)>byte_limit:
        raise ValueError("Complete archive exceeds upload limit")
    return data
