"""Render verified native archives without loading external content or user HTML."""
import html
import io
import json
import re
import zipfile
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from urllib.parse import urlsplit
from native_ticket_policy import TYPES
from native_ticket_archive import digest, MAX_SOURCE_BYTES

SAFE_IMAGES={"image/png","image/jpeg","image/gif","image/webp"}
PATH=re.compile(r"attachments/[0-9]+/[0-9]+\Z")

def esc(value):
    return html.escape(str(value or ""),quote=True)


def display_time(value):
    try:
        dt=datetime.fromisoformat(str(value).replace("Z","+00:00"))
        if dt.tzinfo is None:
            dt=dt.replace(tzinfo=timezone.utc)
        dt=dt.astimezone(ZoneInfo("America/New_York"))
        return f"{dt:%b} {dt.day}, {dt.year} · {dt.strftime('%I:%M %p').lstrip('0')} {dt:%Z}"
    except (ValueError,TypeError,OverflowError):
        return str(value or "")

TOKEN=re.compile(r'(?P<code>\x60[^\x60\n]{1,500}\x60)|(?P<link>\[[^\]\n]{1,500}\]\(https://[^\s()<>]{1,2048}\))|(?P<mention><@!?[0-9]{1,20}>)|(?P<emoji><a?:[A-Za-z0-9_]{1,32}:[0-9]{1,20}>)|(?P<bold>\*\*[^*\n]{1,1000}\*\*)|(?P<italic>\*[^*\n]{1,1000}\*)')

def rich(value,names,depth=0):
    value=str(value or "")
    out=[]
    pos=0
    for match in TOKEN.finditer(value):
        out.append(esc(value[pos:match.start()]))
        token=match.group()
        kind=match.lastgroup
        if kind=="mention":
            uid=token[2:-1].lstrip("!")
            out.append('<span class="mention">'+esc("@"+names.get(uid,"User "+uid))+'</span>')
        elif kind=="emoji":
            # Do not fetch external emoji images or leak the reader's address.
            out.append(esc(":"+token.split(":")[1]+":"))
        elif kind=="code":
            out.append("<code>"+esc(token[1:-1])+"</code>")
        elif kind=="link":
            label,url=token[1:-1].split("](",1)
            try:
                u=urlsplit(url)
                valid=(u.scheme=="https" and u.hostname and not u.username and not u.password
                       and "\\" not in url and not any(ord(ch)<33 for ch in url))
            except ValueError:
                valid=False
            out.append(f'<a href="{esc(url)}" target="_blank" rel="noopener noreferrer">{esc(label)}</a>' if valid else esc(token))
        else:
            tag,n=("strong",2) if kind=="bold" else ("em",1)
            inner=rich(token[n:-n],names,depth+1) if depth<2 else esc(token[n:-n])
            out.append(f"<{tag}>{inner}</{tag}>")
        pos=match.end()
    out.append(esc(value[pos:]))
    return "".join(out)


class Transcript:
    def __init__(self,data,number):
        if len(data)>MAX_SOURCE_BYTES:
            raise ValueError("Archive exceeds limit")
        self.data=data
        self.number=number
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            entries=z.infolist()
            if len({e.filename for e in entries})!=len(entries) or sum(e.file_size for e in entries)>2*MAX_SOURCE_BYTES:
                raise ValueError("Invalid archive manifest")
            self.manifest=json.loads(z.read("transcript.json"))
        if self.manifest["ticket_number"]!=number:
            raise ValueError("Ticket mismatch")
        self.attachments={}
        for m in self.manifest["messages"]:
            for item in m["attachments"]:
                path=item["archive_path"]
                if not PATH.fullmatch(path) or path!=f"attachments/{m['id']}/{item['id']}" or path in self.attachments:
                    raise ValueError("Invalid attachment path")
                self.attachments[path]=item

    def attachment(self,path):
        item=self.attachments.get(path)
        if not item:
            raise KeyError(path)
        with zipfile.ZipFile(io.BytesIO(self.data)) as z:
            data=z.read(path)
        if len(data)!=item["size"] or digest(data)!=item["sha256"]:
            raise ValueError("Attachment integrity failure")
        return item,data

    def render(self):
        rows=[]
        names={str(m["author_id"]):str(m["display_name"]) for m in self.manifest["messages"] if m.get("author_id")}
        kind=TYPES.get(self.manifest["kind"])
        label=kind.label if kind else self.manifest["kind"].replace("-"," ").title()
        for m in self.manifest["messages"]:
            parts=[f'<article><header><strong>{esc(m["display_name"])}</strong> <time>{esc(display_time(m["created_at"]))}</time></header>',
                   f'<div class="content">{rich(m["content"],names)}</div>']
            for e in m["embeds"]:
                parts.append(f'<section class="embed"><strong>{esc(e.get("title"))}</strong><div class="content">{rich(e.get("description"),names)}</div>')
                for f in e.get("fields",[]):
                    parts.append(f'<strong>{esc(f.get("name"))}</strong><div class="content">{rich(f.get("value"),names)}</div>')
                parts.append('</section>')
            for item in m["attachments"]:
                url=f"/tickets/{self.number}/{item['archive_path']}"
                if item.get("content_type") in SAFE_IMAGES:
                    parts.append(f'<img loading="lazy" src="{url}" alt="{esc(item["name"])}">')
                parts.append(f'<a class="attachment" href="{url}?download=1">{esc(item["name"])}</a>')
            parts.append("</article>")
            rows.append("".join(parts))
        return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Novus | Ticket #{self.number}</title><style>
        :root{{color-scheme:dark}}body{{margin:0;background:#202225;color:#e6e8ed;font:15px/1.55 system-ui,sans-serif}}
        main{{max-width:900px;margin:0 auto;padding:28px 20px}}h1{{font-size:24px;margin:0 0 8px}}.meta,time{{color:#aeb4c0;font-size:12px}}
        article{{padding:14px 0;border-bottom:1px solid #34363c}}header{{display:flex;align-items:baseline;gap:4px 12px;flex-wrap:wrap}}
        a{{color:#7bd5f3}}.mention{{background:#41466b;color:#d9dcff;border-radius:3px;padding:0 3px}}code{{background:#17191c;padding:2px 4px;border-radius:3px;overflow-wrap:anywhere}}
        .content{{white-space:pre-wrap;overflow-wrap:anywhere}}.embed{{background:#292b30;border-left:4px solid #00a8e1;padding:12px;margin:10px 0;border-radius:4px}}
        .attachment{{display:block;color:#7bd5f3;margin-top:8px;overflow-wrap:anywhere}}img{{display:block;max-width:100%;max-height:520px;object-fit:contain;border-radius:6px;margin:10px 0}}
        </style></head><body><main><h1>{esc(label)} | Ticket #{self.number}</h1><div class="meta">NOVUS · {len(rows)} messages · Eastern Time</div>{''.join(rows)}</main></body></html>"""
