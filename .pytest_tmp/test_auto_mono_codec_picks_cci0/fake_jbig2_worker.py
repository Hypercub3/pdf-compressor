import sys
from pathlib import Path

args = sys.argv[1:]
base = "out"
inputs = []
i = 0
while i < len(args):
    a = args[i]
    if a == "-b":
        base = args[i + 1]
        i += 2
    elif a in ("-t",):
        i += 2
    elif a.startswith("-"):
        i += 1
    else:
        inputs.append(a)
        i += 1

if True and "-s" in args:
    Path(base + ".sym").write_bytes(b"FAKE_JBIG2_GLOBALS_SYMBOL_DICT_PAYLOAD" * 4)

for idx, _ in enumerate(inputs):
    Path(f"{base}.{idx:04d}").write_bytes(b"JBIG2_PAGE_FRAG_" + str(idx).encode() + (b"X" * 50000))
