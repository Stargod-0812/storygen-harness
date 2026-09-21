"""Prevent two parent jobs from publishing the same named render version."""
import fcntl
import os
from pathlib import Path


def acquire_version_lock(root, version):
    folder = Path(root) / 'versions' / version
    folder.mkdir(parents=True, exist_ok=True)
    handle = (folder / 'render.lock').open('a+')
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as error:
        handle.close()
        raise RuntimeError(f'Render version already running: {version}') from error
    handle.seek(0)
    handle.truncate()
    handle.write(str(os.getpid()))
    handle.flush()
    return handle
