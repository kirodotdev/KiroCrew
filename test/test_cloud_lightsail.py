"""The Lightsail lane's calls, sizes, user data and install script.

``cloud/lightsail.py`` is driven through a recording ``call`` so the argv the CLI would get
is pinned; the user data and the install text are rendered and read as text. Nothing here
reaches AWS.
"""

from __future__ import annotations

import os
import subprocess
from typing import Any

import pytest

from kiro_crew.cloud import (
    lightsail,
    lightsail_install,
    lightsail_sizes,
    lightsail_userdata,
    sizes,
)
from kiro_crew.cloud.aws import AWSError
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

ACTIVATION_ID = "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
ACTIVATION_CODE = "Zk9vQmFyQmF6UXV4MTIzNDU2Nzg5MA=="


class _Calls:
    def __init__(self, answers: list[Any] | None = None, error: AWSError | None = None) -> None:
        self.argv: list[list[str]] = []
        self.kw: list[dict] = []
        self.answers = list(answers or [])
        self.error = error

    def __call__(self, args: list[str], profile: str, region: str, **kw: Any) -> Any:
        self.argv.append(list(args))
        self.kw.append(kw)
        if self.error is not None:
            raise self.error
        return self.answers.pop(0) if self.answers else {}


def _not_found() -> AWSError:
    return AWSError(
        "lightsail:GetInstance failed",
        stderr="An error occurred (NotFoundException) when calling the GetInstance operation",
    )


# ── calls ──


def test_create_sends_the_user_data_by_file_with_both_tags() -> None:
    calls = _Calls()
    lightsail.create_instance(
        name="kc-abc",
        zone="us-east-1a",
        bundle_id="xlarge_3_0",
        user_data_path="/stage/x/user-data.sh",
        tag="kc-abc",
        profile="p",
        region="us-east-1",
        call=calls,
    )
    argv = calls.argv[0]
    assert argv[:2] == ["lightsail", "create-instances"]
    assert argv[argv.index("--user-data") + 1] == "file:///stage/x/user-data.sh"
    assert argv[argv.index("--ip-address-type") + 1] == "ipv4"
    assert argv[argv.index("--blueprint-id") + 1] == "amazon_linux_2023"
    tags = argv[argv.index("--tags") + 1 :]
    assert tags == ["key=kirocrew:managed,value=true", "key=kirocrew:launch,value=kc-abc"]
    assert calls.kw[0]["visible_dirs"] == ("/stage/x",)
    for word in ("--key-pair-name", "--add-ons", "static", "snapshot"):
        assert word not in " ".join(argv)


def test_closing_ports_replaces_every_rule_with_none() -> None:
    calls = _Calls()
    lightsail.close_public_ports("kc-abc", profile="", region="", call=calls)
    assert calls.argv[0][-2:] == ["--port-infos", "[]"]


def test_a_missing_instance_reads_none_and_a_missing_delete_reads_false() -> None:
    assert (
        lightsail.get_instance("kc-abc", profile="", region="", call=_Calls(error=_not_found()))
        is None
    )
    assert not lightsail.delete_instance(
        "kc-abc", profile="", region="", call=_Calls(error=_not_found())
    )
    other = AWSError("denied", stderr="An error occurred (AccessDeniedException) when ...")
    with pytest.raises(AWSError):
        lightsail.get_instance("kc-abc", profile="", region="", call=_Calls(error=other))


def test_an_empty_get_instance_response_does_not_prove_absence() -> None:
    with pytest.raises(AWSError):
        lightsail.get_instance("kc-abc", profile="", region="", call=_Calls([{}]))


def test_delete_drops_add_ons_too() -> None:
    calls = _Calls()
    assert lightsail.delete_instance("kc-abc", profile="", region="", call=calls)
    assert calls.argv[0][-1] == "--force-delete-add-ons"


@pytest.mark.parametrize("name", ["", "-x", "a b", "a;rm", "x"])
def test_a_name_lightsail_would_refuse_is_refused_first(name: str) -> None:
    with pytest.raises(ValueError):
        lightsail.instance_name(name)


