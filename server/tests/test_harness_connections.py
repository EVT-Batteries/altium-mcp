"""Tests of taps, logical signals, broken wires, lengths and closed-beta objects
of a wiring diagram: how parse_wirdoc reports them and what the offline checks
make of them. All on synthetic records (harness_fixture)."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

import harness_tools
from harness_check import check_harness_wiring, compare_wire_pins
from harness_connections import connector_parts, wiring_issues
from harness_fixture import ConnectedSheet, main_sheet, write_prjhar, write_wirdoc
from harness_parser import (
    closed_beta_lost_on_save,
    get_harness_components,
    get_harness_erc_violations,
    get_harness_net_connections,
    get_harness_nets,
    parse_harness_sheets,
    parse_wirdoc,
    parse_wirdoc_records,
)
from test_wiring_library_sync import WiringTestCase


def _parse(records):
    return parse_wirdoc_records([{"HEADER": "x"}, *records], "sheet.WirDoc")


def _issues(*sheets):
    return wiring_issues([(f"S{n}", _parse(s.finish())) for n, s in enumerate(sheets, start=1)])


def _kinds(*sheets):
    return [i["kind"] for i in _issues(*sheets)]


def _by_name(items, name, key="designator"):
    return next(i for i in items if i.get(key) == name)


def _pin_net(parsed, connector, pin):
    return _by_name(_by_name(parsed["connectors"], connector)["pins"], pin)["net"]


def tapped_sheet():
    """W1 (net MAIN) P3.1 - J3.1 with the tap T1, whose branch W2 (net BRANCH)
    goes to J3.2."""
    s = ConnectedSheet()
    s.join("W1", "MAIN", 120, 400, 580, 400)
    s.tap("T1", 300, 390, through="W1")
    s.join("W2", "BRANCH", 300, 390, 300, 350, 580, 350)
    return s


class TestTaps(unittest.TestCase):
    def test_tap_with_its_through_wire_and_branches(self):
        tap = _parse(tapped_sheet().finish())["splices"][0]
        self.assertEqual(
            (tap["style"], tap["through_wire"], tap["through_wire_uid"], tap["branch_wires"]),
            ("tap", "W1", "W1UID", ["W2"]),
        )

    def test_through_wire_known_from_the_wire_alone(self):
        s = tapped_sheet()
        del s.records[next(i for i, r in enumerate(s.records) if r.get("Style") == "1")][
            "ConnectedObjectUniqueId"
        ]
        self.assertEqual(_parse(s.finish())["splices"][0]["through_wire"], "W1")

    def test_net_through_a_tap_is_one_net(self):
        parsed = _parse(tapped_sheet().finish())
        self.assertEqual(parsed["nets"], ["MAIN"])
        self.assertEqual(
            [(p["connector"], p["pin"]) for p in parsed["net_connections"]["MAIN"]],
            [("J3", "1"), ("J3", "2"), ("P3", "1")],
        )
        # as in Altium's compile, a tap adds no pin to the wires' own ends
        self.assertEqual(_by_name(parsed["wires"], "W2")["end_pins"], [["J3", "2"]])

    def test_net_continues_through_a_splice_behind_the_tap(self):
        s = ConnectedSheet()
        s.join("W1", "MAIN", 120, 400, 580, 400)
        s.tap("T1", 300, 390, through="W1")
        s.join("W2", "B", 300, 390, 300, 350, 400, 350)
        s.splice("SP1", 400, 350)
        s.join("W3", "C", 400, 350, 580, 350)
        s.join("W4", "D", 400, 350, 400, 300, 580, 300)
        parsed = _parse(s.finish())
        self.assertEqual({_pin_net(parsed, "J3", n) for n in "123"}, {"MAIN"})
        self.assertIsNone(_pin_net(parsed, "J3", "4"))

    def test_unnamed_through_wire_leaves_the_name_to_the_branch(self):
        # Altium saves an empty comment as "*"
        s = ConnectedSheet()
        s.join("W1", "*", 120, 400, 580, 400)
        s.tap("T1", 300, 390, through="W1")
        s.join("W2", "BRANCH", 300, 390, 300, 350, 580, 350)
        parsed = _parse(s.finish())
        self.assertEqual({_pin_net(parsed, "J3", n) for n in "12"}, {"BRANCH"})

    def test_tap_without_through_wire_joins_its_own_unannotated_branches(self):
        s = ConnectedSheet()
        s.join("W?", "OTHER", 120, 400, 580, 400)
        s.tap("T1", 300, 350)
        for uid, net, points in (("B1", "BR", (300, 350, 580, 350)),
                                 ("B2", "BR2", (300, 350, 300, 300, 580, 300))):
            s.records[s.join("W?", net, *points)]["UniqueID"] = uid
        parsed = _parse(s.finish())
        self.assertEqual([_pin_net(parsed, "J3", n) for n in "123"], ["OTHER", "BR", "BR"])

    def test_splice_keeps_its_results(self):
        parsed = _parse(main_sheet())
        self.assertEqual(parsed["splices"][0]["style"], "splice")
        self.assertNotIn("through_wire", parsed["splices"][0])
        self.assertNotIn("tap_count", parsed["summary"])

    def test_tap_checks(self):
        self.assertEqual(_kinds(tapped_sheet()), [])
        bare = ConnectedSheet()
        bare.join("W1", "A", 120, 400, 580, 400)
        bare.tap("T1", 300, 390, through="W1")
        bare.tap("T2", 300, 200)
        bare.tap("T3", 300, 350)
        bare.join("W2", "B", 300, 350, 580, 350)
        self.assertEqual(
            _kinds(bare), ["unnecessary_tap", "empty_tap", "tap_without_through_wire"]
        )


class TestLogicalSignals(unittest.TestCase):
    def test_reports_intended_connections(self):
        s = ConnectedSheet()
        s.join("W1", "A", 120, 400, 580, 400)
        s.no_connect("NC1", 300, 350)
        s.join("W2", "B", 120, 350, 300, 350)
        s.signal("A", "P3.1", "J3.1")
        s.signal("B", "P3.2", "NC1")
        s.signal("C", "P3.3", "J3.3")
        s.signal("D", "P3.4", "GONE.1")
        parsed = _parse(s.finish())
        self.assertEqual(
            [(x["name"], x["end1"], x["end2"], x["wired"]) for x in parsed["logical_signals"]],
            [
                ("A", "P3.1", "J3.1", True),
                ("B", "P3.2", "NC1", True),
                ("C", "P3.3", "J3.3", False),
                ("D", "P3.4", "(not on the sheet: GONEPIN1)", False),
            ],
        )
        self.assertEqual(parsed["summary"]["logical_signal_count"], 4)
        self.assertEqual(parsed["summary"]["unwired_signal_count"], 2)

    def test_sheet_without_signals_has_no_new_issue(self):
        parsed = _parse(main_sheet())
        self.assertEqual(parsed["logical_signals"], [])
        self.assertEqual(wiring_issues([("S1", parsed)]), [])
        self.assertEqual(_kinds(ConnectedSheet()), [])

    def test_wired_through_a_splice_and_a_tap(self):
        s = tapped_sheet()
        s.signal("MAIN", "P3.1", "J3.1")
        s.signal("BRANCH", "J3.2", "P3.1")
        s.join("W3", "X", 120, 300, 300, 300)
        s.splice("SP1", 300, 300)
        s.join("W4", "X", 300, 300, 580, 300)
        s.signal("X", "P3.3", "J3.3")
        self.assertEqual(_kinds(s), [])

    def test_wire_end_lying_unattached_on_a_pin_is_unwired(self):
        s = ConnectedSheet()
        s.join("W1", "A", 120, 400, 580, 400, attached=False)
        s.signal("A", "P3.1", "J3.1")
        (issue,) = _issues(s)
        self.assertEqual(issue["kind"], "unwired_connection")
        self.assertIn("unattached", issue["detail"])

    def test_crossed_wires_end_on_the_wrong_pin(self):
        s = ConnectedSheet()
        s.join("W1", "A", 120, 400, 300, 400, 300, 350, 580, 350)
        s.join("W2", "B", 120, 350, 280, 350, 280, 400, 580, 400)
        s.signal("A", "P3.1", "J3.1")
        s.signal("B", "P3.2", "J3.2")
        issues = _issues(s)
        self.assertEqual([i["kind"] for i in issues], ["unwired_connection", "wrong_pin"] * 2)
        self.assertIn("J3.1 is wired to P3.2", issues[1]["detail"])
        self.assertEqual(issues[1]["wires"], ["W2"])

    def test_wrong_pin_and_short_through_a_broken_wire(self):
        for wired, kinds in (
            ((), ["unwired_connection", "wrong_pin"] * 2),
            ((400, 350), ["shorted_nets"]),
        ):
            with self.subTest(wired=wired):
                s = ConnectedSheet()
                for n, y in enumerate(wired, start=1):
                    s.join(f"W{n}", "N", 120, y, 580, y)
                # W9: P3.1 - break, break - J3.2
                s.join("W9", "N", 120, 400, 200, 400, 200, 200, 300, 200)
                s.wire_break("W9", 300, 200, "BR1")
                half = s.join("W9", "N", 400, 200, 500, 200, 500, 350, 580, 350)
                s.records[half]["UniqueID"] = "W9BUID"
                s.wire_break("W9", 400, 200, "BR2")
                s.signal("A", "P3.1", "J3.1")
                s.signal("B", "P3.2", "J3.2")
                issues = _issues(s)
                self.assertEqual([i["kind"] for i in issues], kinds)
                self.assertIn("W9", issues[-1]["wires"])

    def test_wrong_pin_and_short_through_a_tap(self):
        for b_wired, kinds in (
            (False, ["shorted_nets", "unwired_connection", "wrong_pin"]),
            (True, ["shorted_nets"]),
        ):
            with self.subTest(b_wired=b_wired):
                s = tapped_sheet()  # P3.1 - J3.1, branch to J3.2
                if b_wired:
                    s.join("W3", "B", 120, 350, 580, 350)
                s.signal("A", "P3.1", "J3.1")
                s.signal("B", "P3.2", "J3.2")
                issues = _issues(s)
                self.assertEqual([i["kind"] for i in issues], kinds)
                self.assertIn("P3.1", issues[-1]["detail"])

    def test_wire_between_two_wired_connections_shorts_them_once(self):
        s = ConnectedSheet()
        s.join("W1", "A", 120, 400, 580, 400)
        s.join("W2", "B", 120, 350, 580, 350)
        s.join("W3", "A", 580, 400, 560, 400, 560, 350, 580, 350)
        s.signal("A", "P3.1", "J3.1")
        s.signal("B", "P3.2", "J3.2")
        (issue,) = _issues(s)
        self.assertEqual(issue["kind"], "shorted_nets")
        self.assertEqual(issue["wires"], ["W1", "W2", "W3"])

    def test_two_signals_sharing_a_pin_are_one_intended_net(self):
        s = ConnectedSheet()
        s.join("W1", "A", 120, 400, 580, 400)
        s.join("W2", "A", 120, 400, 120, 380, 560, 380, 560, 350, 580, 350)
        s.signal("A1", "P3.1", "J3.1")
        s.signal("A2", "P3.1", "J3.2")
        self.assertEqual(_kinds(s), [])

    def test_connection_through_a_wire_break_is_unwired_but_explained(self):
        s = ConnectedSheet()
        s.join("W1", "A", 120, 400, 300, 400)
        s.wire_break("W1", 300, 400, "BR1")
        s.join("W1", "A", 400, 400, 580, 400)
        s.wire_break("W1", 400, 400, "BR2")
        next(r for r in s.records if r.get("X1") == "400")["UniqueID"] = "W1BUID"
        s.signal("A", "P3.1", "J3.1")
        (issue,) = _issues(s)
        self.assertEqual(issue["kind"], "unwired_connection")
        self.assertIn("wire break", issue["detail"])


def broken_wire(prefix, right, **parameters):
    """One half of wire W9, from P3.1 or to J3.1, ending on a wire break."""
    s = ConnectedSheet(prefix)
    points = (300, 400, 580, 400) if right else (120, 400, 300, 400)
    s.join("W9", "N", *points, **parameters)
    s.wire_break("W9", 300, 400, f"{prefix}BR")
    return s


class TestBrokenWires(unittest.TestCase):
    def test_equal_segments_on_two_sheets(self):
        self.assertEqual(_kinds(broken_wire("A", False), broken_wire("B", True)), [])

    def test_segments_that_differ_between_sheets(self):
        b = broken_wire("B", True, Gauge="20 AWG")
        wire = _by_name(b.records, "BW9UID", "UniqueID")
        wire.update(Color="255", DesignItemId="WIRE-20-BK")
        (issue,) = _issues(broken_wire("A", False), b)
        self.assertEqual((issue["kind"], issue["sheet"]), ("segment_mismatch", "S1, S2"))
        for text in (
            "Gauge: 22 AWG (S1) / 20 AWG (S2)",
            "tcolor: 0 (S1) / 255 (S2)",
            "design_item_id: WIRE-22-BK (S1) / WIRE-20-BK (S2)",
        ):
            self.assertIn(text, issue["detail"])

    def test_parameter_of_one_segment_only_is_no_difference(self):
        self.assertEqual(_kinds(broken_wire("A", False), broken_wire("B", True, Note="x")), [])

    def test_descriptions_differ_but_an_empty_one_equals_a_missing_one(self):
        a = broken_wire("A", False, Description="Black")
        self.assertEqual(_kinds(a, broken_wire("B", True, Description="Red")), ["segment_mismatch"])
        empty = broken_wire("A", False, Description="*", Note="*")
        self.assertEqual(_kinds(empty, broken_wire("B", True, Note="")), [])

    def test_wires_of_one_name_without_a_break_are_not_segments(self):
        a, b = ConnectedSheet("A"), ConnectedSheet("B")
        a.join("W1", "N", 120, 400, 580, 400)
        b.join("W1", "M", 120, 400, 580, 400)
        self.assertEqual(_kinds(a, b), [])

    def test_compile_comparison_joins_the_segments_of_a_sheet(self):
        parsed = {"wires": [
            {"designator": "W1", "end_pins": [["P3", "1"]]},
            {"designator": "W1", "end_pins": [["J3", "1"]]},
        ]}
        altium = [{"wire": "W1", "pins": [["J3", "1"], ["P3", "1"]]}]
        self.assertEqual(compare_wire_pins(parsed, altium), (1, []))
        altium[0]["pins"].pop()
        self.assertEqual(len(compare_wire_pins(parsed, altium)[1]), 1)


def _pins(parsed, key):
    """{"P3.1": value} of the pins that have one."""
    return {
        f"{c['designator']}.{p['designator']}": p[key]
        for c in parsed["connectors"] for p in c["pins"] if p.get(key)
    }


class TestConnections(unittest.TestCase):
    """The pins real wiring joins ("connection"), whatever their nets are called."""

    def groups(self, sheet):
        found = {}
        for pin, connection in _pins(_parse(sheet.finish()), "connection").items():
            found.setdefault(connection, []).append(pin)
        return found

    def test_unnamed_wires_are_separate_nets_named_after_the_wire(self):
        for empty in ("*", ""):
            with self.subTest(empty):
                s = ConnectedSheet()
                s.join("W1", empty, 120, 400, 580, 400)
                s.join("W2", empty, 120, 350, 580, 350)
                parsed = _parse(s.finish())
                self.assertEqual(
                    {n: [f"{p['connector']}.{p['pin']}" for p in pins]
                     for n, pins in parsed["net_connections"].items()},
                    {"W1": ["J3.1", "P3.1"], "W2": ["J3.2", "P3.2"]},
                )
                self.assertEqual(parsed["nets"], ["W1", "W2"])
                self.assertEqual(_pins(parsed, "connection"), _pins(parsed, "net"))

    def test_named_wires_keep_their_net_and_have_their_own_connection(self):
        s = ConnectedSheet()
        s.join("W1", "GND", 120, 400, 580, 400)
        s.join("W2", "GND", 120, 350, 580, 350)
        parsed = _parse(s.finish())
        self.assertEqual(len(parsed["net_connections"]["GND"]), 4)
        self.assertEqual(self.groups(s), {"W1": ["J3.1", "P3.1"], "W2": ["J3.2", "P3.2"]})

    def test_wires_met_at_splices_taps_and_pins_are_one_connection(self):
        s = tapped_sheet()  # W1 with branch W2: P3.1, J3.1, J3.2
        s.join("W3", "*", 120, 300, 300, 300)
        s.splice("SP1", 300, 300)
        s.join("W4", "*", 300, 300, 580, 300, attached=False)  # only lies on both
        s.join("W5", "*", 580, 300, 560, 300, 560, 250, 580, 250)
        self.assertEqual(
            self.groups(s),
            {"W1": ["J3.1", "J3.2", "P3.1"], "W3": ["J3.3", "J3.4", "P3.3"]},
        )

    def test_unnamed_wire_takes_the_name_its_connection_has(self):
        s = ConnectedSheet()
        s.join("W1", "*", 120, 400, 580, 400)
        s.join("W2", "SIG", 580, 400, 560, 400, 560, 350, 580, 350)
        self.assertEqual(set(_pins(_parse(s.finish()), "net").values()), {"SIG"})

    def test_splice_takes_the_first_real_name(self):
        s = ConnectedSheet()
        s.join("W1", "*", 120, 400, 300, 400)
        s.splice("SP1", 300, 400)
        s.join("W2", "PWR", 300, 400, 580, 400)
        self.assertEqual(
            _pins(_parse(s.finish()), "net"), {"P3.1": "PWR", "J3.1": "PWR"}
        )

    def test_wires_sharing_a_designator_or_a_net_name_stay_apart(self):
        s = ConnectedSheet()
        for uid, y in (("A1", 400), ("A2", 350)):
            s.records[s.join("W?", "*", 120, y, 580, y)]["UniqueID"] = uid
        s.join("W3", "*", 120, 300, 580, 300)
        s.join("W4", "W3", 120, 250, 580, 250)  # a net called like the unnamed wire
        parsed = _parse(s.finish())
        self.assertEqual(
            {n: len(p) for n, p in parsed["net_connections"].items()},
            {"W? (A1)": 2, "W? (A2)": 2, "W3 (W3UID)": 2, "W3": 2},
        )

    def test_unwired_pin_has_no_connection(self):
        pins = _parse(ConnectedSheet().finish())["connectors"][0]["pins"]
        self.assertEqual([(p["net"], p["connection"]) for p in pins], [(None, None)] * 4)


class TestConnectorParts(unittest.TestCase):
    """Which connector objects are the parts of one connector."""

    def groups(self, *objects):
        """Groups of (designator, library reference, part, part count) objects,
        one per sheet."""
        sheets = [
            (f"S{n}", {"connectors": [{
                "designator": des, "lib_reference": ref, "source_library": "x.DbLib",
                "current_part_id": part, "part_count": count, "unique_id": str(n),
            }]})
            for n, (des, ref, part, count) in enumerate(objects)
        ]
        return [[c["unique_id"] for c in parts] for _, parts in connector_parts(sheets)]

    def test_parts_join_over_sheets_in_part_order(self):
        self.assertEqual(self.groups(("P1", "A", 2, 2), ("P2", "A", 1, 2), ("P1", "A", 1, 2)),
                         [["2", "0"], ["1"]])

    def test_connectors_that_only_share_a_designator_stay_apart(self):
        for a, b in (
            (("P1", "A", 1, 1), ("P1", "A", 1, 1)),  # single-part
            (("P1", "A", 1, 2), ("P1", "B", 2, 2)),  # another symbol
            (("P1", "A", 1, 2), ("P1", "A", 1, 2)),  # the same part twice
            (("P?", "A", 1, 2), ("P?", "A", 2, 2)),  # not annotated
        ):
            self.assertEqual(self.groups(a, b), [["0"], ["1"]], (a, b))

    def test_split_connector_of_a_sheet(self):
        s = ConnectedSheet()
        s.split("P3")
        parsed = _parse(s.finish())
        self.assertEqual(
            [[len(c["pins"]) for c in parts] for _, parts in connector_parts([("S", parsed)])],
            [[4], [1, 3]],
        )


class TestWireFields(unittest.TestCase):
    def test_drawing_colours(self):
        s = ConnectedSheet()
        idx = s.join("W1", "A", 120, 400, 580, 400)
        s.records[idx].update(Color="255", SecondaryColor="65535", BorderColor="8388608")
        wire = _parse(s.finish())["wires"][0]
        self.assertEqual(
            [wire[k] for k in ("tcolor", "tcolor_secondary", "tcolor_tertiary", "tcolor_border")],
            [255, 65535, 0, 8388608],
        )


    def test_description_is_a_parameter_of_the_wire(self):
        s = ConnectedSheet()
        s.join("W1", "A", 120, 400, 580, 400, Description="Hook-up wire")
        s.join("W2", "B", 120, 350, 580, 350, Description="*")
        s.join("W3", "C", 120, 300, 580, 300)
        self.assertEqual(
            [w["description"] for w in _parse(s.finish())["wires"]], ["Hook-up wire", "", ""]
        )


class TestLengths(unittest.TestCase):
    def sheet(self, value, on):
        s = ConnectedSheet()
        s.no_connect("NC1", 300, 200)
        s.cavity(s.pins["P3.1"], "TERM-A", "CAV1")
        crimps = [i for i, r in enumerate(s.records) if r.get("UniqueID") == "CAV1"]
        owner = {
            "crimp": crimps[-1], "pin": s.pins["P3.2"], "filled": s.pins["P3.1"],
            "nc": _index(s.records, "NC1UID"),
        }[on]
        s.add(RECORD=41, OwnerIndex=owner, Name="StripLength", Text=value, IsHidden="T")
        s.add(RECORD=41, OwnerIndex=owner, Name="PullOffLength", Text="*", IsHidden="T")
        parsed = _parse(s.finish())
        pins = _by_name(parsed["connectors"], "P3")["pins"]
        return pins[0], pins[1], parsed["no_connects"][0]

    def test_on_crimp_empty_cavity_and_no_connect(self):
        four_mm = {"raw": 1574803, "mm": 4.0}  # 1 mil = 10000 units
        filled, _, _ = self.sheet("1574803", "crimp")
        self.assertEqual(filled["cavity_parts"][0]["strip_length"], four_mm)
        self.assertNotIn("pull_off_length", filled["cavity_parts"][0])
        self.assertEqual(self.sheet("1574803", "pin")[1]["strip_length"], four_mm)
        self.assertEqual(self.sheet("1574803", "nc")[2]["strip_length"], four_mm)

    def test_left_over_on_the_pin_of_a_filled_cavity(self):
        filled, _, _ = self.sheet("1574803", "filled")
        self.assertNotIn("strip_length", filled)
        self.assertEqual(filled["unused_lengths"]["strip_length"]["mm"], 4.0)

    def test_unset_and_unreadable_values(self):
        for value in ("*", "", " "):
            self.assertNotIn("strip_length", self.sheet(value, "pin")[1], repr(value))
        for value in ("4 mm", "4.5", "1_000", ",5", "1e99", "9223372036854775808"):
            self.assertEqual(
                self.sheet(value, "pin")[1]["strip_length"], {"raw": value, "mm": None}
            )
        self.assertEqual(self.sheet("0", "pin")[1]["strip_length"], {"raw": 0, "mm": 0.0})

    def test_numbers_written_the_ways_altium_accepts(self):
        for value in ("1574803.0", "1,574,803", " +1574803. ", "1.574803e6"):
            self.assertEqual(
                self.sheet(value, "pin")[1]["strip_length"], {"raw": 1574803, "mm": 4.0}, value
            )


def _index(records, uid):
    return next(i for i, r in enumerate(records) if r.get("UniqueID") == uid)


def closed_beta_records():
    s = ConnectedSheet()
    s.add(RECORD=147, UniqueID="TABLE")
    generic = s.add(RECORD=152, UniqueID="GEN")
    s.pin(generic, "1", 300, 350, 0, "GENPIN1")
    s.join("W1", "A", 320, 350, 580, 350)
    return s.finish()


class TestFiles(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def write(self, name, records):
        return write_wirdoc(self.folder / name, records)

    def test_text_formats_are_named(self):
        for kind in ("Ascii", "JSON"):
            path = self.folder / f"{kind}.WirDoc"
            path.write_text(f"|HEADER=Harness Wiring Diagram {kind} File Version 1.0\r\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, f"{kind.upper()} text format"):
                parse_wirdoc(path)
        path.write_bytes(b"something else")
        with self.assertRaisesRegex(ValueError, "not a valid Altium OLE"):
            parse_wirdoc(path)

    def test_closed_beta_objects_are_counted(self):
        path = self.write("Beta.WirDoc", closed_beta_records())
        beta = parse_wirdoc(path)["closed_beta_objects"]
        self.assertEqual(beta["counts"], {"connection_table": 1, "generic_component": 1})
        self.assertEqual(beta["lost_on_save"], ["generic_component"])
        self.assertEqual(closed_beta_lost_on_save(path), {"generic_component": 1})
        # a wire on such a component's pin is not dangling
        types = [p["type"] for p in check_harness_wiring(path)["problems"]]
        self.assertNotIn("dangling_end", types)

    def test_document_without_them(self):
        path = self.write("Plain.WirDoc", main_sheet())
        self.assertNotIn("closed_beta_objects", parse_wirdoc(path))
        self.assertEqual(closed_beta_lost_on_save(path), {})
        self.assertEqual(closed_beta_lost_on_save(self.folder / "missing.WirDoc"), {})

    def test_lost_objects_of_a_text_document(self):
        path = self.folder / "Text.WirDoc"
        path.write_bytes(b"|HEADER=Ascii File Version 1.0\r\n|RECORD=150|A=1\r\n|RECORD=1500|\r\n")
        self.assertEqual(closed_beta_lost_on_save(path), {"dynamic_symbol": 1})
        path.write_text(json.dumps({"Objects": [
            {"ObjectType": "Header", "HEADER": "Harness Wiring Diagram JSON File Version 1.0"},
            {"ObjectType": "HarnessGenericComponent"}, {"ObjectType": "HarnessWire"},
        ]}, indent=2), encoding="utf-8-sig")
        self.assertEqual(closed_beta_lost_on_save(path), {"generic_component": 1})

    def test_drawing_check_reports_the_wiring_issues(self):
        s = ConnectedSheet()
        s.signal("A", "P3.1", "J3.1")
        s.tap("T1", 300, 200)
        problems = check_harness_wiring(self.write("S.WirDoc", s.finish()))["problems"]
        self.assertEqual(
            [(p["type"], p["severity"], p.get("at")) for p in problems],
            [("unwired_connection", "error", None), ("empty_tap", "warning", [3000, 2000])],
        )

    def test_erc_compares_the_sheets_of_a_project(self):
        self.write("One.WirDoc", broken_wire("A", False).finish())
        self.write("Two.WirDoc", broken_wire("B", True, Gauge="20 AWG").finish())
        project = write_prjhar(self.folder / "P.PrjHar", ["One.WirDoc", "Two.WirDoc"], {})
        result = get_harness_erc_violations(project)
        found = [
            v for v in result["violations"]
            if v["type"] == "Mismatched parameters in connected wire segments"
        ]
        self.assertEqual([v["level"] for v in found], ["Error"])
        self.assertIn("One.WirDoc, Two.WirDoc", found[0]["detail"])

    def test_copied_sheets_keep_their_wires_apart(self):
        """Two sheets with the same wire designators and UniqueIDs, other connectors."""
        first, second = ConnectedSheet(), ConnectedSheet()
        for s in (first, second):
            s.join("W1", "*", 120, 400, 580, 400)
        for r in second.records:
            if r.get("Name") == "Designator" and r.get("Text") in ("P3", "J3"):
                r["Text"] = {"P3": "P4", "J3": "J4"}[r["Text"]]
        self.write("One.WirDoc", first.finish())
        self.write("Two.WirDoc", second.finish())
        project = write_prjhar(self.folder / "P.PrjHar", ["One.WirDoc", "Two.WirDoc"], {})
        self.assertEqual(
            {c["net"]: sorted(p["component"] for p in c["pins"])
             for c in get_harness_net_connections(project)},
            {"W1 (W1UID, One.WirDoc)": ["J3", "P3"], "W1 (W1UID, Two.WirDoc)": ["J4", "P4"]},
        )
        found = [p["connection"] for _, data in parse_harness_sheets(project)
                 for c in data["connectors"] for p in c["pins"] if p["connection"]]
        self.assertEqual(len(set(found)), 2, found)

    def test_component_pins_have_the_nets_of_the_project(self):
        halves = broken_wire("A", False), broken_wire("B", True)
        _by_name(halves[1].records, "Comment", "Name")["Text"] = "*"
        self.write("One.WirDoc", halves[0].finish())
        self.write("Two.WirDoc", halves[1].finish())
        project = write_prjhar(self.folder / "P.PrjHar", ["One.WirDoc", "Two.WirDoc"], {})
        by_net = {(p["component"], p["pin"]): c["net"]
                  for c in get_harness_net_connections(project) for p in c["pins"]}
        by_pin = {(c["designator"], p["designator"]): p["net"]
                  for c in get_harness_components(project) for p in c["pins"] if p["net"]}
        self.assertEqual(by_pin, by_net)

    def share_pin_1(self, s):
        """Make pin 1 of the split P3 one of part zero, which both parts show:
        part B at y 100."""
        for idx, r in enumerate(s.records):
            if r.get("UniqueID") in ("P3PIN1", "P3BPIN1"):
                r["OwnerPartId"] = "0"
            if r.get("UniqueID") == "P3BPIN1":
                r["Location.Y"] = "100"
                s.spots[(120, 100)] = idx

    def test_wires_on_both_copies_of_a_shared_pin_are_one_connection(self):
        s = self.split_connector()
        self.share_pin_1(s)
        s.join("W1", "*", 120, 400, 580, 400)
        s.join("W2", "*", 120, 100, 400, 100, 400, 350, 580, 350)
        pins = [(c["designator"], p["designator"], p["connection"], p["net"])
                for c in _parse(s.finish())["connectors"] for p in c["pins"] if p["connection"]]
        self.assertEqual(sorted(pins), [
            ("J3", "1", "W1", "W1"), ("J3", "2", "W1", "W1"),
            ("P3", "1", "W1", "W1"), ("P3", "1", "W1", "W1"),
        ])

    def test_net_that_only_reaches_a_shared_pin_has_a_single_pin(self):
        s = self.split_connector()
        self.share_pin_1(s)
        s.join("W1", "*", 120, 400, 300, 400)
        s.join("W2", "*", 120, 100, 300, 100)
        path = self.write("S.WirDoc", s.finish())
        found = [v["detail"] for v in get_harness_erc_violations(path)["violations"]
                 if v["type"] == "Single Pin Net"]
        self.assertEqual(found, ["Net 'W1' has only 1 connection (P3.1)"])

    def test_open_copy_of_a_shared_pin_has_no_connection(self):
        s = self.split_connector(1)
        self.share_pin_1(s)
        pins = [(p["net"], p["connection"]) for c in _parse(s.finish())["connectors"]
                for p in c["pins"] if (c["designator"], p["designator"]) == ("P3", "1")]
        self.assertEqual(sorted(pins, key=str), [("N1", "W1"), (None, None)])

    def split_connector(self, *wired):
        """A sheet with a two-part P3 (pin 1; pins 2-4) and the given pins wired to J3."""
        s = ConnectedSheet()
        s.split("P3")
        for n in wired:
            y = 450 - 50 * n
            s.join(f"W{n}", f"N{n}", 120, y, 580, y)
        return s

    def test_erc_takes_the_parts_of_a_connector_as_one(self):
        path = self.write("S.WirDoc", self.split_connector(1, 2, 3, 4).finish())
        self.assertEqual(get_harness_erc_violations(path)["violations"], [])

    def test_erc_reports_a_second_connector_of_a_designator_once(self):
        for name in ("One.WirDoc", "Two.WirDoc"):
            self.write(name, self.split_connector(1, 2, 3, 4).finish())
        project = write_prjhar(self.folder / "P.PrjHar", ["One.WirDoc", "Two.WirDoc"], {})
        found = [v["detail"] for v in get_harness_erc_violations(project)["violations"]
                 if v["type"] == "Duplicate Designator" and "P3" in v["detail"]]
        self.assertEqual(len(found), 1, found)
        self.assertIn("One.WirDoc", found[0])
        self.assertIn("Two.WirDoc", found[0])

    def test_erc_pin_shown_by_both_parts(self):
        """A pin of part zero is drawn on every part: wired on one is wired."""
        for wired, expected in (((1, 2, 3, 4), 0), ((2, 3, 4), 1)):
            s = self.split_connector(*wired)
            self.share_pin_1(s)
            parsed = _parse(s.finish())
            shown = [p for c in parsed["connectors"] for p in c["pins"]
                     if c["designator"] == "P3" and p["designator"] == "1"]
            self.assertEqual(len(shown), 2)
            path = self.write("S.WirDoc", s.finish())
            found = [v["detail"] for v in get_harness_erc_violations(path)["violations"]
                     if v["type"] == "Unconnected Pin" and "P3.1 " in v["detail"]]
            self.assertEqual(len(found), expected, found)

    def test_unnamed_wire_broken_over_two_sheets_is_one_net(self):
        halves = broken_wire("A", False), broken_wire("B", True)
        for s in halves:
            _by_name(s.records, "Comment", "Name")["Text"] = "*"
        halves[1].join("W1", "*", 120, 350, 580, 350)
        halves[0].join("W1", "*", 120, 350, 580, 350)  # not broken: another wire
        self.write("One.WirDoc", halves[0].finish())
        self.write("Two.WirDoc", halves[1].finish())
        project = write_prjhar(self.folder / "P.PrjHar", ["One.WirDoc", "Two.WirDoc"], {})
        nets = {
            c["net"]: sorted(f"{p['sheet']} {p['component']}.{p['pin']}" for p in c["pins"])
            for c in get_harness_net_connections(project)
        }
        self.assertEqual(nets, {
            "W9": ["One.WirDoc AP3.1", "Two.WirDoc BJ3.1"],
            "W1 (AW1UID)": ["One.WirDoc AJ3.2", "One.WirDoc AP3.2"],
            "W1 (BW1UID)": ["Two.WirDoc BJ3.2", "Two.WirDoc BP3.2"],
        })
        self.assertEqual(get_harness_nets(project), sorted(nets))
        self.assertEqual(
            [v for v in get_harness_erc_violations(project)["violations"]
             if v["type"] == "Single Pin Net"], [],
        )

    async def test_get_harness_data_filters_and_keeps_the_warning(self):
        s = ConnectedSheet()
        s.signal("A", "P3.1", "J3.1")
        s.connector("P9", "CONN-1P", "CONN_1", 100, 100, "P9UID")
        s.add(RECORD=150, UniqueID="DYN")
        path = str(self.write("S.WirDoc", s.finish()))

        async def read(**arguments):
            return json.loads(await harness_tools.get_harness_data(None, path, **arguments))

        self.assertEqual(len((await read(designators=["P3"]))["logical_signals"]), 1)
        self.assertEqual((await read(designators=["P9"]))["logical_signals"], [])
        narrowed = await read(fields=["wires"])
        self.assertNotIn("logical_signals", narrowed)
        self.assertEqual(narrowed["closed_beta_objects"]["lost_on_save"], ["dynamic_symbol"])


class TestClosedBetaRefusal(WiringTestCase):
    """WiringTestCase replaces the call every tool sends through, so nothing
    here can reach a running Altium."""

    async def test_saving_tools_refuse_to_lose_closed_beta_objects(self):
        path = str(write_wirdoc(self.dir / "Beta.WirDoc", closed_beta_records()))
        self.library(wires="PartNumber,Description,Gauge\nWIRE-22-BK,Hook-up wire,20 AWG\n")
        library = {"dblib_path": str(self.dir / "my.DbLib")}
        calls = {
            "add_harness_wiring": {"wires": [
                {"designator": "W2", "net": "B", "points": [1200, 4000, 5800, 4000]}]},
            "sync_harness_library": library,
            "sync_harness_wires": {"wires_db_path": str(self.dir / "wires.csv")},
            "convert_netlabels_to_text": {},
        }
        for tool, arguments in calls.items():
            with self.subTest(tool):
                self.bridge.reset_mock()
                call = getattr(harness_tools, tool)
                result = json.loads(await call(None, document_path=path, **arguments))
                self.assertFalse(result["success"])
                self.assertIn("1 generic_component", result["error"])
                self.assertIn("allow_closed_beta_loss", result["error"])
                self.bridge.assert_not_called()
                await call(None, document_path=path, **arguments, allow_closed_beta_loss=True)
                self.bridge.assert_called()
