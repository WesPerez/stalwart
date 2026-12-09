#!/usr/bin/env python3
"""Copy renewed shared certificates for the unprivileged mail service."""
import fcntl
import os
from pathlib import Path
import pwd
import subprocess
import tempfile

root=Path('/etc/stalwart/tls')
lock=open('/opt/stalwart/.deployment.lock','a');fcntl.flock(lock,fcntl.LOCK_EX)
source=Path('/etc/letsencrypt/live/weesai.com')
subprocess.run(['openssl','x509','-in',str(source/'cert.pem'),'-checkend','0','-noout'],check=True,stdout=subprocess.DEVNULL)
cert_key=subprocess.check_output(['openssl','x509','-in',str(source/'cert.pem'),'-pubkey','-noout'])
private_key=subprocess.check_output(['openssl','pkey','-in',str(source/'privkey.pem'),'-pubout'])
assert cert_key==private_key
account=pwd.getpwnam('stalwart');root.mkdir(parents=True,exist_ok=True,mode=0o750)
os.chown(root,0,account.pw_gid)
changed=False
for name in ['fullchain.pem','privkey.pem']:
    data=(source/name).read_bytes();dest=root/name
    if dest.exists() and dest.read_bytes()==data:continue
    with tempfile.NamedTemporaryFile(dir=root,delete=False) as f:
        f.write(data);f.flush();os.fsync(f.fileno());os.fchmod(f.fileno(),0o640);os.fchown(f.fileno(),0,account.pw_gid)
    os.replace(f.name,dest);changed=True
if changed and subprocess.run(['systemctl','is-active','--quiet','stalwart.service']).returncode==0:
    subprocess.run(['systemctl','reload','stalwart.service'],check=True)
