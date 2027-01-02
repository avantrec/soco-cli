"""Tracking of running async processes, shared by the HTTP API and MCP servers."""

from os import environ, kill
from signal import SIGINT
from subprocess import Popen
from typing import Dict, Optional  # noqa: F401


def sonos_environment(captured: bool = False) -> Dict[str, str]:
    """
    The environment variables for a 'sonos' command. Its output must never fail
    because of its encoding, and output that's captured is always UTF-8.
    """
    environment = dict(environ)
    if captured:
        environment["PYTHONIOENCODING"] = "utf-8:backslashreplace"
    else:
        environment.setdefault("PYTHONIOENCODING", ":backslashreplace")
    return environment


class ActiveAsyncOps:
    """
    Keep track of running async processes, and allow
    processes to be stopped.

    Supply the Popen object with each PID, if possible. The PID of a process
    that has finished can be reused by any other program, so it mustn't be
    signalled.
    """

    def __init__(self):
        self.active_async_ops = {}
        self._all_pids = set()
        self._processes = {}  # type: Dict[int, Popen]

    def add_async_pid(self, speaker_ip: str, pid: int, process: Optional[Popen] = None):
        self.add_pid(pid, process)
        self.active_async_ops.update({speaker_ip: pid})

    def add_pid(self, pid: int, process: Optional[Popen] = None):
        """Track a PID without a key (e.g., macro async ops)."""
        for old_pid in list(self._all_pids):
            if self._has_finished(old_pid):
                self._forget(old_pid)
        self._all_pids.add(pid)
        if process is not None:
            self._processes[pid] = process
        else:
            self._processes.pop(pid, None)

    def _has_finished(self, pid: int) -> bool:
        process = self._processes.get(pid)
        return process is not None and process.poll() is not None

    def _forget(self, pid: int):
        self._all_pids.discard(pid)
        self._processes.pop(pid, None)
        for key in [k for k, p in self.active_async_ops.items() if p == pid]:
            del self.active_async_ops[key]

    def get_async_pid(self, speaker_ip) -> Optional[int]:
        return self.active_async_ops.get(speaker_ip)

    def remove_async_pid(self, speaker_ip) -> Optional[int]:
        pid = self.active_async_ops.get(speaker_ip)
        if pid is not None:
            self._forget(pid)
        return pid

    def stop_async_process(self, speaker_ip: str) -> Optional[int]:
        pid = self.get_async_pid(speaker_ip)
        if pid is None:
            return None
        if self._has_finished(pid):
            self._forget(pid)
            return None
        try:
            kill(pid, SIGINT)
            self.remove_async_pid(speaker_ip)
        except ProcessLookupError:
            # Process already dead; clean up the stale PID
            self.remove_async_pid(speaker_ip)
        except Exception:
            # Kill failed for another reason (e.g. permissions); leave PID tracked
            return None
        return pid

    def stop_pid(self, pid: int) -> bool:
        """Stop one tracked process. Returns False if it isn't running."""
        if pid not in self._all_pids:
            return False
        running = not self._has_finished(pid)
        if running:
            try:
                kill(pid, SIGINT)
            except ProcessLookupError:
                running = False
            except Exception:
                # As above, leave the PID tracked
                return False
        self._forget(pid)
        return running

    def stop_all_processes(self) -> int:
        """
        Stop all tracked async processes. Returns count of processes signalled.
        """
        count = 0
        for pid in list(self._all_pids):
            if self._has_finished(pid):
                continue
            try:
                kill(pid, SIGINT)
                count += 1
            except (ProcessLookupError, Exception):
                pass
        self.active_async_ops.clear()
        self._all_pids.clear()
        self._processes.clear()
        return count
