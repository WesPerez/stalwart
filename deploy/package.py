"""Record the exact source and files inside the hosted native artifact."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

root = Path(sys.argv[1])
revision = (root / 'REVISION').read_text().strip()
assert len(revision) == 40 and all(c in '0123456789abcdef' for c in revision)
version = subprocess.check_output([str((root / 'stalwart').resolve()), '--version'], text=True).strip()
(root / 'release.json').write_text(json.dumps({
    'repository': 'WesPerez/stalwart', 'commit': revision,
    'version': version, 'protocol': 'stalwart/v1', 'features': ['rocks'],
}, indent=2) + '\n')
files = {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
         for p in sorted(root.rglob('*')) if p.is_file()}
(root / 'SHA256SUMS').write_text(''.join(f'{v}  {k}\n' for k, v in files.items()))
files['SHA256SUMS'] = hashlib.sha256((root/'SHA256SUMS').read_bytes()).hexdigest()
(root / 'files.json').write_text(json.dumps(files, indent=2) + '\n')
