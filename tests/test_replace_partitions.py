"""``strategy: replace_partitions`` is a known word, needs a table that can do it, and is offered to
people who write the names other tools use."""

import unittest

from olc.authoring import authoring_errors
from olc.models._nested import Materialization


def _doc(**mat):
    return {
        "version": "1.0.0",
        "info": {"title": "Sales", "table_name": "sales"},
        "model": {"fields": [{"name": "day", "type": "date"}]},
        "materialization": mat,
    }


class ReplacePartitions(unittest.TestCase):
    def test_it_is_accepted(self):
        self.assertEqual(authoring_errors(_doc(strategy="replace_partitions", partition_by=["day"])), [])
        Materialization(strategy="replace_partitions", partition_by=["day"], format="delta")

    def test_a_database_target_is_refused(self):
        for more in ({"format": "database", "connection": "env:X", "table": "a.b"}, {"format": "dlt"}):
            with self.assertRaisesRegex(ValueError, "needs a lakehouse table"):
                Materialization(strategy="replace_partitions", partition_by=["day"], **more)

    def test_other_names_for_it_point_here(self):
        for word in ("insert_overwrite", "overwrite_partitions"):
            self.assertIn("`replace_partitions`", " ".join(authoring_errors(_doc(strategy=word))))


if __name__ == "__main__":
    unittest.main()
