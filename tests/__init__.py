import os

# The suite runs from inside a colony console as often as not: what marks that console's project and session must not
# reach a test's colony, or its commands act as the real project, wherever the test runs them (board.root_of).
for _marker in ("COLONY_PROJECT", "COLONY_CONSOLE"):
    os.environ.pop(_marker, None)

# The person's own colony home (their projects list, settings, every project's state) is never a test's to touch. Named
# here, before any test sets a home of its own, board.home() refuses it for the rest of the run: a test that leaves
# COLONY_BOARD_HOME unset, or a thread still running after its test's home was put back, fails instead of writing there.
if "COLONY_TEST_FORBIDS" not in os.environ:
    from colony import board as _board
    os.environ["COLONY_TEST_FORBIDS"] = str(_board.home())

# Nor are the person's projects: a test board's registry without roots of its own takes the package's projects/
# folder, which holds the person's real projects, so a test's watcher once reloaded an idle console of theirs onto
# the test's Codex setting, twice. Every test process gets an empty folder there instead.
import atexit as _atexit
import shutil as _shutil
import tempfile as _tempfile
from colony import board as _board
_board.PACKAGE_PROJECTS = __import__("pathlib").Path(_tempfile.mkdtemp(prefix="colony-test-projects-"))
_atexit.register(_shutil.rmtree, _board.PACKAGE_PROJECTS, True)

# Nor /tmp's own: a test's console gets its temp folder (TMPDIR, R210), and the daily check sweeps, in a folder of the
# test process's, never the person's projects' scratch.
from colony import maintenance as _maintenance
_maintenance.TEMP = __import__("pathlib").Path(_tempfile.mkdtemp(prefix="colony-test-temp-")) / _maintenance.TEMP.name
_maintenance.WORK = None                                     # in the folder above, not the person's ~/.colony (R380)
_atexit.register(_shutil.rmtree, _maintenance.TEMP.parent, True)
# A test's watcher starts none of it either: the check's thread outlived its test and wrote in the next ones' homes (seen
# Dec 29 on a computer fast enough to meet it). Its own tests call its parts themselves.
_maintenance.daily = lambda: None

# Nor the real Claude, asked where its week is once a test's stands at its limit.
from colony import usage as _usage
_usage._apart = lambda look: None

# Nor a take of a test's project (R300): a hook a test runs starts none, so no background copy outlives its folder.
os.environ["COLONY_MOMENTS"] = "off"


def patience(seconds):
    """A wait a test allows real programs and threads, stretched while the machine is busy (up to four times): the
    suite shares the machine with the live board, its consoles, helpers' test runs and the voice, which takes most
    cores while it reads aloud, and a window that holds on an idle machine ran out on one loaded past its cores."""
    try:
        load = os.getloadavg()[0] / (os.cpu_count() or 1)
    except OSError:
        load = 1.0
    return seconds * min(4.0, max(1.0, load))

# The browser tests drive Classic unless they choose; COLONY_TEST_LAYOUT=workspace runs them all in the other one (R369).
_board.DEFAULT_LAYOUT = os.environ.get("COLONY_TEST_LAYOUT", "classic")
