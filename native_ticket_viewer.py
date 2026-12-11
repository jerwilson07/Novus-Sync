"""Render verified native archives without loading external content or user HTML."""
import html
import io
import json
import re
import zipfile
from native_ticket_archive import digest, MAX_SOURCE_BYTES

SAFE_IMAGES={"image/png","image/jpeg","image/gif","image/webp"}
PATH=re.compile(r"attachments/[0-9]+/[0-9]+\Z")

def esc(value):
    return html.escape(str(value or ""),quote=True)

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
        for m in self.manifest["messages"]:
            parts=[f'<article><header><strong>{esc(m["display_name"])}</strong> <time>{esc(m["created_at"])}</time></header>',
                   f'<div class="content">{esc(m["content"])}</div>']
            for e in m["embeds"]:
                parts.append(f'<section class="embed"><strong>{esc(e.get("title"))}</strong><div class="content">{esc(e.get("description"))}</div>')
                for f in e.get("fields",[]):
                    parts.append(f'<strong>{esc(f.get("name"))}</strong><div class="content">{esc(f.get("value"))}</div>')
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
        article{{padding:16px 0;border-bottom:1px solid #34363c}}header{{display:flex;align-items:baseline;gap:12px;flex-wrap:wrap}}
        .content{{white-space:pre-wrap;overflow-wrap:anywhere}}.embed{{background:#292b30;border-left:4px solid #00a8e1;padding:12px;margin:10px 0;border-radius:4px}}
        .attachment{{display:block;color:#7bd5f3;margin-top:8px;overflow-wrap:anywhere}}img{{display:block;max-width:100%;max-height:520px;object-fit:contain;border-radius:6px;margin:10px 0}}
        </style></head><body><main><h1>NOVUS | Ticket #{self.number}</h1><div class="meta">{esc(self.manifest["kind"])} · {len(rows)} messages</div>{''.join(rows)}</main></body></html>"""
