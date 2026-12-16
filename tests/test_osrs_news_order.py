import datetime as dt
import sqlite3
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock,patch

from cogs.osrs_news_relay import OSRSNewsRelay,NEWS,CHANGE,daily_batches,changelog_title

class NewsOrderTests(unittest.IsolatedAsyncioTestCase):
    def test_daily_order(self):
        start=dt.datetime(2026,12,16,11,tzinfo=dt.timezone.utc)
        def item(kind,offset,key):
            return {"source":kind,"time":start+dt.timedelta(minutes=offset),"key":key}
        c1,c2,n1,n2=item(CHANGE,0,"1"),item(CHANGE,10,"2"),item(NEWS,5,"3"),item(NEWS,30,"4")
        day,news,changes=daily_batches([n2,c2,n1,c1])[0]
        self.assertEqual(news,[n1,n2])
        self.assertEqual(changes,[c1,c2])
        self.assertEqual(changelog_title(day),"Changelog | December 16th")

    async def test_late_news_moves_only_link(self):
        relay=OSRSNewsRelay.__new__(OSRSNewsRelay)
        relay.db=sqlite3.connect(":memory:")
        self.addCleanup(relay.db.close)
        relay.db.execute("CREATE TABLE relayed (source_key TEXT PRIMARY KEY, post_id INTEGER NOT NULL)")
        relay.db.execute("CREATE TABLE relay_settings (name TEXT PRIMARY KEY,value TEXT NOT NULL)")
        relay.db.executemany("INSERT INTO relayed VALUES (?,?)",[("change1",10),("change2",10),("news",20)])
        relay.setting("standalone_changelog:10","30")
        url="https://discord.com/channels/1/2"
        url="https://discord.com/channels/1/30"
        def message(mid):
            return NS(id=mid,author=NS(id=99),channel=NS(id=2),
                      content="Changelog | December 16th",attachments=[],embeds=[],
                      components=[NS(children=[NS(url=url)])],delete=AsyncMock(),edit=AsyncMock())
        old,new=message(10),message(40)
        dest=NS(id=2,guild=NS(id=1),fetch_message=AsyncMock(side_effect=lambda mid:{10:old,40:new}[mid]),send=AsyncMock(return_value=new))
        class Thread:
            parent_id=2
            name="Changelog | December 16th"
            id=30
        thread=Thread()
        relay.bot=NS(user=NS(id=99),fetch_channel=AsyncMock(return_value=thread))
        day=dt.date(2026,12,16)
        news=[{"key":"news"}]
        changes=[{"key":"change1"},{"key":"change2"}]
        with patch("cogs.osrs_news_relay.discord.Thread",Thread):
            await relay.ensure_changelog_last(dest,day,news,changes)
            await relay.ensure_changelog_last(dest,day,news,changes)
        dest.send.assert_awaited_once()
        old.delete.assert_awaited_once()
        self.assertEqual(relay.post_id("change1"),40)
        self.assertEqual(relay.post_id("change2"),40)
        self.assertEqual(relay.post_id("news"),20)
        self.assertEqual(relay.get_setting("standalone_changelog:40"),"30")
        self.assertEqual(relay.get_setting("changelog_move:10"),"done")
