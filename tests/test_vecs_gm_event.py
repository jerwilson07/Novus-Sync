import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
import datetime as dt
import vecs_gm_event as e

class EventTests(unittest.IsolatedAsyncioTestCase):
    async def test_create_once_and_verify(self):
        with tempfile.TemporaryDirectory() as root:
            db=Path(root)/"test.db"
            event=SimpleNamespace(id=123,creator_id=77,name=e.TITLE,start_time=e.START,
                end_time=e.END,location=e.LOCATION,description=e.DESCRIPTION)
            guild=SimpleNamespace(id=e.GUILD,me=SimpleNamespace(guild_permissions=SimpleNamespace(create_events=True)),
                fetch_scheduled_events=AsyncMock(return_value=[]),
                create_scheduled_event=AsyncMock(return_value=event),
                fetch_scheduled_event=AsyncMock(return_value=event))
            bot=SimpleNamespace(user=SimpleNamespace(id=77),get_guild=lambda g:guild)
            now=e.START-dt.timedelta(days=1)
            await e.publish(bot,db,now=now)
            await e.publish(bot,db,now=now)
            guild.create_scheduled_event.assert_awaited_once()

    async def test_conflicting_event_refused(self):
        with tempfile.TemporaryDirectory() as root:
            guild=SimpleNamespace(id=e.GUILD,me=object(),
                fetch_scheduled_events=AsyncMock(return_value=[SimpleNamespace(name="Vecs Grandmaster",start_time=e.START)]),
                create_scheduled_event=AsyncMock())
            bot=SimpleNamespace(get_guild=lambda g:guild)
            await e.publish(bot,Path(root)/"test.db",now=e.START-dt.timedelta(days=1))
            guild.create_scheduled_event.assert_not_awaited()
