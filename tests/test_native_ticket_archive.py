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
