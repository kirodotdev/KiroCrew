"""The launch's locked sequence moved to ``cloud_launch_start``; its shape is pinned here.

``POST /api/cloud/launch`` (``handlers_cloud.api_cloud_launch_create``) parses the body and
hands the launch to ``cloud_launch_start.start_launch``, which the app hosts seam runs too.
Asserted on the code as a tree: a behavioural test of the first would need a slow disk.
"""

from __future__ import annotations

from kiro_crew.dashboard import handlers_cloud as hc


def test_the_engine_is_resolved_off_the_event_loop() -> None:
    """Resolving an engine reads ``cloud.json``, so it must not run on the loop.

    A slow disk would stall the gateway's other requests and heartbeat. Asserted on the
    code, as a TREE: a behavioural test would need a slow disk, and a substring would
    pin line breaks.
    """
    import ast
    import inspect
    import textwrap

    from kiro_crew.dashboard import cloud_launch_start

    # The launch's locked sequence lives in ``cloud_launch_start._start_launch``, which
    # reaches the handler module's helpers as ``hc._in_executor``.
    tree = ast.parse(textwrap.dedent(inspect.getsource(cloud_launch_start._start_launch)))
    wrapped = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and ast.unparse(n.func).split(".")[-1] == "_in_executor"
        and "_engine" in ast.unparse(n)
    ]
    assert wrapped, "the engine resolve is not inside an _in_executor call"


def test_the_confirmed_recipient_is_read_from_the_body_unaltered() -> None:
    """The operator's confirmation reaches the seam as they gave it.

    It is the one input here that does NOT come from ``cloud.json``, which is the whole
    reason it can contradict it. So this handler neither validates nor normalises it: a
    check here would be a second copy of the engine's rule, and the two drifting is how a
    value passes one and fails the other. It reads the field and forwards it.
    """
    import ast
    import inspect
    import textwrap

    tree = ast.parse(textwrap.dedent(inspect.getsource(hc.api_cloud_launch_create)))
    reads = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and ast.unparse(n).startswith("body.get('confirm_recipient'")
    ]
    assert reads, "the launch body's confirm_recipient is never read"
    from kiro_crew.dashboard import cloud_launch_start

    handed_on = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and ast.unparse(n.func) == "start_launch"
        and "confirm_recipient=confirm_recipient" in ast.unparse(n)
    ]
    assert handed_on, "the confirmation is read and then not handed to the launch"
    start = ast.parse(textwrap.dedent(inspect.getsource(cloud_launch_start._start_launch)))
    forwarded = [
        n
        for n in ast.walk(start)
        if isinstance(n, ast.Call)
        and "_engine" in ast.unparse(n)
        and "confirm_recipient" in ast.unparse(n)
    ]
    assert forwarded, "the confirmation is read and then not passed to the engine"
