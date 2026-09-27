"""Process groups with deadlines, cancellation and durable diagnostic logs."""
import os
from pathlib import Path
import signal
import selectors
import subprocess
import sys
import time
import tempfile


def guard(child):
    """Monitor controller and worker exit in the kernel, avoiding PID polling races."""
    with (Path(tempfile.gettempdir()) / f'storygen-guard-{child.pid}.log').open('w') as log:
        return subprocess.Popen([sys.executable, str(Path(__file__).with_name('guard.py')), str(os.getpid()), str(child.pid)],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=log, start_new_session=True)



def spawn(args, **kwargs):
    """Gate exec on a registered watchdog, including the parent-death race."""
    read_fd, write_fd = os.pipe()
    child = watchdog = None
    try:
        child = subprocess.Popen([sys.executable, str(Path(__file__).with_name('exec_worker.py')), str(read_fd),
                                  *map(str, args)], pass_fds=(read_fd,), start_new_session=True, **kwargs)
        os.close(read_fd)
        read_fd = -1
        watchdog = guard(child)
        with selectors.DefaultSelector() as selector:
            selector.register(watchdog.stdout, selectors.EVENT_READ)
            if not selector.select(30) or watchdog.stdout.readline().strip() != b'READY':
                raise RuntimeError('Process watchdog did not register; external command not started')
        os.write(write_fd, b'G')
        return child, watchdog
    except BaseException:
        if child is not None:
            stop_group(child)
        if watchdog is not None:
            stop_guard(watchdog)
        raise
    finally:
        if read_fd >= 0:
            os.close(read_fd)
        os.close(write_fd)


def stop_guard(watchdog):
    if watchdog.poll() is None:
        watchdog.terminate()
    watchdog.wait(timeout=5)
    if watchdog.stdout:
        watchdog.stdout.close()


def stop_group(process):
    """Reap the direct child and terminate its process group, including orphans."""
    for sig, timeout in ((signal.SIGTERM, 3), (signal.SIGKILL, 3)):
        try:
            os.killpg(process.pid, sig)
        except (ProcessLookupError, PermissionError):
            if process.poll() is None:
                process.kill()
            break
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            continue
    process.wait(timeout=5)


def run(args, directory, tick=lambda: None, timeout=1200, stdin=None, name='command'):
    """Run without shell interpolation; a fenced heartbeat cancels stale work."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    with (directory / (name + '.stdout')).open('wb') as out, (directory / (name + '.stderr')).open('wb') as err:
        process, watchdog = spawn(args, stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                                  stdout=out, stderr=err)
        try:
            if stdin is not None:
                process.stdin.write(stdin.encode())
                process.stdin.close()
            while process.poll() is None:
                tick()
                if time.monotonic() - start > timeout:
                    raise TimeoutError('Process deadline exceeded: ' + name)
                time.sleep(.25)
            if process.returncode:
                raise RuntimeError(f'{name} exited {process.returncode}; inspect {directory / (name + ".stderr")}')
        finally:
            stop_group(process)
            stop_guard(watchdog)
    return (directory / (name + '.stdout')).read_text(errors='replace')


class Resource:
    """Cross-process single-Mac resource slot; heartbeat remains cancellable."""

    def __init__(self, path, tick=lambda: None, deadline=None):
        self.path, self.tick, self.stream, self.deadline = Path(path), tick, None, deadline

    def __enter__(self):
        import fcntl
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.stream = self.path.open('a')
        try:
            while True:
                self.tick()
                if self.deadline is not None and time.monotonic() >= self.deadline:
                    raise TimeoutError('lock_wait_timeout')
                try:
                    fcntl.flock(self.stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return self
                except BlockingIOError:
                    time.sleep(.25)
        except BaseException:
            self.stream.close()
            raise

    def __exit__(self, *args):
        import fcntl
        fcntl.flock(self.stream, fcntl.LOCK_UN)
        self.stream.close()
