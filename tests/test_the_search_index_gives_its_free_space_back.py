"""The search index gives back the space its own rewriting leaves free.

SQLite never shrinks a file: a page a DELETE frees is kept for later writes,
and this index deletes and re-inserts a list on every refetch. A live bot's
index measured 26.7 GB with two thirds of it free pages. compact() copies the
live pages into a fresh file and puts it in place - while the filter keeps
answering - and a write that leaves enough free space behind starts it.

Every bot and file name here is invented.
"""

import os
import sys
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import list_index  # noqa: E402
import runtime  # noqa: E402

from tests.test_crosslist_search import IndexCase  # noqa: E402


class CompactionCase(IndexCase):

    def setUp(self):
        super().setUp()
        self.logged = []
        # Nothing here runs a compaction unless the test says so.
        self.patch(list_index, "COMPACT_MIN_FREE_BYTES", 1 << 62)
        self.patch(list_index, "_next_compact_at", 0.0)

    def patch(self, obj, name, value):
        old = getattr(obj, name)
        setattr(obj, name, value)
        self.addCleanup(setattr, obj, name, old)

    def path(self):
        return list_index._index_path()

    def fill_and_empty(self):
        """A large list indexed and dropped again: free pages behind, the way
        a refetch and a forgotten bot leave them."""
        self.index("SomeBot", "01 - The Only Song Left.flac")
        self.index("OtherBot", "02 - Another Song.flac")
        names = [f"{n:05d} - Some Track Number {n}.flac" for n in range(20000)]
        self.index("BigBot", *names)
        list_index.drop_bot("BigBot")
        # A delete only adds tombstones to FTS5's index; the pages come free
        # when its segments are merged, which a live index does as it is
        # written and this does at once.
        with runtime.list_index_lock:
            conn = list_index._connect()
            conn.execute("INSERT INTO entries (entries) VALUES ('optimize')")
            conn.commit()
            list_index._checkpoint_locked(conn)

    def figures(self):
        with runtime.list_index_lock:
            return list_index._space_figures(list_index._connect())

    def compact(self, **kwargs):
        return list_index.compact(log=self.logged.append, **kwargs)


class CompactingGivesTheSpaceBack(CompactionCase):

    def test_the_file_shrinks_and_answers_as_before(self):
        self.fill_and_empty()
        before = os.path.getsize(self.path())
        self.assertGreater(self.figures()[2], 0)

        given_back = self.compact(force=True)

        self.assertGreater(given_back, 0, self.logged)
        self.assertLess(os.path.getsize(self.path()), before)
        self.assertEqual(self.figures()[2], 0)
        self.assertFalse(os.path.exists(self.path() + ".compact"))
        self.assertEqual(
            sorted(r["filename"] for r in list_index.search(["song"])),
            ["01 - The Only Song Left.flac", "02 - Another Song.flac"])

    def test_the_dead_rows_fts5_still_holds_are_left_behind_too(self):
        """Every list forgotten: no row left, and no page free either - the
        deletes are tombstones in FTS5's own index. A copy of the pages would
        have kept all of it; the index built again holds nothing."""
        names = [f"{n:05d} - Some Track Number {n}.flac" for n in range(20000)]
        self.index("BigBot", *names)
        list_index.drop_bot("BigBot")
        before = os.path.getsize(self.path())

        self.assertGreater(self.compact(force=True), 0, self.logged)

        self.assertLess(os.path.getsize(self.path()), before / 4)
        self.assertEqual(list_index.search(["track"]), [])

    def test_folders_and_the_original_names_come_along(self):
        import list as list_mod
        rows = list_mod.entries_to_filelist_rows(
            [{"filename": "Cafe\u0301 Song.flac", "size": "4.00MB",
              "folder": "D:\\Some Folder\\"}], "CafeBot")
        list_index.index_bot_list("CafeBot", rows)
        self.fill_and_empty()

        self.compact(force=True)

        found = [r for r in list_index.search(["cafe"]) if r["bot"] == "cafebot"]
        self.assertEqual(found, [{"bot": "cafebot", "filename": "Cafe\u0301 Song.flac",
                                  "folder": "D:\\Some Folder\\", "size": "4.00MB"}])

    def test_the_index_is_still_written_to_after_it(self):
        self.fill_and_empty()
        self.compact(force=True)

        self.index("ThirdBot", "03 - A Later Song.flac")

        self.assertEqual([r["filename"] for r in list_index.search(["later"])],
                         ["03 - A Later Song.flac"])
        with runtime.list_index_lock:
            mode = list_index._connect().execute("PRAGMA journal_mode").fetchone()[0]
        self.assertEqual(mode.lower(), "wal")

    def test_an_index_with_little_free_space_is_left_alone(self):
        self.fill_and_empty()
        before = os.path.getsize(self.path())

        self.assertEqual(self.compact(), 0)

        self.assertEqual(os.path.getsize(self.path()), before)

    def test_a_copy_left_by_a_killed_process_is_removed(self):
        self.fill_and_empty()
        with open(self.path() + ".compact", "wb") as f:
            f.write(b"half a copy")

        self.assertGreater(self.compact(force=True), 0)

        self.assertFalse(os.path.exists(self.path() + ".compact"))


