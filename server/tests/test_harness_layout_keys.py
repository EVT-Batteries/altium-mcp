"""edit_harness_layout refuses keys it does not know in the entries of its lists. The table
of accepted keys is held against the code (what it really looks up in an entry) and
against the tool's docstring. Nothing reaches Altium.

Run from server/:  python -m unittest tests.test_harness_layout_keys -v
"""

import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import harness_tools  # noqa: E402
from harness_fixture import write_wirdoc  # noqa: E402
from harness_layout import build_layout_spec  # noqa: E402
from harness_layout_keys import ENTRY_KEYS, unknown_keys  # noqa: E402
from test_harness_layout_points import read, records  # noqa: E402

# An entry per way through the code, each with values it takes to the end
NOTE = {"x1": 0, "y1": 0, "x2": 100, "y2": 100, "text": "n"}
OBJECT = {"comment": "c", "parameters": {"A": "1"}, "blank_parameters": ["B"],
          "delete_parameters": ["C"], "component_kind": "standard"}
ENTRIES = {
    "connectors": [{"designator": "J1", "x": 100, "y": 100, "view": "physical",
                    "view_rotation": 30, "connection_point": {"x": 100, "y": 100}}],
    "connection_points": [{"designator": "CP9", "x": 100, "y": 100}, {"designator": "CP1"}],
    "bundles": [{"designator": "B1", "from": "CP1", "to": "CP2", "length_mm": 5},
                {"designator": "B2", "points": [0, 0, 1000, 0]}],
    "coverings": [{"designator": "C1", "bundles": ["B1"], **OBJECT}, {"designator": "C2"}],
    "layout_labels": [{"designator": "L1", "text": "t", "x": 1, "y": 1, **OBJECT},
                      {"designator": "L2"}],
    "wires": [{"designator": "W1", "length_mm": 5}],
    "notes": [NOTE],
    "note_updates": [{"unique_id": "N1", **NOTE}],
    "move_objects": [{"unique_id": "N1", "offset": [1, 1]}, {"unique_id": "N1", "dx": 1, "dy": 1}],
    "copy_region": [{"region": [0, 0, 1, 1], "offset": [1, 1]}],
    "merge_bundles": [{"connection_point": "CP1"}, {"bundles": ["B1", "B1"]}],
}
# Quoted words of the docstring that are values, or keys inside a key's value
VALUES = {
    "connectors": {"physical", "symbol"},
    "connection_points": {"circle", "square", "insulator", "all"},
    "bundles": {"zoom", "x", "y"},
    "coverings": {"braiding", "standard_no_bom", "standard"},
    "layout_labels": set(),
    "wires": set(),
    "move_objects": {"lines"},
    "copy_region": {"note", "picture"},
}
GRAPHICS = ("notes", "note_updates", "move_objects", "copy_region")


class Recorder(dict):
    """An entry that notes every key looked up in it."""

    def __init__(self, *args):
        super().__init__(*args)
        self.seen = set()

    def get(self, key, default=None):
        self.seen.add(key)
        return super().get(key, default)

    def __getitem__(self, key):
        self.seen.add(key)
        return super().__getitem__(key)

    def __contains__(self, key):
        self.seen.add(key)
        return super().__contains__(key)

    def keys(self):
        recorder = self

        class Keys:
            def __rand__(self, other):
                recorder.seen |= set(other)
                return other & set(recorder)

        return Keys()


def docstring_parts():
    """{argument: its text} of the docstring's Args section and of the graphics list."""
    doc = harness_tools.edit_harness_layout.__doc__
    parts = {}
    for name in VALUES.keys() - set(GRAPHICS):
        found = re.search(rf"^        {name} \(list\):.*?(?=^        \w+ \(|^    \w)", doc,
                          re.M | re.S)
        parts[name] = found.group(0)
    for name in GRAPHICS:
        parts[name] = re.search(rf"^      {name}: .*?(?=^      \w+[: ]|^    \w)", doc,
                                re.M | re.S).group(0)
    parts["merge_bundles"] = re.search(r"^    merge_bundles: .*?\n\n", doc, re.M | re.S).group(0)
    return parts


