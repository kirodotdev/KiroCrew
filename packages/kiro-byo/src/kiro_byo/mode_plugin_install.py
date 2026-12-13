"""First-party Tiga/Dyna ZIP lifecycle; policy data only, never Python code.

All state stays under the existing BYO home. An explicit uninstall marker keeps
old built-in policy resources (source checkouts / upgraded installs) from
silently reappearing. No Crew source files or user policy packs are modified.
"""
from __future__ import annotations

from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re
import stat
import tempfile
from typing import Any
from zipfile import ZipFile, BadZipFile

from .paths import app_home, use_app_home
from .state_io import _file_transaction_lock

_MAX_UPLOAD = 1024 * 1024
_IDS = frozenset({'tiga', 'dyna', 'gaia'})


class ModePluginInstallError(ValueError):
    pass


def _root() -> Path:
    home = app_home()
    data_dir = home / 'data'
    plugin_dir = data_dir / 'mode_plugins'
    # Reject links at either writable directory level. Otherwise a crafted
    # BYO data tree could redirect plugin installs outside the BYO root.
    if (data_dir.is_symlink() or plugin_dir.is_symlink()
            or (hasattr(data_dir, 'is_junction') and data_dir.is_junction())
            or (hasattr(plugin_dir, 'is_junction') and plugin_dir.is_junction())):
        raise ModePluginInstallError('unsafe Mode plugin data directory')
    return plugin_dir


def _state_file() -> Path:
    return _root() / 'state.json'


def _regular(path: Path) -> None:
    if (path.is_symlink() or (hasattr(path, 'is_junction') and path.is_junction())
            or (path.exists() and not path.is_file())):
        raise ModePluginInstallError('unsafe Mode plugin file')
    if (path.parent.is_symlink()
            or (hasattr(path.parent, 'is_junction') and path.parent.is_junction())):
        raise ModePluginInstallError('unsafe Mode plugin directory')


def _read_state() -> dict[str, Any]:
    path = _state_file()
    _regular(path)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise ModePluginInstallError('Mode plugin state is invalid; refusing fallback') from exc
    if not isinstance(data, dict) or data.get('format') != 1:
        raise ModePluginInstallError('Mode plugin state has an unsupported format')
    return data


