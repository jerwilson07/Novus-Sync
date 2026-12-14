"""Bounded WOM prestige evidence retrieval for the private rank snapshot."""
import asyncio
import re
import time
from datetime import datetime,timezone
from urllib.parse import quote
from common import sanitize_rsn,WOM_API_KEY
from ranking_rank_evidence import prestige_kc_evidence

class PrestigeEvidenceLoader:
    def __init__(self,session):
        self.session=session
        self.cache={}
        self.cursor=0

    async def enrich(self,snapshot):
        """Attach current verified primary KC; incomplete coverage stays unknown.

        At most four read-only WOM profile requests per refresh. Rotate the
        uncached queue to avoid repeatedly selecting the same unavailable user.
        Successful source profiles are reused for at most ten minutes.
        """
        now=datetime.now(timezone.utc)
        rows=snapshot["rank_evidence"]
        primary={r["discord_id"]:r["wom_id"] for r in snapshot["links"] if r["primary"]}
        roster={r["wom_id"]:r["rsn"] for r in snapshot["roster"]}
        candidates=[]
        for row in rows:
            did=row["discord_id"]
            wid=primary.get(did)
            name=roster.get(wid)
            if (did not in snapshot["active_discord_ids"] or row.get("prestige_wom_id")!=wid
                    or row.get("ca_tier") not in ("master","grandmaster")
                    or not isinstance(name,str) or not re.fullmatch(r"[A-Za-z0-9 _-]{1,12}",name)):
                continue
            candidates.append((wid,name,row))
        candidates.sort(key=lambda entry:entry[0])
        monotonic=time.monotonic()
        keys={(wid,name.casefold()) for wid,name,_ in candidates}
        self.cache={key:value for key,value in self.cache.items()
                    if key in keys and 0<=monotonic-value[0]<600}
        missing=[]
        for wid,name,row in candidates:
            key=(wid,name.casefold())
            cached=self.cache.get(key)
            kc=prestige_kc_evidence(cached[1],wid,name,now) if cached else None
            if kc is not None:
                row["raid_kc"]=kc
            elif key not in self.cache:
                missing.append((wid,name,row))
        if not missing:
            return
        start=self.cursor%len(missing)
        selected=(missing[start:]+missing[:start])[:4]
        self.cursor+=len(selected)
        headers={"User-Agent":"NovusRoleSync/1.0"}
        if WOM_API_KEY:
            headers["x-api-key"]=WOM_API_KEY
        sem=asyncio.Semaphore(2)
        async def fetch(wid,name,row):
            try:
                async with sem:
                    async with self.session.get("https://api.wiseoldman.net/v2/players/"+quote(sanitize_rsn(name),safe=""),
                            headers=headers,timeout=5,allow_redirects=False) as response:
                        if response.status!=200:
                            return
                        data=await response.json()
                kc=prestige_kc_evidence(data,wid,name,datetime.now(timezone.utc))
                if kc is not None:
                    self.cache[(wid,name.casefold())]=(time.monotonic(),data)
                    row["raid_kc"]=kc
            except Exception:
                # Transport or schema failure is not evidence of zero kills.
                return
        await asyncio.gather(*(fetch(*entry) for entry in selected))
