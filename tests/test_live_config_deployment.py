import json
import tempfile
import unittest
from pathlib import Path
from novus_live_config import LiveConfig, ConfigConflict, ConfigError

class DeploymentManifestTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root=Path(self.temp.name)
        self.store=LiveConfig(root/"db.sqlite")
        self.path=root/"manifest.json"

    def apply(self,data):
        self.path.write_text(json.dumps(data))
        return self.store.apply_deployment_manifest(self.path)

    def request(self,request_id="request-01",expected=0,color="#123456"):
        return {"enabled":True,"request_id":request_id,"expected_revision":expected,
                "changes":{"branding.general_color":color}}

    def test_disabled_and_idempotent_deployment(self):
        self.assertEqual(self.apply({"enabled":False})[1],"disabled")
        self.assertEqual(self.apply(self.request())[0].revision,1)
        self.assertEqual(self.apply(self.request())[1],"already applied")
        self.assertEqual(self.store.history()[0][1],"deployment")
        self.assertEqual(self.store.snapshot().values["branding.general_color"],"#123456")

    def test_stale_and_conflicting_requests(self):
        self.apply(self.request())
        with self.assertRaises(ConfigConflict):
            self.apply(self.request(color="#654321"))
        with self.assertRaises(ConfigConflict):
            self.apply(self.request("request-02"))
        self.assertEqual(self.store.snapshot().revision,1)

    def test_rejects_unsupported_keys_without_revision_change(self):
        data=self.request()
        data["changes"]["welcome.heading"]="hello"
        with self.assertRaises(ConfigError):
            self.apply(data)
        self.assertEqual(self.store.snapshot().revision,0)


    def test_admin_champagne_preserves_general_and_diary(self):
        before=dict(self.store.snapshot().values)
        data=self.request()
        data["changes"]={"branding.admin_color":"#D2AA7A"}
        snapshot,status=self.apply(data)
        self.assertEqual(status,"applied")
        self.assertEqual(snapshot.values["branding.admin_color"],"#D2AA7A")
        for key in ("branding.general_color","branding.diary_color"):
            self.assertEqual(snapshot.values[key],before[key])
        self.assertEqual(self.apply(data)[1],"already applied")
