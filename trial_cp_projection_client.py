"""Opt-in authenticated read-only Apex trial CP client. No role or ledger changes."""
import json
import os
import re
import time
import aiohttp
from trial_cp_notice import valid_projection,positive

PATH="/contributions/trial-projection"
MAX_RESPONSE=4096

def unique_object(pairs):
    result={}
    for key,value in pairs:
        if key in result:
            raise ValueError("Duplicate projection field")
        result[key]=value
    return result

def reject_constant(value):
    raise ValueError("Invalid JSON constant")

def projection_provider(environ=None):
    env=os.environ if environ is None else environ
    if env.get("CP_TRIAL_NOTICE_ENABLED")!="true" or env.get("CP_TRIAL_PROJECTION_CLIENT_ENABLED")!="true":
        return None
    host=env.get("CP_TRIAL_PROJECTION_HTTPS_HOST","")
    url=env.get("CP_TRIAL_PROJECTION_HTTPS_URL","")
    token=env.get("CP_TRIAL_PROJECTION_TOKEN","")
    if (not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]{1,251})[a-z0-9]",host)
            or "." not in host or ".." in host
            or url!="https://"+host+PATH
            or not re.fullmatch(r"[0-9a-f]{64}",token)
            or token in (env.get("CP_APEX_EVIDENCE_HTTPS_TOKEN"),env.get("CP_MEMBERSHIP_HTTPS_TOKEN"),env.get("RANKING_REGISTRY_TOKEN"))):
        raise ValueError("Dedicated projection host and credential required")

    async def load(discord_id,episode_id):
        if not positive(discord_id) or not positive(episode_id):
            raise ValueError("Invalid projection identity")
        timeout=aiohttp.ClientTimeout(total=2.5)
        async with aiohttp.ClientSession(timeout=timeout,trust_env=False) as session:
            async with session.post(url,json={"discord_id":discord_id,"episode_id":episode_id},
                headers={"Authorization":"Bearer "+token,"Accept":"application/json","Cache-Control":"no-store"},
                allow_redirects=False) as response:
                if (response.status!=200 or response.content_type!="application/json"
                        or "no-store" not in {v.strip().lower() for v in response.headers.get("Cache-Control","").split(",")}):
                    raise ValueError("Projection unavailable")
                raw=bytearray()
                async for chunk in response.content.iter_chunked(1024):
                    raw.extend(chunk)
                    if len(raw)>MAX_RESPONSE:
                        raise ValueError("Projection response too large")
                data=json.loads(raw,object_pairs_hook=unique_object,parse_constant=reject_constant)
        if not valid_projection(data,discord_id=discord_id,episode_id=episode_id,now=int(time.time())):
            raise ValueError("Projection evidence unavailable")
        return data
    return load
