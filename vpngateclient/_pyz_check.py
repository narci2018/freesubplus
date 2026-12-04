# -*- coding: utf-8 -*-
"""Use PyInstaller's own PYZ reader to verify the fixed code is in the package."""
import sys
from pathlib import Path

PYZ = Path(r"C:\Tools2\freesub\vpngateclient\build\AuraApp\PYZ-00.pyz")
MARKERS = [b"ack_array_len", b"_node_transport", "17 字节".encode()]

try:
    from PyInstaller.archive.readers import PYZReader
except ImportError as e:
    print("PyInstaller reader unavailable:", e)
    sys.exit(1)

reader = PYZReader(str(PYZ))
hits = []
count = 0
for name in reader.namelist():
    count += 1
    try:
        blob = reader.extract(name)
    except Exception:
        continue
    found = [m for m in MARKERS if m in blob]
    if found:
        hits.append((name, found))
print(f"PYZ entries scanned: {count}")
for name, found in hits:
    print(f"  {name}: {found}")
print("RESULT:", "FIXED CODE CONFIRMED IN PACKAGE" if hits else "markers not found")
