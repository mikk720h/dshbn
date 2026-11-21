import logging

# Keep expected warnings (e.g. "API unavailable") out of the test output.
_log = logging.getLogger("discrip")
_log.addHandler(logging.NullHandler())
_log.propagate = False
