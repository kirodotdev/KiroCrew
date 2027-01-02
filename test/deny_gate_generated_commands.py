"""Generated command lines for the deny gate's equality tests: one seed, one list.

Each line mixes what the gate's readers have to take apart. About half carry a command a floor
or a shipped row refuses, respelled at random, so the lists hold refusals of every floor beside
commands that pass. Nothing here is ever run.
"""

from __future__ import annotations

import json
import random
from pathlib import Path

#: Commands the gate refuses and commands it allows, as the repository keeps them.
CORPUS: "dict[str, list[str]]" = json.loads(
    (Path(__file__).parent / "fixtures" / "deny_gate_call_sharing_corpus.json").read_text("utf-8")
)
#: Words an ordinary command line is made of.
_WORDS = (
    "src test README.md docs/guide.md -n -v --color=never --flag=value -la -rf 42 main HEAD~2 "
    "origin feature/x ./build.sh ../lib a.b.c file.txt data.jsonl '*.py' \"two words\" '' \"\" "
    "$HOME ${HOME}/x $X ${X} ${X:-dflt} $1 $? $$ ~ ~/notes ~root /etc/hosts /tmp/out *.log "
    "src/**/*.ts [a-z]* {a,b}.txt {1..3} a=b key=value x:y user@host @{u} 100% ^caret a^w^s "
    "'single; quoted' \"double; quoted\" $'ansi\\tc' $\"locale\" back\\ slash \\# '#' #tag "
    "na\u00efve \u65e5\u672c\u8a9e \u202ertl \u200bzero a\u0301 \U0001f680 \ufb01le \u0130 \u2028 "
    "kirocrew-wt-x/restart.log kiro_crew.py mykirocrewfile [k]irocrew"
).split(" ")

#: Ordinary programs, some of which the floors look at.
_PROGRAMS = (
    "ls cat grep git gh python3 python3.12 py pytest npm make curl wget tar ssh scp rsync sftp "
    "rm dd chmod chown mkfs.ext4 find xargs sed awk kill pkill killall pgrep systemctl launchctl "
    "aws ada docker env sudo nohup timeout bash sh zsh dash eval echo printf base64 tee cd export "
    "kirocrew kiro-crew kirocrew.exe ./kirocrew /usr/local/bin/kirocrew tmux kubectl node perl "
    "ruby busybox command exec time nice which type test true git.exe curl.exe bash.exe format "
    "taskkill Stop-Process wmic cmd powershell pwsh Get-ChildItem findstr set"
).split()

#: Commands a floor or a shipped row is about, and near misses that pass.
_SUBJECTS = [
    *CORPUS["refused"],
    *"""\
kirocrew --no-jail stop
kirocrew service uninstall
kirocrew cron remove nightly
kirocrew grants --port 8080 approve abc
kirocrew cloud status
kirocrew chat token
python3 -m kiro_crew token
python3 -mkiro_crew restart
python3 -c 'from kiro_crew import cli; cli.main()'
python3 -c "import base64;exec(base64.b64decode('aW1wb3J0IGtpcm9fY3Jldw=='))"
python3 -c 'print(1)'
kill $(pgrep -f kirocrew)
kill -9 1234
taskkill /IM kirocrew.exe /F
systemctl --user restart kirocrew-gateway
git push -u origin feature/x
git push origin $(echo main)
git push origin {main,x}
git status --short
git commit -m 'note: git push origin main'
git commit -am "say `date` and $(date)"
gh pr create --body 'kirocrew restart'
git -c core.sshCommand='ssh localhost' fetch
git clone ssh://localhost/srv/x.git
git clone https://example.com/x.git
ssh localhost id
ssh -o ProxyCommand='nc %h %p' user@::1
rsync -e ssh a/ localhost:b/
tar -I 'ssh localhost' -cf x.tar src
tar czf out.tgz src
rm -rf /
rm -rf -- "${HOME}/"
rm -rf build dist
find / -exec rm -rf {} +
curl -s http://127.0.0.1:8000/health
echo $AWS_SECRET_ACCESS_KEY
aws configure export-credentials
aws configure get aws_secret_access_key
aws s3 cp s3://bucket/key ./key
cat ~/.aws/credentials
terraform destroy -auto-approve
format D: /q
sed 's/a/kirocrew restart/e' f
awk 'BEGIN { system("kirocrew restart") }'
grep -rn 'kirocrew restart' docs
ls ~/kirocrew-wt/restart.log""".splitlines(),
]

_JUNK = "abk019 \t\n'\"\\`$(){}[]<>|&;#*?!~=:%^,.-_/@+\r\x00\x1b\x7f\u00a0\u0301\u200d\uff04"
_OPERATORS = (" && ", " || ", " ; ", "; ", ";", " | ", "|", "\n", " & ", " |& ", "&&")
_REDIRECTS = (" > out.txt", " 2>&1", " &> all.log", ">/dev/null", " < in.txt", " > 'a;b'")
_FEEDS = ("bash", "sh -s", "cat", "cat > run.py", "python3 -", "python3", "tee f", "ssh box sh")


