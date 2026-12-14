"""Staged HTTPS client for private Apex enrollment redemption."""
import asyncio
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, ProxyHandler, HTTPRedirectHandler
from dink_enrollment_protocol import REDEEM_PATH, verify, verify_setup_response

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None

def enrollment_client(origin,key):
    u=urlsplit(origin)
    if (u.scheme!="https" or not u.hostname or u.username or u.password
            or u.path not in ("","/") or u.query or u.fragment):
        raise ValueError("Explicit HTTPS Apex origin required")
    if not isinstance(key,bytes) or len(key)<32:
        raise ValueError("Dedicated enrollment key required")
    opener=build_opener(ProxyHandler({}),NoRedirect())
    url=origin.rstrip("/")+REDEEM_PATH
    def perform(raw,signature,actor):
        proof=verify(key,raw,signature,actor_id=actor)
        request=Request(url,data=raw,method="POST",headers={
            "Content-Type":"application/json","Accept":"application/json",
            "X-Novus-Actor":str(actor),"X-Novus-Signature":signature,
            "Cache-Control":"no-store"})
        with opener.open(request,timeout=10) as response:
            if response.status!=200 or response.headers.get_content_type()!="application/json":
                raise ValueError("Enrollment unavailable")
            return verify_setup_response(key,proof,response.read(1025),
                response.headers.get("X-Novus-Signature"))
    async def redeem(raw,signature,*,actor_id):
        return await asyncio.to_thread(perform,raw,signature,actor_id)
    return redeem
