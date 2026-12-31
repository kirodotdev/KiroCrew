"""Write a desktop backend tree's boot image (``kiro_crew.boot_image``).

    <tree's python> -s -P packaging/build_boot_image.py [--check]

Run by packaging/build-desktop.sh with the interpreter of the tree it just built, after
every prune and stamp and before signing. An installed desktop app cannot write into its
own tree (a new file breaks the macOS seal, and Program Files and an AppImage are
read-only), so the image a venv install makes for itself after its first start is made
here.

It starts the tree's own gateway once, on an empty temporary home and with every
download, install and report switched off, asks it which modules and patterns that start needed, and hands the answer to
``kiro_crew.boot_image_fill --sealed``. A tree whose gateway does not come up fails the
build: it would not start for anyone.

The installed app runs the image's code and never looks at the files it was made from. Who
changes a module of a finished tree (another package installed over it, a patch) runs this
script once more. ``--check`` builds nothing: it fails when a module's file is no longer
the one the image was made from.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import marshal
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

_START_TIMEOUT_SECS = 300.0
#: After READY: what the page asks for first and the deferred start work still import.
_SETTLE_SECS = 8.0
_READY = "KIROCREW_READY:"


#: What a first start would fetch, install or report. A build needs none of it, and must
#: not depend on the hosts it comes from.
_OFFLINE = {
    "CI": "1",  # the browser set-up
    "DO_NOT_TRACK": "1",
    "KIROCREW_SKIP_APP_STORE_FETCH": "1",
    "KIROCREW_SKIP_FEATURE_VIDEO_DOWNLOAD": "1",
    "KIROCREW_SKIP_KAS_ENGINE_INSTALL": "1",
    "KIROCREW_SKIP_MEMORY_INDEX_INSTALL": "1",
    "KIROCREW_SKIP_MODEL_DOWNLOAD": "1",
    "KIROCREW_UPDATE_NO_CHECKOUT_ROOT": "1",
}


#: What the gateway of a build must not see of the account that builds: settings of another
#: Kiro Crew, its Python's, its session, and every credential a build step holds.
_NOT_PASSED = ("KIROCREW_", "KIRO_", "AWS_", "XDG_", "DBUS_")
_NOT_PASSED_WORDS = ("TOKEN", "SECRET", "PASSWORD", "PASSPHRASE", "CREDENTIAL", "_KEY")
_NOT_PASSED_NAMES = ("PYTHONPATH", "PYTHONHOME", "PYTHONPYCACHEPREFIX")


def _passed(name: str) -> bool:
    upper = name.upper()
    return not (
        upper.startswith(_NOT_PASSED)
        or upper in _NOT_PASSED_NAMES
        or any(word in upper for word in _NOT_PASSED_WORDS)
    )


def _environment(home: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if _passed(k)}
    temp, roaming, local = (home / leaf for leaf in ("tmp", "roaming", "local"))
    for folder in (temp, roaming, local):
        folder.mkdir(exist_ok=True)
    return (
        env
        | _OFFLINE
        | {name: str(temp) for name in ("TMPDIR", "TEMP", "TMP")}
        # A first start writes there too: its launcher link, the agent's settings, a run folder.
        | {"HOME": str(home), "USERPROFILE": str(home)}
        | {"APPDATA": str(roaming), "LOCALAPPDATA": str(local)}
        | {
            # No table there means no former built-in app is fetched.
            "KIROCREW_HARNESS_ADOPTION_PINS": str(home / "adoption-pins.json"),
            "KIROCREW_HOME": str(home / "crew"),
            "KIRO_HOME": str(home / "kiro"),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONNOUSERSITE": "1",
        }
    )


def _opened_files() -> dict[str, None]:
    """From here on, each file this process opens for its content, in order. What the
    import system opens is left out: the image serves it. So is an archive: a start needs
    the few modules of it that the image lacks, and not to read all of it ahead."""
    opened: dict[str, None] = {}

    def hook(event: str, args: tuple[object, ...]) -> None:
        if event == "open" and args and isinstance(args[0], str) and args[0][-4:] != ".zip":
            opener = sys._getframe(1).f_code.co_filename
            if not opener.startswith("<frozen importlib"):
                opened.setdefault(args[0])

    sys.addaudithook(hook)
    return opened


def _put_answer(answer: Path, value: object) -> None:
    partial = answer.with_suffix(".partial")
    # nosemgrep: python.lang.security.audit.marshal.marshal-usage -- bytes of this build's own, never input
    partial.write_bytes(marshal.dumps(value))
    os.replace(partial, answer)


def _take_answer(answer: Path) -> Any:
    # nosemgrep: python.lang.security.audit.marshal.marshal-usage -- bytes of this build's own, never input
    return marshal.loads(answer.read_bytes())


def _traced_gateway(answer: Path) -> None:
    """In the child: run the gateway, and write what its start needed to *answer*."""
    import runpy

    opened = _opened_files()
    from kiro_crew import boot_image, boot_prefetch

    real = sys.stdout

    def write_answer() -> None:
        reads = list(opened)
        time.sleep(_SETTLE_SECS)
        first = boot_image.modules_before_the_image()
        request = boot_image.refresh_request()
        if request is not None and sys.platform == "win32":
            request["reads"] = boot_prefetch.start_reads(boot_image.image_path(), first, reads)
        _put_answer(answer, request)

    class Watch:
        def __getattr__(self, name: str) -> object:
            return getattr(real, name)

        def write(self, text: str) -> int:
            if text.startswith(_READY):
                threading.Thread(target=write_answer, daemon=True).start()
                return len(text)  # the line carries a sign-in token: never in a build log
            return real.write(text)

    sys.stdout = Watch()  # type: ignore[assignment]
    sys.argv = ["kirocrew", "gateway", "--test-mode"]
    runpy.run_module("kiro_crew", run_name="__main__", alter_sys=False)


def _imported_codegen(answer: Path) -> None:
    """In the child: write the patterns and dataclass texts the gateway's own imports make
    to *answer*. The traced gateway has an empty adoption table, and some patterns list
    what the shipped table holds."""
    from kiro_crew import _bootstrap, boot_image

    _bootstrap.prepare_gateway_imports()
    import kiro_crew.cli_server
    import kiro_crew.dashboard.server
    import kiro_crew.slack.gateway  # noqa: F401

    request = boot_image.refresh_request()
    _put_answer(answer, {} if request is None else request["codegen"])


def _stop(child: subprocess.Popen[bytes]) -> None:
    """End the gateway: its own shutdown where a signal can ask for it, else its tree."""
    from kiro_crew import platform_compat

    if child.poll() is None:
        if platform_compat.IS_POSIX:
            child.terminate()
        else:
            # A child of the gateway that ends by itself meanwhile makes taskkill fail.
            with contextlib.suppress(OSError):
                platform_compat.kill_process_tree(child.pid)
    try:
        child.wait(60)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait()


def _trace(home: Path) -> dict[str, object]:
    answer = home / "request"
    log = home / "gateway.log"
    with open(log, "wb") as err:
        child = subprocess.Popen(
            [sys.executable, "-s", "-P", __file__, "--trace", str(answer)],
            env=_environment(home),
            cwd=home,
            stdin=subprocess.DEVNULL,
            stdout=err,
            stderr=err,
        )
        try:
            deadline = time.monotonic() + _START_TIMEOUT_SECS
            while not answer.exists():
                if child.poll() is not None or time.monotonic() > deadline:
                    tail = log.read_bytes()[-4000:].decode("utf-8", "replace")
                    raise SystemExit(f"ERROR: the built backend's gateway did not start:\n{tail}")
                time.sleep(0.2)
        finally:
            _stop(child)
    request = _take_answer(answer)
    if request is None:
        raise SystemExit("ERROR: the built tree already has a boot image")
    return request


def _shipped_codegen(home: Path) -> dict[bytes, object]:
    """What :func:`_imported_codegen` finds with the tables the tree ships."""
    answer = home / "codegen"
    env = _environment(home)
    del env["KIROCREW_HARNESS_ADOPTION_PINS"]
    subprocess.run(
        [sys.executable, "-s", "-P", __file__, "--codegen", str(answer)],
        env=env,
        cwd=home,
        stdin=subprocess.DEVNULL,
        check=True,
        timeout=_START_TIMEOUT_SECS,
    )
    return _take_answer(answer)


def _check() -> int:
    from kiro_crew import boot_image, packed_modules

    image = boot_image.BootImage.open(boot_image.image_path())
    if image is None or not image.sealed:
        raise SystemExit("ERROR: this tree has no boot image that its Python can use")

    def unchanged(name: str, digest: bytes) -> bool:
        entry = image.entry(name)
        assert entry is not None
        try:
            try:
                source: bytes | None = Path(entry.path).read_bytes()
            except (FileNotFoundError, NotADirectoryError):  # a file that is there wins
                source = packed_modules.source(entry.path)
        except OSError:
            return False
        return source is not None and boot_image.source_digest(source) == digest

    changed = [name for name, digest in image.sources.items() if not unchanged(name, digest)]
    if changed:
        raise SystemExit(
            f"ERROR: {len(changed)} module(s) changed after the boot image was made, and the app "
            f"would run their old code: {', '.join(changed[:10])}\n"
            "Make the image again: run this script without --check."
        )
    print(f"boot image: the files of its {len(image.sources)} modules are unchanged")
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--trace", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--codegen", type=Path, help=argparse.SUPPRESS)
    parser.add_argument(
        "--check",
        action="store_true",
        help="build nothing; fail when a module's file changed after the image was made",
    )
    args = parser.parse_args(argv)
    if args.trace is not None:
        _traced_gateway(args.trace)
        return 0
    if args.codegen is not None:
        _imported_codegen(args.codegen)
        return 0
    from kiro_crew import platform_compat

    if not platform_compat.is_bundled_interpreter():
        raise SystemExit("ERROR: run this with the Python of a built desktop backend tree")
    if args.check:
        return _check()
    spec = importlib.util.find_spec("kiro_crew")
    assert spec is not None and spec.origin is not None
    image = (
        Path(spec.origin).parent
        / "__pycache__"
        / (f"gateway-boot.{sys.implementation.cache_tag}.image")
    )
    reads = image.with_suffix(".reads")
    for made_before in (image, reads):  # a start with either is not the one to trace
        made_before.unlink(missing_ok=True)
    image.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="kc-boot-image-", ignore_cleanup_errors=True) as temp:
        home = Path(temp)
        request = _trace(home)
        listed = request.pop("reads", None)
        request["codegen"] = _shipped_codegen(home) | request["codegen"]  # type: ignore[operator]
        subprocess.run(
            [
                *(sys.executable, "-s", "-P", "-X", "no_debug_ranges"),
                *("-m", "kiro_crew.boot_image_fill", "--sealed", str(image)),
            ],
            # nosemgrep: python.lang.security.audit.marshal.marshal-usage -- bytes of this build's own, never input
            input=marshal.dumps(request),
            env=_environment(home),
            check=True,
        )
    modules = len(request["modules"])  # type: ignore[arg-type]
    print(f"boot image: {modules} modules, {image.stat().st_size / 1048576:.1f} MiB")
    if listed is not None:
        from kiro_crew import boot_prefetch

        count = boot_prefetch.write_list(listed, str(reads))  # type: ignore[arg-type]
        print(f"boot prefetch: {count} files")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
