import json

from kiro_crew.apps.builtins.auto_improvement.spine.archive import Archive


def _archive(tmp_path, lines):
    arch = Archive(tmp_path / "results")
    arch.jsonl.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return arch


def _row(cand_id, delta):
    return json.dumps({"cand_id": cand_id, "status": "discarded", "primary_delta": delta})


def test_non_object_json_lines_do_not_abort_top_k(tmp_path):
    arch = _archive(tmp_path, ["5", "[1]", '"x"', "null", _row("real", -0.2)])
    assert [r["cand_id"] for r in arch.top_k()] == ["real"]


def test_nan_and_infinite_deltas_are_not_ranked(tmp_path):
    lines = [_row("nan", "NaN"), _row("ninf", "-Infinity"), _row("good", -0.1), _row("ok", -0.05)]
    arch = _archive(tmp_path, lines)
    assert [r["cand_id"] for r in arch.top_k()] == ["good", "ok"]


def test_a_bignum_delta_is_not_ranked(tmp_path):
    lines = [_row("big", 10**400), _row("good", -0.1)]
    arch = _archive(tmp_path, lines)
    assert [r["cand_id"] for r in arch.top_k()] == ["good"]


def test_a_bool_delta_is_not_ranked(tmp_path):
    arch = _archive(tmp_path, [_row("flag", True), _row("good", -0.1)])
    assert [r["cand_id"] for r in arch.top_k()] == ["good"]
