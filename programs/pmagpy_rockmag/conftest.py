"""App tests import the package as top-level ``pmagpy_rockmag`` (see pmagpy_rockmag.py)."""
import os
import sys
import tempfile

import matplotlib
import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(_HERE))                            # programs/
sys.path.insert(0, os.path.dirname(os.path.dirname(_HERE)))           # repo root
matplotlib.use("Agg")

# the PmagPy folder (copies of the examples, contributions downloaded from MagIC) is a temporary
# one: a test run never writes into the user's ~/PmagPy, also when a test clears the setting
import tempfile as _tempfile                                           # noqa: E402
from pmagpy_panel import datasets as _datasets                         # noqa: E402
_PMAGPY_HOME = _tempfile.mkdtemp(prefix="pmagpy_home_test_")
_datasets.DEFAULT_HOME = _PMAGPY_HOME
# ... and the recent list every application shares is a temporary one too: the folders the tests open
# never reach the user's ~/.pmagpy/recent_magic_dirs.json (bound before any application is imported)
_datasets.SHARED_RECENT_FILE = os.path.join(_PMAGPY_HOME, "recent_magic_dirs.json")
os.environ.setdefault("PMAGPY_APPS_OUTPUT", _PMAGPY_HOME)
# keep the test run's loads out of the user's shared recent-directories list
os.environ.setdefault("PMAGPY_ROCKMAG_RECENT",
                      os.path.join(tempfile.mkdtemp(prefix="pmagpy_rockmag_test_"), "recent.json"))


@pytest.fixture(autouse=True)
def no_browser(monkeypatch):
    """The notebook code the views write ends in ``show()``; running it in a test must not open a browser."""
    from pmagpy import rockmag
    monkeypatch.setattr(rockmag, "show", lambda *a, **k: None)
