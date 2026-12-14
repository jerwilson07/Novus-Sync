import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from rwt_detection import classify
from cogs.rwt_monitoring_cog import Store

class DetectionTests(unittest.TestCase):
    def test_serious(self):
        for text in ("Anyone selling GP?", "Looking to buy 500m",
                     "by any chance someone that has to much gp and willing to sell some ? 😁",
                     "I'll pay you $50 for 100m"):
            with self.subTest(text=text):
                self.assertEqual(classify(text).action,"quarantine")

    def test_ignore(self):
        for text in ("Clearly I bought my Infernal Cape lol","Buying a TBow for 1.5b",
                     "Anyone lending GP for Bingo?", "Discussing Jagex's RWT bans",
                     "Anyone selling gp jk", "Don't buy GP", "I sold my scythe for 1b"):
            with self.subTest(text=text):
                self.assertIsNone(classify(text))

    def test_ambiguous_and_bounded(self):
        self.assertEqual(classify("How much per mil?",{"rate_question":100}).action,"review")
        self.assertEqual(classify("Anyone selling GP?",{"direct_request":-100}).action,"review")
        self.assertEqual(classify("selling gp",{"currency_trade":100}).action,"review")

    def test_persistent_single_feedback(self):
        with tempfile.TemporaryDirectory() as folder:
            path=str(Path(folder)/"test.sqlite")
            store=Store(path)
            message=SimpleNamespace(id=1,channel=SimpleNamespace(id=2),author=SimpleNamespace(id=3),
                                    content="Anyone selling GP?")
            self.assertTrue(store.insert(message,classify(message.content)))
            self.assertFalse(store.insert(message,classify(message.content)))
            self.assertTrue(store.resolve(1,"dismiss",4))
            self.assertFalse(store.resolve(1,"confirm",5))
            self.assertEqual(Store(path).adjustments(),{"direct_request":-4})
            self.assertEqual(Store(path).get(1)["reviewer_id"],4)
