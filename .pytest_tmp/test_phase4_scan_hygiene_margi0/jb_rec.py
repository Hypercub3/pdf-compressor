import sys
from pathlib import Path
args = sys.argv[1:]
Path('J:\\Dropbox\\Code\\Windows Utilities\\PDF Compressor\\.pytest_tmp\\test_phase4_scan_hygiene_margi0\\jb_args.txt').write_text(" ".join(args), encoding="utf-8")
base = args[args.index("-b") + 1]
inputs = [a for a in args if not a.startswith("-") and a != base]
if "-s" in args:
    Path(base + ".sym").write_bytes(b"SYM")
for i, _ in enumerate(inputs):
    Path(f"{base}.{i:04d}").write_bytes(b"FRAG")
