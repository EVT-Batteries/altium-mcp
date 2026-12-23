"""The script side of multiboard_document's export and loaded actions, read as
text: it runs in Altium only, where a lost check exports the wrong view or
discards edits, and a close right after an export has crashed Altium."""

import re
import unittest
from pathlib import Path

UNIT = Path(__file__).resolve().parents[1] / "AltiumScript" / "multiboard_document.pas"


def _code():
    """The unit without comments, its strings kept, whitespace collapsed per line."""
    text = UNIT.read_bytes().decode("latin-1").replace("\r\n", "\n")
    return re.sub(r"('[^'\n]*')|//[^\n]*", lambda m: m[1] or "", text)


CODE = _code()


def routine(name):
    start = re.search(rf"^(?:function|procedure) {name}\b", CODE, re.M).start()
    return re.sub(r"\s+", " ", CODE[start : CODE.index("\nend;", start) + 5])


def bare(text):
    return re.sub(r"'[^'\n]*'", "''", text)


class Dispatch(unittest.TestCase):
    def test_each_action_reaches_its_routine(self):
        text = routine("ExecuteMultiboardDocumentCommand")
        self.assertIn(
            "if (Action = 'export') then Result := P14Export(DocPath, Kind, OutPath) "
            "else if (Action = 'loaded') then Result := "
            "P14Loaded(DocPath) else Result := ExecuteMultiboardDocument(Action, DocPath);",
            text,
        )

    def test_each_request_field_is_read(self):
        text = routine("ExecuteMultiboardDocumentCommand")
        for key, name in (
            ("output_path", "OutPath"),
            ("export_format", "Kind"),
        ):
            self.assertIn(
                f"(Pos('\"{key}\"', RequestData[i]) > 0) then {name} := "
                "JSONLineValue(RequestData[i])",
                text,
            )


class Closing(unittest.TestCase):
    def test_an_edited_document_is_never_closed(self):
        self.assertIn(
            "if (ServerDoc <> nil) and (not DocumentModified(ServerDoc)) then "
            "Client.CloseDocument(ServerDoc);",
            routine("P14CloseOwnDocument"),
        )
        for name in ("P14Export", "P14Loaded"):
            self.assertNotIn("Client.CloseDocument", routine(name))

    def test_nothing_is_closed_after_an_export(self):
        text = routine("P14Export")
        sent = text.index("Client.SendMessage(")
        success = text[sent : text.index(" except ")]
        self.assertNotIn("P14CloseOwnDocument", success)
        self.assertIn("Sent := True; Client.SendMessage(", text)
        self.assertIn(
            "except if Opened and (not Sent) then P14CloseOwnDocument(ServerDoc);", text
        )

    def test_a_failed_load_closes_its_own_document(self):
        text = routine("P14Loaded")
        self.assertIn(
            "except if Opened then P14CloseOwnDocument(ServerDoc);", text
        )

    def test_every_reply_says_whether_the_document_stayed_open(self):
        for name in ("P14Export", "P14Loaded"):
            text = routine(name)
            replies = re.findall(r"Result := (?='\{)(?:'[^']*'|[^;'])*;", text)
            self.assertGreaterEqual(len(replies), 3, name)
            for reply in replies:
                self.assertIn('"left_open": ', reply, name)


class Bitmap(unittest.TestCase):
    def test_altiums_blank_bitmap_export_cannot_be_reached(self):
        for name in ("ExportToBitmap", "MaxWidth", "MaxHeight"):
            self.assertNotIn(name, CODE)


class Focus(unittest.TestCase):
    def test_export_only_from_the_view_of_the_document(self):
        text = routine("P14Export")
        check = (
            "Client.ShowDocument(ServerDoc); Shown := P14FrontDocument(0); "
            "if (NormalizedPath(Shown) <> NormalizedPath(DocPath)) then begin"
        )
        self.assertIn(check, text)
        refused = text[text.index(check) : text.index("Sent := True;")]
        self.assertIn("Exit; end;", refused)
        self.assertIn("Client.CurrentView.OwnerDocument.FileName", routine("P14FrontDocument"))

    def test_the_previous_document_is_shown_again(self):
        for name in ("P14Export", "P14Loaded"):
            text = routine(name)
            self.assertLess(
                text.index("PrevPath := P14FrontDocument(0);"),
                text.index("Client.ShowDocument(ServerDoc);"),
            )
        export = routine("P14Export")
        self.assertIn(
            "Client.CurrentView); P14ShowAgain(PrevPath, DocPath);", export
        )
        self.assertIn("Client.ShowDocument(Prev);", routine("P14ShowAgain"))

    def test_an_open_document_is_loaded_by_its_own_name(self):
        self.assertIn(
            "LoadPath := DocPath; if (ServerDoc <> nil) then LoadPath := "
            "ServerDoc.FileName; Data := "
            "SystemDesignServer.GetDocumentDataByPath(LoadPath);",
            routine("P14Loaded"),
        )


class Shape(unittest.TestCase):
    def test_blocks_are_closed(self):
        text = bare(CODE)
        opened = len(re.findall(r"\b(?:begin|try|case)\b", text))
        self.assertEqual(opened, len(re.findall(r"\bend\b(?!\.)", text)))
        self.assertEqual(text.count("("), text.count(")"))


if __name__ == "__main__":
    unittest.main()
