"""Run fixtures with network disabled and SQLite restricted to a temporary sandbox.

Usage: python tests/run_offline.py [--all]
The project .env and its databases are never used. No real Telegram client is allowed.
"""

import os
from pathlib import Path
import socket
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock


def main():
    if sys.version_info < (3, 11):
        raise SystemExit("Use Python 3.11+ (the project requires tomllib).")
    project = Path(__file__).resolve().parent.parent
    sys.path.insert(0, str(project))
    connect = sqlite3.connect

    def blocked(*args, **kwargs):
        raise RuntimeError("OFFLINE TEST: network/real Telegram access is disabled")

    with tempfile.TemporaryDirectory(prefix="adhoc-offline-") as directory:
        sandbox = Path(directory).resolve()
        os.chdir(sandbox)
        # Nested TemporaryDirectory() calls in existing tests must remain here too.
        tempfile.tempdir = str(sandbox)
        os.environ["TMPDIR"] = str(sandbox)
        os.environ.pop("DATABASE_URL", None)
        os.environ.pop("TIMED_DATABASE_URL", None)
        os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
        sys.dont_write_bytecode = True

        def isolated_connect(database, *args, **kwargs):
            raw = os.fspath(database)
            if raw != ":memory:":
                if raw.startswith("file:"):
                    from urllib.parse import unquote, urlparse
                    target = Path(unquote(urlparse(raw).path)).resolve()
                else:
                    target = Path(raw).resolve()
                if not target.is_relative_to(sandbox):
                    raise RuntimeError(f"OFFLINE TEST: database outside sandbox rejected: {target}")
            return connect(database, *args, **kwargs)

        with mock.patch("sqlite3.connect", side_effect=isolated_connect), \
             mock.patch.object(socket.socket, "connect", side_effect=blocked), \
             mock.patch.object(socket.socket, "connect_ex", side_effect=blocked), \
             mock.patch("socket.create_connection", side_effect=blocked), \
             mock.patch("socket.getaddrinfo", side_effect=blocked), \
             mock.patch("urllib.request.urlopen", side_effect=blocked):
            pattern = "test_*.py" if "--all" in sys.argv else "test_planning_policy.py"
            suite = unittest.defaultTestLoader.discover(str(project / "tests"), pattern=pattern)
            print("Offline fixtures only; SQLite sandbox and network guard enabled.", flush=True)
            result = unittest.TextTestRunner(verbosity=2).run(suite)
        return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
