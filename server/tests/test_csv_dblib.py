"""csv_dblib: which column of a CSV-backed .DbLib is the key, and which
parameter each column becomes (the DbLib's field maps)."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from csv_dblib import ADD_NEVER, UPDATE_NEVER, find_dblib, load_csv_table, load_dblib

LINKS = (
    "[DatabaseLinks]\n"
    'ConnectionString=Provider=MSDASQL.1;Extended Properties="Driver={Microsoft Access '
    'Text Driver (*.txt, *.csv)};Dbq=Z:\\missing\\;Extensions=csv;"\n'
)


def field_map(column, parameter=None, key=False, table="parts.csv", **modes):
    """Options text of one [FieldMap<n>]; parameter None: no ParameterName key."""
    options = [
        f"FieldName={table}.{column}", f"TableNameOnly={table}", f"FieldNameOnly={column}",
        f"FieldType={0 if key else 1}",
    ]
    if parameter is not None:
        options.append(f"ParameterName={parameter}")
    return "|".join(options + [f"{k}={v}" for k, v in modes.items()])


class CsvDbLibTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def library(self, csv_text, *maps, table="", encoding="utf-8"):
        (self.dir / "parts.csv").write_text(csv_text, encoding="utf-8")
        text = LINKS + "[Table1]\nTableName=parts.csv\nEnabled=True\n" + table
        for n, options in enumerate(maps, 1):
            text += f"[FieldMap{n}]\nOptions={options}\n"
        path = self.dir / "my.DbLib"
        path.write_text(text, encoding=encoding)
        return load_dblib(path)

    CSV = "Row,MPN,Maker\n1,CONN-4P,Acme\n2,CONN-6P,Acme\n"

    def test_key_is_the_field_mapped_as_key(self):
        lib = self.library(self.CSV, field_map("MPN", "MPN", key=True))
        self.assertIsNone(lib.find("1"))
        table, row = lib.find("CONN-6P")
        self.assertEqual((table.key, row["Row"]), ("MPN", "2"))

    def test_key_of_the_table_section(self):
        for text in ("UserWhereText=[MPN] = '{MPN}'\n", "Key=MPN\n", "Key=[mpn]\n"):
            with self.subTest(text):
                lib = self.library(self.CSV, table=text)
                self.assertIsNotNone(lib.find("CONN-4P"))

    def test_first_column_without_a_usable_key(self):
        """No key named, or one the CSV does not have (a renamed header)."""
        for maps in ((), (field_map("Gone", "Gone", key=True),)):
            with self.subTest(maps):
                lib = self.library(self.CSV, *maps)
                self.assertEqual(lib.tables["parts.csv"].key, "Row")
                self.assertIsNotNone(lib.find("1"))
        self.assertEqual(load_csv_table(self.dir / "parts.csv").tables["parts.csv"].key, "Row")

    def test_renamed_and_excluded_columns(self):
        lib = self.library(
            "MPN,Maker,Note,Secret,Desc,Sym\nT-1,Acme,keep,hide,Socket,SYM\n",
            field_map("MPN", "Part No", key=True),
            field_map("maker", "Manufacturer"),
            field_map("Note"),
            field_map("Secret", ""),
            field_map("Desc", "[Description]"),
            field_map("Sym", "[Library Ref]"),
        )
        table, row = lib.find("T-1")
        self.assertEqual(table.parameters(row), {
            "Part No": "T-1", "Manufacturer": "Acme", "Note": "keep", "Description": "Socket",
        })
        # what a synced object may carry: an excluded column is not among them
        self.assertEqual(table.columns, ["Part No", "Manufacturer", "Note", "Description", "Sym"])
        self.assertEqual(table.key_parameter, "Part No")
        # the row itself keeps the file's columns
        self.assertEqual(row["Secret"], "hide")

    def test_excluded_written_as_none(self):
        lib = self.library("MPN,Secret\nT-1,hide\n", field_map("Secret", "[None]"))
        table, row = lib.find("T-1")
        self.assertEqual(table.parameters(row), {"MPN": "T-1"})
        self.assertEqual(table.columns, ["MPN"])

    def test_parameter_takes_the_name_of_an_excluded_column(self):
        lib = self.library(
            "MPN,Color,Jacket\nW-1,RAL 9005,Black\n",
            field_map("Color", ""), field_map("Jacket", "Color"),
        )
        table, row = lib.find("W-1")
        self.assertEqual(table.parameters(row), {"MPN": "W-1", "Color": "Black"})
        self.assertEqual(table.value(row, "color"), "Black")
        self.assertEqual(table.value(row, "Gauge"), "")

    def test_value_of_a_column_by_its_own_name(self):
        lib = self.library("MPN,Color\nW-1,Black\n", field_map("Color", "Jacket Color"))
        table, row = lib.find("W-1")
        self.assertEqual(table.value(row, "Color"), "Black")
        self.assertEqual(table.value(row, "Jacket Color"), "Black")

    def test_field_options_follow_the_parameter_name(self):
        lib = self.library(
            "MPN,Maker\nT-1,Acme\n",
            field_map("Maker", "Manufacturer", AddMode=ADD_NEVER, UpdateMode=UPDATE_NEVER),
        )
        table = lib.tables["parts.csv"]
        self.assertEqual(table.mode("Manufacturer", "add"), ADD_NEVER)
        self.assertEqual(table.mode("manufacturer", "update"), UPDATE_NEVER)

    def placed(self, lib, **params):
        """(key, table) of the row placed() finds."""
        found = lib.placed({k.replace("_", " "): v for k, v in params.items()})
        return found and (found[0], found[1].name)

    def test_placed_by_the_key_parameter(self):
        """PartNumber is a column of its own here: the key field's parameter
        names the row, as Altium matches it, else the Design Item Id."""
        lib = self.library(
            "PartNumber,MPN\nHOUSE-7,CONN-4P\nHOUSE-8,CONN-6P\n",
            field_map("MPN", "Maker Part", key=True))
        four, six = ("CONN-4P", "parts.csv"), ("CONN-6P", "parts.csv")
        self.assertEqual(self.placed(lib, PartNumber="HOUSE-7", Maker_Part="CONN-4P"), four)
        self.assertEqual(self.placed(lib, PartNumber="HOUSE-7", Design_Item_Id="CONN-4P"), four)
        self.assertEqual(self.placed(lib, Maker_Part="CONN-4P"), four)
        # the one whose row has the object's PartNumber
        self.assertEqual(self.placed(lib, PartNumber="HOUSE-8", Maker_Part="CONN-4P",
                                     Design_Item_Id="CONN-6P", Source_Table="parts.csv"), six)
        self.assertIsNone(self.placed(lib, PartNumber="HOUSE-7"))

    def test_placed_by_partnumber_where_that_is_the_link(self):
        """A table without a PartNumber column: the parameter was written as
        the link, so it decides, also when it names no row."""
        lib = self.library("MPN,Rating\nOLD,300V\nNEW,600V\n")
        for source in ({}, {"Source_Table": "parts.csv"}):
            with self.subTest(source):
                self.assertEqual(self.placed(lib, PartNumber="NEW", MPN="OLD", **source),
                                 ("NEW", "parts.csv"))
                self.assertIsNone(self.placed(lib, PartNumber="TYPO", MPN="OLD", **source))

    def test_placed_prefers_the_source_table(self):
        self.library("PartNumber,MPN\nX-1,CONN-4P\n")
        (self.dir / "more.csv").write_text("PartNumber,MPN\nHOUSE-7,X-1\nX-1,X-2\n", encoding="utf-8")
        path = self.dir / "my.DbLib"
        path.write_text(path.read_text(encoding="utf-8") + (
            "[Table2]\nTableName=more.csv\nEnabled=True\n"
            f"[FieldMap1]\nOptions={field_map('MPN', 'MPN', key=True, table='more.csv')}\n"
        ), encoding="utf-8")
        lib = load_dblib(path)
        self.assertEqual(self.placed(lib, PartNumber="X-1", MPN="X-2"), ("X-1", "parts.csv"))
        self.assertEqual(self.placed(lib, PartNumber="X-1", MPN="X-2", Source_Table="more.csv"),
                         ("X-2", "more.csv"))
        self.assertEqual(self.placed(lib, PartNumber="HOUSE-7", MPN="X-1"), ("X-1", "more.csv"))

    def test_placed_takes_no_other_part_from_a_foreign_table(self):
        """The object's PartNumber is gone from its own table, and its MPN is a
        key in another one, of a row with another PartNumber."""
        self.library("PartNumber,MPN\nH1,M-1\n")
        (self.dir / "more.csv").write_text("PartNumber,MPN\nZ9,X-1\n", encoding="utf-8")
        path = self.dir / "my.DbLib"
        path.write_text(path.read_text(encoding="utf-8") + (
            "[Table2]\nTableName=more.csv\nEnabled=True\n"
            f"[FieldMap1]\nOptions={field_map('MPN', 'MPN', key=True, table='more.csv')}\n"
        ), encoding="utf-8")
        lib = load_dblib(path)
        self.assertIsNone(self.placed(lib, PartNumber="H9", MPN="X-1", Source_Table="parts.csv"))
        self.assertEqual(self.placed(lib, PartNumber="Z9", MPN="X-1"), ("X-1", "more.csv"))

    def test_byte_order_mark_and_unreadable_text(self):
        lib = self.library(self.CSV, field_map("MPN", "MPN", key=True), encoding="utf-8-sig")
        self.assertIsNotNone(lib.find("CONN-4P"))
        with self.assertRaises(ValueError):  # not guessed: a name would be written wrong
            self.library(self.CSV, field_map("MPN", "Größe"), encoding="cp1252")

    def test_find_skips_a_folder_it_cannot_read(self):
        """A folder deleted during the search hides only what is in it."""
        self.library(self.CSV)
        library = self.dir / "z" / "my.DbLib"
        for name in ("a", "z"):
            (self.dir / name).mkdir()
        for name in ("my.DbLib", "parts.csv"):
            (self.dir / name).rename(self.dir / "z" / name)
        real = os.scandir

        def scandir(path):
            if Path(path).name == "a":
                raise FileNotFoundError("gone")
            return real(path)

        with patch("os.scandir", scandir), patch.dict("os.environ"):
            os.environ.pop("ALTIUM_DBLIB_PATH", None)
            self.assertEqual(find_dblib(self.dir), library)

    def test_find_order(self):
        """Nearer the document first, by name within a level, three levels."""
        self.library(self.CSV)
        folders = [self.dir / "a" / "b", self.dir / "a", self.dir]
        folders[0].mkdir(parents=True)
        text = (self.dir / "my.DbLib").read_text(encoding="utf-8")
        with patch.dict("os.environ"):
            os.environ.pop("ALTIUM_DBLIB_PATH", None)
            (self.dir / "my.DbLib").unlink()
            for folder in folders:
                (folder / "parts.csv").write_text(self.CSV, encoding="utf-8")
                for name in ("m.DbLib", "b.dblib", "a.template.DbLib"):
                    (folder / name).write_text(text, encoding="utf-8")
                self.assertEqual(find_dblib(self.dir), folder / "b.dblib")


if __name__ == "__main__":
    unittest.main()
