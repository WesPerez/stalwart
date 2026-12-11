"""Verify real competing processes, without accessing the production root."""
import fcntl
import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import json

SPEC = importlib.util.spec_from_file_location('release', Path(__file__).with_name('release.py'))
release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release)


class DeploymentLock(unittest.TestCase):
    def test_native_candidate_requires_exact_source_and_latest_run(self):
        head = 'a' * 40
        row = dict(id=10, head_sha=head, head_branch='mine', event='push', path=release.WORKFLOW,
                   repository=dict(id=release.REPO_ID), head_repository=dict(id=release.REPO_ID),
                   status='completed', conclusion='success')
        latest = dict(row, id=11, conclusion='failure')
        self.assertEqual(release.native_candidate([row, latest], head), latest)
        for key, value in [('head_sha', 'b' * 40), ('head_branch', 'main'), ('event', 'workflow_dispatch'),
                           ('path', '.github/workflows/other.yml'), ('repository', dict(id=1)),
                           ('head_repository', dict(id=1))]:
            self.assertIsNone(release.native_candidate([dict(row, **{key: value})], head))
        with patch.object(release, 'run', side_effect=[b'null', json.dumps({'workflow_runs': [row]}).encode()]):
            self.assertEqual(release.deployment_candidate(head), row)
        pending = dict(id='request-original', status='in_progress', conclusion=None)
        with patch.object(release, 'run', return_value=json.dumps(pending).encode()) as command:
            self.assertEqual(release.deployment_candidate(head), pending)
            self.assertEqual(command.call_count, 1)

    def test_waits_for_existing_owner_and_then_acquires(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'lock'
            script = "import fcntl,sys,time; f=open(sys.argv[1],'a'); fcntl.flock(f,fcntl.LOCK_EX); print('locked',flush=True); time.sleep(.4)"
            owner = subprocess.Popen([sys.executable, '-B', '-c', script, path], stdout=subprocess.PIPE, text=True)
            try:
                self.assertEqual(owner.stdout.readline().strip(), 'locked')
                with path.open('a') as lock:
                    release.wait_deployment_lock(lock, timeout=3)
                    self.assertEqual(owner.wait(timeout=3), 0)
                    with path.open('a') as competitor:
                        with self.assertRaises(BlockingIOError):
                            fcntl.flock(competitor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                if owner.poll() is None:
                    owner.kill(); owner.wait(timeout=3)
                owner.stdout.close()

    def test_timeout_preserves_existing_owner(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'lock'
            with path.open('a') as owner, path.open('a') as contender:
                fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
                started = time.monotonic()
                with self.assertRaisesRegex(RuntimeError, 'still owns the lock'):
                    release.wait_deployment_lock(contender, timeout=.1)
                self.assertLess(time.monotonic() - started, 1)
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)


if __name__ == '__main__':
    unittest.main()
