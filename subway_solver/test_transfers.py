from collections import defaultdict
from types import SimpleNamespace
import unittest

from transfers import path_for


def proposal(*arcs):
    table = defaultdict(list)
    for i, (a, b, fare) in enumerate(arcs):
        table[a].append({"id": str(i), "from": a, "to": b, "fare": fare,
                         "gateEvent": fare if fare in ("exit", "enter") else None,
                         "timeS": None, "distanceM": None, "mode": "walk"})
    return SimpleNamespace(known=SimpleNamespace(arcs=table))


class TransferTests(unittest.TestCase):
    def test_paid_path_cannot_use_unknown_or_public_passage(self):
        p = proposal(("a", "x", "public"), ("x", "b", "paid"), ("a", "b", "unknown"))
        self.assertIsNone(path_for(p, "a", "b", ()))
        self.assertEqual(path_for(p, "a", "a", ()), [])

    def test_reentry_requires_ordered_exit_and_entry(self):
        p = proposal(("a", "x", "exit"), ("x", "y", "public"), ("y", "b", "enter"))
        self.assertIsNone(path_for(p, "a", "b", ()))
        self.assertEqual([e["id"] for e in path_for(p, "a", "b", ("exit", "enter"))], ["0", "1", "2"])
        self.assertIsNone(path_for(p, "b", "a", ("exit", "enter")))


if __name__ == "__main__":
    unittest.main()
