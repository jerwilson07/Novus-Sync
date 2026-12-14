import unittest
from cogs.legacy_bingo_cleanup_cog import TARGETS, BINGO_CATEGORY, STAFF_CATEGORY, validate_inventory, overwrite_identity

def row(ident, name, kind, parent=None):
    return {"id":str(ident), "name":name, "type":kind, "parent_id":str(parent) if parent else None}

class BingoRetirementTests(unittest.TestCase):
    def test_exact_scope_and_missing_channels(self):
        raw = [row(ident,name,kind,parent) for ident,(name,kind,parent) in TARGETS.items()]
        raw.append(row(STAFF_CATEGORY, "STAFF", 4))
        self.assertEqual(set(validate_inventory(raw)), set(TARGETS)|{STAFF_CATEGORY})
        self.assertEqual(validate_inventory([]), {})
    def test_unknown_child_aborts(self):
        with self.assertRaises(ValueError):
            validate_inventory([row(999, "other", 0, BINGO_CATEGORY)])
    def test_renamed_or_moved_target_aborts(self):
        ident = 1567971718260326621
        with self.assertRaises(ValueError):
            validate_inventory([row(ident,"staff-general",0,STAFF_CATEGORY)])
        with self.assertRaises(ValueError):
            validate_inventory([row(ident,"bingo-planning",0,999)])
    def test_staff_category_is_not_a_target(self):
        self.assertNotIn(STAFF_CATEGORY,TARGETS)

    def test_overwrite_comparison_ignores_order_not_masks(self):
        first = {"id":"123", "type":0, "allow":"1024", "deny":"0"}
        second = {"id":"456", "type":1, "allow":"0", "deny":"2048"}
        a = {"permission_overwrites":[first, second]}
        b = {"permission_overwrites":[second, first]}
        self.assertEqual(overwrite_identity(a), overwrite_identity(b))
        b["permission_overwrites"][0] = dict(second, deny="0")
        self.assertNotEqual(overwrite_identity(a), overwrite_identity(b))
