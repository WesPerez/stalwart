#!/usr/bin/env python3
"""Install an exact hosted CI artifact under the Mail service deployment lock."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
import urllib.request
import zipfile

ROOT = Path('/opt/stalwart')
ETC = Path('/etc/stalwart')
DATA = Path('/var/lib/stalwart')
BACKUP = Path('/var/backups/stalwart')
REPO = 'WesPerez/stalwart'
REPO_ID = 1490136026
WORKFLOW = '.github/workflows/mine-native.yml'
REF = 'refs/heads/mine'
ROUTER = '/usr/local/lib/github-ci-fallback/router_client.py'

def run(*args, **kwargs):
    return subprocess.check_output([str(x) for x in args], timeout=300, **kwargs)

def digest(path):
    h = hashlib.sha256()
    with open(path, 'rb') as stream:
        for data in iter(lambda: stream.read(1048576), b''): h.update(data)
    return h.hexdigest()

def write_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        os.fchmod(stream.fileno(), 0o600)
        stream.write((json.dumps(obj, indent=2) + '\n').encode())
        stream.flush(); os.fsync(stream.fileno())
    os.replace(stream.name, path)

def switch(release):
    with tempfile.TemporaryDirectory(dir=ROOT) as work:
        link = Path(work) / 'current'; link.symlink_to(release)
        os.replace(link, ROOT / 'current')

def health():
    with urllib.request.urlopen('http://127.0.0.1:18080/healthz/ready', timeout=5) as response:
        if response.status != 200: raise RuntimeError('Stalwart not ready')

def wait_ready():
    for attempt in range(45):
        try:
            health()
            return
        except Exception:
            if attempt == 44: raise
            time.sleep(1)

def wait_deployment_lock(lock, timeout=60):
    deadline = time.monotonic() + timeout
    while True:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError('Another deployment still owns the lock; no deployment changes were made') from None
            time.sleep(min(0.2, remaining))

def native_candidate(rows, head):
    matches = [row for row in rows if row.get('head_sha') == head
               and row.get('head_branch') == 'mine' and row.get('event') == 'push'
               and row.get('path') == WORKFLOW
               and row.get('repository', {}).get('id') == REPO_ID
               and row.get('head_repository', {}).get('id') == REPO_ID
               and isinstance(row.get('id'), int) and row['id'] > 0]
    return max(matches, key=lambda row: row['id'], default=None)

def deployment_candidate(head):
    candidate = json.loads(run('python3', ROUTER, 'candidate', '--repo', REPO, '--workflow', WORKFLOW,
                               '--ref', REF, '--sha', head, '--event', 'push'))
    if candidate is not None:
        return candidate
    inventory = json.loads(run('gh', 'api', f'repositories/{REPO_ID}/actions/workflows/mine-native.yml/runs'
                               f'?branch=mine&event=push&head_sha={head}&per_page=30'))
    return native_candidate(inventory['workflow_runs'], head)

def snapshot():
    """Service must be stopped: keep one complete, checksum verified recovery group."""
    assert run('systemctl', 'show', 'stalwart.service', '-p', 'ActiveState', '--value').strip() == b'inactive'
    BACKUP.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(prefix='.new-', dir=BACKUP) as work:
        work = Path(work); archive = work / 'stalwart-data.tar.gz'
        run('tar', '--create', '--gzip', '--file', archive, '--numeric-owner', '--acls', '--xattrs',
            '--directory=/', 'etc/stalwart', 'var/lib/stalwart')
        run('tar', '--compare', '--gzip', '--file', archive, '--numeric-owner', '--acls', '--xattrs', '--directory=/')
        revision = (ROOT / 'current/REVISION').read_text().strip()
        write_json(work / 'manifest.json', {'source': revision, 'sha256': digest(archive),
                   'bytes': archive.stat().st_size, 'createdAt': time.time(),
                   'restore': 'Stop stalwart; restore etc/stalwart and var/lib/stalwart with numeric owners; use source revision from verified CI.'})
        latest = BACKUP / 'latest'
        if latest.exists():
            import ctypes
            libc = ctypes.CDLL(None, use_errno=True)
            fn = libc.renameat2
            fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
            if fn(-100, os.fsencode(work), -100, os.fsencode(latest), 2):
                raise OSError(ctypes.get_errno(), 'backup exchange failed')
        else:
            work.rename(latest)
    return str(latest)

def stage(revision, request):
    if not re.fullmatch('[0-9a-f]{40}', revision): raise ValueError('full source SHA required')
    repository = json.loads(run('gh', 'api', f'repositories/{REPO_ID}'))
    if repository['full_name'] != REPO: raise ValueError('repository identity mismatch')
    evidence = json.loads(run('python3', ROUTER, 'verified', '--repo', REPO,
        '--workflow', WORKFLOW, '--ref', REF, '--sha', revision, '--request', request,
        '--event', 'push', '--require-job', 'native'))
    source = evidence['source']
    if (source['sha'], source['repository'], source['repository_id']) != (revision, REPO, REPO_ID):
        raise ValueError('CI source identity mismatch')
    artifact, = [a for a in evidence['artifacts'] if a['name'] == 'stalwart-native-linux-amd64' and not a.get('expired')]
    match = re.fullmatch(r'repos/' + re.escape(REPO) + r'/(actions/artifacts/[0-9]+/zip|releases/assets/[0-9]+)', artifact['download_path'])
    if not match: raise ValueError('invalid download path')
    target = ROOT / 'releases' / revision
    with tempfile.TemporaryDirectory(prefix='.delivery-', dir=ROOT) as scratch:
        scratch = Path(scratch); archive = scratch / 'artifact.zip'
        with open(archive, 'wb') as stream:
            command = ['gh', 'api', f'repositories/{REPO_ID}/{match[1]}']
            if match[1].startswith('releases/'):
                command += ['-H', 'Accept: application/octet-stream']
            subprocess.run(command,
                           stdout=stream, timeout=300, check=True)
        if 'sha256:' + digest(archive) != artifact['digest']: raise ValueError('artifact digest mismatch')
        package = scratch / 'runtime.tar.gz'
        with zipfile.ZipFile(archive) as z:
            member = z.getinfo('stalwart-native.tar.gz')
            if member.file_size > 256 * 1024**2: raise ValueError('oversize package')
            with z.open(member) as src, open(package, 'wb') as dst: shutil.copyfileobj(src, dst)
        unpack = scratch / 'content'; unpack.mkdir()
        with tarfile.open(package) as tar:
            members = tar.getmembers()
            if len(members)>100 or sum(m.size for m in members)>512*1024**2 or not all(m.isfile() or m.isdir() for m in members):
                raise ValueError('invalid package members')
            tar.extractall(unpack, filter='data')
        run('sha256sum', '-c', '--quiet', 'SHA256SUMS', cwd=unpack)
        manifest = json.loads((unpack / 'release.json').read_text())
        if (manifest['commit'], manifest['repository'], manifest['protocol']) != (revision, REPO, 'stalwart/v1'):
            raise ValueError('package identity mismatch')
        if run(unpack / 'stalwart', '--version').decode().strip() != manifest['version']:
            raise ValueError('binary version mismatch')
        (unpack / 'archive.sha256').write_text(digest(package) + '\n')
        for p in unpack.rglob('*'): p.chmod(0o755 if p.is_dir() or p.name=='stalwart' else 0o644)
        unpack.chmod(0o755)
        if target.exists(): run('diff', '-qr', unpack, target)
        else: unpack.rename(target)
        write_json(ROOT / 'receipts' / (revision + '.json'), evidence)
    return target

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--sha'); parser.add_argument('--request')
    parser.add_argument('--stage-only', action='store_true')
    parser.add_argument('--backup-only', action='store_true')
    parser.add_argument('--poll', action='store_true')
    parser.add_argument('--resume', action='store_true')
    args = parser.parse_args()
    os.umask(0o077); ROOT.mkdir(parents=True, exist_ok=True)
    ROOT.chmod(0o755)
    (ROOT/'releases').mkdir(exist_ok=True); (ROOT/'releases').chmod(0o755)
    lock = open(ROOT/'.deployment.lock', 'a'); wait_deployment_lock(lock)
    journal = json.loads((ROOT/'deployment.json').read_text()) if (ROOT/'deployment.json').exists() else {}
    unfinished = journal.get('phase') == 'switching'
    if unfinished and not args.resume:
        raise RuntimeError('Unfinished deployment; preserve its recovery group and use --resume after inspection')
    if args.resume:
        if not unfinished: raise RuntimeError('No unfinished deployment')
        if (ROOT/'current/REVISION').read_text().strip()!=journal['commit']:
            raise RuntimeError('Interrupted deployment pointer mismatch')
        run('systemctl', 'start', 'stalwart.service')
        wait_ready()
        journal.update(phase='healthy', updatedAt=time.time())
        write_json(ROOT/'deployment.json', journal)
        return
    if args.backup_only:
        run('systemctl', 'stop', 'stalwart.service')
        try: snapshot()
        finally: run('systemctl', 'start', 'stalwart.service')
        wait_ready(); return
    if args.poll:
        head = json.loads(run('gh', 'api', f'repositories/{REPO_ID}/commits/mine'))['sha']
        if (ROOT/'current/REVISION').exists() and (ROOT/'current/REVISION').read_text().strip()==head:
            if journal.get('phase')!='healthy' or journal.get('commit')!=head:
                raise RuntimeError('Current release has no completed deployment receipt')
            health(); return
        candidate = deployment_candidate(head)
        if not candidate or candidate.get('status') != 'completed' or candidate.get('conclusion')!='success':
            print('Waiting for verified mine CI'); return
        args.sha, args.request = head, str(candidate['id'])
    if not args.sha or not args.request: parser.error('--sha and --request are required')
    target = stage(args.sha, args.request)
    if args.stage_only: print(target); return
    initialized = (ETC/'config.json').exists() and (ROOT/'current/REVISION').exists()
    previous = str((ROOT/'current').resolve()) if (ROOT/'current').exists() else None
    if initialized:
        run('systemctl', 'stop', 'stalwart.service')
        try: recovery = snapshot()
        except BaseException:
            run('systemctl', 'start', 'stalwart.service'); raise
    else: recovery = None
    write_json(ROOT/'deployment.json', {'phase':'switching','commit':args.sha,'previous':previous,'recovery':recovery})
    switch(target)
    run('systemctl', 'start', 'stalwart.service')
    if initialized:
        wait_ready()
    write_json(ROOT/'deployment.json', {'phase':'healthy' if initialized else 'bootstrap', 'commit':args.sha,
               'previous':previous, 'recovery':recovery,'request':args.request,'updatedAt':time.time()})

if __name__ == '__main__': main()
