"""Makes the test tree for scripts/integration-sender.sh in the folder given as the argument.
Test use only. Prints nothing."""

import os
import random
import sys

root = sys.argv[1]
rng = random.Random(7)


def put(rel, data):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)
    os.utime(path, (1700000000, 1700000000))


for i in range(200):
    folders = ["projects/team/deep", "projects/team", "projects", "photos/2024", "photos/2025"]
    folder = folders[i % 5]
    put(f"{folder}/file-{i:03d}.txt", f"small file {i}\n".encode() * rng.randint(1, 40))
put("projects/team/deep/big.bin", rng.randbytes(1024 * 1024) * 50)  # 50 MB
put("photos/Ünïcødé-файл-日本語.txt", b"unicode name\n")
put("photos/" + "long-name-" * 22 + ".txt", b"a name over 200 characters\n")
put("docs/CANARY-name-7f3a1c.txt", b"CANARY-CONTENT-9c1d5e-never-visible-to-the-keeper\n")
os.makedirs(os.path.join(root, "empty-folder"), exist_ok=True)
# Symlinks: they must be backed up as links (never followed). The absolute one points at a
# secret that exists only on the Sender, outside /data.
for target, name in [
    ("file-001.txt", "projects/team/deep/rel-link"),  # relative, to a file
    ("/appdata/gocryptfs.pass", "docs/abs-link"),  # absolute, outside /data
    ("../photos/2024", "docs/dir-link"),  # to a folder
    ("no-such-target", "docs/broken-link"),  # broken
]:
    os.symlink(target, os.path.join(root, name))
