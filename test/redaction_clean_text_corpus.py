"""Several thousand texts of the shapes the gateway searches for credentials.

Command lines, tool output, slices of this package's own files, JSON, paths, prose in
several languages and texts cut at the callers' limits, a third of them with a synthetic
credential in them, beside the suite's own redaction cases. Seeded, so every run asks the
same questions. Plain module, never collected.
"""

from __future__ import annotations

import json
import random
from pathlib import Path

from redaction_structured_cases import benign_cases, github_classic, secret_cases
from redaction_verifier_corpus import AMBIGUOUS, BENIGN, LEAKS

import kiro_crew
from kiro_crew.testing import synthetic_credentials as synthetic

#: A companion's approval address (a placeholder), and another set's.
APPROVE = "https://approve.example.com/auth"
OTHER = "https://other.example.com/ok"

#: Where the gateway's callers cut a text, or a reader of one changes how it reads it.
CUTS = (16, 40, 128, 500, 1_499, 1_500, 1_501, 2_046, 2_047, 2_048, 4_094, 4_096)

_PROSE = (
    "Open the settings page and choose a name for the new chat before you start it.",
    "Die Sitzung wurde beendet, bevor die Antwort vollständig übertragen war.",
    "El agente no encontró ningún archivo que coincida con el patrón indicado.",
    "La réponse est prête ; relisez-la avant de l’envoyer à toute l’équipe.",
    "会话已经结束，请先保存更改，然后再打开新的窗口。密码框留空即可。",
    "このファイルは別のセッションで編集されています。もう一度読み込んでください。",
    "이 작업은 백그라운드에서 실행되며 완료되면 알림이 표시됩니다.",
    "Сеанс завершён, изменения сохранены в журнале вместе с ключами сборки.",
    "यह सत्र समाप्त हो गया है, कृपया पृष्ठ को फिर से लोड करें।",
    "انتهت الجلسة قبل حفظ التغييرات، أعد المحاولة بعد قليل.",
)
_COMMANDS = (
    "git -C {path} log --oneline -n {n} -- {word}.py",
    "rg -n --hidden '{word}' {path} | head -{n}",
    "docker run --rm -p {n}:80 -e MODE={word} registry.example.com/{word}:{n}",
    "curl -sS -H 'Accept: application/json' https://api.example.com/v1/{word}?page={n}",
    "aws s3 cp {path} s3://example-{word}/{n}/ --region us-west-2",
    "python -m pytest -q {path}/test_{word}.py -k 'case_{n}'",
    "psql -h db.example.com -U app -d {word} -c 'select count(*) from t{n}'",
    "find {path} -name '*.{word}' -mtime -{n} -print0 | xargs -0 wc -l",
    "export {upper}_TIMEOUT={n}; ./run {word} --password-stdin < {path}",
)
_OUTPUT = (
    "-rw-r--r--. 1 dev dev {n} Jan  1 12:03 {word}.py",
    '{path}/{word}.py:{n}:    raise ValueError("{word}")',
    "PASSED test/test_{word}.py::test_case_{n}",
    '  File "{path}/{word}.py", line {n}, in {word}',
    "commit {sha}\nAuthor: Dev <dev@example.com>\n\n    {word} {n}",
    "[2027-01-01 04:{m:02d}:07] INFO {word}: {n} rows in {m} ms",
    "\x1b[32m{word}\x1b[0m {n}/{n} ok",
    "{word} token={n}",
)
_WORDS = ("gateway", "session", "token", "secret", "reader", "password", "folder", "api_key")


