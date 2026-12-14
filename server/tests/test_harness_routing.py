"""Tests for harness_routing: Altium's assignment of wires to layout bundles
(HarnessBundlesContentCollector). Synthetic graphs only."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from harness_routing import alnum_compare, route_wires  # noqa: E402


def layout(bundles, held, wires, cables=(), splices=None, twists=(), shields=(), ncs=()):
    """bundles: uid -> (cp1, cp2, length[, index]); held: cp -> [(obj, pins or None)]."""
    cps = []
    for uid, (a, b, *_rest) in bundles.items():
        for cp in (a, b):
            if cp not in cps:
                cps.append(cp)
    for cp in held:
        if cp not in cps:
            cps.append(cp)
    return route_wires(
        cp_order=cps,
        cp_bundles={cp: [u for u, (a, b, *_r) in bundles.items() if cp in (a, b)] for cp in cps},
        cp_held=held,
        bundles={
            u: {"end1": a, "end2": b, "length": ln, "index": rest[0] if rest else i}
            for i, (u, (a, b, ln, *rest)) in enumerate(bundles.items())
        },
        wires=[{"twists": [], "shields": [], "via": [], **w} for w in wires],
        cables=list(cables),
        splices=splices or {},
        twists=list(twists),
        shields=list(shields),
        no_connects=set(ncs),
    )


def route(result, uid):
    r = result["routes"].get(uid)
    return list(r.bundles) if r else None


class AlnumTest(unittest.TestCase):
    def test_numbers_compare_as_numbers(self):
        names = ["W10", "W2", "w1", "W1"]
        from functools import cmp_to_key

        self.assertEqual(sorted(names, key=cmp_to_key(alnum_compare)), ["w1", "W1", "W2", "W10"])
        self.assertLess(alnum_compare("W02", "W10"), 0)


class RoutingTest(unittest.TestCase):
    def test_shortest_route_then_document_index(self):
        # A-B directly (B1) or over C (B2 + B3), same total length: the lower index sum wins
        res = layout(
            {"B1": ("A", "B", 20, 10), "B2": ("A", "C", 10, 1), "B3": ("C", "B", 10, 2)},
            {"A": [("J1", ["J1.1"])], "B": [("NC1", None)]},
            [{"uid": "W1", "name": "W1", "end1": "J1.1", "end2": "NC1"}],
        )
        self.assertEqual(route(res, "W1"), ["B2", "B3"])

    def test_wire_inside_one_connection_point_takes_its_shortest_bundle(self):
        res = layout(
            {"B1": ("A", "B", 50), "B2": ("A", "C", 30)},
            {"A": [("J1", ["J1.1"]), ("SP1", None)]},
            [{"uid": "W1", "name": "W1", "end1": "J1.1", "end2": "SP1"}],
        )
        self.assertEqual(route(res, "W1"), ["B2"])

    def test_pin_held_by_two_points_uses_either(self):
        res = layout(
            {"B1": ("A", "C", 50), "B2": ("B", "C", 10)},
            {"A": [("J1", ["J1.1"])], "B": [("J1", ["J1.1"])], "C": [("NC1", None)]},
            [{"uid": "W1", "name": "W1", "end1": "J1.1", "end2": "NC1"}],
        )
        self.assertEqual(route(res, "W1"), ["B2"])

    def test_route_through_another_point_of_the_same_end_is_refused(self):
        # J1.1 held by A and B; A-B-C would pass B, which holds the same end
        res = layout(
            {"B1": ("A", "B", 1), "B2": ("B", "C", 100)},
            {"A": [("J1", ["J1.1"])], "B": [("J1", ["J1.1"])], "C": [("NC1", None)]},
            [{"uid": "W1", "name": "W1", "end1": "J1.1", "end2": "NC1"}],
        )
        self.assertEqual(route(res, "W1"), ["B2"])

    def test_splice_neighbour_prefers_a_route_ending_where_the_routed_one_ends(self):
        # W1: J1 (A) -> SP1 held by both D and E. W1 is routed first (fewer routes),
        # W2 then prefers the point W1 ends at even though the other is shorter
        res = layout(
            {"B1": ("A", "D", 10), "B2": ("A", "E", 20), "B3": ("D", "F", 50), "B4": ("E", "F", 5)},
            {"A": [("J1", ["J1.1"])], "D": [("SP1", None)], "E": [("SP1", None)],
             "F": [("J2", ["J2.1"])]},
            [{"uid": "W1", "name": "W1", "end1": "J1.1", "end2": "SP1"},
             {"uid": "W2", "name": "W2", "end1": "SP1", "end2": "J2.1"}],
            splices={"SP1": ["W1", "W2"]},
        )
        self.assertEqual(route(res, "W1"), ["B1"])
        self.assertEqual(route(res, "W2"), ["B3"])

    def test_twisted_wires_sharing_no_bundle_are_not_routed(self):
        res = layout(
            {"B1": ("A", "B", 10), "B2": ("A", "C", 10)},
            {"A": [("J1", ["J1.1", "J1.2"])], "B": [("NC1", None)], "C": [("NC2", None)]},
            [{"uid": "W1", "name": "W1", "end1": "J1.1", "end2": "NC1", "twists": ["T1"]},
             {"uid": "W2", "name": "W2", "end1": "J1.2", "end2": "NC2", "twists": ["T1"]}],
            twists=[{"uid": "T1", "designator": "TW1", "wire_uids": ["W1", "W2"]}],
        )
        self.assertIsNone(route(res, "W1"))
        self.assertEqual(res["reasons"]["W1"], "associates")

    def test_twist_on_another_sheet_with_the_same_designator_is_related(self):
        res = layout(
            {"B1": ("A", "B", 10), "B2": ("A", "C", 10)},
            {"A": [("J1", ["J1.1", "J1.2"])], "B": [("NC1", None)], "C": [("NC2", None)]},
            [{"uid": "W1", "name": "W1", "end1": "J1.1", "end2": "NC1", "twists": ["T1"]},
             {"uid": "W2", "name": "W2", "end1": "J1.2", "end2": "NC2", "twists": []}],
            twists=[{"uid": "T1", "designator": "TW1", "wire_uids": ["W1"]},
                    {"uid": "T2", "designator": "tw1", "wire_uids": ["W2"]}],
        )
        self.assertIsNone(route(res, "W1"))

    def test_cable_is_routed_first_and_its_wires_follow(self):
        # alone, W1 would take the short B1; its cable's other wire needs B2 + B3
        res = layout(
            {"B1": ("A", "B", 10), "B2": ("A", "C", 10), "B3": ("C", "B", 10)},
            {"A": [("J1", ["J1.1", "J1.2"])], "B": [("J2", ["J2.1", "J2.2"])],
             "C": [("SP1", None)]},
            [{"uid": "W1", "name": "W1", "end1": "J1.1", "end2": "J2.1"},
             {"uid": "W2", "name": "W2", "end1": "J1.2", "end2": "J2.2"}],
            cables=[{"uid": "C1", "designator": "CB1", "wire_uids": ["W1", "W2"],
                     "via": ["B3"]}],
        )
        self.assertEqual(route(res, "C1"), ["B2", "B3"])
        self.assertEqual(route(res, "W1"), ["B2", "B3"])
        self.assertEqual(res["lines"]["C1"].name, "CB1 (W1, W2)")

    def test_shield_pin_wire_takes_a_route_of_the_shielded_wires(self):
        res = layout(
            {"B1": ("A", "B", 10), "B2": ("A", "C", 5)},
            {"A": [("J1", ["J1.1", "J1.9"])], "B": [("J2", ["J2.1"])], "C": [("NC1", None)]},
            [{"uid": "W1", "name": "W1", "end1": "J1.1", "end2": "J2.1", "shields": ["S1"]},
             {"uid": "WD", "name": "WD", "end1": "J1.9", "end2": "S1"}],
            shields=[{"uid": "S1", "designator": "SH1", "wire_uids": ["W1"]}],
        )
        self.assertEqual(route(res, "WD"), ["B1"])

    def test_assigned_bundle_and_unrouted_reason(self):
        res = layout(
            {"B1": ("A", "B", 10), "B2": ("A", "C", 10), "B3": ("C", "B", 10), "B9": ("X", "Y", 1)},
            {"A": [("J1", ["J1.1"])], "B": [("NC1", None)]},
            [{"uid": "W1", "name": "W1", "end1": "J1.1", "end2": "NC1", "via": ["B3"]},
             {"uid": "W2", "name": "W2", "end1": "J1.1", "end2": "NC1", "via": ["B9"]}],
        )
        self.assertEqual(route(res, "W1"), ["B2", "B3"])
        self.assertIsNone(route(res, "W2"))
        self.assertEqual(res["reasons"]["W2"], "assigned")


if __name__ == "__main__":
    unittest.main()
