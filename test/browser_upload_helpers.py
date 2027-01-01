"""The chat's half of an ``upload``, for tests that drive the gateway's half.

The gateway sends only what the chat read, so a test packs the files first, as the
``browser`` tool or the chat's stub does.
"""

from __future__ import annotations

import dataclasses
import secrets
from types import SimpleNamespace
from typing import Any

from kiro_crew.browser_harness import ops, upload, upload_copy


def _pack(args: dict[str, Any]) -> str:
    token = secrets.token_hex(16)
    upload.pack(token, args)
    return token


def packed(ctx: ops.OpContext, args: dict[str, Any]) -> ops.OpContext:
    """*ctx* with the chat's copy of the files *args* names."""
    return dataclasses.replace(ctx, upload_copy=_pack(args))


def stage(ctx: ops.OpContext, paths: list[Any], now: float | None = None) -> upload.Staged:
    """What the gateway stages of *paths*, as the chat read them."""
    ctx = packed(ctx, {"path": paths})
    assert ctx.upload_dir is not None
    groups, _skipped = upload._files(ctx, paths, strict=False)
    return upload.stage(groups, ctx.upload_dir, now=now, token=ctx.upload_copy)


async def run_upload(ctx: ops.OpContext, args: dict[str, Any]) -> dict[str, Any]:
    """The ``upload`` op on the files *args* names, as the chat read them."""
    return await ops.run_op("upload", args, packed(ctx, args))


def sent(args: dict[str, Any]) -> dict[str, Any]:
    """*args* as the ``browser`` tool posts them, with a fresh copy of the files."""
    return {**args, upload_copy.COPY_ARG: _pack(args)}


def card_ctx(args: dict[str, Any]) -> Any:
    """The part of an op's context its card reads."""
    return SimpleNamespace(
        upload_copy=_pack(args), upload_dir="uploads", read_allowed=lambda _path: True
    )
