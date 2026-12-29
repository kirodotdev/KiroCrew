"""A system ssh include's stand-in is read-only and lands on the file, on a real kernel.

``test_sandbox_launcher_ssh_includes.py`` drives the stage against a libc that renames the
copy into place, which cannot show what the kernel does with the mounts. Here a user and
mount namespace mounts a tmpfs as the private stand-in stage, the rendered launcher program
binds the copy over an include under ``tmp_path``, and the include's name must then reach a
read-only mount holding the same bytes, mode 0444, that a write or a chmod cannot change, and
that stays after the stage is detached, as ``retire_stand_in_stage`` detaches it.

Linux needs unprivileged user and mount namespaces, which the namespace-sandbox CI job
provides and the shard runners do not, so there the test skips with that reason. It skips,
never fails, where ``unshare`` or a tmpfs mount is unavailable.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import textwrap

import pytest
from test_sandbox_launcher_program import payload

from kiro_crew import sandbox_launcher
from kiro_crew.sandbox import userns_available
from kiro_crew.testing.wait import default_timeout

pytestmark = [
    pytest.mark.skipif(sys.platform != "linux", reason="Linux namespace launcher only"),
    pytest.mark.skipif(
        not userns_available(),
        reason="this host cannot build the namespace sandbox (no unprivileged user and mount "
        "namespaces)",
    ),
]

_INNER = textwrap.dedent("""\
    import errno
    import importlib.util
    import json
    import os
    import sys

    stage, target, program_file, plan_file = sys.argv[1:5]
    spec = importlib.util.spec_from_file_location("launcher_program", program_file)
    program = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(program)
    libc = program._load_libc()
    if libc.mount(b"tmpfs", stage.encode(), b"tmpfs", 2 | 4, b"mode=0700") != 0:
        sys.exit(42)
    with open(plan_file, encoding="utf-8") as fh:
        run = program.Launch(json.load(fh), libc, environ={})
    run.src_prefix = "kirocrew_sb_test_"
    before = os.stat(target)
    with open(target, "rb") as fh:
        data = fh.read()
    run.system_ssh_includes = [(target.encode(), (before.st_dev, before.st_ino))]
    fd = os.open(stage, os.O_PATH | os.O_DIRECTORY)
    run.stand_in_stage = (fd, stage, None)
    program.stand_in_system_ssh_includes(run)
    run.stand_in_stage = None
    os.close(fd)
    if libc.umount2(stage.encode(), 2) != 0:
        sys.stderr.write("could not detach the stage\\n")
        sys.exit(3)

    after = os.stat(target)
    if (after.st_dev, after.st_ino) == (before.st_dev, before.st_ino):
        sys.stderr.write("the name does not reach a copy\\n")
        sys.exit(1)
    if after.st_mode & 0o7777 != 0o444:
        sys.stderr.write("the copy's mode is %o\\n" % (after.st_mode & 0o7777))
        sys.exit(1)
    with open(target, "rb") as fh:
        if fh.read() != data:
            sys.stderr.write("the copy holds other bytes\\n")
            sys.exit(1)
    if not os.statvfs(target).f_flag & os.ST_RDONLY:
        sys.stderr.write("the copy's mount is not read-only\\n")
        sys.exit(1)
    for attempt in (lambda: open(target, "ab"), lambda: os.chmod(target, 0o644)):
        try:
            attempt()
        except OSError as exc:
            if exc.errno != errno.EROFS:
                raise
        else:
            sys.stderr.write("the copy could be changed\\n")
            sys.exit(2)
    print("OK")
    """)


def test_the_copy_is_a_read_only_mount_on_the_include(tmp_path):
    """Every mount and file is under ``tmp_path``, in namespaces that end with the run."""
    unshare = shutil.which("unshare")
    if unshare is None:
        pytest.skip("unshare not available on this host")
    probe = subprocess.run(
        [unshare, "-Urm", "--propagation", "private", "true"],
        capture_output=True,
        cwd=str(tmp_path),
        timeout=default_timeout(),
    )
    if probe.returncode != 0:
        pytest.skip(
            "user namespaces unavailable: %s" % probe.stderr.decode(errors="replace").strip()
        )

    stage = tmp_path / "stage"
    stage.mkdir()
    include = tmp_path / "50-redhat.conf"
    include.write_bytes(b"GSSAPIAuthentication yes\n")
    include.chmod(0o644)
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps(payload()))
    inner = tmp_path / "inner_stage.py"
    inner.write_text(_INNER)
    program_file = tmp_path / "launcher_program.py"
    program_file.write_text(sandbox_launcher.launcher_program_source(), encoding="utf-8")
    result = subprocess.run(
        [
            unshare,
            "-Urm",
            "--propagation",
            "private",
            sys.executable,
            str(inner),
            str(stage),
            str(include),
            str(program_file),
            str(plan),
        ],
        capture_output=True,
        cwd=str(tmp_path),
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
    )
    if result.returncode == 42:
        pytest.skip("tmpfs mount unavailable inside the namespace: %s" % result.stderr)

    assert result.returncode == 0, (
        f"the include's stand-in is not a read-only copy on the file: "
        f"stdout={result.stdout!r} stderr={result.stderr!r}"
    )
    assert "OK" in result.stdout
    assert "WARNING" not in result.stderr
    assert include.read_bytes() == b"GSSAPIAuthentication yes\n"