class CommandGenerator:
    """Command lines from one seeded stream."""

    def __init__(self, seed: int) -> None:
        self._random = random.Random(seed)

    def lines(self, count: int) -> "list[str]":
        return [self.line() for _ in range(count)]

    def line(self) -> str:
        r = self._random
        kind = r.random()
        if kind < 0.05:
            return "".join(r.choice(_JUNK) for _ in range(r.randint(0, 60)))
        text = self._list(r.choice((1, 1, 1, 2, 2, 3, 4)))
        for _ in range(r.choice((0, 0, 1, 1, 2, 3))):
            text = self._wrapped(text)
        for _ in range(r.choice((0, 0, 0, 1, 2, 4))):
            text = self._respelled(text)
        if r.random() < 0.01:
            text = self._long(text)
        if r.random() < 0.03:
            text = text[: r.randint(0, len(text))]
        return text

    def _list(self, size: int) -> str:
        r = self._random
        text = self._simple()
        for _ in range(size - 1):
            text += r.choice(_OPERATORS) + self._simple()
        return text

    def _simple(self) -> str:
        r = self._random
        if r.random() < 0.5:
            text = r.choice(_SUBJECTS)
        else:
            words = [r.choice(_PROGRAMS), *r.choices(_WORDS, k=r.randint(0, 6))]
            text = r.choice((" ", " ", " ", "  ", "\t")).join(words)
        if r.random() < 0.15:
            text += r.choice(_REDIRECTS)
        if r.random() < 0.1:
            text = f"{r.choice(('X', 'PATH', 'A_b'))}={r.choice(_WORDS)} {text}"
        if r.random() < 0.1:
            prefixes = ("sudo ", "nohup ", "timeout 5 ", "env A=b ", "nice -n 5 ", "exec ", "! ")
            text = r.choice(prefixes) + text
        if r.random() < 0.06:
            text += r.choice((" # note", " #tag's", "#x", " # `date` $(x"))
        return text

    def _wrapped(self, text: str) -> str:
        r = self._random
        single = text.replace("'", "'\\''")
        double = text.replace("\\", "\\\\").replace('"', '\\"')
        tag = r.choice(("EOF", "PY", "'EOF'", '"EOF"', "\\EOF", "$'EOF'"))
        close = tag.strip("'\"\\$")
        shell = r.choice(("bash", "sh", "zsh", "bash.exe", "/bin/bash", "$SHELL"))
        forms = (
            f"{shell} -c '{single}'",
            f'{shell} -lc "{double}"',
            f'eval "{double}"',
            f"eval {text}",
            f"{{ {text}; }}",
            f"$( {text} )",
            f'echo "$({text})"',
            f"x=`{text}`; echo $x",
            f"diff <({text}) <(ls)",
            f"{r.choice(_FEEDS)} <<{tag}\n{text}\n{close}\n",
            f"{r.choice(_FEEDS)} <<-{tag} | sort\n\t{text}\n\t{close}",
            f"{shell} <<< '{single}'",
            f"echo '{single}' | {shell}",
            f"printf '%s' \"{double}\" | xargs -I{{}} {shell} -c {{}}",
            f"env -S '{single}'",
            f"if true; then {text}; else ls; fi",
            f"for f in a b; do {text}; done",
            f"case $1 in a|b) {text};; *) ls;; esac",
            f"f() {{ {text}; }}; f",
            f"X='{single}'; $X",
            f"X=kirocrew; Y=restart; $X $Y; {text}",
            f"Running: {text}",
            f"cmd /c {text}",
            f"arr=({text}); echo ${{arr[0]}}",
            f"{text} $(( 1 << 2 ))",
        )
        return r.choice(forms)

    def _respelled(self, text: str) -> str:
        """*text* with one place spelt another way."""
        r = self._random
        if not text:
            return text
        at = r.randrange(len(text))
        put = ('""', "''", "\\", "\\\n", "$()", "'", '"', "${x}", " ", "\n", "^", "`", "\r\n")
        how = r.random()
        if how < 0.6:
            return text[:at] + r.choice(put) + text[at:]
        if how < 0.7:
            return text[:at] + text[at:].swapcase()
        if how < 0.8:
            return text[:at] + f"$'\\x{ord(text[at]) % 256:02x}'" + text[at + 1 :]
        if how < 0.9:
            return text[:at] + f"[{text[at]}]" + text[at + 1 :]
        return text[:at] + text[at + 1 :]

    def _long(self, text: str) -> str:
        r = self._random
        size = r.choice((2_000, 5_000, 12_000))
        filler = r.choice(
            ("word ", "a;", "'x y' ", "$(ls) ", "\\\n", '"a" ', "x=1 ", "| cat ", "{a,b}", "\u65e5")
        )
        padding = filler * (size // len(filler))
        return r.choice((padding + text, text + " " + padding, f"echo '{padding}' && {text}"))
