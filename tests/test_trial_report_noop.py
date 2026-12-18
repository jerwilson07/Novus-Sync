"""Regression tests for unchanged report suppression, without starting Discord."""
import ast
import pathlib
import unittest


path = pathlib.Path(__file__).resolve().parents[1] / "cogs" / "trial_progress_cog.py"
tree = ast.parse(path.read_text())
node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "report_payload_unchanged")
scope = {}
exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), "exec"), scope)
unchanged = scope["report_payload_unchanged"]


class Item:
    def __init__(self, value):
        self.value = value
    def to_dict(self):
        return self.value


class Message:
    content = "report"
    attachments = []
    embeds = [Item({"description": "current", "color": 1})]
    components = [Item({"type": 1, "id": 123, "components": [{"type": 2, "custom_id": "pages", "id": 456}]})]


class View:
    def to_components(self):
        return [{"type": 1, "components": [{"type": 2, "custom_id": "pages"}]}]


class TrialReportNoopTest(unittest.TestCase):
    def test_equal_payload_ignores_only_component_ids(self):
        m = Message()
        self.assertTrue(unchanged(m, m.content, m.embeds, View()))

    def test_changed_content_embed_controls_or_attachment_requires_edit(self):
        m = Message()
        self.assertFalse(unchanged(m, "new", m.embeds, View()))
        self.assertFalse(unchanged(m, m.content, [Item({"description": "different", "color": 1})], View()))
        self.assertFalse(unchanged(m, m.content, m.embeds, None))
        m.attachments = [object()]
        self.assertFalse(unchanged(m, m.content, m.embeds, View()))

    def test_no_controls(self):
        m = Message()
        m.components = []
        self.assertTrue(unchanged(m, m.content, m.embeds, None))


if __name__ == "__main__":
    unittest.main()
