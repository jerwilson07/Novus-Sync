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
