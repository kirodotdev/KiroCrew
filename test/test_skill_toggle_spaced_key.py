"""The skill switches change ``inject_on_trigger : false`` and ``pinned : true``, which the
loader reads as those settings; the builtin sync and its check keep the exact rule."""

from __future__ import annotations

import pytest

from kiro_crew.frontmatter import SKILL_LOADER, parse_frontmatter
from kiro_crew.skills import SkillsLoader, _strip_carried_opt_out
from kiro_crew.skills_builtin_sync import _carried_skill_md


def _write(root, name: str, text: str):
    skill = root / name
    skill.mkdir(parents=True)
    md = skill / "SKILL.md"
    md.write_bytes(text.encode("utf-8"))
    return md


#: A spaced opt-out, its line ending, and the indented lines after it, which stay.
OPT_OUTS = {
    "space": ("inject_on_trigger : false", "\n", ""),
    "tab": ("inject_on_trigger\t: false", "\n", ""),
    "quoted": ('inject_on_trigger : " False"', "\n", ""),
    "prose": ("inject_on_trigger : false\n  note", "\n", "  note\n"),
    "crlf": ("inject_on_trigger : false", "\r\n", ""),
}
PINS = {"space": ("pinned : true", ""), "prose": ("pinned : true\n  note", "  note\n")}


@pytest.mark.parametrize(("opt_out", "nl", "left"), OPT_OUTS.values(), ids=OPT_OUTS)
def test_turning_injection_on_removes_a_spaced_opt_out(tmp_path, opt_out, nl, left) -> None:
    kept = f"---{nl}name: deploy{nl}description: ship it{nl}"
    md = _write(tmp_path, "deploy", f"{kept}{opt_out}{nl}---{nl}body{nl}")
    value = parse_frontmatter(md.read_text(), SKILL_LOADER)["inject_on_trigger"]
    assert value.strip().lower() == "false"
    loader = SkillsLoader(skills_path=tmp_path, install_builtins=False)
    try:
        assert loader.set_inject_on_trigger("deploy", True) is True
        assert md.read_bytes() == f"{kept}{left}---{nl}body{nl}".encode()  # line endings kept
        assert [s["inject_on_trigger"] for s in loader.list_skills()] == [True]
    finally:
        loader.close()


def test_a_round_trip_leaves_the_files_the_builtin_check_accepts(tmp_path) -> None:
    """Off appends the opt-out after a spaced ``true``; on removes only the opt-out."""
    packaged = "---\nname: deploy\ninject_on_trigger : true\ndescription: d\n---\nb\n"
    md = _write(tmp_path, "deploy", packaged)
    loader = SkillsLoader(skills_path=tmp_path, install_builtins=False)
    try:
        assert loader.set_inject_on_trigger("deploy", False) is True
        assert parse_frontmatter(md.read_text(), SKILL_LOADER)["inject_on_trigger"] == "false"
        assert _strip_carried_opt_out(md.read_bytes()) == packaged.encode("utf-8")
        assert loader.set_inject_on_trigger("deploy", True) is True
        assert md.read_bytes() == packaged.encode("utf-8")
    finally:
        loader.close()


@pytest.mark.parametrize(("pin", "left"), PINS.values(), ids=PINS)
def test_unpinning_removes_a_spaced_pin(tmp_path, pin, left) -> None:
    md = _write(tmp_path, "auto/tidy", f"---\nname: tidy\ndescription: tidy up\n{pin}\n---\nbody\n")
    assert parse_frontmatter(md.read_text(), SKILL_LOADER)["pinned"] == "true"
    loader = SkillsLoader(skills_path=tmp_path, install_builtins=False)
    try:
        assert loader.set_pinned("auto/tidy", False) is True
        assert (
            md.read_bytes().decode() == f"---\nname: tidy\ndescription: tidy up\n{left}---\nbody\n"
        )
        assert "pinned" not in parse_frontmatter(md.read_text(), SKILL_LOADER)
    finally:
        loader.close()


