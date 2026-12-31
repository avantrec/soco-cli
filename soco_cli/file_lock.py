"""Locks that work between programs, as well as between threads."""

import errno
import logging
import time
from typing import Any

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
    import msvcrt

POLL_INTERVAL = 0.2

# The errors when something else has the lock. Any other error means that locks
# can't be used, e.g., on some network drives.
IN_USE_ERRORS = (errno.EACCES, errno.EAGAIN, errno.EDEADLK)


class FileLock:
    """
    An exclusive lock, using a file that's created if necessary. The lock is
    released by the operating system if the program exits.

    If locks can't be used, acquire() succeeds anyway: it's better to carry on
    without the lock than not at all.
    """

    def __init__(self, pathname: str, poll_interval: float = POLL_INTERVAL):
        self._path = pathname
        self._poll_interval = poll_interval
        self._file = None  # type: Any

    def acquire(self, blocking: bool = True) -> bool:
        try:
            lock_file = open(self._path, "a")
        except OSError as e:
            logging.info("Can't open the lock file: {}".format(e))
            return True
        while True:
            try:
                self._lock(lock_file)
                self._file = lock_file
                return True
            except OSError as e:
                if e.errno not in IN_USE_ERRORS:
                    logging.info("Can't use the lock file: {}".format(e))
                    lock_file.close()
                    return True
                if not blocking:
                    lock_file.close()
                    return False
            logging.info("Waiting for the lock '{}'".format(self._path))
            time.sleep(self._poll_interval)

    def release(self) -> None:
        # Closing the file releases the lock
        if self._file:
            self._file.close()
            self._file = None

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *_):
        self.release()

    @staticmethod
    def _lock(lock_file: Any) -> None:
        if fcntl:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            lock_file.seek(0)
            msvcrt.locking(  # pyright: ignore
                lock_file.fileno(), msvcrt.LK_NBLCK, 1  # pyright: ignore
            )
