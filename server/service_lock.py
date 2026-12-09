"""One native lock per state directory, retained through serial shutdown."""
from contextlib import contextmanager
import errno
import os
import stat


@contextmanager
def service_lock(directory):
    flags = os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0)
    fd = os.open(directory / 'service.lock', flags, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError('The service lock must be a regular file with one link.')
        try:
            if os.name == 'nt':
                import msvcrt
                # Offset zero is shared by every contender, including for an empty file.
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise
            raise RuntimeError('One service process/worker only: serial broker is already owned.') from exc
        yield
    finally:
        os.close(fd)
