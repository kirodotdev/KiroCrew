import runpy
from pathlib import Path

CORE = Path(__file__).resolve().parents[1]

def test_canonical_layer_contract():
    report = runpy.run_path(str(CORE / "scripts/verify_layers.py"))["verify"](CORE)
    assert report["passed"], report["issues"]

def test_acp_owns_one_cardinal_runtime():
    from kiro_byo.acp.acp_server import AcpServer
    from kiro_byo.cardinal.system import CardinalSystem
    s = AcpServer()
    try:
        assert type(s._cardinal()) is CardinalSystem
        assert s._cardinal() is s._cardinal()
    finally:
        s._executor.shutdown()
