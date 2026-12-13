"""Opt-in OpenAI Videos asynchronous jobs, kept separate from Crew-owned jobs.

A durable submission intent is written *before* POST. Once persisted, an
ambiguous upstream result is NEVER automatically submitted again. Poll and
content fetch require the returned server ID and the same connection binding.
The management UI is read-only; only Crew-authorized native calls mutate jobs.
"""
from __future__ import annotations

from ... import secure_http

import base64
import hashlib
import heapq
import ipaddress
import json
import os
import re
import time
import urllib.request
import urllib.parse
import uuid
from pathlib import Path
from typing import Any, Callable

from ...resource_contracts import ProviderSpec
from ...config import KiroByoConfig
from ...paths import app_home
from ...providers.http_sse import standard_json_headers
from ...sandbox import SandboxError, WorkspaceSandboxBackend
from ...specialist_router import choose_task_specialist, specialist_candidates, _retired_official_video_endpoint
from ...specialized_media_reference import MediaReferenceError, read_generated_image
from ...specialized_transport import specialist_endpoint, read_binary_response, read_json_response
from ...state_io import _file_transaction_lock
from ...providers.admission import LocalAdmissionError, LocalAdmissionInterrupted
from ...web_tools import SafeWebClient, WebToolError
from ...runtime.workspace_artifacts import (
    WorkspaceArtifactError, media_output_scope, save_generated_artifact, verify_workspace_artifact,
)


class VideoJobError(RuntimeError):
    pass


_STATUSES = frozenset({"queued", "in_progress", "completed", "failed", "cancelled", "expired"})
_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
_VIDEO_OUTPUT_LEGACY = re.compile(r"video-[0-9a-f]{32}\.mp4\Z")
_VIDEO_OUTPUT_BOUND = re.compile(r"video-([0-9a-f]{64})-[0-9a-f]{32}\.mp4\Z")
_SIZES = frozenset({"1280x720", "720x1280"})
_SECONDS = frozenset({4, 8, 12})
_MAX_MP4 = 96 * 1024 * 1024
_MAX_JOURNAL_BYTES = 64 * 1024


def _workspace_key(sandbox: WorkspaceSandboxBackend) -> str:
    """Bind durable jobs to their originating Crew workspace, not only app home."""
    return hashlib.sha256(os.path.normcase(str(sandbox.root)).encode('utf-8')).hexdigest()


def _multipart_video_request(fields: dict[str, str]) -> tuple[bytes, str]:
    """OpenAI Videos create uses multipart/form-data even for text-only jobs."""
    boundary = "kirobyo-" + uuid.uuid4().hex
    parts = []
    for name, value in fields.items():
        parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n'
                      'Content-Type: text/plain; charset=utf-8\r\n\r\n').encode('ascii')
                     + value.encode('utf-8') + b'\r\n')
    return b''.join(parts) + f'--{boundary}--\r\n'.encode('ascii'), f'multipart/form-data; boundary={boundary}'


def has_video_models(config: KiroByoConfig) -> bool:
    return bool(specialist_candidates(config, "video_generation"))


def _ledger_dir(home: Path) -> Path:
    root = home / "data" / "video_jobs"
    # Redirections could expose the journal to untrusted workspace paths.
    for path in (home, home / "data", root):
        if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
            raise VideoJobError("redirected video ledger is forbidden")
    root.mkdir(parents=True, exist_ok=True)
    return root


def _path(home: Path, job_id: str) -> Path:
    if not isinstance(job_id, str) or not re.fullmatch(r"[0-9a-f]{64}", job_id):
        raise VideoJobError("invalid local video job ID")
    path = _ledger_dir(home) / f"{job_id}.json"
    if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
        raise VideoJobError("redirected video job is forbidden")
    return path


def _unique_journal_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    row: dict[str, Any] = {}
    for key, value in pairs:
        if key in row:
            raise ValueError("duplicate video journal key")
        row[key] = value
    return row


