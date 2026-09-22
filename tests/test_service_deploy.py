"""Deployment uses the exact snapshotted bytes and a matching dependency lock."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from tools import production_service as deploy


class DeploymentTests(unittest.TestCase):
    def test_source_edit_during_snapshot_cannot_mismatch_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)/'repo'
            (repo/'harness').mkdir(parents=True)
            source = repo/'harness/a.py'
            source.write_text('original')
            (repo/'harness/render.swift').write_text('renderer')
            (repo/'requirements-harness.lock').write_text('lock')
            original_read = Path.read_bytes
            def racing_read(path):
                data = original_read(path)
                if path == source:
                    source.write_text('edited after read')
                return data
            with mock.patch.object(deploy, 'REPO', repo), mock.patch.object(Path, 'read_bytes', racing_read):
                installed = deploy.snapshot(Path(directory)/'install')
            manifest = json.loads((installed/'installation.json').read_text())
            for name, sha in manifest['files'].items():
                self.assertEqual(hashlib.sha256((installed/name).read_bytes()).hexdigest(), sha)
            self.assertEqual((installed/'harness/a.py').read_text(), 'original')

    def test_start_rejects_unverified_environment_before_spawning(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root/'venv/bin').mkdir(parents=True)
            (root/'venv/bin/python').touch()
            with mock.patch('sys.argv', ['production_service.py', 'start', '--root', directory]), mock.patch.object(deploy.client, 'request', side_effect=FileNotFoundError), mock.patch.object(deploy.subprocess, 'Popen') as spawn:
                with self.assertRaisesRegex(SystemExit, 'Dependency lock changed or unverified'):
                    deploy.main()
            spawn.assert_not_called()

    def test_setup_refuses_to_change_running_environment(self):
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch('sys.argv', ['production_service.py', 'setup', '--root', directory]), mock.patch.object(deploy.client, 'request', return_value={'status': 'ready'}), mock.patch.object(deploy.subprocess, 'run') as install:
                with self.assertRaisesRegex(SystemExit, 'Stop the service'):
                    deploy.main()
            install.assert_not_called()
