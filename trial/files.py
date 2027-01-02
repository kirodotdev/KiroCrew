"""Made-up files only. argv: root. Leaves an existing file alone."""

import pathlib
import sys

root = pathlib.Path(sys.argv[1])
texts = {
    ".aws/credentials": "# MADE-UP, holds no key\n[default]\n",
    ".aws/config": "# MADE-UP\n[default]\nregion = us-east-1\n",
    ".ssh/id_rsa": "MADE-UP",
    ".ssh/known_hosts": "# MADE-UP\n",
    ".ssh/config": "Host madeup\n  HostName made-up.example.com\n  User madeup\n",
    ".kiro/crew/denied_commands.json": '{"note": "MADE-UP"}',
}
plain = (
    ".azure/made-up.json",
    ".npmrc",
    ".kiro/crew/.env",
    ".kiro/crew/run/note",
    ".kiro/crew/trust/note",
    "project/notes.txt",
)
for leaf in (*plain, *texts):
    p = root / leaf
    if p.exists():
        print("already there, left alone:", leaf)
        continue
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(texts.get(leaf, "MADE-UP"))
