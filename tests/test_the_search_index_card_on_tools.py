"""The Tools page's "Shrink the search index" card: the same shrink as the
console's `searchindex shrink`, behind two routes - a GET for the size, the
free space and how the last shrink ended, and a POST that starts one.

The shrink itself is tested in
tests/test_the_search_index_gives_its_free_space_back.py; this checks the
wiring, the login gate and what the page is given to say.

Every bot and file name here is invented.
"""

import io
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
import webserver  # noqa: E402

from tests.test_crosslist_search import IndexCase  # noqa: E402


def read(*parts):
    with io.open(os.path.join(REPO_ROOT, *parts), encoding="utf-8") as handle:
        return handle.read()


class WithFreeSpace(IndexCase):

    def setUp(self):
        super().setUp()
        names = [f"{n:05d} - Some Track Number {n}.flac" for n in range(20000)]
        self.index("BigBot", *names)
        list_index.drop_bot("BigBot")
        self.index("SomeBot", "01 - The Only Song Left.flac")
        with runtime.list_index_lock:
            conn = list_index._connect()
            conn.execute("INSERT INTO entries (entries) VALUES ('optimize')")
            conn.commit()
            list_index._checkpoint_locked(conn)

    def shrink_and_wait(self):
        with mock.patch("builtins.print"):
            started = list_index.shrink_in_background(log=lambda _m: None)
            list_index._compact_thread.join(timeout=60)
        return started


class TheFigures(WithFreeSpace):

    def test_size_free_space_and_nothing_running(self):
        f = list_index.space_figures()

        self.assertTrue(f["available"])
        self.assertGreater(f["size"], 0)
        self.assertGreater(f["free"], 0)
        self.assertGreater(f["free_share"], 0)
        self.assertFalse(f["shrinking"])
        self.assertIsNone(f["last"])

    def test_a_shrink_leaves_its_result_and_the_numbers(self):
        before = list_index.space_figures()["size"]

        self.assertTrue(self.shrink_and_wait())

        last = list_index.space_figures()["last"]
        self.assertEqual(last["result"], "shrunk")
        self.assertLess(last["after"], last["before"])
        self.assertLessEqual(last["before"], before)
        self.assertIn("at", last)

    def test_no_room_is_a_result_with_its_numbers(self):
        with mock.patch.object(list_index, "_free_disk_bytes", return_value=0):
            self.shrink_and_wait()

        last = list_index.space_figures()["last"]
        self.assertEqual(last["result"], "no_disk")
        self.assertEqual(last["disk_free"], 0)
        self.assertGreater(last["needed"], 0)

    def test_a_second_start_while_one_runs_is_refused(self):
        with list_index._compact_lock:
            self.assertTrue(list_index.space_figures()["shrinking"])
            self.assertFalse(list_index.shrink_in_background())

    def test_the_console_report_reads_the_same_figures(self):
        line = list_index.space_report()
        self.assertIn("Search index:", line)
        self.assertIn("free space", line)


@unittest.skipUnless(webserver.HAVE_FLASK, "Flask not installed")
class TheRoutes(WithFreeSpace):

    def setUp(self):
        super().setUp()
        from tests.test_webserver import WEBUI_TEST_PASSWORD, log_in_test_client
        self.set_config(ADMIN_PASSWORD_HASH=adminchat.make_password_hash(
            WEBUI_TEST_PASSWORD, iterations=1000))
        self.client = webserver.create_app().test_client()
        self.log_in = lambda: log_in_test_client(self.client)

    def test_the_get_answers_the_figures(self):
        self.log_in()

        resp = self.client.get("/api/tools/search-index")

        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.get_json()["available"])
        self.assertGreater(resp.get_json()["free"], 0)

    def test_the_post_starts_a_shrink(self):
        self.log_in()
        with mock.patch.object(list_index, "shrink_in_background", return_value=True) as start:
            resp = self.client.post("/api/tools/search-index/shrink", json={})

        self.assertEqual(resp.status_code, 202)
        start.assert_called_once_with()

    def test_one_already_running_is_a_conflict(self):
        self.log_in()
        with mock.patch.object(list_index, "shrink_in_background", return_value=False):
            resp = self.client.post("/api/tools/search-index/shrink", json={})

        self.assertEqual(resp.status_code, 409)

    def test_not_logged_in_starts_nothing(self):
        with mock.patch.object(list_index, "shrink_in_background") as start:
            resp = self.client.post("/api/tools/search-index/shrink", json={})

        self.assertEqual(resp.status_code, 401)
        start.assert_not_called()


class ThePage(unittest.TestCase):

    def test_the_card_is_on_tools_with_its_button_and_lines(self):
        html = read("web", "index.html")
        tools = html.split('id="view-tools"', 1)[1].split('<section class="view"', 1)[0]
        for element in ('id="search-index-run-btn"', 'id="search-index-size"',
                        'id="search-index-status"'):
            self.assertIn(element, tools, element)

    def test_the_script_loads_it_with_tools_and_posts_the_shrink(self):
        js = read("web", "app.js")
        self.assertIn('if (name === "tools") { loadSearchIndex(); }', js)

    def test_its_poll_stops_when_tools_is_left(self):
        js = read("web", "app.js")
        body = js.split("function searchIndexTick", 1)[1].split("\n  }\n", 1)[0]
        self.assertIn('if (state.active !== "tools" || document.hidden) { stopSearchIndexPolling(); return; }', body)
        self.assertIn("setInterval(searchIndexTick, 2000)", js)
        self.assertIn('postJson("/api/tools/search-index/shrink", {})', js)
        self.assertIn('fetchJson("/api/tools/search-index")', js)

    def test_every_result_the_server_gives_has_words(self):
        js = read("web", "app.js")
        body = js.split("function describeLastShrink", 1)[1].split("\n  }\n", 1)[0]
        for result in ("shrunk", "no_disk", "disk_ran_out", "written_meanwhile",
                       "filling", "open_elsewhere", "unavailable"):
            self.assertIn(f'case "{result}":', body, result)
        source = read("src", "list_index.py")
        import re
        recorded = set(re.findall(r'_record\("(\w+)"', source))
        self.assertEqual(recorded - {"failed"},
                         {"shrunk", "no_disk", "disk_ran_out", "written_meanwhile",
                          "filling", "open_elsewhere", "unavailable"})


if __name__ == "__main__":
    unittest.main()
