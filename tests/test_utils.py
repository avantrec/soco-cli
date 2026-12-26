import signal
import unittest

import pytest

from soco_cli import utils
from soco_cli.utils import convert_to_seconds


class ConvertToSeconds(unittest.TestCase):
    def test_colon_separated(self):
        assert convert_to_seconds("00:01:01") == 61
        assert convert_to_seconds("01:30") == 90 * 60
        with self.assertRaises(ValueError):
            convert_to_seconds("")
        assert convert_to_seconds("00:61:65") == (61 * 60) + 65

    def test_hms(self):
        assert convert_to_seconds("12s") == 12
        assert convert_to_seconds("3m") == 3 * 60
        assert convert_to_seconds("2h") == 2 * 60 * 60


class TestExitCleanup:
    @pytest.fixture(autouse=True)
    def no_exit(self, monkeypatch):
        self.calls = []
        monkeypatch.setattr(utils, "INTERACTIVE", False)
        monkeypatch.setattr(utils, "SINGLE_KEYSTROKE", False)
        monkeypatch.setattr(utils, "suspend_sighandling", False)
        monkeypatch.setattr(
            utils.os, "_exit", lambda code: self.calls.append("exit {}".format(code))
        )
        yield
        utils.set_exit_cleanup(None)

    @pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM])
    def test_runs_before_exit(self, sig):
        utils.set_exit_cleanup(lambda: self.calls.append("cleanup"))
        utils.sig_handler(sig, None)
        assert self.calls == ["cleanup", "exit 0"]

    def test_runs_only_once(self):
        utils.set_exit_cleanup(lambda: self.calls.append("cleanup"))
        utils.sig_handler(signal.SIGINT, None)
        utils.sig_handler(signal.SIGINT, None)
        assert self.calls == ["cleanup", "exit 0", "exit 0"]

    def test_second_ctrl_c_during_cleanup_exits(self):
        utils.set_exit_cleanup(lambda: utils.sig_handler(signal.SIGINT, None))
        utils.sig_handler(signal.SIGINT, None)
        assert self.calls == ["exit 0", "exit 0"]

    def test_failing_cleanup_still_exits(self):
        def fail():
            raise RuntimeError("x")

        utils.set_exit_cleanup(fail)
        utils.sig_handler(signal.SIGINT, None)
        assert self.calls == ["exit 0"]

    def test_none_clears_it(self):
        utils.set_exit_cleanup(lambda: self.calls.append("cleanup"))
        utils.set_exit_cleanup(None)
        utils.sig_handler(signal.SIGINT, None)
        assert self.calls == ["exit 0"]


if __name__ == "__main__":
    unittest.main()
