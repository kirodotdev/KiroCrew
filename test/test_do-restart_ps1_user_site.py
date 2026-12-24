from pathlib import Path

from kiro_crew.platform_compat_bundle import BUNDLED_BACKEND_DIST_DIRNAME

PS_SCRIPT = Path(__file__).resolve().parents[1] / "skills" / "gateway-restart" / "do-restart.ps1"


def _fallback_lines() -> list[str]:
    text = PS_SCRIPT.read_text(encoding="utf-8")
    catch = text.index("} catch {\n    $err = $_.Exception.Message")
    body = text[catch : text.index("Write-ArtifactExclusive $StatusFile $status")]
    return [line.strip() for line in body.splitlines()]


def test_only_the_desktop_bundle_python_drops_the_user_site() -> None:
    lines = _fallback_lines()
    flags = [line for line in lines if line.startswith("$pyFlags = ")]
    assert flags == [
        "$pyFlags = @(if (@($venvPython -split '[\\\\/]') -contains"
        f' "{BUNDLED_BACKEND_DIST_DIRNAME}")'
        ' { "-s", "-P" } else { "-P" })'
    ]
    calls = [line for line in lines if "& $venvPython" in line]
    assert calls == ["$fbOutput = & $venvPython @pyFlags -m kiro_crew restart 2>&1"]
    assert lines.index(flags[0]) < lines.index(calls[0])
