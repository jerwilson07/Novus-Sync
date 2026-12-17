import json
import unittest
from datetime import datetime,timezone
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord
from cogs import member_reviews_cog as m


class CleanupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.source=NS(id=10)
        self.original=NS(id=100,channel=self.source,author=NS(id=3),
            created_at=datetime(2026,12,15,tzinfo=timezone.utc),edited_at=None,
            content="Legacy audit",embeds=[],attachments=[],reference=None,stickers=[])
        self.source.fetch_message=AsyncMock(return_value=self.original)
        record=m.legacy_record(self.original)
        self.store=Mock()
        self.store.saved_metadata.return_value=[{"filename":"council-original-100.json","payload":json.dumps(record).encode()}]
        self.copy=NS(id=200,author=NS(id=99),pinned=False,content="",
                     embeds=m.council_history_cards(record,1),attachments=[],delete=AsyncMock())

    async def eligible(self):
        return await m.council_copy_is_verified_duplicate(self.store,self.source,self.copy,99)

    async def test_verified_import(self):
        self.assertTrue(await self.eligible())

    async def test_native_bot_post(self):
        self.copy.embeds=[discord.Embed(title="Live log")]
        self.assertFalse(await self.eligible())
        self.source.fetch_message.assert_not_awaited()

    async def test_native_webhook_even_with_marker(self):
        self.copy.author.id=42
        self.assertFalse(await self.eligible())
        self.source.fetch_message.assert_not_awaited()

    async def test_pinned_import_preserved(self):
        self.copy.pinned=True
        self.assertFalse(await self.eligible())

    async def test_original_wrong_channel(self):
        self.original.channel=NS(id=11)
        self.assertFalse(await self.eligible())

    async def test_original_missing(self):
        self.source.fetch_message.side_effect=discord.NotFound(NS(status=404,reason="Not Found"),"Missing")
        self.assertFalse(await self.eligible())

    async def test_no_persisted_metadata(self):
        self.store.saved_metadata.return_value=[]
        self.assertFalse(await self.eligible())

    async def test_original_changed(self):
        self.original.content="Different"
        self.assertFalse(await self.eligible())

    async def test_modified_copy_preserved(self):
        self.copy.embeds[0].description="Staff-added context"
        self.assertFalse(await self.eligible())

    async def test_unmatched_evidence_preserved(self):
        self.copy.attachments=[NS()]
        self.assertFalse(await self.eligible())

    async def test_batch_only_removes_verified_and_keeps_native(self):
        native=NS(id=201,author=NS(id=99),pinned=False,content="Native",embeds=[],attachments=[],delete=AsyncMock())
        async def history(**kwargs):
            yield self.copy
            yield native
        destination=NS(name="Audit Logs",history=history)
        values={}
        def legacy_status(key,value=None):
            if value is not None:
                values[key]=value
            return values.get(key)
        self.store.legacy_status.side_effect=legacy_status
        await m.cleanup_council_history_batch(self.store,self.source,destination,99,"key")
        self.copy.delete.assert_awaited_once()
        native.delete.assert_not_awaited()
        self.assertEqual(values["key:cleanup_cursor"],"201")
        self.assertEqual(values["key:cleanup_complete"],"1")
        await m.cleanup_council_history_batch(self.store,self.source,destination,99,"key")
        self.copy.delete.assert_awaited_once()
