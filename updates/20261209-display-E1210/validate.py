from pathlib import Path
import hashlib
root=Path(__file__).resolve().parent
entries={}
for line in (root/'SHA256SUMS').read_text().splitlines():
    h,n=line.split('  ',1)
    p=Path(n)
    assert not p.is_absolute() and '..' not in p.parts and n not in entries
    entries[n]=h
actual={p.relative_to(root).as_posix():p for p in root.rglob('*') if p.is_file() and '__pycache__' not in p.parts and p.name!='SHA256SUMS'}
assert set(actual)==set(entries)
for n,p in actual.items():
    assert not p.is_symlink() and hashlib.sha256(p.read_bytes()).hexdigest()==entries[n],n
    if p.suffix=='.py':compile(p.read_bytes(),n,'exec')
print('OK:',len(actual),'files; syntax, inventory and SHA-256')
