import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import discord
from static_panel_rotation import rotate_edited_static_panel, ET


class StaticPanelRotationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name)/"panels.db"
        self.now = datetime(2026,12,18,15,0,tzinfo=ET)
        self.old = NS(id=10, content="static exact", author=NS(id=77), pinned=True,
                      edited_at=self.now, attachments=[], reactions=[], webhook_id=None)
        self.new = NS(id=11, content="static exact", author=NS(id=77), pinned=False,
                      edited_at=None, attachments=[], reactions=[], webhook_id=None)
        self.messages = {10:self.old}
        async def fetch(mid):
            if mid not in self.messages:
                raise discord.NotFound(NS(status=404,reason="Not Found"),"Missing")
            return self.messages[mid]
        async def create():
            self.messages[11]=self.new
            return self.new
        async def pin(**kwargs):
            self.new.pinned=True
        async def delete():
            self.assertTrue(self.new.pinned)
            self.messages.pop(10)
        self.channel=NS(fetch_message=AsyncMock(side_effect=fetch))
        self.send=AsyncMock(side_effect=create)
        self.new.pin=AsyncMock(side_effect=pin)
        self.old.delete=AsyncMock(side_effect=delete)
        self.candidates=AsyncMock(side_effect=lambda:list(self.messages.values()))

    def matches(self,m):
        return m.content=="static exact" and m.author.id==77

    async def rotate(self,now=None):
        return await rotate_edited_static_panel(self.db,"test",self.channel,
            candidates=self.candidates,matches=self.matches,send=self.send,now=now or self.now)

    async def test_replaces_edited_and_preserves_pin_once_daily(self):
        self.assertEqual(await self.rotate(),"replaced")
        self.assertEqual(set(self.messages),{11})
        self.assertTrue(self.new.pinned)
        self.send.assert_awaited_once()
        self.old.delete.assert_awaited_once()
        self.assertEqual(await self.rotate(),"checked")
        self.assertEqual(await self.rotate(self.now.replace(day=19)),"unchanged")
        self.send.assert_awaited_once()

    async def test_noop_when_unedited_or_before_3pm(self):
        self.assertEqual(await self.rotate(self.now.replace(hour=14)),"not_due")
        self.old.edited_at=None
        self.assertEqual(await self.rotate(),"unchanged")
        self.send.assert_not_awaited()
        self.old.delete.assert_not_awaited()

    async def test_uncertain_send_never_retried_or_retired(self):
        self.send.side_effect=TimeoutError()
        with self.assertRaises(TimeoutError):
            await self.rotate()
        self.assertEqual(await self.rotate(self.now.replace(day=19)),"held_uncertain_send")
        self.send.assert_awaited_once()
        self.old.delete.assert_not_awaited()

    async def test_recovery_of_failed_pin_uses_exact_replacement(self):
        self.new.pin.side_effect=RuntimeError("Pin failure")
        with self.assertRaises(RuntimeError):
            await self.rotate()
        self.old.delete.assert_not_awaited()
        async def pin(**kw):
            self.new.pinned=True
        self.new.pin.side_effect=pin
        self.assertEqual(await self.rotate(),"replaced")
        self.send.assert_awaited_once()

    async def test_unsafe_or_ambiguous_original_not_retired(self):
        self.old.reactions=[object()]
        self.assertEqual(await self.rotate(),"withheld")
        self.old.reactions=[]
        self.messages[12]=NS(id=12)
        self.assertEqual(await self.rotate(self.now.replace(day=19)),"withheld")
        self.send.assert_not_awaited()
        self.old.delete.assert_not_awaited()
