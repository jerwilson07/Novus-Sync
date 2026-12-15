import io
import json
import unittest
import zipfile
from types import SimpleNamespace
from native_ticket_archive import archive_bytes,digest

class Attachment:
    id=42
    filename="../../example.png"
    size=3
    async def read(self):
        return b"abc"

class ArchiveTests(unittest.IsolatedAsyncioTestCase):
    async def test_original_attachment_bytes_and_readable_transcript(self):
        record=SimpleNamespace(number=7,kind="support",owner_id=1,channel_id=2)
        message=SimpleNamespace(id=3,attachments=[Attachment()])
        snapshot=[{"created_at":"2026-12-10","display_name":"Member","author_id":1,
                   "content":"Example message","embeds":[{"title":"Example embed"}],
                   "attachments":[{"id":42,"name":"../../example.png","size":3}]}]
        data=await archive_bytes(record,[message],snapshot,10000)
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            self.assertEqual(z.read("attachments/3/42"),b"abc")
            self.assertIn(b"Example message",z.read("transcript.txt"))
            item=json.loads(z.read("transcript.json"))["messages"][0]["attachments"][0]
            self.assertEqual(item["sha256"],digest(b"abc"))
            self.assertNotIn("../../example.png",z.namelist())

    async def test_failed_or_oversized_attachment_refuses_archive(self):
        record=SimpleNamespace(number=7,kind="support",owner_id=1,channel_id=2)
        attachment=Attachment()
        attachment.size=4
        message=SimpleNamespace(id=3,attachments=[attachment])
        snapshot=[{"attachments":[{"id":42}]}]
        with self.assertRaises(ValueError):
            await archive_bytes(record,[message],snapshot,10000)
        with self.assertRaises(ValueError):
            await archive_bytes(record,[message],snapshot,2)


    async def test_retry_refreshes_original_and_preserves_exact_bytes(self):
        from unittest.mock import AsyncMock,patch
        from native_ticket_archive import read_verified_attachment
        original=SimpleNamespace(id=42,filename="original.png",size=3,read=AsyncMock(return_value=b"a"))
        refreshed=SimpleNamespace(id=42,filename="original.png",size=3,read=AsyncMock(return_value=b"abc"))
        message=SimpleNamespace(id=3,channel=SimpleNamespace(fetch_message=AsyncMock(return_value=SimpleNamespace(id=3,attachments=[refreshed]))))
        with patch("native_ticket_archive.asyncio.sleep",new=AsyncMock()):
            self.assertEqual(await read_verified_attachment(message,original),b"abc")
        message.channel.fetch_message.assert_awaited_once_with(3)
        refreshed.read.assert_awaited_once()

    async def test_changed_attachment_never_substituted(self):
        from unittest.mock import AsyncMock,patch
        from native_ticket_archive import read_verified_attachment,AttachmentUnavailable
        original=SimpleNamespace(id=42,filename="original.png",size=3,read=AsyncMock(return_value=b"a"))
        replacement=SimpleNamespace(id=43,filename="original.png",size=3,read=AsyncMock(return_value=b"abc"))
        message=SimpleNamespace(id=3,channel=SimpleNamespace(fetch_message=AsyncMock(return_value=SimpleNamespace(id=3,attachments=[replacement]))))
        with patch("native_ticket_archive.asyncio.sleep",new=AsyncMock()):
            with self.assertRaises(AttachmentUnavailable):
                await read_verified_attachment(message,original)
        replacement.read.assert_not_awaited()
