from discrip.progress import EtaEstimator


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def test_too_early_gives_none():
    c = Clock()
    e = EtaEstimator(clock=c)
    assert e.update(0.0) is None
    c.t += 1
    assert e.update(0.005) is None


def test_steady_rate():
    c = Clock()
    e = EtaEstimator(clock=c)
    e.update(0.10)            # clock starts here, not at 0%
    c.t += 60
    assert abs(e.update(0.20) - 480) < 1e-6   # 10% per minute, 80% left


def test_restarts_when_fraction_drops():
    c = Clock()
    e = EtaEstimator(clock=c)
    e.update(0.0)
    c.t += 100
    e.update(0.9)
    c.t += 5
    assert e.update(0.0) is None             # next title: start over
    c.t += 10
    assert abs(e.update(0.5) - 10) < 1e-6


def test_done_is_zero():
    c = Clock()
    e = EtaEstimator(clock=c)
    e.update(0.0)
    c.t += 10
    assert e.update(1.0) == 0.0


def load_tests(loader, tests, pattern):
    """unittest runs the plain test_ functions here too (not only pytest)."""
    import unittest
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn) and not isinstance(fn, type):
            tests.addTest(unittest.FunctionTestCase(fn))
    return tests