#: Settings no line removal clears alone: a spaced block scalar, whose header alone reads empty,
#: and a line between a block scalar and an indented line, which would then join that block.
STUCK = {
    "literal": "{key} : |-\n  {value}",
    "clip": "{key} : |\n  {value}",
    "folded": "{key} : >\n  {value}",
    "joins": "description: |-\n  Ship.\n{key}: {value}\n  # note",
    "joins-spaced": "description: |-\n  Ship.\n{key} : {value}\n  # note",
    "joins-case-variant": "{upper} : |-\n  custom\n{key}: {value}\n  # note",
}


def _both_switches_refuse(tmp_path, opt_out: str, pin: str, *, inject: bool, pin_it: bool) -> None:
    """Both switches return False and leave both files byte-identical."""
    opted = _write(tmp_path, "deploy", f"---\nname: d\n{opt_out}\n---\nb\n")
    pinned = _write(tmp_path, "auto/tidy", f"---\nname: t\n{pin}\n---\nb\n")
    before = (opted.read_bytes(), pinned.read_bytes())
    loader = SkillsLoader(skills_path=tmp_path, install_builtins=False)
    try:
        assert loader.set_inject_on_trigger("deploy", inject) is False
        assert loader.set_pinned("auto/tidy", pin_it) is False
        assert (opted.read_bytes(), pinned.read_bytes()) == before
    finally:
        loader.close()


@pytest.mark.parametrize("setting", STUCK.values(), ids=STUCK)
def test_a_setting_the_switch_cannot_clear_alone_is_kept_and_reported(tmp_path, setting) -> None:
    """The switch writes nothing and reports a failed toggle rather than change another field."""
    opt_out = setting.format(key="inject_on_trigger", upper="INJECT_ON_TRIGGER", value="false")
    pin = setting.format(key="pinned", upper="PINNED", value="true")
    _both_switches_refuse(tmp_path, opt_out, pin, inject=True, pin_it=False)


def test_a_case_variant_key_line_goes_as_on_main(tmp_path) -> None:
    """The exact rule drops ``INJECT_ON_TRIGGER:`` in any case, and the switch still works."""
    md = _write(tmp_path, "deploy", "---\nname: d\nINJECT_ON_TRIGGER: true\n---\nb\n")
    loader = SkillsLoader(skills_path=tmp_path, install_builtins=False)
    try:
        assert loader.set_inject_on_trigger("deploy", False) is True
        assert md.read_bytes() == b"---\nname: d\ninject_on_trigger: false\n---\nb\n"
    finally:
        loader.close()


def test_turning_injection_off_or_pinning_refuses_to_join_a_line_to_a_block(tmp_path) -> None:
    """Those directions drop the exact ``inject_on_trigger:`` and ``pinned:`` lines too."""
    opt_in = STUCK["joins"].format(key="inject_on_trigger", value="true")
    unpinned = STUCK["joins"].format(key="pinned", value="false")
    _both_switches_refuse(tmp_path, opt_in, unpinned, inject=False, pin_it=True)


def test_an_indented_occurrence_in_a_block_scalar_is_left_alone(tmp_path) -> None:
    text = (
        "---\nname: doc\ndescription: |\n  inject_on_trigger : false is how to opt out\n"
        "  pinned : true keeps it\n---\nbody\n"
    )
    md = _write(tmp_path, "doc", text)
    loader = SkillsLoader(skills_path=tmp_path, install_builtins=False)
    try:
        assert loader.set_inject_on_trigger("doc", True) is True
        assert md.read_bytes().decode("utf-8") == text
    finally:
        loader.close()


@pytest.mark.parametrize(
    "packaged",
    [
        "---\nname: x\ndescription: d\n---\nbody\n",
        "---\nname: x\ndescription: d\ninject_on_trigger : true\n---\nbody\n",
    ],
    ids=["no-key", "spaced-key"],
)
def test_the_builtin_carry_and_its_check_keep_the_exact_rule(tmp_path, packaged) -> None:
    """The sync appends the exact opt-out line to the packaged bytes, and the check strips it."""
    src = tmp_path / "x"
    src.mkdir()
    (src / "SKILL.md").write_bytes(packaged.encode("utf-8"))
    carried = _carried_skill_md(src)
    assert (
        carried == packaged.replace("\n---\nbody", "\ninject_on_trigger: false\n---\nbody").encode()
    )
    assert _strip_carried_opt_out(carried) == packaged.encode("utf-8")
