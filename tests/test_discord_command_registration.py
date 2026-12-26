"""Validate the production slash-command allowlist without Discord API calls."""
import ast
from pathlib import Path
import unittest

import discord
from discord import app_commands


def production_allowlist():
    source=Path(__file__).resolve().parents[1]/"main.py"
    assignments=[
        node.value for node in ast.walk(ast.parse(source.read_text(encoding="utf-8")))
        if isinstance(node,ast.Assign) and any(
            isinstance(target,ast.Name) and target.id=="allowed_commands"
            for target in node.targets
        )
    ]
    if len(assignments)!=1:
        raise AssertionError("Expected one production command allowlist")
    return ast.literal_eval(assignments[0])


class SlashCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_operational_commands_remain_registered(self):
        allowed=production_allowlist()
        expected={
            "audit","autolink","linkuser",
            "vouch","vouches","trialpathway","rpp",
            "serverexport","ticket","rsn","warn","strike",
        }
        self.assertEqual(allowed,expected)
        client=discord.Client(intents=discord.Intents.none())
        try:
            tree=app_commands.CommandTree(client)
            async def handler(interaction: discord.Interaction):
                pass

            for name in sorted(allowed|{"syncall","approve","trials","promotions","verificationreminder","tenure","tenurehistory","tenurecredit","syncuser","native_ticket_pilot","winnerbackendtest","exportchat","liveconfig","native_ticket_publish"}):
                tree.add_command(app_commands.Command(
                    name=name,description=f"{name} test",callback=handler
                ))
            for command in tree.get_commands():
                if command.name not in allowed:
                    tree.remove_command(command.name)
            self.assertEqual({command.name for command in tree.get_commands()},allowed)
        finally:
            await client.close()


if __name__=="__main__":
    unittest.main()


class RetiredStartupFeaturesTests(unittest.TestCase):
    def test_retired_dashboard_and_completed_channel_rename_not_shipped(self):
        root=Path(__file__).resolve().parents[1]
        for name in ("cogs/api_cog.py","cogs/approved_channel_migration.py","nginx/nginx.conf"):
            self.assertFalse((root/name).exists(),name)
        self.assertNotIn("  nginx:",(root/"docker-compose.yml").read_text())
        self.assertNotIn('"cogs.api_cog"',(root/"main.py").read_text())


class StaticChannelRoutingTests(unittest.TestCase):
    def test_retired_chat_export_and_channel_rename_job(self):
        root=Path(__file__).resolve().parents[1]
        self.assertFalse((root/"cogs/chat_export.py").exists())
        self.assertNotIn("migrate_channel_names_v1",(root/"cogs/tasks_cog.py").read_text())

    def test_no_static_channel_name_lookup(self):
        root=Path(__file__).resolve().parents[1]
        failures=[]
        for path in [*root.glob("*.py"),*(root/"cogs").glob("*.py")]:
            tree=ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node,ast.Call) and isinstance(node.func,ast.Attribute) and node.func.attr in ("get","find"):
                    if node.args and any(isinstance(a,ast.Attribute) and a.attr in ("channels","text_channels","categories","forums") for a in ast.walk(node.args[0])):
                        if any(k.arg=="name" for k in node.keywords):
                            failures.append((path.name,node.lineno))
                if isinstance(node,ast.Compare) and any(isinstance(a,ast.Attribute) and a.attr=="name" and isinstance(a.value,ast.Name) and a.value.id in ("channel","hub","dest","destination","log_channel") for a in ast.walk(node)):
                    if any(isinstance(a,ast.Constant) and isinstance(a.value,str) for a in ast.walk(node)):
                        failures.append((path.name,node.lineno))
        self.assertEqual(failures,[])
