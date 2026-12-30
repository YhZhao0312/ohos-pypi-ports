import unittest

import apsw
import apsw.sqlite_extra
from apsw.tests.async_meta import get_meta


class APSWTests(unittest.TestCase):
    def setUp(self):
        self.db = apsw.Connection(":memory:")
        self.addCleanup(self.db.close)

    def test_bundled_sqlite(self):
        self.assertEqual(apsw.apsw_version(), "3.53.4.0")
        self.assertTrue(apsw.using_amalgamation)
        self.assertEqual(self.db.execute("SELECT sqlite_version()").get, "3.53.4")

    def test_transaction_rollback(self):
        self.db.execute("CREATE TABLE items(name TEXT UNIQUE)")
        with self.assertRaises(apsw.ConstraintError):
            with self.db:
                self.db.executemany("INSERT INTO items VALUES (?)", [("重复",), ("重复",)])
        self.assertEqual(self.db.execute("SELECT count(*) FROM items").get, 0)

    def test_full_text_search(self):
        self.db.execute("CREATE VIRTUAL TABLE docs USING fts5(body)")
        self.db.executemany("INSERT INTO docs VALUES (?)", [("SQLite wrapper",), ("other",)])
        rows = self.db.execute("SELECT body FROM docs WHERE docs MATCH ?", ("sqlite",))
        self.assertEqual(list(rows), [("SQLite wrapper",)])

    def test_installed_extension(self):
        apsw.sqlite_extra.load(self.db, "testextension")
        self.db.enable_load_extension(False)
        self.assertEqual(self.db.execute("SELECT half(?)", (7,)).get, 3.5)

    def test_installed_async_metadata(self):
        self.assertEqual(get_meta("Connection", "async_run", "function"), "async")
        self.assertEqual(get_meta("Cursor", "description_full", "attribute"), "value")


if __name__ == "__main__":
    unittest.main()
