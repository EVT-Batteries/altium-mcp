"""Unit tests for two review shortcuts: texts_at_origin of a layout drawing
(shown texts Altium left at the sheet origin) and get_harness_drawing_data's
issues_only. Synthetic data; nothing reaches Altium.

Run from server/:  python -m unittest tests.test_review_shortcuts -v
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
import harness_drawing_tools
from harness_layout import texts_at_origin


def _text(x, y, hidden=False):
    return {"x": x, "y": y, "hidden": hidden, "justification": "bottom_left"}


class TestTextsAtOrigin(unittest.TestCase):
    def test_only_shown_texts_at_the_origin(self):
        bundles = [
            {"designator": "B2", "texts": {
                "Designator": _text(0, 0),
                "Length": _text(0, 0),
                "Comment": _text(0, 0, hidden=True),
            }},
            {"designator": "B1", "texts": {"Designator": _text(1200, 0)}},
        ]
        connectors = [{"designator": "P1", "texts": {"Designator": _text(0, 900)}}]
        unnamed = [{"unique_id": "UCP9", "texts": {"Designator": _text(0, 0)}}]
        self.assertEqual(
            texts_at_origin(connectors, bundles, unnamed),
            ["B2.Designator", "B2.Length", "UCP9.Designator"],
        )
        self.assertEqual(texts_at_origin([], [{"designator": "B1"}]), [])


class TestIssuesOnly(unittest.TestCase):
    def test_keeps_issues_and_page_extents_only(self):
        review = {
            "document": "d.HarDwf",
            "source": "d.LdrDoc",
            "pages": [{
                "page": 2, "id": "7", "width_mm": 559.0, "height_mm": 432.0,
                "template": "t", "items": [{"id": "1"}] * 50,
                "layout_views": [{"item": "1", "content_mm": [1, 2, 3, 4]}],
            }],
            "component_views": [{"id": "9"}],
            "projections": [{"designator": "P1"}],
            "issues": [{"kind": "todo_text", "page": 2}],
        }
        tmp = Path(tempfile.mkdtemp()) / "d.HarDwf"
        tmp.write_bytes(b"")
        with patch("harness_drawing.review_drawing", return_value=review):
            out = json.loads(asyncio.run(
                harness_drawing_tools.get_harness_drawing_data(None, str(tmp), issues_only=True)
            ))
        self.assertEqual(
            out,
            {
                "success": True,
                "document": "d.HarDwf",
                "source": "d.LdrDoc",
                "pages": [{"page": 2, "width_mm": 559.0, "height_mm": 432.0,
                           "layout_views": [{"item": "1", "content_mm": [1, 2, 3, 4]}]}],
                "issues": [{"kind": "todo_text", "page": 2}],
            },
        )


if __name__ == "__main__":
    unittest.main()
