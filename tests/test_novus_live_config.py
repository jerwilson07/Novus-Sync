import tempfile
import unittest
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from novus_live_config import LiveConfig, ConfigError, ConfigConflict, DEFAULTS

ACTOR="1532830356875513906"


class LiveConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db=str(Path(self.temp.name)/"test.db")
        self.config=LiveConfig(self.db)

    def write(self, changes, revision=0):
        return self.config.update(changes,expected_revision=revision,actor_id=ACTOR,reason="test update")

    def test_persistence_and_immutability(self):
        self.assertEqual(self.config.snapshot().revision,0)
        first=self.write({"branding.general_color":"#abcdef"})
        self.assertEqual(first.revision,1)
        self.assertEqual(LiveConfig(self.db).snapshot().values["branding.general_color"],"#ABCDEF")
        with self.assertRaises(TypeError):
            first.values["branding.general_color"]="bad"

    def test_invalid_batch_never_partially_writes(self):
        with self.assertRaises(ConfigError):
            self.write({"branding.general_color":"#ffffff","arbitrary.script":"run"})
        self.assertEqual(self.config.snapshot().revision,0)
        self.assertEqual(dict(self.config.snapshot().values),dict(DEFAULTS))

    def test_reject_unsafe_values_and_actor(self):
        for changes in ({"welcome.heading":"@everyone"}, {"branding.general_color":"red"},
                        {"welcome.heading":"https://example.com"}, {"welcome.heading":123}):
            with self.assertRaises(ConfigError):
                self.write(changes)
        with self.assertRaises(ConfigError):
            self.config.update({"branding.general_color":"#AABBCC"},expected_revision=0,actor_id="bad",reason="test")
        self.assertEqual(self.config.snapshot().revision,0)

    def test_rollback_preserves_history(self):
        self.write({"branding.general_color":"#AABBCC"})
        restored=self.config.rollback(0,expected_revision=1,actor_id=ACTOR,reason="restore defaults")
        self.assertEqual(restored.revision,2)
        self.assertEqual(dict(restored.values),dict(DEFAULTS))
        self.assertEqual(self.config.snapshot(1).values["branding.general_color"],"#AABBCC")
        self.assertEqual([row[0] for row in self.config.history()],[2,1,0])

    def test_noop_preserves_revision(self):
        result=self.write({"branding.general_color":DEFAULTS["branding.general_color"]})
        self.assertEqual(result.revision,0)
        self.assertEqual(len(self.config.history()),1)

    def test_concurrent_updates_detect_stale_revision(self):
        def change(value):
            try:
                return self.write({"branding.general_color":value}).revision
            except ConfigConflict:
                return "conflict"
        with ThreadPoolExecutor(max_workers=2) as workers:
            results=list(workers.map(change,["#123456","#654321"]))
        self.assertCountEqual(results,[1,"conflict"])
        self.assertEqual(self.config.snapshot().revision,1)

    def test_invalid_rollback_preserves_state(self):
        self.write({"branding.general_color":"#AABBCC"})
        with self.assertRaises(ConfigError):
            self.config.rollback(99,expected_revision=1,actor_id=ACTOR,reason="missing revision")
        self.assertEqual(self.config.snapshot().revision,1)


if __name__=="__main__":
    unittest.main()
