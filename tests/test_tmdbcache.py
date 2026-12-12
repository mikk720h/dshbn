import os
import time
import unittest
from unittest import mock

from discrip import thediscdb


class TmdbCacheTests(unittest.TestCase):
    URL = "https://api.themoviedb.org/3/search/movie?api_key=k&query=Alien"

    def setUp(self):
        for p in thediscdb.tmdb_cache_dir().glob("*"):
            p.unlink()
        self.calls = []

    def download(self, body=b'{"results": []}', fail=False):
        def fetch(url, data, headers, timeout):
            self.calls.append(url)
            if fail:
                raise OSError("TMDB is down")
            return body
        return mock.patch.object(thediscdb, "_download", side_effect=fetch)

    def test_second_lookup_asks_tmdb_nothing(self):
        with self.download(b'{"results": [1]}'):
            a = thediscdb._urllib_fetch(self.URL, None, {}, 10)
            b = thediscdb._urllib_fetch(self.URL.replace("api_key=k", "api_key=other"), None, {}, 10)
        self.assertEqual((a, b, len(self.calls)), (b'{"results": [1]}', b'{"results": [1]}', 1))

    def test_old_answer_is_asked_again_and_used_when_tmdb_is_down(self):
        with self.download(b'{"v": 1}'):
            thediscdb._urllib_fetch(self.URL, None, {}, 10)
        path = thediscdb._tmdb_cache_file(self.URL)
        old = time.time() - (thediscdb.TMDB_FRESH_DAYS + 1) * 86400
        os.utime(path, (old, old))
        with self.download(fail=True):
            self.assertEqual(thediscdb._urllib_fetch(self.URL, None, {}, 10), b'{"v": 1}')
        self.assertEqual(len(self.calls), 2)                                  # it did try TMDB first
        with self.download(b'{"v": 2}'):
            self.assertEqual(thediscdb._urllib_fetch(self.URL, None, {}, 10), b'{"v": 2}')

    def test_nothing_kept_when_down_and_never_seen(self):
        with self.download(fail=True), self.assertRaises(OSError):
            thediscdb._urllib_fetch(self.URL, None, {}, 10)

    def test_only_tmdb_get_answers_are_kept(self):
        with self.download(b"not json"):
            thediscdb._urllib_fetch(self.URL, None, {}, 10)
            thediscdb._urllib_fetch(self.URL, None, {}, 10)                   # broken answer: not kept
            thediscdb._urllib_fetch("https://thediscdb.com/graphql", b"{}", {}, 10)
            thediscdb._urllib_fetch("https://thediscdb.com/graphql", b"{}", {}, 10)
        self.assertEqual(len(self.calls), 4)
        self.assertFalse(list(thediscdb.tmdb_cache_dir().glob("*.json")))


if __name__ == "__main__":
    unittest.main()
