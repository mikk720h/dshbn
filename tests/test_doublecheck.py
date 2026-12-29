"""Double check in the episode review: is a left-out title perhaps the real episode?"""

import unittest
from unittest import mock

from discrip import doublecheck as dc
from discrip.robot import AP_DURATION, AP_TYPE, Stream, Title
from discrip.series import EpisodePlan, Session
from tests.test_gui import HAVE_QT

if HAVE_QT:
    from PySide6.QtWidgets import QApplication, QMessageBox

    from discrip.gui.dialogs import EpisodeReviewDialog

SEASON = [56, 55, 53, 57, 54, 56, 55, 54, 49, 53]              # The Tudors, season 1


def plan(tid, clock, episode=None, subs=2, rate="25", note="guess: disc order"):
    m, s = map(int, clock.split(":"))
    streams = [Stream(0, {AP_TYPE: "Video", 21: rate}), Stream(1, {AP_TYPE: "Audio"})] \
        + [Stream(2 + i, {AP_TYPE: "Subtitles"}) for i in range(subs)]
    return EpisodePlan(Title(tid, {AP_DURATION: f"{m // 60}:{m % 60:02d}:{s:02d}"}, streams), episode is not None, 1,
                       episode, kind="episode" if episode else "extra", note=note if episode else "possible episode")


def tudors(ninth="46:54", left="48:40", **kw):
    return [plan(1, "51:30", 8), plan(2, ninth, 9), plan(3, "50:14", 10), plan(4, left, **kw), plan(5, "5:19")]


class DoubleCheckTests(unittest.TestCase):
    def test_the_right_ones_are_ticked(self):
        r = dc.check(tudors(), SEASON, 1)
        self.assertEqual(r.verdict, dc.OK, r)
        self.assertTrue(r.pal)
        self.assertEqual([p.title.id for p, _ in r.others], [4])         # the short clips aren't worth a word
        self.assertIn("none of the episodes", r.others[0][1])

    def test_the_extra_is_ticked_instead_of_the_episode(self):
        r = dc.check(tudors(ninth="48:40", left="46:54"), SEASON, 1)
        self.assertEqual(r.verdict, dc.LOOK)
        self.assertEqual([x.plan.code for x in r.rows if x.why], ["S01E09"])
        self.assertIn("title 4", r.rows[1].why)
        self.assertIn("S01E09", r.headline)

    def test_an_ntsc_disc_is_not_taken_for_a_fast_one(self):
        p = [plan(1, "53:50", 8, rate="29.97"), plan(2, "49:05", 9, rate="29.97"), plan(3, "52:40", 10, rate="29.97")]
        r = dc.check(p, SEASON, 1)
        self.assertEqual((r.verdict, r.pal), (dc.OK, False))

    def test_lengths_that_cannot_tell(self):
        p = [plan(1, "22:01", 1), plan(2, "22:05", 2), plan(3, "22:03")]
        self.assertEqual(dc.check(p, [22, 22], 1).verdict, dc.UNKNOWN)
        self.assertEqual(dc.check(p, [], 1).verdict, dc.UNKNOWN)
        self.assertEqual(dc.check([plan(3, "22:03")], [22], 1).verdict, dc.UNKNOWN)

    def test_a_ticked_title_without_subtitles(self):
        p = [plan(1, "51:30", 8), plan(2, "46:54", 9, subs=0), plan(3, "50:14", 10)]
        r = dc.check(p, SEASON, 1)
        self.assertEqual(r.verdict, dc.LOOK)
        self.assertIn("no subtitle tracks", r.rows[1].why)
        self.assertIn("extra is often like that", dc.check(tudors(subs=0), SEASON, 1).others[0][1])

    def test_far_off_and_double_episodes(self):
        self.assertIn("shorter", dc.check([plan(1, "30:00", 8)], SEASON, 1).rows[0].why)
        double = plan(1, "98:40", 9)
        double.episode_last = 10
        self.assertEqual(dc.check([double], SEASON, 1).verdict, dc.OK)

    def test_the_window_text(self):
        text = dc.html(dc.check(tudors(ninth="48:40", left="46:54"), SEASON, 1))
        self.assertIn("Title 4", text)
        self.assertIn("4% faster", text)

    @unittest.skipUnless(HAVE_QT, "PySide6 not installed")
    def test_the_button_changes_nothing(self):
        app = QApplication.instance() or QApplication([])
        s = Session("The Tudors", 1)
        s.episode_runtimes = SEASON
        plans, seen = tudors(), []
        d = EpisodeReviewDialog(plans, "The Tudors", "{show} {episode}", 8, s)
        with mock.patch.object(QMessageBox, "exec", lambda box: seen.append(box.text())):
            d.check_btn.click()
        self.assertIn("Everything fits", seen[0])
        self.assertEqual([(p.title.id, p.include) for p in plans],
                         [(1, True), (2, True), (3, True), (4, False), (5, False)])
        d.deleteLater()
        app.processEvents()


if __name__ == "__main__":
    unittest.main()