class TestTable(unittest.TestCase):
    def test_every_list_of_the_tool_is_in_the_table(self):
        self.assertEqual(set(ENTRY_KEYS), set(ENTRIES))

    def test_the_table_is_what_the_code_reads(self):
        for name, entries in ENTRIES.items():
            with self.subTest(name):
                recorded = [Recorder(e) for e in entries]
                layout = read()
                layout["coverings"].append({"designator": "C2", "unique_id": "UC2"})
                layout["layout_labels"].append({"designator": "L2", "unique_id": "UL2"})
                build_layout_spec(layout, **{name: recorded})
                self.assertEqual(set().union(*(r.seen for r in recorded)), set(ENTRY_KEYS[name]))

    def test_every_key_the_docstring_names_is_accepted(self):
        for name, text in docstring_parts().items():
            with self.subTest(name):
                words = set(re.findall(r'"([a-z][a-z0-9_]*)"', text)) - VALUES.get(name, set())
                self.assertTrue(words or name == "notes")
                self.assertEqual(words - set(ENTRY_KEYS[name]), set())
        # keys the docstring names without quotes, or for several lists at once
        for name in ("notes", "note_updates"):
            self.assertLessEqual(
                {"text", "area_color", "text_color", "font", "show_border", "solid", "alignment",
                 "word_wrap", "x1", "y1", "x2", "y2"}, set(ENTRY_KEYS[name]))
        self.assertIn("style_from", ENTRY_KEYS["notes"])
        for name in ("connectors", "connection_points", "bundles", "coverings", "layout_labels"):
            self.assertLessEqual({"texts", "designator", "unique_id"}, set(ENTRY_KEYS[name]))


class TestRefusal(unittest.TestCase):
    def test_accepted_entries_pass(self):
        self.assertEqual(unknown_keys(ENTRIES), [])
        self.assertEqual(unknown_keys({"bundles": None, "wires": []}), [])

    def test_names_the_key_the_entry_and_the_accepted_keys(self):
        for name in ENTRY_KEYS:
            with self.subTest(name):
                (error,) = unknown_keys({name: [{"unique_id": "U7", "colour": 1}]}
                                        if "unique_id" in ENTRY_KEYS[name]
                                        else {name: [{"colour": 1}]})
                self.assertIn(name, error)
                self.assertIn("'colour'", error)
                self.assertIn("U7" if "unique_id" in ENTRY_KEYS[name] else "entry 1", error)
                for key in ENTRY_KEYS[name]:
                    self.assertIn(key, error)

    def test_delete_points_to_the_delete_list(self):
        for name in ("connection_points", "bundles", "coverings", "layout_labels", "note_updates"):
            (error,) = unknown_keys({name: [{"unique_id": "U1", "delete": True}]})
            self.assertIn('delete=["U1"]', error)
        for name in ("connectors", "wires"):
            (error,) = unknown_keys({name: [{"designator": "J1", "delete": True}]})
            self.assertIn("never deleted", error)

    def test_an_entry_that_is_no_object(self):
        (error,) = unknown_keys({"bundles": ["B1"]})
        self.assertIn("bundles entry 1", error)


class TestTool(unittest.IsolatedAsyncioTestCase):
    async def test_refused_before_anything_is_sent(self):
        bridge = AsyncMock()
        with tempfile.TemporaryDirectory() as tmp:
            doc = write_wirdoc(Path(tmp) / "T.LdrDoc", records())
            spec_file = Path(tmp) / "spec.txt"
            with (
                patch("main.altium_bridge._execute_command_locked", bridge),
                patch("harness_tools.HARNESS_LAYOUT_SPEC_FILE", spec_file),
            ):
                for flat in (None, {"root": "J1"}):
                    out = json.loads(await harness_tools.edit_harness_layout(
                        None, document_path=str(doc), flat_layout=flat,
                        connection_points=[{"designator": "CP1", "delete": True}],
                        bundles=[{"designator": "B1", "length": 5}]))
                    self.assertFalse(out["success"])
                    self.assertEqual(len(out["errors"]), 2, out)
            self.assertFalse(spec_file.exists())
        bridge.assert_not_called()


if __name__ == "__main__":
    unittest.main()
