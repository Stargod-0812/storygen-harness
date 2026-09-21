"""Wait for the watchdog handshake before executing any external side effect."""
import os
import sys

fd = int(sys.argv[1])
permission = os.read(fd, 1)
os.close(fd)
if permission != b'G':
    raise SystemExit(125)
os.execvpe(sys.argv[2], sys.argv[2:], os.environ)
