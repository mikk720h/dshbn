import unittest
from pathlib import Path
from unittest import mock

from discrip import makemkv

FIXTURE = Path(__file__).parent / "fixtures" / "makemkv-alien-1.18.4.txt"


class ScanStepTests(unittest.TestCase):
    def test_steps_add_up(self):
        steps = [["Opening DVD disc", 0.0], ["Processing title sets", 3.0], ["Scanning contents", 10.0],
                 ["Processing title sets", 500.0]]
        self.assertEqual(makemkv.scan_steps(steps, 520.0),
                         "; MakeMKV's steps: Opening DVD disc 00:03 · Processing title sets 00:27 · "
                         "Scanning contents 08:10")
        self.assertEqual(makemkv.scan_steps([], 5.0), "")

    def test_the_scan_log_says_where_the_time_went(self):
        import itertools
        clock = itertools.count(0, 60)              # every call a minute later
        body = FIXTURE.read_text(encoding="utf-8").splitlines()

        def stream(cmd, on_line, **kw):
            on_line('PRGC:5018,0,"Opening DVD disc"')
            on_line('PRGC:5019,0,"Scanning contents"')
            for line in body:
                on_line(line)
            return 0
        tool = mock.Mock()
        tool.cmd.side_effect = lambda *a: list(a)
        with mock.patch.object(makemkv.proc, "stream", side_effect=stream), \
                mock.patch.object(makemkv.time, "monotonic", side_effect=lambda: next(clock)), \
                self.assertLogs("discrip", "DEBUG") as logs:
            info = makemkv.disc_info(tool, "disc:0", 0)
        self.assertTrue(info.titles)
        text = "\n".join(logs.output)
        self.assertIn("MakeMKV's steps: Opening DVD disc 01:00 · Scanning contents", text)
        self.assertRegex(text, r"MakeMKV \(at \d\d:\d\d\): MakeMKV v1.18.4")


if __name__ == "__main__":
    unittest.main()