def _atomic(path: Path, data: bytes) -> None:
    _regular(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if (path.parent.is_symlink()
            or (hasattr(path.parent, 'is_junction') and path.parent.is_junction())):
        raise ModePluginInstallError('unsafe Mode plugin directory')
    fd, name = tempfile.mkstemp(prefix='.mode-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def _save_state(state: dict[str, Any]) -> None:
    _atomic(_state_file(), (json.dumps({'format': 1, **state}, ensure_ascii=False, sort_keys=True) + '\n').encode())


def mode_policy_snapshot(mode: Any, *, state: dict[str, Any] | None = None) -> tuple[Path, bytes] | None:
    """Return the exact bounded bytes admitted by the selected ledger snapshot.

    Never check a digest then hand a mutable path to the parser for a second
    read. Concurrent update/uninstall can fail closed or return the previously
    verified snapshot, but cannot admit different bytes under the old digest.
    """
    entry = None
    if mode.id in _IDS:
        state = _read_state() if state is None else state
        entry = state.get(mode.id)
        if entry is not None and (not isinstance(entry, dict)
                or entry.get('installed') is not True or entry.get('enabled') is not True):
            return None
    path = _root() / f'{mode.id}.json' if entry is not None else mode.policy_path
    _regular(path)
    if not path.is_file():
        return None
    try:
        with path.open('rb') as handle:
            data = handle.read(_MAX_UPLOAD + 1)
    except FileNotFoundError:
        return None
    if len(data) > _MAX_UPLOAD:
        return None
    if entry is not None:
        digest = entry.get('sha256')
        if not isinstance(digest, str) or sha256(data).hexdigest() != digest:
            return None
    return path, data


def mode_policy_snapshots(declarations):
    """One read of the first-party ledger for a registry discovery pass."""
    state = _read_state()
    return tuple((mode, mode_policy_snapshot(mode, state=state)) for mode in declarations)


def mode_policy_source(mode: Any) -> Path | None:
    """Compatibility lookup only; execution must consume the verified bytes."""
    snapshot = mode_policy_snapshot(mode)
    return snapshot[0] if snapshot is not None else None


def _mode(mid: str) -> Any:
    from .modes import builtin_mode
    if mid not in _IDS:
        raise ModePluginInstallError('only Tiga, Dyna and Gaia mode packages are supported')
    return builtin_mode(mid)


def status(home: Path | None = None) -> dict[str, Any]:
    if home is not None:
        with use_app_home(home):
            return status()
    state = _read_state()
    rows = []
    for mid in ('tiga', 'dyna', 'gaia'):
        mode = _mode(mid)
        entry = state.get(mid)
        legacy = entry is None and mode.policy_path.is_file()
        installed = bool(legacy or (isinstance(entry, dict) and entry.get('installed') is True))
        enabled = mode_policy_snapshot(mode, state=state) is not None
        rows.append({'id': mid, 'installed': installed, 'enabled': enabled,
                     'version': entry.get('version', 'bundled') if isinstance(entry, dict) else ('bundled' if legacy else ''),
                     'source': 'legacy' if legacy else 'zip' if installed else 'none'})
    return {'plugins': rows, 'mode_available': any(row['enabled'] for row in rows)}


def _unpack(mid: str, payload: bytes) -> tuple[bytes, str]:
    if not payload or len(payload) > _MAX_UPLOAD:
        raise ModePluginInstallError('ZIP size must be 1–1048576 bytes')
    try:
        with ZipFile(io.BytesIO(payload)) as zf:
            entries = zf.infolist()
            if len(entries) != 2 or {i.filename for i in entries} != {'manifest.json', 'policy.json'}:
                raise ModePluginInstallError('ZIP must contain only manifest.json and policy.json')
            if any(i.is_dir() or i.file_size > _MAX_UPLOAD or i.flag_bits & 1
                   or stat.S_IFMT(i.external_attr >> 16) not in (0, stat.S_IFREG)
                   for i in entries):
                # Match Gaia's regular-file-only rule. Device/FIFO/socket
                # metadata is not an acceptable policy or manifest entry.
                raise ModePluginInstallError('invalid ZIP member')
            manifest = json.loads(zf.read('manifest.json'))
            policy_bytes = zf.read('policy.json')
    except (BadZipFile, OSError, KeyError, ValueError, RuntimeError) as exc:
        raise ModePluginInstallError(f'invalid ZIP: {exc}') from exc
    if not isinstance(manifest, dict) or set(manifest) != {'format', 'api', 'id', 'version', 'sha256'}:
        raise ModePluginInstallError('invalid Mode manifest')
    if manifest.get('format') != 'kiro-byo-mode' or manifest.get('api') != 1 or manifest.get('id') != mid:
        raise ModePluginInstallError('wrong Mode identity or API')
    version = manifest.get('version')
    if not isinstance(version, str) or not re.fullmatch(r'(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)', version):
        raise ModePluginInstallError('invalid Mode version')
    if sha256(policy_bytes).hexdigest() != manifest.get('sha256'):
        raise ModePluginInstallError('Mode checksum mismatch')
    try:
        raw = json.loads(policy_bytes)
        from .policy_packs import parse_policy_pack
        pack = parse_policy_pack(raw, source='builtin')
    except (UnicodeError, ValueError, TypeError) as exc:
        raise ModePluginInstallError(f'invalid policy pack: {exc}') from exc
    mode = _mode(mid)
    if (pack.id != mid or pack.plugin_version != version or not pack.enabled or
            pack.default_policy != mode.default_type or tuple(p.id for p in pack.policies) != mode.type_ids):
        raise ModePluginInstallError('Mode pack conflicts with its trusted Mode form contract')
    return policy_bytes, version


def install(mid: str, payload: bytes, home: Path | None = None) -> dict[str, Any]:
    if home is not None:
        with use_app_home(home):
            return install(mid, payload)
    _mode(mid)
    data, version = _unpack(mid, payload)
    # Both first-party plugins share one JSON ledger; lock the ledger.
    with _file_transaction_lock(_state_file()):
        state = _read_state()
        path = _root() / f'{mid}.json'
        _regular(path)
        before = path.read_bytes() if path.exists() else None
        entry_before = state.get(mid)
        try:
            _atomic(path, data)
            state[mid] = {'installed': True, 'enabled': True, 'version': version,
                          'sha256': sha256(data).hexdigest()}
            _save_state(state)
        except Exception:
            if before is not None:
                _atomic(path, before)
            elif path.exists():
                path.unlink()
            if entry_before is not None:
                state[mid] = entry_before
            else:
                state.pop(mid, None)
            raise
    return status()


def set_enabled(mid: str, enabled: bool, home: Path | None = None) -> dict[str, Any]:
    if home is not None:
        with use_app_home(home):
            return set_enabled(mid, enabled)
    _mode(mid)
    if type(enabled) is not bool:
        raise ModePluginInstallError('enabled must be a boolean')
    # Both first-party plugins share one JSON ledger; lock the ledger.
    with _file_transaction_lock(_state_file()):
        state = _read_state()
        entry = state.get(mid)
        if entry is None and _mode(mid).policy_path.is_file():
            # Legacy installation: activation managed by an explicit state file.
            data = _mode(mid).policy_path.read_bytes()
            _atomic(_root() / f'{mid}.json', data)
            from .policy_packs import parse_policy_pack
            pack = parse_policy_pack(json.loads(data))
            entry = {'installed': True, 'version': pack.plugin_version, 'sha256': sha256(data).hexdigest()}
        if not isinstance(entry, dict) or entry.get('installed') is not True:
            raise ModePluginInstallError('Mode is not installed')
        # An explicitly installed ZIP must remain intact before it can be
        # re-enabled. Otherwise the UI could claim success while the mode
        # registry correctly refuses to load the damaged pack.
        policy = _root() / f'{mid}.json'
        _regular(policy)
        if enabled and (not policy.is_file() or sha256(policy.read_bytes()).hexdigest() != entry.get('sha256')):
            raise ModePluginInstallError('Mode plugin files missing or modified; reinstall required')
        state[mid] = {**entry, 'enabled': enabled}
        _save_state(state)
    return status()


def uninstall(mid: str, home: Path | None = None) -> dict[str, Any]:
    if home is not None:
        with use_app_home(home):
            return uninstall(mid)
    _mode(mid)
    # Both first-party plugins share one JSON ledger; lock the ledger.
    with _file_transaction_lock(_state_file()):
        state = _read_state()
        state[mid] = {'installed': False, 'enabled': False}
        # Publish the tombstone *first* so another reader cannot resurrect
        # the immutable legacy resource even if a later unlink fails.
        _save_state(state)
        path = _root() / f'{mid}.json'
        _regular(path)
        if path.exists():
            path.unlink()
    return status()
