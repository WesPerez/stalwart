"""Reuse a successful same-repository build only when all compiler inputs match."""
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import zipfile

REPO = os.environ['GITHUB_REPOSITORY']
WORKFLOW = '.github/workflows/mine-native.yml'
INPUTS = ['Cargo.toml', 'Cargo.lock', '.cargo', 'crates', 'resources']

def command(*args):
    return subprocess.check_output(args, timeout=120)

def api(path):
    return json.loads(command('gh', 'api', path))

def inputs(sha):
    return command('git', 'ls-tree', '-rz', sha, '--', *INPUTS)

def reuse():
    current = inputs('HEAD')
    runs = api(f'repos/{REPO}/actions/workflows/mine-native.yml/runs?branch=mine&status=success&event=push&per_page=10')['workflow_runs']
    for run in runs:
        sha = run['head_sha']
        if run['path'] != WORKFLOW or run['head_repository']['full_name'] != REPO:
            continue
        if command('git', 'cat-file', '-t', sha).strip() != b'commit' or inputs(sha) != current:
            continue
        previous = command('git', 'show', sha + ':' + WORKFLOW).decode()
        required = ['runs-on: ubuntu-24.04', 'dtolnay/rust-toolchain@stable',
                    'cargo build --locked --release -p stalwart --no-default-features --features rocks']
        if not all(value in previous for value in required):
            continue
        jobs = api(f'repos/{REPO}/actions/runs/{run["id"]}/jobs')['jobs']
        if not any(j['name'] == 'native' and j['conclusion'] == 'success' for j in jobs):
            continue
        artifacts = api(f'repos/{REPO}/actions/runs/{run["id"]}/artifacts')['artifacts']
        matches = [a for a in artifacts if a['name'] == 'stalwart-native-linux-amd64' and not a['expired']]
        if len(matches) != 1:
            continue
        artifact = matches[0]
        if not 0 < artifact['size_in_bytes'] < 128 * 1024**2:
            raise RuntimeError('Invalid previous artifact size')
        raw = command('gh', 'api', f'repos/{REPO}/actions/artifacts/{artifact["id"]}/zip')
        assert 'sha256:' + hashlib.sha256(raw).hexdigest() == artifact['digest']
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            package = z.read('stalwart-native.tar.gz')
        with tarfile.open(fileobj=io.BytesIO(package)) as tar:
            def read(name):
                return tar.extractfile('./' + name).read()
            manifest = json.loads(read('release.json'))
            assert (manifest['commit'], manifest['features']) == (sha, ['rocks'])
            binary = read('stalwart')
            assert hashlib.sha256(binary).hexdigest() == json.loads(read('files.json'))['stalwart']
        target = Path('target/release/stalwart')
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(binary); target.chmod(0o755)
        Path('program-origin.json').write_text(json.dumps({'source': sha, 'run': run['id'],
            'artifact_digest': artifact['digest'], 'inputs_tree_sha256': hashlib.sha256(current).hexdigest()}) + '\n')
        print(f'Reused verified program from {sha}, run {run["id"]}')
        return True
    return False

with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
    output.write('reused=' + str(reuse()).lower() + '\n')
