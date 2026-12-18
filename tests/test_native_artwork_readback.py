"""Regression tests for distinguishing a verified mismatch from an unavailable CDN read."""
import ast
import asyncio
import logging
import pathlib
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

path = pathlib.Path(__file__).resolve().parents[1] / "cogs" / "native_ticket_cog.py"
tree = ast.parse(path.read_text())
nodes = [n for n in tree.body if isinstance(n, (ast.ClassDef, ast.AsyncFunctionDef)) and
         n.name in ("ConfirmedArtworkMismatch", "verify_public_artwork")]
scope = dict(asyncio=asyncio, urlsplit=urlsplit, logger=logging.getLogger("test"),
             discord=NS(HTTPException=RuntimeError), aiohttp=NS(ClientError=OSError),
             PANEL_ARTWORK={"pvm-diary": ("diary.png",)},
             same_artwork=lambda original, received: original == received,
             digest=lambda data: data,
             embedded_artwork_cdn_url=lambda msg, cid, filename: msg.embeds[0].image.url,
             fetch_embedded_artwork=AsyncMock())
exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), scope)
verify = scope["verify_public_artwork"]
Mismatch = scope["ConfirmedArtworkMismatch"]


class ArtworkReadbackTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.message = NS(attachments=[], embeds=[NS(image=NS(url="https://cdn.discordapp.com/attachments/1/2/diary.png"))])
        self.channel = NS(id=1, fetch_message=AsyncMock(return_value=self.message))
        self.download = scope["fetch_embedded_artwork"]
        self.download.reset_mock(side_effect=True, return_value=True)

    async def verify(self):
        return await verify(self.channel, 2, "pvm-diary", b"original", lambda msg: True, delays=(0,))

    async def test_same_artwork_does_not_require_edit(self):
        self.download.return_value = b"original"
        self.assertIs(await self.verify(), self.message)

    async def test_complete_different_artwork_is_confirmed(self):
        self.download.return_value = b"different"
        with self.assertRaises(Mismatch):
            await self.verify()

    async def test_temporary_read_failure_is_not_confirmed_drift(self):
        self.download.side_effect = asyncio.TimeoutError()
        with self.assertRaises(ValueError) as caught:
            await self.verify()
        self.assertNotIsInstance(caught.exception, Mismatch)

    async def test_empty_download_is_not_confirmed_drift(self):
        self.download.return_value = b""
        with self.assertRaises(ValueError) as caught:
            await self.verify()
        self.assertNotIsInstance(caught.exception, Mismatch)

    async def test_missing_artwork_is_confirmed(self):
        self.message.embeds[0].image.url = None
        with self.assertRaises(Mismatch):
            await self.verify()


if __name__ == "__main__":
    unittest.main()
