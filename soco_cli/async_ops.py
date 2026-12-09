"""Tracking of running async processes, shared by the HTTP API and MCP servers."""

import sys
from os import kill
from signal import SIGINT
from typing import Optional


def _kill(pid: int, sig: int) -> None:
    # Resolve 'kill' through soco_cli.http_api when that module is loaded, so that
    # patching soco_cli.http_api.kill (as the HTTP API tests do) keeps working
    # after ActiveAsyncOps moved here.
    http_api = sys.modules.get("soco_cli.http_api")
    kill_func = getattr(http_api, "kill", kill) if http_api is not None else kill
    kill_func(pid, sig)


class ActiveAsyncOps:
    """
    Keep track of running async processes, and allow
    processes to be stopped.
    """

    def __init__(self):
        self.active_async_ops = {}
        self._all_pids = set()

    def add_async_pid(self, speaker_ip: str, pid: int):
        self.active_async_ops.update({speaker_ip: pid})
        self._all_pids.add(pid)

    def add_pid(self, pid: int):
        """Track a PID without a key (e.g., macro async ops)."""
        self._all_pids.add(pid)

    def get_async_pid(self, speaker_ip) -> Optional[int]:
        return self.active_async_ops.get(speaker_ip)

    def remove_async_pid(self, speaker_ip) -> Optional[int]:
        pid = self.active_async_ops.get(speaker_ip)
        if pid is not None:
            self.active_async_ops.pop(speaker_ip)
            self._all_pids.discard(pid)
        return pid

    def stop_async_process(self, speaker_ip: str) -> Optional[int]:
        pid = self.get_async_pid(speaker_ip)
        if pid is None:
            return None
        try:
            _kill(pid, SIGINT)
            self.remove_async_pid(speaker_ip)
        except ProcessLookupError:
            # Process already dead; clean up the stale PID
            self.remove_async_pid(speaker_ip)
        except Exception:
            # Kill failed for another reason (e.g. permissions); leave PID tracked
            return None
        return pid

    def stop_all_processes(self) -> int:
        """
        Stop all tracked async processes. Returns count of processes signalled.
        """
        count = 0
        for pid in list(self._all_pids):
            try:
                _kill(pid, SIGINT)
                count += 1
            except (ProcessLookupError, Exception):
                pass
        self.active_async_ops.clear()
        self._all_pids.clear()
        return count
