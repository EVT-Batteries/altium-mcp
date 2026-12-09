"""Unit tests for open_project: a project already open is left alone, a child
subproject of a multi-board project is opened through that project, a lone
project directly. Synthetic project files; the bridge command
multiboard_document is mocked, nothing reaches Altium.

Run from server/:  python -m unittest tests.test_open_project -v
"""

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import main  # noqa: F401 - registers the tool modules
import multiboard_tools


def _project_file(path: Path, documents: list[str]) -> Path:
    lines = ["[Design]", "Version=1.0", ""]
    for n, doc in enumerate(documents, start=1):
        lines += [f"[Document{n}]", f"DocumentPath={doc}", ""]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\r\n".join(lines), encoding="utf-8")
    return path


class FakeAltium:
    """multiboard_document as Altium answers it: open projects by path; opening a
    .PrjMbd also opens the subprojects it lists."""

    def __init__(self, open_paths=()):
        self.open = {Path(p).resolve() for p in open_paths}
        self.calls = []

    async def __call__(self, action, path):
        path = Path(path).resolve()
        self.calls.append((action, path.name))
        if action == "open" and path not in self.open:
            self.open.add(path)
            if path.suffix.lower() == ".prjmbd":
                for line in path.read_text(encoding="utf-8").splitlines():
                    if line.startswith("DocumentPath="):
                        self.open.add((path.parent / line.split("=", 1)[1]).resolve())
        return {"success": True, "action": action, "open": path in self.open}


class TestOpenProject(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.har = _project_file(self.tmp / "H1" / "H1.PrjHar", ["H1.WirDoc"])
        self.lone = _project_file(self.tmp / "Other" / "X.PrjHar", ["X.WirDoc"])
        self.mbd = _project_file(self.tmp / "Sys.PrjMbd", ["Sys.MbsDoc", "H1/H1.PrjHar"])

    def run_tool(self, fake, path):
        with patch("multiboard_tools._multiboard_document", fake):
            return json.loads(asyncio.run(multiboard_tools.open_project(None, str(path))))

    def test_child_subproject_opened_through_its_multiboard_project(self):
        fake = FakeAltium()
        out = self.run_tool(fake, self.har)
        self.assertTrue(out["success"])
        self.assertFalse(out["was_open"])
        self.assertEqual(Path(out["opened_via"]), self.mbd)
        self.assertIn(("open", "Sys.PrjMbd"), fake.calls)
        self.assertNotIn(("open", "H1.PrjHar"), fake.calls)

    def test_lone_project_opened_directly(self):
        fake = FakeAltium()
        out = self.run_tool(fake, self.lone)
        self.assertTrue(out["success"])
        self.assertEqual(Path(out["opened_via"]), self.lone)
        self.assertEqual(fake.calls, [("status", "X.PrjHar"), ("open", "X.PrjHar")])

    def test_open_project_left_alone(self):
        fake = FakeAltium(open_paths=[self.har])
        out = self.run_tool(fake, self.har)
        self.assertTrue(out["success"])
        self.assertTrue(out["was_open"])
        self.assertEqual(fake.calls, [("status", "H1.PrjHar")])

    def test_refuses_what_is_not_a_project(self):
        doc = self.tmp / "H1" / "H1.WirDoc"
        doc.write_bytes(b"")
        out = self.run_tool(FakeAltium(), doc)
        self.assertFalse(out["success"])
        self.assertIn("project_path", out["error"])

    def test_parent_lookup(self):
        self.assertEqual(multiboard_tools._parent_multiboard_project(self.har), self.mbd)
        self.assertIsNone(multiboard_tools._parent_multiboard_project(self.lone))


if __name__ == "__main__":
    unittest.main()
