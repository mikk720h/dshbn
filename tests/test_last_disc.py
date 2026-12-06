"""The box set's last disc: a small warning when the season doesn't end where TMDB/IMDb says."""

import unittest

from discrip.series import Session, last_disc_warning


def session(known: int, ripped: list[int]) -> Session:
    s = Session("Heroes", 3)
    s.episode_titles = {str(n): f"Episode {n}" for n in range(1, known + 1)}
    s.record_disc("a", "HEROES_S3_D1", ripped[: len(ripped) // 2], 1)
    s.record_disc("b", "HEROES_S3_D6", ripped[len(ripped) // 2:], 6)
    return s


class LastDiscWarningTests(unittest.TestCase):
    def test_season_ends_on_the_last_disc(self):
        self.assertEqual(last_disc_warning(session(25, list(range(1, 26)))), "")

    def test_last_disc_ends_short(self):
        text = last_disc_warning(session(25, list(range(1, 24))))
        self.assertIn("ends at episode 23", text)
        self.assertIn("2 episodes short", text)

    def test_one_episode_too_many(self):
        text = last_disc_warning(session(25, list(range(1, 27))))
        self.assertIn("one episode too many", text)

    def test_unknown_season_length_says_nothing(self):
        s = session(0, list(range(1, 10)))
        self.assertEqual(last_disc_warning(s), "")


if __name__ == "__main__":
    unittest.main()