def test_zones_bundles_and_blueprints_are_read_from_lightsail() -> None:
    regions = {
        "regions": [
            {
                "name": "us-east-1",
                "availabilityZones": [
                    {"zoneName": "us-east-1a", "state": "available"},
                    {"zoneName": "us-east-1b", "state": "impaired"},
                ],
            }
        ]
    }
    assert lightsail.available_zones("us-east-1", profile="", call=_Calls([regions])) == [
        "us-east-1a"
    ]
    assert lightsail.available_zones("eu-west-9", profile="", call=_Calls([regions])) == []
    bundles = {
        "bundles": [
            {"bundleId": "xlarge_3_0", "isActive": True, "supportedPlatforms": ["LINUX_UNIX"]},
            {"bundleId": "xlarge_win_3_0", "isActive": True, "supportedPlatforms": ["WINDOWS"]},
        ]
    }
    assert lightsail.bundle_active("xlarge_3_0", profile="", region="", call=_Calls([bundles]))
    assert not lightsail.bundle_active(
        "xlarge_win_3_0", profile="", region="", call=_Calls([bundles])
    )
    blueprints = {"blueprints": [{"blueprintId": "amazon_linux_2023", "isActive": True}]}
    assert lightsail.blueprint_active(profile="", region="", call=_Calls([blueprints]))


def test_a_region_without_a_lightsail_endpoint_reads_as_not_offered() -> None:
    no_endpoint = AWSError(
        "lightsail:GetRegions failed",
        stderr='Could not connect to the endpoint URL: "https://lightsail.us-west-1.amazonaws.com/"',
    )
    listed = {"regions": [{"name": "us-east-1", "availabilityZones": []}]}
    asked: list[str] = []

    def call(args, profile, region, **kw):
        asked.append(region)
        if region == "us-west-1":
            raise no_endpoint
        return listed

    assert lightsail.available_zones("us-west-1", profile="", call=call) == []
    assert asked == ["us-west-1", lightsail.REGIONS_HOME]
    listed["regions"].append({"name": "us-west-1", "availabilityZones": []})
    with pytest.raises(AWSError, match="lightsail:GetRegions failed"):
        lightsail.available_zones("us-west-1", profile="", call=call)


def test_the_ec2_id_comes_from_the_support_code_only() -> None:
    assert lightsail.ec2_instance_id({"supportCode": "123456/i-0a1b2c3d4e5f60718"}) == (
        "i-0a1b2c3d4e5f60718"
    )
    assert lightsail.ec2_instance_id({"supportCode": "123456/not-an-id"}) == ""
    assert lightsail.ec2_instance_id({}) == ""


# ── sizes ──


def test_every_shared_size_key_maps_to_a_16_gb_or_larger_ipv4_bundle() -> None:
    assert set(lightsail_sizes.BUNDLES) == set(sizes.TIERS_BY_KEY)
    for bundle in lightsail_sizes.BUNDLES.values():
        assert bundle.ram_gb >= 16
        assert "ipv6" not in bundle.bundle_id
    assert lightsail_sizes.bundle_for("light").approx_usd_per_hr == 0.1129
    with pytest.raises(KeyError):
        lightsail_sizes.bundle_for("m7g.large")


# ── install ──


def test_the_node_pins_are_the_ec2_templates() -> None:
    pins = lightsail_install.node_pins()
    template = (
        lightsail_install.Path(lightsail_install.__file__).parent
        / "templates"
        / "kirocrew-ec2.yaml"
    ).read_text(encoding="utf-8")
    assert f"NODE_V={pins.version}" in template
    assert f"NODE_SHA={pins.sha256}" in template
    assert f"NODE_MIN={pins.minimum}" in template


@pytest.mark.parametrize("ref", ["main; rm -rf /", "../x", "-b", "a b", "$(x)"])
def test_a_ref_a_shell_or_git_reads_specially_is_refused(ref: str) -> None:
    with pytest.raises(ValueError):
        lightsail_install.checked_ref(ref)


def test_an_empty_ref_installs_main() -> None:
    assert lightsail_install.checked_ref("") == "main"
    assert lightsail_install.checked_ref("v1.2.3") == "v1.2.3"


