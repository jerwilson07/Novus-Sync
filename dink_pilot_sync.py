"""Live-data adapter for a disabled-by-default, single-account Dink pilot."""
import asyncio
import os
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from dink_feed_registry import build_feed_snapshot, GROUP_ID
from novus_roles import GUILD_ID

def read_links(path,guild_id):
    path=Path(path)
    if not path.is_file():
        raise ValueError("Existing Sync membership database required")
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=3)) as db:
        db.execute("BEGIN")
        row=db.execute("SELECT group_id FROM guild_configs WHERE guild_id=?",(guild_id,)).fetchone()
        if row!=(GROUP_ID,):
            raise ValueError("Unexpected clan configuration")
        primary=db.execute("SELECT discord_id,rsn,wom_id FROM links WHERE guild_id=?",(guild_id,)).fetchall()
        alts=db.execute("SELECT discord_id,rsn,wom_id FROM alt_links WHERE guild_id=?",(guild_id,)).fetchall()
        return primary,alts

def evidence_loader(bot,path):
    async def load(guild):
        if guild is None or guild.id!=GUILD_ID or not guild.chunked:
            raise ValueError("Complete Novus guild cache required")
        cog=bot.get_cog("TasksCog")
        if cog is None:
            raise ValueError("WOM membership service unavailable")
        group,status=await asyncio.wait_for(cog.get_wom_group(GROUP_ID),timeout=4)
        if status!=200 or not isinstance(group,dict):
            raise ValueError("Fresh WOM roster unavailable")
        stamp=int(time.time())
        primary,alts=await asyncio.to_thread(read_links,path,guild.id)
        return group,primary,alts,stamp
    return load

def snapshot_provider(bot,load,actor_id,account):
    """Export only the configured pilot's currently linked account, not the full roster."""
    from common import sanitize_rsn
    name=sanitize_rsn(account).casefold()
    async def snapshot():
        guild=bot.get_guild(GUILD_ID)
        group,primary,alts,stamp=await load(guild)
        data=build_feed_snapshot(group,primary,alts,guild,now=stamp)
        eligible={wid for owner,_,wid in primary+alts if owner==actor_id}
        data["accounts"]=[row for row in data["accounts"]
            if row["wom_id"] in eligible and row["rsn"]==name]
        return data
    return snapshot


def attach_pilot(bot, app, env):
    """Register only when explicitly enabled; caller owns app and command lifecycle."""
    if env.get("DINK_PILOT_ENABLED")!="true":
        return None
    from discord import Object, app_commands
    from dink_membership_server import make_registry_app
    from dink_membership_protocol import PATH
    from dink_enrollment_client import enrollment_client
    from dink_enrollment_interaction import enroll
    actor=env.get("DINK_PILOT_USER_ID","")
    if not re.fullmatch(r"[0-9]{17,20}",actor):
        raise ValueError("Exactly one pilot Discord user required")
    actor=int(actor)
    account=env.get("DINK_PILOT_RSN","")
    if not re.fullmatch(r"[A-Za-z0-9 _-]{1,12}",account):
        raise ValueError("Explicit pilot account required")
    def key(name):
        v=env.get(name,"")
        if not re.fullmatch(r"[0-9a-fA-F]{64}",v):
            raise ValueError("Missing pilot key: "+name)
        return bytes.fromhex(v)
    registry_key,enrollment_key=key("DINK_REGISTRY_KEY"),key("DINK_ENROLLMENT_KEY")
    if registry_key==enrollment_key:
        raise ValueError("Independent pilot keys required")
    root=Path(env.get("NOVUS_DATA_DIR",""))
    if not root.is_absolute():
        raise ValueError("Existing persistent Sync data directory required")
    path=root/"wom_multi.db"
    if not path.is_file():
        raise ValueError("Existing membership database required")
    redeem=enrollment_client(env.get("DINK_RECEIVER_ORIGIN",""),enrollment_key)
    load=evidence_loader(bot,path)
    registry=make_registry_app(registry_key,snapshot_provider(bot,load,actor,account))
    route=next(r for r in registry.router.routes() if r.method=="POST")
    guild=Object(id=GUILD_ID)
    if bot.tree.get_command("dinksetup",guild=guild) is not None:
        raise ValueError("Dink pilot command already registered")
    @app_commands.command(name="dinksetup",description="Private Novus Dink pilot setup")
    @app_commands.describe(rotate="Explicitly replace a lost or exposed setup URL")
    async def setup(interaction: __import__("discord").Interaction, rotate:bool=False):
        await enroll(interaction,account=account,rotate=rotate,pilot_users={actor},
            load_evidence=load,redeem=redeem,key=enrollment_key)
    app.router.add_post(PATH,route.handler)
    bot.tree.add_command(setup,guild=guild)
    return guild
