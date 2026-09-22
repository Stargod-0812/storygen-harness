"""Install/start a pinned local StoryGen service independent of the editing checkout."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import signal
import shutil
import tempfile
import subprocess
import sys
import time

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from harness import client  # noqa: E402


def snapshot(root):
    files = sorted((REPO/'harness').glob('*.py')) + [REPO/'harness/render.swift', REPO/'requirements-harness.lock']
    contents = {str(p.relative_to(REPO)): p.read_bytes() for p in files}
    checksums = {name: hashlib.sha256(data).hexdigest() for name, data in contents.items()}
    version = hashlib.sha256(json.dumps(checksums, sort_keys=True).encode()).hexdigest()
    target = root/'releases'/version
    manifest = {'version': version, 'files': checksums}

    def verify():
        if json.loads((target/'installation.json').read_text()) != manifest:
            raise ValueError('Installation manifest changed')
        for name, sha in checksums.items():
            if hashlib.sha256((target/name).read_bytes()).hexdigest() != sha:
                raise ValueError('Installed code snapshot changed')

    if target.exists():
        verify()
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix='.install-', dir=target.parent))
    try:
        for name, data in contents.items():
            destination = temporary/name
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(data)
            destination.chmod(0o444)
        (temporary/'installation.json').write_text(json.dumps(manifest, indent=2))
        try:
            temporary.rename(target)
        except OSError:
            if not target.exists():
                raise
        verify()
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
    return target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['setup', 'start', 'status', 'stop'])
    parser.add_argument('--root', type=Path, default=REPO/'.storygen-service')
    parser.add_argument('--port', type=int, default=8778)
    parser.add_argument('--workers', type=int, choices=[1, 2], default=1)
    args = parser.parse_args()
    root = args.root.resolve()
    runtime = root/'runtime'
    python = root/'venv/bin/python'
    lock_hash = hashlib.sha256((REPO/'requirements-harness.lock').read_bytes()).hexdigest()
    environment_manifest = root/'environment.json'
    if args.command == 'setup':
        try:
            client.request(runtime, 'GET', 'health')
        except (OSError, ValueError):
            pass
        else:
            raise SystemExit('Stop the service before changing its Python environment')
        root.mkdir(parents=True, exist_ok=True)
        if not python.exists():
            subprocess.run(['uv', 'venv', str(root/'venv'), '--python', '3.11'], check=True)
        subprocess.run(['uv', 'pip', 'sync', '--python', str(python), str(REPO/'requirements-harness.lock')], check=True)
        environment_manifest.write_text(json.dumps({'requirements_sha256': lock_hash}))
        print(snapshot(root))
    elif args.command == 'start':
        if not python.exists():
            raise SystemExit('Run setup first')
        try:
            existing = client.request(runtime, 'GET', 'health')
        except (OSError, ValueError):
            existing = None
        if existing:
            print(json.dumps(existing))
            return
        if not environment_manifest.exists() or json.loads(environment_manifest.read_text()).get('requirements_sha256') != lock_hash:
            raise SystemExit('Dependency lock changed or unverified; run setup before start')
        installed = snapshot(root)
        runtime.mkdir(parents=True, exist_ok=True)
        with (root/'controller.log').open('ab') as log:
            child = subprocess.Popen([str(python), '-m', 'harness.service', 'serve', '--root', str(runtime),
                                      '--port', str(args.port), '--workers', str(args.workers)], cwd=installed,
                                     stdout=log, stderr=log, start_new_session=True)
        for _ in range(600):
            if child.poll() is not None:
                raise SystemExit('Service startup failed; inspect '+str(root/'controller.log'))
            try:
                info = client.request(runtime, 'GET', 'health')
                if info['pid'] == child.pid:
                    print(json.dumps(dict(info, installation=str(installed))))
                    return
            except (OSError, ValueError):
                pass
            time.sleep(.1)
        raise SystemExit('Service not ready; inspect controller.log')
    else:
        info = client.request(runtime, 'GET', 'health')
        if args.command == 'stop':
            os.kill(info['pid'], signal.SIGTERM)
        print(json.dumps(info))


if __name__ == '__main__':
    main()