def test_the_run_script_prints_its_state_and_parses() -> None:
    assert lightsail_install.parse_state("x\nKCLS-STATE done\n") == "done"
    assert lightsail_install.parse_state("KCLS-STATE failed: Node.js checksum") == (
        "failed: Node.js checksum"
    )
    assert lightsail_install.parse_state("") == ""
    text = lightsail_install.run_script(lightsail_install.Source(ref="v1.2.3"), 60)
    assert "KCLS-STATE" in text


SHIPPED = lightsail_install.Source(
    bucket="kirocrew-src-000000000000-us-east-1",
    key="lightsail/AROAEXAMPLE:mi-0123/kc-abc/kirocrew-src.tar.gz",
    account="000000000000",
    region="us-east-1",
)


_POSIX_SHELL = pytest.mark.skipif(os.name == "nt", reason="runs the scripts in a POSIX bash")


@_POSIX_SHELL
@pytest.mark.parametrize("source", [lightsail_install.Source(ref="v1.2.3"), SHIPPED])
def test_the_run_script_starts_the_install_once_and_is_valid_shell(source) -> None:
    text = lightsail_install.run_script(source, 60)
    start = text.index("registering|prepared)")
    assert start < text.index("systemd-run", start) < text.index("deadline=")
    done = subprocess.run(
        ["bash", "-n"], input=text, capture_output=True, text=True, encoding="utf-8"
    )
    assert done.returncode == 0, done.stderr
    body = lightsail_install.install_body(source)
    done = subprocess.run(
        ["bash", "-n"], input=body, capture_output=True, text=True, encoding="utf-8"
    )
    assert done.returncode == 0, done.stderr


def test_a_shipped_source_is_read_as_root_with_the_owner_pinned() -> None:
    body = lightsail_install.install_body(SHIPPED)
    assert "HOME=/root aws s3api get-object" in body
    assert "--expected-bucket-owner 000000000000" in body
    assert "git clone" not in body
    clone = lightsail_install.install_body(lightsail_install.Source(ref="v1.2.3"))
    assert "--branch v1.2.3" in clone and "s3api" not in clone


@pytest.mark.parametrize(
    "bad",
    [
        {"bucket": "Bad_Bucket"},
        {"key": "../x"},
        {"account": "123"},
        {"region": "us-east-1; reboot"},
    ],
)
def test_a_malformed_shipped_source_is_refused(bad: dict) -> None:
    import dataclasses

    with pytest.raises(ValueError):
        lightsail_install.install_body(dataclasses.replace(SHIPPED, **bad))


# ── user data ──


def _render(**kw: str) -> str:
    args = {
        "activation_id": ACTIVATION_ID,
        "activation_code": ACTIVATION_CODE,
        "region": "us-east-1",
    }
    args.update(kw)
    return lightsail_userdata.render(**args)


def test_the_user_data_stops_and_masks_ssh_first() -> None:
    text = _render()
    lines = text.splitlines()
    assert lines[0] == "#!/bin/bash" and lines[1] == lightsail_userdata.SSH_OFF
    assert "systemctl mask sshd.service sshd.socket" in lines[1]
    assert text.index("amazon-ssm-agent -register") < text.index("state prepared")
    assert '"ConsumptionOrder":["OnPrem"]' in text


def test_the_user_data_carries_three_values_and_nothing_of_this_machine(monkeypatch) -> None:
    monkeypatch.setenv("KIRO_API_KEY", "kiro-key-value-that-must-not-travel")
    text = _render()
    assert ACTIVATION_ID in text and ACTIVATION_CODE in text and "us-east-1" in text
    assert text.count(ACTIVATION_CODE) == 1
    assert "kiro-key-value-that-must-not-travel" not in text
    assert os.path.expanduser("~") not in text.replace(f"/home/{lightsail.RUN_AS}", "")
    for word in ("KIRO_API_KEY", "POD_KIRO_API_KEY", "token", "AWS_SECRET", "aws_access_key"):
        assert word not in text
    assert len(text.encode("utf-8")) <= lightsail_userdata.MAX_BYTES


