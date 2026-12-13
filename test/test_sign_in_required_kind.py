"""Every signed-out terminal row carries a sign-in kind, whatever the harness.

KAS rows are ``auth_required`` and the Kiro CLI harness's ``kiro_cli_sign_in``; every
other harness's row is ``sign_in_required``, so a consumer never has to match the
harness's prose to tell a sign-in stop from another error.
"""

import pytest

from kiro_crew.acp.client import AcpAuthRequired, AcpError, _raise_acp_error
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_KIRO,
    ACP_BACKENDS_HOST_AUTH_CALLBACK,
    ACP_BACKENDS_KNOWN,
)
from kiro_crew.dashboard.chat_runner import _terminal_error_meta
from kiro_crew.dashboard.chat_utils_injected_rows import (
    AUTH_REQUIRED_KIND,
    KIRO_CLI_SIGN_IN_KIND,
    SIGN_IN_REQUIRED_KIND,
)

_OTHER_BACKENDS = sorted(
    b
    for b in ACP_BACKENDS_KNOWN
    if b not in ACP_BACKENDS_HOST_AUTH_CALLBACK and b != ACP_BACKEND_KIRO
)
_SIGN_IN_KINDS = {AUTH_REQUIRED_KIND, KIRO_CLI_SIGN_IN_KIND, SIGN_IN_REQUIRED_KIND}


def test_there_are_other_backends_to_cover():
    assert _OTHER_BACKENDS


@pytest.mark.parametrize("backend", _OTHER_BACKENDS)
def test_auth_required_on_another_harness_is_sign_in_required(backend):
    assert _terminal_error_meta(AcpAuthRequired("signed out", backend=backend)) == {
        "kind": SIGN_IN_REQUIRED_KIND
    }


@pytest.mark.parametrize("backend", _OTHER_BACKENDS)
def test_session_expiry_frame_on_another_harness_is_sign_in_required(backend):
    frame = {"code": -32603, "message": "request failed", "data": "HTTP 401 Unauthorized"}
    with pytest.raises(AcpError) as excinfo:
        _raise_acp_error(frame, backend=backend)
    assert _terminal_error_meta(excinfo.value) == {"kind": SIGN_IN_REQUIRED_KIND}


@pytest.mark.parametrize("backend", sorted(ACP_BACKENDS_KNOWN))
def test_every_harness_signed_out_row_has_a_sign_in_kind(backend):
    meta = _terminal_error_meta(AcpAuthRequired("signed out", backend=backend))
    assert meta is not None and meta["kind"] in _SIGN_IN_KINDS, backend


def test_kiro_cli_keeps_its_own_kind():
    meta = _terminal_error_meta(AcpAuthRequired("signed out", backend=ACP_BACKEND_KIRO))
    assert meta == {"kind": KIRO_CLI_SIGN_IN_KIND}


def test_an_error_that_is_not_a_sign_in_stays_plain():
    assert _terminal_error_meta(AcpError("Your session has expired.", transient=False)) is None
    assert _terminal_error_meta(RuntimeError("not logged into the VPN")) is None