def _read(path: Path) -> dict[str, Any]:
    try:
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            raw = stream.read(_MAX_JOURNAL_BYTES + 1)
        if len(raw) > _MAX_JOURNAL_BYTES:
            raise ValueError("video journal exceeds safe size")
        row = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_journal_keys,
                         parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)))
    except (OSError, ValueError, UnicodeError) as exc:
        raise VideoJobError("video job is missing or corrupted; submission is not retried") from exc
    if not isinstance(row, dict) or row.get("local_id") != path.stem:
        raise VideoJobError("video job identity mismatch")
    # A syntactically valid journal can still contain damaged or incompatible
    # types. Refuse to interpret it as a new/finished paid task or sort it in
    # the App projection. Keep the file so the operator can restore it.
    if (not isinstance(row.get("status"), str)
            or row["status"] not in _STATUSES | {"submission_unknown"}
            or any(type(row.get(field)) is not int or row[field] < 0
                   for field in ("created_at", "updated_at"))
            or not isinstance(row.get("workspace_key"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", row["workspace_key"])
            or ("cancel_requested" in row and type(row["cancel_requested"]) is not bool)
            or ("content_sha256" in row and
                (not isinstance(row["content_sha256"], str) or
                 not re.fullmatch(r"[0-9a-f]{64}", row["content_sha256"])))
            or ("reference_image_used" in row and type(row["reference_image_used"]) is not bool)
            or (row.get("reference_image_used") is True and (
                not isinstance(row.get("reference_image_sha256"), str) or not re.fullmatch(
                    r"[0-9a-f]{64}", row["reference_image_sha256"])))):
        raise VideoJobError("video job status or metadata corrupted")
    return row


def _write(path: Path, row: dict[str, Any], *, create: bool = False) -> None:
    content = (json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
    if create:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(path, flags, 0o600), "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        return
    temporary = path.with_name(f"{path.stem}.{uuid.uuid4().hex}.tmp")
    try:
        with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _update(home: Path, job_id: str, **changes: Any) -> dict[str, Any]:
    path = _path(home, job_id)
    with _file_transaction_lock(path):
        row = _read(path)
        row.update(changes)
        row["updated_at"] = int(time.time())
        _write(path, row)
        return row


def _commit_submission(home: Path, job_id: str, remote_id: str, status: str) -> dict[str, Any]:
    """Never let a late POST response overwrite a manually reconciled ID."""
    path = _path(home, job_id)
    with _file_transaction_lock(path):
        row = _read(path)
        if row.get("remote_id") and row["remote_id"] != remote_id:
            raise VideoJobError("submission result conflicts with manually reconciled remote ID")
        if row.get("remote_id"):
            return row
        row.update(remote_id=remote_id, status=status, updated_at=int(time.time()),
                   detail="Remote job ID persisted; status is provider-reported")
        _write(path, row)
        return row


def _update_status(home: Path, job_id: str, status: str) -> dict[str, Any]:
    """Only apply provider statuses that do not regress a previously saved state."""
    path = _path(home, job_id)
    with _file_transaction_lock(path):
        row = _read(path)
        old = row.get("status")
        terminal = {"completed", "failed", "cancelled", "expired"}
        if old in terminal or (old == "in_progress" and status == "queued"):
            return row
        row.update(status=status, updated_at=int(time.time()),
                   detail="Provider status retrieved")
        _write(path, row)
        return row


def _existing_video_output(sandbox: WorkspaceSandboxBackend, row: dict[str, Any]) -> dict[str, Any]:
    """Validate an already committed output without retrieving or rewriting it.

    A local unsigned journal may be manually edited. Its recorded SHA does
    not make another workspace file a BYO-generated video output. Legacy
    records without a digest retain an explicitly weaker size-only result.
    """
    raw = row.get("path")
    size = row.get("bytes")
    if not isinstance(raw, str) or type(size) is not int or not 0 < size <= _MAX_MP4:
        raise VideoJobError("recorded video output receipt is invalid")
    try:
        original = Path(raw).expanduser()
        if (not original.is_absolute() or original.is_symlink()
                or original.parent.is_symlink()
                or (hasattr(original, "is_junction") and original.is_junction())
                or (hasattr(original.parent, "is_junction") and original.parent.is_junction())):
            raise VideoJobError("recorded video output must be a generated workspace video")
        path = sandbox.resolve_read_path(original)
        relative = path.relative_to(sandbox.root)
        if len(relative.parts) != 2 or relative.parts[0] != "byo-media":
            raise VideoJobError("recorded video output must be a generated workspace video")
        bound = _VIDEO_OUTPUT_BOUND.fullmatch(relative.name)
        if bound is not None:
            if row.get("local_id") != bound.group(1):
                raise VideoJobError("recorded video output is bound to another local job")
            job_binding = "local_job_id"
        elif _VIDEO_OUTPUT_LEGACY.fullmatch(relative.name):
            # Older random filenames are still readable, but a file digest
            # alone does not establish its ownership by this local job.
            job_binding = "legacy_unbound"
        else:
            raise VideoJobError("recorded video output must be a generated workspace video")
        digest = row.get("content_sha256")
        if digest:
            verify_workspace_artifact(sandbox, path, size=size, sha256=digest, max_bytes=_MAX_MP4)
        elif not path.is_file() or path.stat().st_size != size:
            raise VideoJobError("previous video output missing or changed; review before further download")
    except (SandboxError, WorkspaceArtifactError, OSError, ValueError) as exc:
        raise VideoJobError("previous video output missing, changed or outside generated workspace video") from exc
    return {**_summary(row), "already_saved": True,
            "integrity_check": "sha256_verified" if digest else "legacy_size_only",
            "job_binding": job_binding}


def _summary(row: dict[str, Any]) -> dict[str, Any]:
    # Never return prompt, credentials, raw responses or a mutable protocol URL.
    keys = ("local_id", "remote_id", "status", "model", "wire_model_id", "provider_id",
            "execution_protocol", "selection_policy", "selection_source", "cancel_requested", "created_at",
            "updated_at", "size", "seconds", "path", "bytes", "detail",
            "reference_image_used")
    summary = {key: row[key] for key in keys if key in row}
    if row.get("reference_image_used") is True:
        summary["reference_image_sha256"] = row["reference_image_sha256"]
    if row.get("path"):
        # Expose the *recorded* digest alongside the result receipt, not a
        # fresh assertion that an uninspected file is currently intact. Only
        # download/existing-output paths actually perform byte verification.
        digest = row.get("content_sha256")
        summary["integrity_recorded"] = bool(digest)
        if isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest):
            summary["sha256"] = digest
    return summary


def video_job_snapshot(home: Path | None = None, *, limit: int = 30) -> dict[str, Any]:
    """Local read-only UI projection; no remote calls or billing."""
    if type(limit) is not int or not 1 <= limit <= 100:
        raise VideoJobError("invalid video job list limit")
    root = _ledger_dir(home or app_home())
    records: list[tuple[int, str, dict[str, Any]]] = []
    scan_truncated = False
    count = unreadable = 0
    for scanned, entry in enumerate(root.glob("*.json")):
        if scanned >= 2000:
            scan_truncated = True
            break
        try:
            if entry.name != f"{entry.stem}.json" or not re.fullmatch(r"[0-9a-f]{64}", entry.stem):
                continue
            row = _summary(_read(_path(home or app_home(), entry.stem)))
        except VideoJobError:
            row = {"local_id": entry.stem, "status": "journal_unreadable",
                   "detail": "Local record unreadable; do not resubmit; review or restore journal"}
        count += 1
        unreadable += row["status"] == "journal_unreadable"
        item = (row.get("updated_at", 0), row["local_id"], row)
        if len(records) < limit:
            heapq.heappush(records, item)
        elif item[:2] > records[0][:2]:
            heapq.heapreplace(records, item)
    jobs = [row for _, _, row in sorted(records, key=lambda item: item[:2], reverse=True)]
    return {"jobs": jobs, "has_more": scan_truncated or count > limit,
            "scan_truncated": scan_truncated, "scanned_count": count,
            "unreadable_count": unreadable,
            "source": "byo_local_journal", "remote_polled": False, "read_only": True}


def _endpoint(provider: ProviderSpec, remote_id: str = "", *, content: bool = False) -> str:
    if remote_id and not _ID.fullmatch(remote_id):
        raise VideoJobError("unsafe remote video ID")
    suffix = f"/{remote_id}" if remote_id else ""
    return specialist_endpoint(provider, "videos") + suffix + ("/content" if content else "")


def _video_response(payload: dict[str, Any], *, expected: str = "", protocol: str = "") -> tuple[str, str]:
    remote_id, status = payload.get("id"), payload.get("status")
    if not isinstance(remote_id, str) or not _ID.fullmatch(remote_id) or (expected and remote_id != expected):
        raise VideoJobError("video API returned missing or mismatched job ID")
    # CMR returns {id,error:null} at creation; a queued state is not a success claim.
    if protocol == "cmr_videos_async" and not expected and status is None and payload.get("error") is None:
        status = "queued"
    if status == "canceled":
        status = "cancelled"
    if protocol == "cmr_videos_async" and status == "failed":
        error = payload.get("error")
        if isinstance(error, dict) and error.get("code") == "cancelled":
            status = "cancelled"
    if protocol == "cmr_videos_async" and payload.get("error") is not None and status not in {"failed", "cancelled"}:
        raise VideoJobError("CMR video returned an error outside failed/cancelled status")
    if status not in _STATUSES:
        raise VideoJobError("video API returned an unrecognized task status")
    return remote_id, status


def _same_binding(row: dict[str, Any], provider: ProviderSpec) -> None:
    # A job must not be polled with a silently replaced account or endpoint.
    salt = row.get("salt")
    if (not isinstance(salt, str) or row.get("provider_id") != provider.id
            or row.get("binding") != hashlib.sha256((salt + provider.base_url + provider.api_key
                                                      + provider.connection_revision).encode()).hexdigest()):
        raise VideoJobError("provider connection changed; manually reconcile this video job")


def _create_video_body(protocol: str, model_id: str, prompt: str, size: str,
                       seconds: int, *, reference_image: tuple[bytes, str] | None = None) -> tuple[bytes, str]:
    if protocol == "cmr_videos_async":
        # Tencent CMR Video API (Oct 2026): JSON contents[], duration, resolution,
        # aspect_ratio. This binding is explicit, never inferred from model name.
        contents = [{"type": "text", "text": prompt}]
        if reference_image is not None:
            binary, mime = reference_image
            contents.append({"type": "image", "role": "first_frame",
                             "url": "data:" + mime + ";base64," + base64.b64encode(binary).decode("ascii")})
        payload = {"model": model_id, "contents": contents,
                   "duration": seconds, "resolution": "720p",
                   "aspect_ratio": "16:9" if size == "1280x720" else "9:16"}
        if reference_image is not None:
            payload["task_type"] = "image_to_video"
        return json.dumps(payload, ensure_ascii=False).encode(), "application/json"
    if reference_image is not None:
        raise VideoJobError("reference images require the CMR image-to-video protocol")
    fields = {"model": model_id, "prompt": prompt, "size": size, "seconds": str(seconds)}
    if protocol == "openai_videos_async":
        return _multipart_video_request(fields)
    if protocol == "openai_videos_async_json":
        return json.dumps(fields, ensure_ascii=False).encode(), "application/json"
    raise VideoJobError("unimplemented video submit protocol")


def video_task(config: KiroByoConfig, sandbox: WorkspaceSandboxBackend, action: str, *,
               prompt: str = "", model: str = "", size: str = "1280x720", seconds: int = 4,
               request_key: str = "", job_id: str = "", remote_id: str = "",
               reference_image_path: str = "", expected_sha256: str = "",
               pack: str = "", policy: str = "",
               opener: Callable[..., Any] | None = None, home: Path | None = None,
               media_fetcher: Callable[[str], bytes] | None = None) -> dict[str, Any]:
    """Single Crew-gated native entry point. Never autoplays, polls or resubmits."""
    if not isinstance(expected_sha256, str) or (expected_sha256 and not re.fullmatch(r"[0-9a-f]{64}", expected_sha256)):
        raise VideoJobError("invalid expected reference image SHA-256")
    if expected_sha256 and (action != "submit" or not reference_image_path):
        raise VideoJobError("expected SHA-256 requires a reference image on video submit")
    home = home or app_home()
    if action == "submit":
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 4000:
            raise VideoJobError("video prompt must contain 1-4000 characters")
        if size not in _SIZES or type(seconds) is not int or seconds not in _SECONDS:
            raise VideoJobError("unsupported video size or duration")
        if not isinstance(request_key, str) or len(request_key) > 120:
            raise VideoJobError("invalid video request key")
        try:
            provider, spec, choice = choose_task_specialist(
                config, "video_generation", model=model, pack=pack, policy=policy,
                required_protocol="cmr_videos_async" if reference_image_path else "",
                required_input_modality="image" if reference_image_path else "",
            )
            media_output_scope(sandbox)
            endpoint = _endpoint(provider)
        except (ValueError, RuntimeError, SandboxError, WorkspaceArtifactError) as exc:
            if (not specialist_candidates(config, "video_generation")
                    and any(_retired_official_video_endpoint(p) for p in config.providers)):
                raise VideoJobError("official OpenAI Videos API shut down 2026-09-24; "
                                    "use an explicitly verified compatible provider") from exc
            if reference_image_path:
                raise VideoJobError("no CMR image-to-video model with declared image input or workspace access") from exc
            raise VideoJobError("video model, protocol, workspace or policy unavailable") from exc
        reference_image = None
        reference_sha256 = ""
        if reference_image_path:
            if choice["execution_protocol"] != "cmr_videos_async":
                raise VideoJobError("reference images require the CMR image-to-video protocol")
            try:
                binary, mime, reference_sha256 = read_generated_image(sandbox, reference_image_path)
            except MediaReferenceError as exc:
                raise VideoJobError(str(exc)) from exc
            if expected_sha256 and reference_sha256 != expected_sha256:
                raise VideoJobError("reference image SHA-256 mismatch; no request submitted")
            reference_image = (binary, mime)
        parameters = ["video_generation", model or "auto", pack or config.mode_pack,
                      policy or config.mode_type, size, seconds, prompt]
        if reference_sha256:
            parameters.append(reference_sha256)  # Preserve pre-existing text-only idempotency IDs.
        fingerprint = hashlib.sha256(json.dumps(parameters, ensure_ascii=False).encode()).hexdigest()
        workspace_key = _workspace_key(sandbox)
        # An explicit idempotency key is scoped to the workspace, independent
        # of changing payload/Provider selection. Conflicting use is refused.
        identity = ["video_generation", workspace_key, "key", request_key] if request_key else [
            "video_generation", workspace_key, "payload", *parameters]
        local_id = hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()
        path = _path(home, local_id)
        now = int(time.time())
        salt = uuid.uuid4().hex
        row = {"local_id": local_id, "status": "submission_unknown", "created_at": now,
               "updated_at": now, "workspace_key": workspace_key, "payload_hash": fingerprint,
               "provider_id": provider.id, "model": spec.key,
               "wire_model_id": spec.wire_model_id, "execution_protocol": choice["execution_protocol"],
               "reference_image_used": bool(reference_image),
               "reference_image_sha256": reference_sha256 if reference_image is not None else "",
               "selection_policy": choice.get("selection_policy"),
               "selection_source": choice["selection_source"], "size": size, "seconds": seconds,
               "salt": salt, "binding": hashlib.sha256((salt + provider.base_url + provider.api_key
                                                          + provider.connection_revision).encode()).hexdigest(),
               "detail": "Submission intent persisted; remote creation not yet confirmed"}
        with _file_transaction_lock(path):
            if path.exists():
                previous = _read(path)
                if (previous.get("workspace_key") != workspace_key
                        or previous.get("payload_hash") != fingerprint):
                    raise VideoJobError("video request key already used with different inputs")
                return {**_summary(previous), "duplicate_blocked": True}
            _write(path, row, create=True)  # durable before the potentially billable POST
        body, content_type = _create_video_body(choice["execution_protocol"],
                                                spec.wire_model_id, prompt, size, seconds,
                                                reference_image=reference_image)
        request = urllib.request.Request(endpoint, body,
            headers={**standard_json_headers(provider), "Content-Type": content_type,
                     "Accept": "application/json"}, method="POST")
        try:
            payload = read_json_response(request, timeout=min(120.0, max(2.0, provider.timeout_seconds)),
                                         max_bytes=128 * 1024, label="video submit",
                                         error_type=VideoJobError, opener=opener, health_provider=provider,
                                         allow_null_error=choice["execution_protocol"] == "cmr_videos_async")
            remote_id, status = _video_response(payload, protocol=choice["execution_protocol"])
        except Exception as exc:
            # Only the transport admission boundary proves that this POST was
            # never dispatched. Roll back our own unchanged intent, not a
            # journal that another caller has reconciled or modified.
            if isinstance(exc, VideoJobError) and isinstance(exc.__cause__, (LocalAdmissionError, LocalAdmissionInterrupted)):
                with _file_transaction_lock(path):
                    current = _read(path)
                    if current == row:
                        path.unlink()
                        raise VideoJobError("video local admission refused; request not sent; no automatic retry") from exc
                raise VideoJobError("video local admission refused; request not sent; changed journal retained for review") from exc
            # Never resend after uncertain network status or malformed remote response.
            _update(home, local_id, detail="Submission result unknown; do not submit again without reconciliation")
            raise VideoJobError(f"video submission uncertain; local job {local_id}; no automatic retry") from exc
        return _summary(_commit_submission(home, local_id, remote_id, status))
    if reference_image_path:
        raise VideoJobError("reference image is only valid for video submit")
    return _operate_video(config, sandbox, home, action, job_id, remote_id, opener, media_fetcher)


def _cmr_signed_media(url: str, *, fetcher: Callable[[str], bytes] | None = None) -> bytes:
    """Only DNS-pinned public HTTPS, no redirects or provider auth on CDN GET."""
    if not isinstance(url, str) or len(url) > 4096 or any(ord(ch) < 32 for ch in url):
        raise VideoJobError("invalid CMR signed media URL")
    try:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname or ""
        if (parts.scheme != "https" or not host or parts.username is not None or parts.password is not None
                or parts.port not in {None, 443} or host.lower() in {"localhost", "localhost.localdomain"}
                or host.endswith((".local", ".internal"))):
            raise VideoJobError("CMR media URL must be public HTTPS")
        try:
            literal = ipaddress.ip_address(host)
        except ValueError:
            literal = None
        if literal is not None and not literal.is_global:
            raise VideoJobError("CMR media URL cannot target a private address")
    except (ValueError, AttributeError) as exc:
        raise VideoJobError("invalid CMR signed media URL") from exc
    if fetcher is not None:
        data = fetcher(url)  # test seam only; unavailable through Crew tool schema
    else:
        try:
            client = SafeWebClient(timeout_seconds=60, max_bytes=_MAX_MP4, max_redirects=0)
            _, content_type, data = client._request_bytes(url)
        except WebToolError as exc:
            raise VideoJobError("CMR media download failed secure URL validation or transport") from exc
        if content_type.split(";", 1)[0].strip().lower() not in {"video/mp4", "application/octet-stream"}:
            raise VideoJobError("CMR media URL did not serve video bytes")
    if not isinstance(data, bytes) or not 12 <= len(data) <= _MAX_MP4 or data[4:8] != b"ftyp":
        raise VideoJobError("CMR media was not a bounded MP4 file")
    return data


def _download_cmr_media(provider: ProviderSpec, remote_id: str,
                        opener: Callable[..., Any] | None,
                        fetcher: Callable[[str], bytes] | None) -> bytes:
    """Refresh signed URL via remote job GET; never persist or expose the token."""
    request = urllib.request.Request(_endpoint(provider, remote_id),
              headers={**standard_json_headers(provider), "Accept": "application/json"}, method="GET")
    payload = read_json_response(request, timeout=min(60.0, max(2.0, provider.timeout_seconds)),
                                 max_bytes=128 * 1024, label="CMR video output", error_type=VideoJobError,
                                 opener=opener, health_provider=provider, allow_task_error=True)
    _, status = _video_response(payload, expected=remote_id, protocol="cmr_videos_async")
    if status != "completed":
        raise VideoJobError("CMR video is not completed; retrieve status before download")
    outputs = payload.get("outputs")
    if not isinstance(outputs, list) or len(outputs) != 1 or not isinstance(outputs[0], dict):
        raise VideoJobError("CMR video response is missing a single output")
    return _cmr_signed_media(outputs[0].get("url"), fetcher=fetcher)


def _cancel_video(config: KiroByoConfig, home: Path, job_id: str, row: dict[str, Any],
                  provider: ProviderSpec, remote_id: str,
                  opener: Callable[..., Any] | None) -> dict[str, Any]:
    """Explicit Crew-approved CMR queued-job cancellation, NEVER video deletion."""
    if row.get("execution_protocol") != "cmr_videos_async":
        raise VideoJobError("this video protocol does not define safe cancellation")
    if row.get("status") != "queued":
        raise VideoJobError("only queued CMR video jobs can be cancelled")
    # Record the one-shot cancel intent first: a lost response is NOT safe to
    # repeat, even though DELETE happens to be the CMR cancel HTTP method.
    path = _path(home, job_id)
    with _file_transaction_lock(path):
        current = _read(path)
        if current.get("status") != "queued" or current.get("cancel_requested"):
            raise VideoJobError("video cancel already attempted or state changed; query status")
        current.update(cancel_requested=True, updated_at=int(time.time()),
                       detail="Cancellation attempted; confirmation pending; query status before further action")
        _write(path, current)
    request = urllib.request.Request(_endpoint(provider, remote_id),
               headers={**standard_json_headers(provider), "Accept": "application/json"}, method="DELETE")
    open_fn = opener or secure_http.open_request
    try:
        with open_fn(request, timeout=min(60.0, max(2.0, provider.timeout_seconds))) as response:
            if response.getcode() != 204:
                raise VideoJobError("CMR cancellation did not confirm HTTP 204")
    except Exception as exc:
        # HTTP 405/409 and network loss do not prove cancellation. No replay.
        raise VideoJobError("video cancel unconfirmed; query remote status, do not retry") from exc
    return _summary(_update_status(home, job_id, "cancelled"))


def _operate_video(config: KiroByoConfig, sandbox: WorkspaceSandboxBackend, home: Path,
                   action: str, job_id: str, remote_id: str,
                   opener: Callable[..., Any] | None,
                   media_fetcher: Callable[[str], bytes] | None) -> dict[str, Any]:
    """Reconcile, query or download only after validating the original binding."""
    if action not in {"status", "download", "reconcile", "cancel"}:
        raise VideoJobError("unsupported video action")
    row = _read(_path(home, job_id))
    if row.get("workspace_key") != _workspace_key(sandbox):
        raise VideoJobError("video job belongs to a different workspace")
    provider = next((p for p in config.providers if p.id == row.get("provider_id")), None)
    if provider is None:
        raise VideoJobError("original video provider is no longer configured")
    _same_binding(row, provider)
    if action == "reconcile":
        # Requires a caller-supplied server ID and a real GET response for
        # that ID. Never makes a replacement POST or transfers credentials.
        if row.get("status") != "submission_unknown" or row.get("remote_id"):
            raise VideoJobError("only unresolved submissions may be reconciled")
        if not isinstance(remote_id, str) or not _ID.fullmatch(remote_id):
            raise VideoJobError("unsafe remote video ID")
        request = urllib.request.Request(_endpoint(provider, remote_id),
                                         headers={**standard_json_headers(provider), "Accept": "application/json"},
                                         method="GET")
        payload = read_json_response(request, timeout=min(60.0, max(2.0, provider.timeout_seconds)),
                                     max_bytes=128 * 1024, label="video reconciliation",
                                     error_type=VideoJobError, opener=opener, health_provider=provider,
                                     allow_task_error=row.get("execution_protocol") == "cmr_videos_async")
        _, status = _video_response(payload, expected=remote_id,
                                    protocol=row.get("execution_protocol", ""))
        path = _path(home, job_id)
        with _file_transaction_lock(path):
            current = _read(path)
            if current.get("status") != "submission_unknown" or current.get("remote_id"):
                raise VideoJobError("video job changed during reconciliation")
            current.update(remote_id=remote_id, status=status, updated_at=int(time.time()),
                           detail="Manually reconciled remote ID; provider status retrieved")
            _write(path, current)
        return _summary(current)
    remote_id = row.get("remote_id", "")
    if not isinstance(remote_id, str) or not _ID.fullmatch(remote_id):
        raise VideoJobError("remote job ID unavailable; submission may have occurred; manual reconciliation required")
    if action == "cancel":
        return _cancel_video(config, home, job_id, row, provider, remote_id, opener)
    if action == "status":
        request = urllib.request.Request(_endpoint(provider, remote_id),
                                         headers={**standard_json_headers(provider), "Accept": "application/json"},
                                         method="GET")
        payload = read_json_response(request, timeout=min(60.0, max(2.0, provider.timeout_seconds)),
                                     max_bytes=128 * 1024, label="video status",
                                     error_type=VideoJobError, opener=opener, health_provider=provider,
                                     allow_task_error=row.get("execution_protocol") == "cmr_videos_async")
        _, status = _video_response(payload, expected=remote_id,
                                    protocol=row.get("execution_protocol", ""))
        return _summary(_update_status(home, job_id, status))
    return _download_video(sandbox, home, job_id, row, provider, remote_id, opener, media_fetcher)


def _download_video(sandbox: WorkspaceSandboxBackend, home: Path, job_id: str,
                    row: dict[str, Any], provider: ProviderSpec, remote_id: str,
                    opener: Callable[..., Any] | None,
                    media_fetcher: Callable[[str], bytes] | None) -> dict[str, Any]:
    """Idempotently save an approved video's bytes; never follow provider redirects."""
    if row.get("status") != "completed":
        raise VideoJobError("video must report completed before download")
    if row.get("path"):
        return _existing_video_output(sandbox, row)
    try:
        media_output_scope(sandbox)
    except WorkspaceArtifactError as exc:
        raise VideoJobError("workspace does not allow video output") from exc
    if row.get("execution_protocol") == "cmr_videos_async":
        binary = _download_cmr_media(provider, remote_id, opener, media_fetcher)
    else:
        request = urllib.request.Request(_endpoint(provider, remote_id, content=True),
                                         headers={**standard_json_headers(provider), "Accept": "video/mp4"},
                                         method="GET")
        binary = read_binary_response(request, timeout=min(120.0, max(2.0, provider.timeout_seconds)),
                                      max_bytes=_MAX_MP4, label="video content",
                                      error_type=VideoJobError, opener=opener, health_provider=provider)
        if len(binary) < 12 or binary[4:8] != b"ftyp":
            raise VideoJobError("video content is not an MP4 file")
    try:
        dest, digest = save_generated_artifact(sandbox, "video", "mp4", binary, max_bytes=_MAX_MP4,
                                               job_id=job_id)
    except WorkspaceArtifactError as exc:
        raise VideoJobError(str(exc)) from exc
    # Same job may be downloaded in parallel. Never overwrite the persisted
    # winner. If the journal cannot commit our fresh file's identity, remove
    # only our new output rather than leaving an untracked large media file.
    try:
        winner = None
        with _file_transaction_lock(_path(home, job_id)):
            current = _read(_path(home, job_id))
            if current.get("path"):
                dest.unlink(missing_ok=True)
                winner = current
            else:
                current.update(path=str(dest), bytes=len(binary), content_sha256=digest,
                               updated_at=int(time.time()))
                _write(_path(home, job_id), current)
    except (OSError, ValueError, TimeoutError, VideoJobError) as exc:
        try:
            dest.unlink(missing_ok=True)
        except OSError:
            pass
        raise VideoJobError("video journal commit failed; inspect this job before another download") from exc
    if winner is not None:
        return _existing_video_output(sandbox, winner)
    return {**_summary(current), "integrity_check": "sha256_verified",
            "job_binding": "local_job_id"}
