"""Best-effort lifecycle telemetry independent of SQLite; never logs credentials/body."""
import datetime
import json
import os
from pathlib import Path
import sys
import time


def emit(root, event, **fields):
    record = {'timestamp': datetime.datetime.now(datetime.timezone.utc).isoformat(),
              'monotonic_seconds': time.monotonic(), 'pid': os.getpid(), 'event': event, **fields}
    line = (json.dumps(record, ensure_ascii=False, sort_keys=True)+'\n').encode()
    try:
        fd = os.open(Path(root)/'lifecycle.jsonl', os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            if os.write(fd, line) != len(line): raise OSError('Partial diagnostic write')
        finally:
            os.close(fd)
    except OSError:
        # A database/filesystem outage may also prevent file telemetry; the launcher captures stderr.
        print(line.decode().rstrip(), file=sys.stderr, flush=True)
    return record


def previous_exit(root):
    path = Path(root)/'lifecycle.jsonl'
    if not path.exists(): return 'no_previous_lifecycle_record'
    try:
        with path.open('rb') as stream:
            stream.seek(max(0, path.stat().st_size-131072))
            rows = stream.read().splitlines()
        for line in reversed(rows):
            try: row = json.loads(line)
            except (ValueError, UnicodeDecodeError): continue
            if row.get('event') == 'service_stopped': return 'recorded_shutdown'
            if row.get('event') == 'service_started': return 'previous_exit_not_recorded_cause_unknown'
    except OSError:
        return 'previous_log_unreadable'
    return 'previous_lifecycle_outside_tail_or_unknown'
