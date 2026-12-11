"""Opt-in HTTPS transcript web app. Discord OAuth identifies users; fresh staff
authorization is required for every document and attachment request.
No bot token, archive bytes, or OAuth tokens are exposed in browser URLs.
"""
import secrets
import time
from urllib.parse import urlencode,urlsplit
from aiohttp import web,ClientSession,ClientTimeout
from native_ticket_viewer import Transcript, SAFE_IMAGES

COOKIE="__Host-novus-transcript"
STATE_COOKIE="__Host-novus-oauth"
TTL=900
STATE_TTL=300
MAX_SESSIONS=512
DISCORD_API="https://discord.com/api/v10"

def valid_origin(origin):
    u=urlsplit(origin)
    if u.scheme!="https" or not u.hostname or u.username or u.password or u.query or u.fragment or u.path not in ("","/"):
        raise ValueError("An HTTPS origin is required")
    return origin.rstrip("/")

def set_cookie(response,name,value,ttl):
    response.set_cookie(name,value,max_age=ttl,secure=True,httponly=True,samesite="Lax",path="/")

@web.middleware
async def privacy_headers(request,handler):
    try:
        response=await handler(request)
    except web.HTTPException as exc:
        response=exc
    response.headers.update({
        "Cache-Control":"no-store, private","Pragma":"no-cache",
        "Referrer-Policy":"no-referrer","X-Content-Type-Options":"nosniff",
        "X-Frame-Options":"DENY","Content-Security-Policy":
            "default-src 'none'; style-src 'unsafe-inline'; img-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'",
        "Permissions-Policy":"camera=(), microphone=(), geolocation=()",
    })
    return response

def create_app(origin,client_id,client_secret,authorize,load_archive):
    origin=valid_origin(origin)
    if not client_id.isdecimal() or not client_secret:
        raise ValueError("Discord OAuth configuration required")
    callback=origin+"/oauth/callback"
    sessions={}
    states={}
    app=web.Application(middlewares=[privacy_headers],client_max_size=8192)

    def prune():
        now=time.monotonic()
        for mapping in (sessions,states):
            for key,value in list(mapping.items()):
                if value[0]<=now:
                    mapping.pop(key,None)

    def number_from(request):
        value=request.match_info["number"]
        if not value.isdecimal() or len(value)>15 or int(value)<1:
            raise web.HTTPNotFound()
        return int(value)

    async def user(request):
        prune()
        token=request.cookies.get(COOKIE,"")
        session=sessions.get(token)
        if not session:
            return None
        member_id=session[1]
        if not await authorize(member_id):
            sessions.pop(token,None)
            raise web.HTTPForbidden(text="Staff access required.")
        return member_id

    async def login(request):
        number=number_from(request)
        prune()
        if len(states)>=MAX_SESSIONS:
            raise web.HTTPServiceUnavailable(text="Try again later.")
        state=secrets.token_urlsafe(32)
        states[state]=(time.monotonic()+STATE_TTL,number)
        query=urlencode({"client_id":client_id,"redirect_uri":callback,
                         "response_type":"code","scope":"identify","state":state})
        response=web.HTTPFound("https://discord.com/oauth2/authorize?"+query)
        set_cookie(response,STATE_COOKIE,state,STATE_TTL)
        return response

    async def callback_handler(request):
        prune()
        state=request.query.get("state","")
        code=request.query.get("code","")
        cookie=request.cookies.get(STATE_COOKIE,"")
        if not state or not cookie or not state.isascii() or not cookie.isascii() or not secrets.compare_digest(state,cookie) or not code:
            raise web.HTTPForbidden(text="Invalid login.")
        pending=states.pop(state,None)
        if not pending:
            raise web.HTTPForbidden(text="Expired login.")
        async with ClientSession(timeout=ClientTimeout(total=12)) as http:
            async with http.post(DISCORD_API+"/oauth2/token",data={
                "client_id":client_id,"client_secret":client_secret,"grant_type":"authorization_code",
                "code":code,"redirect_uri":callback},allow_redirects=False) as result:
                if result.status!=200:
                    raise web.HTTPForbidden(text="Discord login failed.")
                access=(await result.json()).get("access_token")
            if not access:
                raise web.HTTPForbidden(text="Discord login failed.")
            async with http.get(DISCORD_API+"/users/@me",headers={"Authorization":"Bearer "+access},allow_redirects=False) as result:
                if result.status!=200:
                    raise web.HTTPForbidden(text="Discord login failed.")
                identity=await result.json()
        try:
            member_id=int(identity["id"])
        except (ValueError,KeyError,TypeError):
            raise web.HTTPForbidden(text="Discord login failed.")
        if not await authorize(member_id):
            raise web.HTTPForbidden(text="Staff access required.")
        if len(sessions)>=MAX_SESSIONS:
            raise web.HTTPServiceUnavailable(text="Try again later.")
        sessions.pop(request.cookies.get(COOKIE,""),None)
        token=secrets.token_urlsafe(32)
        sessions[token]=(time.monotonic()+TTL,member_id)
        response=web.HTTPFound(f"/tickets/{pending[1]}")
        set_cookie(response,COOKIE,token,TTL)
        set_cookie(response,STATE_COOKIE,"",0)
        return response

    async def document(request):
        number=number_from(request)
        if not await user(request):
            return web.HTTPFound(f"/login/{number}")
        data=await load_archive(number)
        if data is None:
            raise web.HTTPNotFound()
        return web.Response(text=Transcript(data,number).render(),content_type="text/html")

    async def attachment(request):
        number=number_from(request)
        if not await user(request):
            raise web.HTTPUnauthorized(text="Sign in to view attachments.")
        data=await load_archive(number)
        if data is None:
            raise web.HTTPNotFound()
        path=f"attachments/{request.match_info['message']}/{request.match_info['attachment']}"
        try:
            item,body=Transcript(data,number).attachment(path)
        except KeyError:
            raise web.HTTPNotFound()
        mime=item.get("content_type")
        inline=mime in SAFE_IMAGES and request.query.get("download")!="1"
        response=web.Response(body=body,content_type=mime if inline else "application/octet-stream")
        if not inline:
            # Server-generated safe name; original name is visible in the transcript.
            response.headers["Content-Disposition"]=f'attachment; filename="attachment-{item["id"]}"'
        return response

    app.router.add_get("/login/{number}",login)
    app.router.add_get("/oauth/callback",callback_handler)
    app.router.add_get("/tickets/{number}",document)
    app.router.add_get("/tickets/{number}/attachments/{message}/{attachment}",attachment)
    return app
