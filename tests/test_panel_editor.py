import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
import panel_editor

class Embed:
    def __init__(self,title,description="generated"):
        self.title=title
        self.description=description
        self.thumbnail=SimpleNamespace(url=None)
        self.colour=1
    def copy(self):return Embed(self.title,self.description)
    def to_dict(self):return dict(title=self.title,description=self.description,color=1)

class EditorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"editor.sqlite3"
        self.store=panel_editor.PanelStore(self.path)
        self.channel=SimpleNamespace(id=panel_editor.PANEL_CHANNEL_ID)
        self.default=[Embed("panel "+str(i)) for i in range(15)]
        self.bot=SimpleNamespace(user=SimpleNamespace(id=12),fetch_channel=AsyncMock(return_value=self.channel))
        self.message=SimpleNamespace(id=100,author=SimpleNamespace(id=12),channel=self.channel,
            webhook_id=None,content="",attachments=[],components=[],embeds=[self.default[0].copy()])
        async def edit(*,embed,allowed_mentions):
            self.message.embeds=[embed]
            return self.message
        self.message.edit=AsyncMock(side_effect=edit)
        self.channel.fetch_message=AsyncMock(return_value=self.message)
        self.editor=panel_editor.PanelEditor(self.bot,self.channel,self.default,self.store,"stamp")
        self.row=self.editor.snapshot_row(0,self.message)

    def test_recovery_and_restart(self):
        self.store.stage("a"*32,0,self.row["source"],100,"generated","manual","publish")
        self.message.embeds[0].description="manual"
        self.editor.recover(0,self.message)
        reopened=panel_editor.PanelStore(self.path)
        editor=panel_editor.PanelEditor(self.bot,self.channel,self.default,reopened,"stamp")
        self.assertEqual(editor.desired(0).description,"manual")
        newer=panel_editor.PanelEditor(self.bot,self.channel,self.default,reopened,"new-stamp")
        self.assertEqual(newer.desired(0).description,"generated")
        reopened.stage("b"*32,0,self.row["source"],100,"manual","generated","reset")
        self.message.embeds[0].description="generated"
        editor.recover(0,self.message)
        self.assertIsNone(reopened.override(0))

    def test_interrupted_edit_preserves_unexpected_content(self):
        self.store.stage("a"*32,0,self.row["source"],100,"generated","manual","publish")
        self.message.embeds[0].description="other"
        with self.assertRaises(ValueError):self.editor.recover(0,self.message)
        self.assertEqual(self.store.pending(0)["id"],"a"*32)
        self.assertIsNone(self.store.override(0))

    def test_validation(self):
        self.assertFalse(panel_editor.valid_body("\ud800"))
        self.assertFalse(panel_editor.valid_body("😀"*2049))
        self.assertIsNone(panel_editor.config({}))
        with self.assertRaises(ValueError):panel_editor.config({"NOVUS_PANEL_BRIDGE_URL":"https://example.com/panel-bridge","NOVUS_PANEL_BRIDGE_KEY":"b"*64})
        self.message.author.id=13
        with self.assertRaises(ValueError):self.editor.snapshot_row(0,self.message)

    async def test_publish_reset_and_conflict(self):
        try:
            import discord
            import ranking_guide_publication
        except ImportError:
            self.skipTest("Discord dependency is installed in CI")
        with patch.object(panel_editor,"policy_stamp",return_value="stamp"),patch.object(ranking_guide_publication,"channel_owned",return_value=True):
            command=dict(id="a"*32,panel=0,revision=self.row["revision"],source=self.row["source"],
                         body="manual",action="publish",expires_at=int(time.time())+100)
            self.assertEqual((await self.editor.handle(dict(command,revision="stale")))["status"],"conflict")
            self.assertEqual((await self.editor.handle(dict(command,expires_at=1)))["status"],"rejected")
            self.message.edit.assert_not_awaited()
            self.assertEqual((await self.editor.handle(command))["status"],"applied")
            self.assertEqual(self.message.embeds[0].description,"manual")
            self.assertEqual(self.store.override(0)["body"],"manual")
            self.assertEqual((await self.editor.handle(command))["status"],"applied")
            self.assertEqual(self.message.edit.await_count,1)
            reset=dict(command,id="b"*32,revision=self.editor.rows[0]["revision"],body="",action="reset")
            self.assertEqual((await self.editor.handle(reset))["status"],"applied")
            self.assertEqual(self.message.embeds[0].description,"generated")
            self.assertIsNone(self.store.override(0))