@pytest.mark.parametrize(
    "bad",
    [
        {"activation_id": "not-a-uuid"},
        {"activation_code": "short"},
        {"activation_code": "x' ; rm -rf / ; '" + "a" * 20},
        {"region": "us-east-1; reboot"},
    ],
)
def test_a_value_outside_its_pattern_is_refused(bad: dict) -> None:
    with pytest.raises(ValueError):
        _render(**bad)


@_POSIX_SHELL
def test_the_user_data_is_valid_shell() -> None:
    done = subprocess.run(
        ["bash", "-n"], input=_render(), capture_output=True, text=True, encoding="utf-8"
    )
    assert done.returncode == 0, done.stderr


def _shim(folder, name: str, body: str) -> None:
    path = folder / name
    path.write_text("#!/bin/bash\n" + body, encoding="utf-8")
    path.chmod(0o755)


def _install_rig(tmp_path, state: str, *, run_unit: bool = True):
    """The real shell, with root, systemd and the network replaced by local stand-ins.

    ``systemctl`` reports the install unit as not running; a started unit runs to its end
    before ``systemd-run`` returns, or (``run_unit=False``) dies right after it wrote
    ``installing``. Answers ``(send, calls)``.
    """
    bin_dir, root = tmp_path / "bin", tmp_path / "root"
    bin_dir.mkdir()
    for sub in ("state", "home/ec2-user", "log"):
        (root / sub).mkdir(parents=True)
    calls = tmp_path / "calls"
    # sudo: drop its options and run the command as this user.
    _shim(
        bin_dir,
        "sudo",
        'while [ "${1#-}" != "$1" ]; do case "$1" in -u) shift ;; esac; shift; done\n"$@"\n',
    )
    state_file = root / "state" / "state"
    unit = '"$@"' if run_unit else f"echo installing > {state_file}"
    _shim(
        bin_dir,
        "systemd-run",
        f'echo start >> {calls}\nwhile [ "${{1#-}}" != "$1" ]; do shift; done\n{unit}\n',
    )
    _shim(bin_dir, "systemctl", "exit 3\n")
    _shim(
        bin_dir,
        "git",
        'd="${@: -1}"; mkdir -p "$d"; printf "echo installed\\n" > "$d/install.sh"\n',
    )
    for name in ("kirocrew", "loginctl", "chown"):
        _shim(bin_dir, name, "exit 0\n")

    def localize(text: str) -> str:
        for real, here in (
            (lightsail_install.STATE_DIR, str(root / "state")),
            (lightsail_install.LOG_FILE, str(root / "log" / "install.log")),
            (f"/home/{lightsail.RUN_AS}", str(root / "home" / lightsail.RUN_AS)),
            ("/tmp/kcinstall.sh", str(tmp_path / "kcinstall.sh")),
        ):
            text = text.replace(real, here)
        return text

    state_file.write_text(state + "\n", encoding="utf-8")
    source = lightsail_install.Source(ref="v1.2.3")
    script = localize(lightsail_install.run_script(source, 30, 1))
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp_path)}

    def send() -> str:
        done = subprocess.run(
            ["bash", "-c", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            timeout=FALLBACK_TIMEOUT_SECS,
        )
        return lightsail_install.parse_state(done.stdout)

    def started() -> list[str]:
        return calls.read_text(encoding="utf-8").splitlines() if calls.exists() else []

    return send, started


@_POSIX_SHELL
def test_the_run_script_installs_once_and_a_second_send_only_waits(tmp_path) -> None:
    send, started = _install_rig(tmp_path, "prepared")
    assert send() == "done"
    assert send() == "done"
    assert started() == ["start"]


@_POSIX_SHELL
def test_an_install_a_reboot_ended_is_started_again(tmp_path) -> None:
    send, started = _install_rig(tmp_path, "installing")
    assert send() == "done"
    assert started() == ["start"]


@_POSIX_SHELL
def test_a_wait_on_an_install_that_stopped_ends_at_once(tmp_path) -> None:
    send, started = _install_rig(tmp_path, "prepared", run_unit=False)
    assert send() == "failed: install stopped"
    assert started() == ["start"]
