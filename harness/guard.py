"""macOS process-exit watchdog; prevents orphan encoders after controller death."""
import contextlib
import os
import select
import signal
import sys


def main():
    parent, worker = map(int, sys.argv[1:3])
    if not hasattr(select, 'kqueue'):
        raise RuntimeError('This production worker requires macOS kqueue supervision')
    with contextlib.closing(select.kqueue()) as queue:
        try:
            if os.getppid() != parent:
                raise ProcessLookupError('Controller already exited')
            changes = [select.kevent(pid, filter=select.KQ_FILTER_PROC, flags=select.KQ_EV_ADD | select.KQ_EV_ONESHOT,
                                    fflags=select.KQ_NOTE_EXIT) for pid in (parent, worker)]
            queue.control(changes, 0, 0)
            print('READY', flush=True)
            queue.control(None, 1, None)
        except ProcessLookupError:
            pass
        try:
            os.killpg(worker, signal.SIGKILL)
        except ProcessLookupError:
            pass


if __name__ == '__main__':
    main()
