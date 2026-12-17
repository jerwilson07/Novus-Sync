import io
import json
import unittest
import zipfile
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
from PIL import Image
from native_ticket_archive import archive_bytes,digest,read_verified_attachment,AttachmentUnavailable

class Attachment:
    id=42
    filename="../../example.png"
    size=3
    async def read(self):
        return b"abc"

class ArchiveTests(unittest.IsolatedAsyncioTestCase):
    def image_fixture(self, *, actual_size=(32,24), reported_size=1, url=None, data=None, refreshed_data=None):
        if data is None:
            out=io.BytesIO()
            Image.new("RGB",actual_size,(23,42,61)).save(out,format="PNG")
            data=out.getvalue()
        fields=dict(id=42,filename="proof.png",size=reported_size,content_type="image/png",width=32,height=24,
                    url=url or "https://cdn.discordapp.com/attachments/2/42/proof.png?ex=1&is=2&hm=3")
        original=SimpleNamespace(**fields,read=AsyncMock(return_value=data))
        refreshed=SimpleNamespace(**fields,read=AsyncMock(return_value=data if refreshed_data is None else refreshed_data))
        fresh=SimpleNamespace(id=3,attachments=[refreshed])
        channel=SimpleNamespace(id=2,fetch_message=AsyncMock(return_value=fresh))
        message=SimpleNamespace(id=3,channel=channel,attachments=[original])
        return message,original,refreshed,data

    async def test_complete_full_resolution_cdn_image_with_larger_size_is_retained(self):
        message,original,refreshed,data=self.image_fixture()
        record=SimpleNamespace(number=7,kind="application",owner_id=1,channel_id=2)
        snapshot=[{"id":3,"created_at":"2026-12-15","display_name":"Member","author_id":1,
                   "content":"Proof","embeds":[],"attachments":[{"id":42,"name":"proof.png","size":1}]}]
        with patch("native_ticket_archive.asyncio.sleep",new=AsyncMock()):
            archive=await archive_bytes(record,[message],snapshot,10000)
        original.read.assert_awaited_once()
        refreshed.read.assert_awaited_once()
        message.channel.fetch_message.assert_awaited_once_with(3)
        with zipfile.ZipFile(io.BytesIO(archive)) as z:
            self.assertEqual(z.read("attachments/3/42"),data)
            item=json.loads(z.read("transcript.json"))["messages"][0]["attachments"][0]
            self.assertEqual(item["discord_reported_size"],1)
            self.assertEqual(item["size"],len(data))
            self.assertEqual(item["sha256"],digest(data))
            self.assertIn(b"Original upload byte identity not independently established",z.read("transcript.txt"))

    async def test_incomplete_resized_transformed_shorter_and_unstable_images_are_rejected(self):
        _,_,_,valid=self.image_fixture()
        for kwargs in ({"data":valid[:-12]},{"actual_size":(16,12)},
                       {"url":"https://cdn.discordapp.com/attachments/2/42/proof.png?width=32&height=24"},
                       {"url":"https://media.discordapp.net/attachments/2/42/proof.png"},
                       {"reported_size":len(valid)+1},{"refreshed_data":b"not png"}):
            with self.subTest(kwargs=kwargs):
                message,original,_,_=self.image_fixture(**kwargs)
                with patch("native_ticket_archive.asyncio.sleep",new=AsyncMock()):
                    with self.assertRaises(AttachmentUnavailable):
                        await read_verified_attachment(message,original)

    async def test_cdn_encoding_and_mime_parameter_changes_are_verified(self):
        out=io.BytesIO()
        Image.new("RGB",(32,24),(12,30,80)).save(out,format="WEBP",lossless=True)
        message,original,refreshed,data=self.image_fixture(data=out.getvalue())
        original.content_type=refreshed.content_type="image/png; charset=binary"
        record=SimpleNamespace(number=9,kind="application",owner_id=1,channel_id=2)
        snapshot=[{"id":3,"created_at":"2026-12-15","display_name":"Member","author_id":1,
                   "content":"Proof","embeds":[],"attachments":[{"id":42,"name":"proof.png","size":1,"content_type":"image/png"}]}]
        with patch("native_ticket_archive.asyncio.sleep",new=AsyncMock()):
            archive=await archive_bytes(record,[message],snapshot,10000)
        with zipfile.ZipFile(io.BytesIO(archive)) as z:
            item=json.loads(z.read("transcript.json"))["messages"][0]["attachments"][0]
            self.assertEqual(item["content_type"],"image/webp")
            self.assertEqual(item["discord_reported_content_type"],"image/png")
            self.assertEqual(item["archive_dimensions"],[32,24])
            self.assertEqual(z.read(item["archive_path"]),data)

    async def test_valid_png_with_trailing_data_preserved(self):
        _,_,_,png=self.image_fixture()
        msg,original,_,data=self.image_fixture(data=png+b"trailing original bytes")
        with patch("native_ticket_archive.asyncio.sleep",new=AsyncMock()):
            self.assertEqual(await read_verified_attachment(msg,original),data)

    async def test_size_mismatch_needs_successful_refresh_and_actual_bytes_fit_limit(self):
        message,original,_,data=self.image_fixture()
        message.channel.fetch_message.side_effect=OSError("offline")
        with patch("native_ticket_archive.asyncio.sleep",new=AsyncMock()):
            with self.assertRaises(AttachmentUnavailable):
                await read_verified_attachment(message,original)
        message,_,_,data=self.image_fixture()
        record=SimpleNamespace(number=7,kind="application",owner_id=1,channel_id=2)
        with patch("native_ticket_archive.asyncio.sleep",new=AsyncMock()):
            with self.assertRaisesRegex(ValueError,"Downloaded attachments exceed archive limit"):
                await archive_bytes(record,[message],[{"attachments":[{"id":42,"size":1}]}],len(data)-1)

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

