"""Staged authenticated read-only registry route; not connected to live startup."""
import asyncio
import time
from collections import OrderedDict
from aiohttp import web
from dink_membership_protocol import PATH,MAX_REQUEST,MAX_RESPONSE,encode,verify,sign,request_fields

def make_registry_app(key,snapshot_provider):
    sign(key,b"request",b"")
    app=web.Application(client_max_size=MAX_REQUEST)
    lock=asyncio.Lock()
    seen=OrderedDict()
    max_nonces=4096
    async def serve(request):
        if request.content_length is None or not 0<request.content_length<=MAX_REQUEST:
            return web.Response(status=400)
        if request.content_type!="application/json":
            return web.Response(status=400)
        try:
            raw=await request.read()
            nonce=request_fields(verify(key,b"request",raw,request.headers.get("X-Novus-Signature"),MAX_REQUEST))
        except (ValueError,TypeError,UnicodeError,RecursionError):
            return web.Response(status=401)
        if lock.locked():
            return web.Response(status=503)
        try:
            async with lock:
                # Use a monotonic clock for replay retention, independent of wall-clock changes.
                stamp=time.monotonic()
                while seen and stamp-next(iter(seen.values()))>65:
                    seen.popitem(last=False)
                if nonce in seen:
                    return web.Response(status=409)
                if len(seen)>=max_nonces:
                    return web.Response(status=503)
                seen[nonce]=stamp
                snapshot=await asyncio.wait_for(snapshot_provider(),timeout=5)
                now=int(time.time())
                if (not isinstance(snapshot,dict) or snapshot.get("complete") is not True or
                    type(snapshot.get("generated_at")) is not int or not 0<=now-snapshot["generated_at"]<=60):
                    return web.Response(status=503)
                body=encode({"nonce":nonce,"issued_at":now,"snapshot":snapshot})
                if len(body)>MAX_RESPONSE:
                    return web.Response(status=503)
                return web.Response(body=body,content_type="application/json",
                    headers={"X-Novus-Signature":sign(key,b"response",body),"Cache-Control":"no-store"})
        except Exception:
            return web.Response(status=503)
    app.router.add_post(PATH,serve)
    return app