def _planted(seed: int) -> tuple[str, ...]:
    """Credentials of each kind, alone and after the label that makes one of a value."""
    return (
        github_classic(seed=seed),
        "aws_secret_access_key=" + synthetic.aws_secret(seed),
        "Authorization: Bearer " + synthetic.synth(32, seed=seed),
        'password: "' + synthetic.synth(20, seed=seed) + '"',
        f"{APPROVE}?token=" + synthetic.synth(24, seed=seed),
        f"{OTHER}?token=" + synthetic.synth(24, seed=seed),
        # Read only past a quote its own quoting escapes, or only as its JSON decodes.
        f"DB_PASSWORD='ab'\\''{synthetic.synth(24, seed=seed)}'",
        f'{{"a": "pass\\u0077ord={synthetic.synth(24, seed=seed)}"}}',
        # A window of a stream: the label came before it.
        synthetic.synth(24, seed=seed),
        synthetic.SAMPLE_SLACK_BOT_TOKEN,
    )


def corpus(seed: int = 27) -> list[str]:
    """The texts, each once, in a fixed order."""
    rng = random.Random(seed)
    package = Path(kiro_crew.__file__).parent
    sources = sorted(p for p in package.glob("*.py") if p.stat().st_size > 6_000)
    files = [p.read_text(encoding="utf-8") for p in rng.sample(sources, 60)]

    def filled(template: str) -> str:
        word, n = rng.choice(_WORDS), rng.randrange(1, 9_000)
        path = f"/home/dev/work/{rng.choice(_WORDS)}/{rng.choice(_WORDS)}_{n}"
        return template.format(
            word=word,
            upper=word.upper(),
            n=n,
            m=n % 60,
            path=path,
            sha=f"{rng.getrandbits(160):040x}",
        )

    def piece() -> str:
        text = rng.choice(files)
        size = rng.choice((12, 30, 90, 400, 1_800, 2_600, 5_000))
        start = rng.randrange(len(text) - 1_000)
        return text[start : start + size]

    def value(depth: int = 2) -> object:
        kind = rng.randrange(5 if depth else 3)
        if kind == 0:
            return rng.randrange(10_000)
        if kind in (1, 2):
            return filled(rng.choice(_COMMANDS + _OUTPUT)) if kind == 1 else rng.choice(_PROSE)
        if kind == 3:
            return [value(depth - 1) for _ in range(rng.randrange(1, 4))]
        return {rng.choice(_WORDS): value(depth - 1) for _ in range(rng.randrange(1, 4))}

    makers = (
        lambda: filled(rng.choice(_COMMANDS)),
        lambda: "\n".join(filled(rng.choice(_OUTPUT)) for _ in range(rng.choice((1, 1, 3, 12)))),
        piece,
        lambda: json.dumps({"input": value()}, ensure_ascii=rng.random() < 0.5),
        lambda: json.dumps({"text": json.dumps(value())}),
        lambda: filled("{path}/{word}.json"),
        lambda: " ".join(rng.choices(_PROSE, k=rng.choice((1, 1, 2, 6)))),
        lambda: rng.choice(_WORDS) + rng.choice(("", "=", ": ", "-")) + str(rng.randrange(99)),
    )
    texts = [text for _, text, *_ in secret_cases()] + [text for _, text in benign_cases()]
    texts += [row[2] for row in (*BENIGN, *LEAKS, *AMBIGUOUS)]
    for number in range(4_400):
        text = makers[number % len(makers)]()
        if number % 3 == 0:
            at = rng.randrange(len(text) + 1)
            secret = rng.choice(_planted(number))
            text = (
                text[:at] + rng.choice((" ", "\n", "")) + secret + rng.choice((" ", "")) + text[at:]
            )
        texts.append(text)
    for cut in CUTS:
        for number in range(20):
            # A credential that ends at the cut, one the cut parts, and none.
            secret = rng.choice(_planted(number))
            kept = len(secret) if number % 3 == 0 else rng.randrange(len(secret))
            filler = (filled(rng.choice(_COMMANDS)) + " ") * (cut // 20 + 1)
            head = filler[: max(0, cut - kept)]
            texts.append((head + secret)[:cut] if number % 3 != 2 else filler[:cut])
    texts += ["", " ", "\n", "a", "\ud800", "x" * 3_000]
    return list(dict.fromkeys(texts))
