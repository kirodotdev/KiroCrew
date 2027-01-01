"""The Rust Slack server's proof, from the Python side.

It signs what the host checks: ``test/fixtures/channel_frame_mac.json`` holds events
answers with the MAC of each, checked here against ``shim.frame_mac`` and in
``channel-servers/slack-rs/src/proof.rs`` against the Rust code. And the starter
(``python -m kirocrew_channel_slack``) leaves the host's channel open for it.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

import pytest

from kiro_crew.channel_host import proof_channel, shim
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

TEST = Path(__file__).resolve().parents[1]
TABLE = json.loads((TEST / "fixtures" / "channel_frame_mac.json").read_text(encoding="utf-8"))
SECRET = bytes(range(shim.SECRET_BYTES))

#: Stands in for the Rust build: writes its secret on the descriptor it was named.
_BINARY = """#!{python}
import os
os.write(int(os.environ["CHANNEL_PROOF_FD"]), bytes(range(32)))
"""

_STARTER = """
import sys
from pathlib import Path
from kirocrew_channel_slack import __main__ as starter
starter.BUNDLED_BINARY = Path(sys.argv[1])
starter.main()
"""


@pytest.mark.parametrize("row", TABLE, ids=[r["name"] for r in TABLE])
def test_the_shared_table_holds_the_host_s_own_macs(row: dict) -> None:
    mac = shim.frame_mac(SECRET, row["nonce"], row["n"], row["method"], row["body"])
    assert mac == row["mac"]


@pytest.mark.skipif(os.name != "posix", reason="the Rust build ships on POSIX wheels only")
@pytest.mark.xdist_group(name="subprocess_spawn")
@pytest.mark.asyncio
async def test_the_starter_leaves_the_channel_to_the_rust_build(tmp_path: Path) -> None:
    binary = tmp_path / "kirocrew-channel-slack"
    binary.write_text(_BINARY.format(python=sys.executable), encoding="utf-8")
    binary.chmod(0o755)
    channel = proof_channel.open_channel()
    assert channel is not None
    try:
        server = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            _STARTER,
            str(binary),
            env={
                **os.environ,
                "SLACK_RUST_SERVER": "1",
                proof_channel.PROOF_FD_ENV: channel.name,
            },
            cwd=tmp_path,
            **channel.spawn_args,
        )
        channel.close_theirs()
        got = await asyncio.wait_for(channel.read_secret(), FALLBACK_TIMEOUT_SECS)
        assert await server.wait() == 0
    finally:
        channel.close_theirs()
        channel.close()
    assert got == SECRET
