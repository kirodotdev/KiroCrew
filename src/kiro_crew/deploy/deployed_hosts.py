"""CloudFront hosts this install deployed: the only hosts a webapp card may frame.

A ``*.cloudfront.net`` host shape proves nothing: any AWS account can create one,
and an agent can write ``webapp_metadata.deploy_target.public_url`` through the
artifact tools. So the live-preview frame is allowed only for a host this
gateway itself got back from a deploy (``engine.deploy``) or read from the
owner's own AWS profiles in the Deployments listing (``engine.list_sites``).
Nothing an artifact carries is read here.

Storage: ``<data home>/deployed-hosts/hosts.json``, a JSON list of hostnames,
written only by the gateway. The artifact tools and the REST surface have no
writer for it, and the directory is sealed read-only for sandboxed processes
(``sandbox_leaves._CREW_READONLY_LEAVES``) and for the file-edit tool
(``security.paths_lists._WRITE_PROTECTED_HOME_PATHS``); its lock and temp files
land inside it.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from kiro_crew.atomic_write import atomic_write, replace_with_retry
from kiro_crew.config.paths import config_dir
from kiro_crew.platform_compat import file_lock, open_lock_file

logger = logging.getLogger(__name__)

CLOUDFRONT_HOST_RE = re.compile(r"^[a-z0-9]+\.cloudfront\.net\Z")
# Newest hosts kept. Every entry comes from AWS (a deploy result or the owner's
# own listing), so this is far past what one install deploys (CloudFront's
# default quota is 200 distributions per account). Past it the oldest hosts drop
# out with a logged warning and their cards show a link until a listing re-adds them.
_MAX_HOSTS = 5000


STORE_DIRNAME = "deployed-hosts"


def _store_path() -> Path:
    return config_dir() / STORE_DIRNAME / "hosts.json"


def cloudfront_host(url: str) -> str | None:
    """The host of an ``https://<id>.cloudfront.net`` URL with no userinfo, else None."""
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
    except ValueError:
        return None
    if parsed.scheme != "https" or parsed.username or parsed.password or not host:
        return None
    return host if CLOUDFRONT_HOST_RE.fullmatch(host) else None


def _load(*, for_update: bool = False) -> list[str]:
    """The recorded hosts. A read answers ``[]`` on any failure (fail closed: no
    frame). The update path treats a missing file as empty, moves a file that does
    not parse aside to ``<name>.corrupt-<utc>`` before starting empty, and raises
    on any other read error, so a save never replaces hosts it could not read."""
    path = _store_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return []
    except OSError:
        if for_update:
            raise
        return []
    except (ValueError, RecursionError):
        data = None
    if isinstance(data, list):
        return [h for h in data if isinstance(h, str) and CLOUDFRONT_HOST_RE.fullmatch(h)]
    if for_update:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        aside = path.with_name(f"{path.name}.corrupt-{stamp}")
        replace_with_retry(path, aside)
        logger.warning("deployed-hosts record did not parse; moved it to %s", aside.name)
    return []


def is_deployed_host(host: str) -> bool:
    """True if this install deployed ``host`` (blocking file read)."""
    return bool(host) and host in _load()


def record_deployed_urls(urls: Iterable[str]) -> None:
    """Add the CloudFront hosts of ``urls`` (deploy results or the owner's own
    site listing) to the store. Best-effort: a failure is logged, never raised,
    so it cannot fail the deploy or the listing that called it."""
    new = [h for h in (cloudfront_host(u or "") for u in urls) if h]
    if not new:
        return
    path = _store_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open_lock_file(path.with_suffix(".lock")) as fd:
            with file_lock(fd, exclusive=True, required=True):
                hosts = _load(for_update=True)
                if all(h in hosts for h in new):
                    return
                for h in new:
                    if h in hosts:
                        hosts.remove(h)
                    hosts.append(h)
                if len(hosts) > _MAX_HOSTS:
                    logger.warning(
                        "deployed-hosts record is full: dropped the %d oldest of %d hosts; "
                        "their webapp cards show a link instead of a live preview",
                        len(hosts) - _MAX_HOSTS,
                        len(hosts),
                    )
                    hosts = hosts[-_MAX_HOSTS:]
                atomic_write(path, json.dumps(hosts, indent=2), fsync=True)
    except Exception as e:  # noqa: BLE001 -- best-effort record
        logger.warning("could not record deployed CloudFront hosts: %s", e)
