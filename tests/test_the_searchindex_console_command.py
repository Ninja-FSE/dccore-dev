"""`searchindex [shrink]`: the console's way to see how much of the search
index is free space, and to shrink it now rather than when it next does so
on its own. The shrink itself is tested in
tests/test_the_search_index_gives_its_free_space_back.py; this checks the
command: the report, the answer to a shrink, and who may run which.

Every bot and file name here is invented.
"""

import os
import sys
import unittest
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import adminchat  # noqa: E402
import list_index  # noqa: E402
import runtime  # noqa: E402

from tests.test_crosslist_search import IndexCase  # noqa: E402


class FakeSession:
    nick = "web:test"
    read_only = False

    def __init__(self):
        self.lines = []

    def send(self, text=""):
        self.lines.append(str(text))


class TheSearchIndexCommand(IndexCase):

    def setUp(self):
        super().setUp()
        self.session = FakeSession()
        # The command runs off the session's thread; here, inline.
        patch = mock.patch.object(adminchat, "_run_detached",
                                  lambda session, label, fn: fn())
        patch.start()
        self.addCleanup(patch.stop)
        names = [f"{n:05d} - Some Track Number {n}.flac" for n in range(20000)]
        self.index("BigBot", *names)
        list_index.drop_bot("BigBot")
        self.index("SomeBot", "01 - The Only Song Left.flac")
        with runtime.list_index_lock:
            conn = list_index._connect()
            conn.execute("INSERT INTO entries (entries) VALUES ('optimize')")
            conn.commit()
            list_index._checkpoint_locked(conn)

    def run_command(self, args):
        with mock.patch("builtins.print"):
            adminchat._cmd_searchindex(self.session, args)
        return self.session.lines

    def test_with_no_word_it_reports_the_size_and_the_free_space(self):
        lines = self.run_command("")

        self.assertEqual(len(lines), 1)
        self.assertIn("Search index:", lines[0])
        self.assertIn("free space", lines[0])
        self.assertIn("searchindex shrink", lines[0])

    def test_shrink_shrinks_and_says_by_how_much(self):
        before = os.path.getsize(list_index._index_path())

        lines = self.run_command("shrink")

        self.assertLess(os.path.getsize(list_index._index_path()), before)
        self.assertTrue(lines[-1].startswith("Shrank the search index from"), lines)
        self.assertFalse(any("[LIST-INDEX]" in line for line in lines), lines)
        self.assertEqual([r["filename"] for r in list_index.search(["song"])],
                         ["01 - The Only Song Left.flac"])

    def test_a_shrink_that_cannot_run_says_why(self):
        with mock.patch.object(list_index, "_free_disk_bytes", return_value=0):
            lines = self.run_command("shrink")

        self.assertTrue(any("free some disk" in line for line in lines), lines)
        self.assertIn("was not shrunk", lines[-1])

    def test_another_word_gets_the_usage(self):
        lines = self.run_command("now")

        self.assertEqual(lines, ["Usage: searchindex [shrink]"])

    def test_it_is_in_the_command_list(self):
        self.assertIn("searchindex", adminchat.COMMANDS)

    def test_a_read_only_session_may_look_but_not_shrink(self):
        self.session.read_only = True
        with mock.patch("console_settings.refused_read_only"):
            self.assertFalse(adminchat._refused_read_only(self.session, "searchindex", ""))
            self.assertTrue(adminchat._refused_read_only(self.session, "searchindex", "shrink"))


if __name__ == "__main__":
    unittest.main()