class ItNeverLosesAWrite(CompactionCase):

    def test_a_list_indexed_during_the_copy_drops_the_copy(self):
        self.fill_and_empty()
        before = os.path.getsize(self.path())
        real_copy = list_index._copy_into

        def copy_then_a_fetch_completes(path, target):
            real_copy(path, target)
            self.index("LateBot", "04 - Fetched Meanwhile.flac")

        self.patch(list_index, "_copy_into", copy_then_a_fetch_completes)

        self.assertEqual(self.compact(force=True), 0)

        self.assertEqual(os.path.getsize(self.path()), before)
        self.assertFalse(os.path.exists(self.path() + ".compact"))
        self.assertEqual([r["filename"] for r in list_index.search(["meanwhile"])],
                         ["04 - Fetched Meanwhile.flac"])
        self.assertTrue(any("tried again later" in m for m in self.logged), self.logged)

    def test_no_room_on_the_disk_copies_nothing(self):
        self.fill_and_empty()
        before = os.path.getsize(self.path())
        copies = []
        self.patch(list_index, "_free_disk_bytes", lambda folder: 0)
        self.patch(list_index, "_copy_into", lambda *a: copies.append(a))

        self.assertEqual(self.compact(force=True), 0)

        self.assertEqual(copies, [])
        self.assertEqual(os.path.getsize(self.path()), before)
        self.assertTrue(any("free some disk" in m for m in self.logged), self.logged)

    def test_an_index_of_dead_rows_asks_only_for_what_it_holds(self):
        """The old file's live pages are FTS5's dead rows too; asking for
        that much kept a bot with 0 rows in 8.2 GB from compacting."""
        names = [f"{n:05d} - Some Track Number {n}.flac" for n in range(20000)]
        self.index("BigBot", *names)
        list_index.drop_bot("BigBot")
        reserve = list_index.COMPACT_DISK_RESERVE_BYTES
        self.patch(list_index, "_free_disk_bytes", lambda folder: reserve + 1)

        self.assertGreater(self.compact(force=True), 0, self.logged)

    def test_the_disk_running_out_mid_build_stops_it(self):
        self.fill_and_empty()
        names = [f"{n:05d} - Some Kept Number {n}.flac" for n in range(5000)]
        self.index("KeptBot", *names)
        before = os.path.getsize(self.path())
        asked = []

        def free_until_the_build_starts(folder):
            asked.append(folder)
            return 1 << 50 if len(asked) == 1 else 0

        self.patch(list_index, "_free_disk_bytes", free_until_the_build_starts)

        self.assertEqual(self.compact(force=True), 0)

        self.assertGreater(len(asked), 1)
        self.assertEqual(os.path.getsize(self.path()), before)
        self.assertFalse(os.path.exists(self.path() + ".compact"))
        self.assertEqual(len(list_index.search(["kept"], limit=10000)), list_index.MAX_SEARCH_LIMIT)
        self.assertTrue(any("Stopped shrinking" in m for m in self.logged), self.logged)

    def test_a_failed_copy_leaves_the_index_as_it_was(self):
        self.fill_and_empty()
        before = os.path.getsize(self.path())

        def copy_fails(path, target):
            with open(target, "wb") as f:
                f.write(b"partial")
            raise OSError("disk full")

        self.patch(list_index, "_copy_into", copy_fails)

        self.assertEqual(self.compact(force=True), 0)

        self.assertEqual(os.path.getsize(self.path()), before)
        self.assertFalse(os.path.exists(self.path() + ".compact"))
        self.assertEqual(len(list_index.search(["song"])), 2)


class AWriteStartsIt(CompactionCase):

    def test_a_write_finding_enough_free_space_compacts_in_the_background(self):
        self.fill_and_empty()
        self.patch(list_index, "COMPACT_MIN_FREE_BYTES", 0)
        self.patch(list_index, "_compact_thread", None)

        list_index.drop_bot("SomeBot")

        thread = list_index._compact_thread
        self.assertIsNotNone(thread)
        thread.join(timeout=60)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.figures()[2], 0)
        self.assertEqual([r["filename"] for r in list_index.search(["song"])],
                         ["02 - Another Song.flac"])

    def test_a_start_holding_no_list_still_looks(self):
        """The startup backfill finishing is what looks at a file grown
        before - and an operator who forgot every list holds none."""
        self.fill_and_empty()
        list_index.close()
        self.patch(list_index, "COMPACT_MIN_FREE_BYTES", 0)
        self.patch(list_index, "_compact_thread", None)

        list_index.backfill_in_background({}, log=self.logged.append).join(timeout=60)

        thread = list_index._compact_thread
        self.assertIsNotNone(thread)
        thread.join(timeout=60)
        self.assertEqual(self.figures()[2], 0)

    def test_not_again_before_the_retry_time(self):
        self.patch(list_index, "COMPACT_MIN_FREE_BYTES", 0)
        self.patch(list_index, "_next_compact_at", float("inf"))
        self.patch(list_index, "_compact_thread", None)

        self.fill_and_empty()

        self.assertIsNone(list_index._compact_thread)

    def test_the_thresholds(self):
        self.patch(list_index, "COMPACT_MIN_FREE_BYTES", 1000)
        self.patch(list_index, "COMPACT_MIN_FREE_FRACTION", 0.25)
        self.assertTrue(list_index.worth_compacting(100, 40, 10))
        self.assertFalse(list_index.worth_compacting(100, 41, 10))   # under a quarter
        self.assertFalse(list_index.worth_compacting(10, 40, 10))    # under the bytes
        self.assertFalse(list_index.worth_compacting(100, 0, 0))


if __name__ == "__main__":
    unittest.main()
