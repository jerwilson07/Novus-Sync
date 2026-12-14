import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from aiohttp import web
from discord import app_commands
from dink_pilot_sync import attach_pilot, read_links
from novus_roles import GUILD_ID

class PilotSyncWiringTests(unittest.TestCase):
    def test_disabled_does_not_attach(self):
        app=web.Application()
        self.assertIsNone(attach_pilot(None,app,{}))
        self.assertEqual(list(app.router.routes()),[])

    def test_explicit_configuration_attaches_only_one_route_and_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"wom_multi.db"
            with sqlite3.connect(path) as db:
                db.execute("CREATE TABLE guild_configs(guild_id INTEGER,group_id INTEGER)")
                db.execute("INSERT INTO guild_configs VALUES (?,25802)",(GUILD_ID,))
                for table in ("links","alt_links"):
                    db.execute("CREATE TABLE "+table+"(guild_id INTEGER,discord_id INTEGER,rsn TEXT,wom_id INTEGER)")
                db.execute("INSERT INTO links VALUES (?,?,?,?)",(GUILD_ID,42,"Vecs",7))
            self.assertEqual(read_links(path,GUILD_ID), ([(42,"Vecs",7)],[]))
            tree=SimpleNamespace(get_command=lambda *a,**k:None,add_command=lambda *a,**k:None)
            bot=SimpleNamespace(tree=tree)
            app=web.Application()
            env={"DINK_PILOT_ENABLED":"true","DINK_PILOT_USER_ID":"123456789012345678",
                 "DINK_PILOT_RSN":"Vecs","NOVUS_DATA_DIR":tmp,
                 "DINK_REGISTRY_KEY":"01"*32,"DINK_ENROLLMENT_KEY":"02"*32,
                 "DINK_RECEIVER_ORIGIN":"https://receiver.example.com"}
            guild=attach_pilot(bot,app,env)
            self.assertEqual(guild.id,GUILD_ID)
            self.assertEqual([r.resource.canonical for r in app.router.routes()],["/internal/dink/membership/v1"])
            with self.assertRaises(ValueError):
                attach_pilot(bot,web.Application(),dict(env,DINK_ENROLLMENT_KEY="01"*32))
