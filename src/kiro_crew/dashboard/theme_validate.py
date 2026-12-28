"""Theme-pack validation & parsing core (non-HTTP).

Pure, handler-free building blocks for the installable theme-pack subsystem:
the CSS tokenizer, every ``_validate_*`` routine, all ``_THEME_*`` constants
(caps, enums, regexes, denylists, CSP strings), the read-only asset descriptor
builder, and the path/slug helpers. The HTTP handlers live in
``kiro_crew.dashboard.handlers.themes`` and import from here; this module must
never import the handler layer (one-way dependency, no import cycles).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path, PureWindowsPath
from typing import Any

from kiro_crew.config.loader import config_dir
from kiro_crew.dashboard.theme_css_layout import (  # noqa: F401 -- re-exported
    _THEME_OVERLAY_MAX_ZINDEX,
    _css_bad_token,
    _css_comment_spans,
    _css_external_image_set,
    _css_strip_comments,
    _decode_css_escapes,
    _overrides_layout_violation,
)
from kiro_crew.hooks import safe_read_file_bytes_nolink
from kiro_crew.platform_compat import is_link_or_junction
from kiro_crew.slugs import slug_hash_fallback
from kiro_crew.user_json import loads_user_json, wide_bom_reason

# ── Custom Themes — validation & parsing core ──


_THEMES_DIR_NAME = "themes"
_THEME_NAME_MAX_LEN = 60
_THEME_SLUG_MAX_LEN = 40
_THEME_EMOJI_MAX_LEN = 4
_THEME_DEFAULT_EMOJI = "🎨"
_THEME_REQUIRED_VARS = ("--bg", "--text", "--accent")

# CSS variables that constitute a complete theme definition.
_THEME_CSS_VARS = (
    "--bg",
    "--bg-accent",
    "--bg-elevated",
    "--bg-hover",
    "--card",
    "--card-fg",
    "--card-hl",
    "--panel",
    "--panel-strong",
    "--chrome",
    "--text",
    "--text-strong",
    "--muted",
    "--muted-strong",
    "--muted-fg",
    "--border",
    "--border-strong",
    "--border-hover",
    "--accent",
    "--accent-fg",
    "--accent-hover",
    "--accent-subtle",
    "--accent-glow",
    "--ring",
    "--ok",
    "--ok-fg",
    "--ok-subtle",
    "--warn",
    "--warn-fg",
    "--warn-subtle",
    "--danger",
    "--danger-fg",
    "--danger-subtle",
    "--info",
    "--info-fg",
    "--aim",
    "--aim-fg",
    "--aim-subtle",
    "--clarify",
    "--clarify-subtle",
    "--json-key",
    "--json-str",
    "--json-num",
    "--json-bool",
    "--diff-add",
    "--diff-add-text",
    "--diff-del",
    "--diff-del-text",
    "--diff-hunk",
    "--diff-hunk-text",
    "--diff-meta-text",
    "--shadow-sm",
    "--shadow-md",
    "--shadow-lg",
    # Terminal ANSI hues. The other fourteen entries the built-in terminal needs
    # are derived from --bg / --text / --danger / --ok / --warn / --info above;
    # magenta and cyan carry no semantic meaning elsewhere in the UI, so a pack
    # that wants its own terminal palette sets these two. --term-bg / --term-fg /
    # --term-cursor / --term-selection colour the terminal surface independently
    # of the agent chat; each falls back to --bg / --text / --accent /
    # --accent-subtle when a pack omits it.
    "--term-magenta",
    "--term-cyan",
    "--term-bg",
    "--term-fg",
    "--term-cursor",
    "--term-selection",
    # The lit top/bottom band of the Liquid Glass panes. Optional: omitted keeps
    # the polarity default from liquid-glass.css.
    "--glass-band-plain",
)


def _themes_dir() -> Path:
    """Return the custom themes directory under config_dir()."""
    return config_dir() / _THEMES_DIR_NAME


# Positive allowlist: only characters that appear in legitimate CSS color,
# shadow, and length values.  This blocks semicolons, braces, backslashes,
# angle brackets, quotes, at-signs, colons, and everything else that could
# escape the CSS declaration context.
_CSS_VALUE_ALLOWED_RE = re.compile(r"^[a-zA-Z0-9#(),.\- %/]+$")

# Function denylist for dangerous CSS functions whose individual characters
# pass the allowlist above (e.g. url(), expression(), image(), image-set()).
_CSS_DANGEROUS_FUNC_RE = re.compile(
    r"url\s*\(|expression\s*\(|image\s*\(|image-set\s*\(",
    re.IGNORECASE,
)

# Set of allowed CSS variable names (mirrors frontend ALLOWED_CSS_VARS).
_THEME_CSS_VARS_SET: frozenset[str] = frozenset(_THEME_CSS_VARS)


def _sanitize_css_value(value: str) -> str | None:
    """Validate a single CSS value using a positive character allowlist.

    Returns the trimmed value if safe, or None if rejected.
    """
    if not isinstance(value, str):
        return None
    if len(value) > 200:
        return None
    trimmed = value.strip()
    if not trimmed:
        return None
    if not _CSS_VALUE_ALLOWED_RE.match(trimmed):
        return None
    if _CSS_DANGEROUS_FUNC_RE.search(trimmed):
        return None
    return trimmed


def _validate_theme_data(data: dict) -> str | None:
    """Validate a theme JSON object. Returns error string or None.

    Validates keys against ``_THEME_CSS_VARS_SET`` allowlist.
    Unknown keys are rejected.
    """
    if not isinstance(data, dict):
        return "theme must be a JSON object"
    name = data.get("name", "")
    if not isinstance(name, str):
        return "name must be a string"
    name = name.strip()
    if not name:
        return "name is required"
    if len(name) > _THEME_NAME_MAX_LEN:
        return f"name too long (max {_THEME_NAME_MAX_LEN} chars)"
    emoji = data.get("emoji", "")
    if not isinstance(emoji, str):
        return "emoji must be a string"
    for mode in ("dark", "light"):
        mode_data = data.get(mode, {})
        if not isinstance(mode_data, dict):
            return f"'{mode}' must be a JSON object"
        for required_var in _THEME_REQUIRED_VARS:
            if required_var not in mode_data:
                return f"'{mode}' is missing required" f" variable '{required_var}'"
        for key, val in mode_data.items():
            if key not in _THEME_CSS_VARS_SET:
                return f"'{mode}' key '{key}' is not a recognized theme variable"
            if _sanitize_css_value(val) is None:
                return f"'{mode}' variable '{key}' has an invalid value"
    return None


def _strip_to_allowed_vars(mode_data: dict[str, str]) -> dict[str, str]:
    """Return only the allowed CSS vars with sanitized values.

    Defense-in-depth: even after validation, re-filter before writing
    so only known variables with clean values reach disk.
    """
    result: dict[str, str] = {}
    for key, val in mode_data.items():
        if key not in _THEME_CSS_VARS_SET:
            continue
        clean = _sanitize_css_value(val)
        if clean is not None:
            result[key] = clean
    return result


# The prefix the hash fallback builds on, and the constant slug carried by an
# installed pack whose name filters to nothing: such a pack sits at
# ``_themes_dir()/custom/`` whatever its name is.
_THEME_LEGACY_SLUG = "custom"


def _theme_slug_ascii_part(name: str) -> str:
    """The ASCII-filtered slug for *name*, empty when nothing survives.

    Split out of :func:`_slugify_theme_name` so a caller can ask whether a slug
    came from the hash fallback WITHOUT pattern-matching the result: a theme
    named ``"Custom 0123456789abcdef"`` filters to ``custom-0123456789abcdef``,
    which is indistinguishable by shape from a ``custom-<16 hex>`` fallback.
    Emptiness here is the exact condition the fallback keys on.
    """
    slug = re.sub(r"[^a-z0-9\-]", "-", name.lower()).strip("-")
    slug = re.sub(r"-+", "-", slug)
    return slug[:_THEME_SLUG_MAX_LEN]


def _slugify_theme_name(name: str) -> str:
    """Convert a theme name to a filesystem-safe slug."""
    return _theme_slug_ascii_part(name) or slug_hash_fallback(
        name, _THEME_LEGACY_SLUG
    )


def _theme_identity_source(manifest: dict[str, Any]) -> str:
    """The exact string this manifest's slug derives from.

    ``theme.json`` may declare its own ``slug``; otherwise the display ``name``
    is used. Two packs agreeing on this string derive the same slug, which is
    what makes it usable as a pack identity by the install path.
    """
    raw = manifest.get("slug")
    if isinstance(raw, str) and raw.strip():
        return raw
    name = manifest.get("name", "")
    return name if isinstance(name, str) else ""


def _safe_theme_slug(slug: str) -> str | None:
    """Return the slug if it is filesystem-safe (no traversal), else None.

    Mirrors the inline guard in ``api_theme_detail`` so install/remove share
    one path-traversal check.
    """
    if not isinstance(slug, str) or not slug:
        return None
    cleaned = re.sub(r"[^a-z0-9\-]", "", slug)
    if not cleaned or cleaned != slug:
        return None
    return cleaned


# ── Installed theme directories (Level 0) ──
#
# Editor-created custom themes are flat ``<slug>.json`` files under
# ``_themes_dir()``.  *Installed* themes (from a local folder or GitHub) are
# directories ``_themes_dir()/<slug>/`` holding a ``theme.json`` manifest plus
# a ``variables.json`` (top-level or under ``styles/``).  A file ``<slug>.json``
# and a directory ``<slug>/`` never collide, so the two stores sit side by side.
#
# Level 0 (Color) only: the installer accepts colour variables and rejects any
# Level 1/2 payload (branding, fonts, overrides.css, overlays, topbar, audio,
# persona) — the declared ``level`` must be 0 AND no higher-tier asset may be
# present.  Validation is defensive by construction: bounded entry count, a
# per-file and total size cap, a filename allowlist, symlink rejection, and a
# containment check so nothing resolves outside the theme directory.

_THEME_MANIFEST_NAME = "theme.json"
_THEME_VARIABLES_REL = ("variables.json", "styles/variables.json")
# VCS/meta files tolerated (not counted, not rejected, not copied into the store)
# so a cloned repo or a folder carrying LICENSE validates cleanly.
_THEME_META_IGNORE = frozenset(
    {".git", ".github", ".gitignore", ".ds_store", "license", "license.md", "license.txt"}
)
_THEME_MAX_FILE_BYTES = 64 * 1024  # generic JSON cap (theme.json / variables.json)
# GitHub install: https-only, host allowlist, argv (no shell), bounded time.
_THEME_GITHUB_HOSTS = frozenset({"github.com", "www.github.com"})
_THEME_CLONE_TIMEOUT_SEC = 30

# Manifest schema version. A pack declares ``formatVersion`` (integer) in
# theme.json; this is the newest major the installer understands. A pack
# declaring a higher major is rejected with an honest "needs a newer KiroCrew"
# message rather than an opaque schema error (one-way-door schema guard).
_THEME_FORMAT_VERSION = 1

# ── Capability tiers (0 color · 1 branded · 2 experience) ──
_THEME_MAX_LEVEL = 2
# Allowed sub-directories -> minimum level that unlocks them.
_THEME_ALLOWED_DIRS = {
    "styles": 0,
    "styles/fonts": 1,
    "branding": 1,
    "overlays": 2,
    "topbar": 2,
    "audio": 2,
    "loader": 1,
}
# Per-level ceilings (entry count + total uncompressed bytes, §6.2).
_THEME_ENTRIES_BY_LEVEL = {0: 32, 1: 64, 2: 160}
_THEME_TOTAL_BYTES_BY_LEVEL = {0: 256 * 1024, 1: 2 * 1024 * 1024, 2: 5 * 1024 * 1024}
# A pack may ship faces for two ROLES (proportional + monospace), so the cap
# covers both: three sans weights plus a mono pair is a realistic set. The
# binding limit stays the per-level total-byte ceiling, not this count.
_THEME_MAX_FONTS = 6
# Which Font Family option a face feeds. An entry with no (or an unknown) role
# is proportional.
_THEME_FONT_ROLES = frozenset({"sans", "mono"})
_THEME_FONT_DEFAULT_ROLE = "sans"
# theme.json `settingsTiles`: the Settings icon tiles keep the fixed system hues
# (the default, first) or take the pack's palette roles (buildCustomThemeCss).
_THEME_SETTINGS_TILES = ("fixed", "palette")
# Font tokens a pack must NOT declare in overrides.css. Declaring them there
# lands the font on <body>, below where the Font Family preference is applied,
# which silently swallows the user's Mono/System choice. The supported route is
# the role-tagged ``fonts`` list in theme.json, which the preference respects.
_THEME_FONT_PIN_PROPS = frozenset(
    {"--font-body", "--mono", "--theme-font-sans", "--theme-font-mono"}
)
# Selectors broad enough that a font-family on them shadows the whole UI, so a
# font-family declaration on one is a pin. Narrower surfaces (.topbar, a
# .code-block, button.primary) stay free to set their own face.
_THEME_FONT_PIN_SELECTORS = frozenset({"body", "html", "*", ":root"})
_THEME_MAX_OVERLAYS = 5
_THEME_PERSONA_MAX_CHARS = 2000
_THEME_BOTNAME_MAX = 48  # branding bot-name display cap (plain text)
# How the desktop boot splash draws `branding/splash.*`: in its centre box
# (contain, the default) or over the whole window (cover).
_THEME_SPLASH_FITS = frozenset({"contain", "cover"})
# Installed themes may select only these bundled Lucide symbols. Names cross the
# manifest/API boundary; executable components and arbitrary SVG never do.
_THEME_LOADER_ICONS = frozenset(
    {"cloud", "flower", "heart", "moon", "sparkles", "star", "sun", "zap"}
)
_THEME_LOADER_ICONS_MIN = 4
_THEME_LOADER_ICONS_MAX = len(_THEME_LOADER_ICONS)
# Custom loader artwork an installed pack ships itself (Level 1): the pack's own
# images, served with a strict Content-Type + nosniff and the sandboxed asset CSP
# like any other pack asset (logo/favicon). One image renders on its own; 2..8
# are cycled by the stock carousel. Animated WebP/APNG/GIF and animated SVG all
# self-animate inside the <img>, so a pack can ship a single fully-authored loop.
# SVG is safe here for the same reason logo.svg is: an <img>-referenced SVG runs
# in the browser's secure static/animated mode — no scripts, no external loads —
# and is served under _THEME_ASSET_CSP (default-src 'none'; sandbox), never as a
# top-level document.
_THEME_LOADER_IMAGE_MAX = 8
_THEME_LOADER_IMAGE_EXTS = ("png", "webp", "gif", "svg")
# Per-file size caps by category (bytes), §4.1.
_THEME_FILE_CAPS = {
    "manifest": 16 * 1024,
    "variables": 64 * 1024,
    "readme": 32 * 1024,
    "overrides": 100 * 1024,
    "font": 512 * 1024,
    "logo": 100 * 1024,
    "favicon": 50 * 1024,
    "wordmark": 100 * 1024,
    # Loader-art headroom: the welcome image may be an animated WebP/GIF.
    "welcome": 256 * 1024,
    # The desktop boot splash art fills the window, so it gets the preview's room.
    "splash": 512 * 1024,
    "preview": 512 * 1024,
    "overlay": 200 * 1024,
    "topbar": 100 * 1024,
    # Custom loader: a pack's own image for the carousel / single loader.
    "loader_icon": 256 * 1024,
    "audio_manifest": 16 * 1024,
    "audio": 512 * 1024,
    "audio_ambient": 2 * 1024 * 1024,
    "persona": 8 * 1024,
}
# overrides.css install-time denylist (§4.2). The positive selector allowlist is
# applied at runtime scoping; install rejects the dangerous patterns + the
# explicitly forbidden selectors.
_THEME_CSS_DENY_RE = re.compile(
    r"@import|expression\s*\(|javascript:|-moz-binding|"
    r"url\s*\(\s*['\"]?\s*(?:https?:)?//",
    re.IGNORECASE,
)
# Evasion normalization for the denylist: a hand-rolled
# denylist must see what the BROWSER sees, or a pack smuggles a forbidden token
# past it. Browsers strip CSS comments and decode `\`-escapes during tokenization,
# so `ur/**/l(` and `\75 rl(` both become `url(`. We reproduce exactly those two
# normalizations (comment strip + escape decode) and run the denylist on the
# normalized text too — NOT a full CSS parse (that is a separate CSSOM rework),
# just the minimal decode needed so the known evasion families can't hide the
# tokens.
_CSS_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)


def _css_denylist_normalize(s: str) -> tuple[str, str]:
    """Strip comments + decode escapes — the two browser-tokenizer steps a pack
    could exploit to hide a denylisted token (external url(), expression(), …).

    Two readings, and the denylist runs on both. The string-aware strip is what
    the browser reads: a quoted ``/*`` opens no comment, so it cannot swallow the
    text up to a later real comment and hide an escaped token there. The plain
    regex strip is the older, wider reading and stays as a second pass, so
    nothing it refused passes now."""
    return (
        _decode_css_escapes(_css_strip_comments(s, "")),
        _decode_css_escapes(_CSS_COMMENT_RE.sub("", s)),
    )


_THEME_CSS_FORBIDDEN = ("iframe", "script", "[data-auth]", ".token", ".credential", "#app-root")
# overlay/topbar HTML install-time denylist (§5.2 step 5) — ADVISORY / defense-in-
# depth only. It is deliberately shallow (misses backtick/alias/sendBeacon/etc.
# forms) and is NOT the security boundary: overlay/topbar HTML is served under
# _THEME_OVERLAY_CSP and rendered in a sandbox="allow-scripts" (no-same-origin)
# iframe, which is what actually neutralises external script/fetch/cookie access
# at runtime. This just rejects the obvious mistakes at install time.
_THEME_HTML_DENY_RE = re.compile(
    r"<script[^>]*\bsrc\s*=|document\.cookie|\blocalStorage\b|\bsessionStorage\b|"
    r"\bXMLHttpRequest\b|\bfetch\s*\(\s*['\"]?(?:https?:)?//",
    re.IGNORECASE,
)

# ── Overlay / topbar theme.json declarations (§3.1) ──
# Declarations are OPTIONAL: a theme.json with no ``overlays``/``topbar`` keys
# still validates and falls back to filesystem-derived placement. When present,
# they let a pack pin placement/behaviour instead of inheriting the hardcoded
# defaults below.
_THEME_OVERLAY_ID_RE = re.compile(r"^[a-z0-9-]{1,64}$")
# Closed position enum (LOCKED — doc gives examples only).
_THEME_OVERLAY_POSITIONS = frozenset(
    {
        "top", "bottom", "left", "right",
        "top-left", "top-right", "bottom-left", "bottom-right",
        "center", "fullscreen",
    }
)
_THEME_OVERLAY_ANIMATIONS = frozenset({"continuous", "once", "none"})
_THEME_OVERLAY_TRIGGER_RE = re.compile(r"^(continuous|activate|idle-[0-9]{1,3}s)$")
_THEME_OVERLAY_DEFAULT_POSITION = "fullscreen"
_THEME_OVERLAY_DEFAULT_ZINDEX = 40
_THEME_OVERLAY_DEFAULT_ANIMATION = "continuous"
_THEME_OVERLAY_DEFAULT_TRIGGER = "continuous"
# "behind" paints under the nav/chat/panels; it must be click-through because
# the content above covers it everywhere, so its clicks could never arrive.
_THEME_OVERLAY_LAYERS = frozenset({"above", "behind"})
_THEME_OVERLAY_DEFAULT_LAYER = "above"
# A pack HTML ``src`` names a single ``.html`` file, optionally prefixed with its
# subdir (``overlays/foo.html`` or ``foo.html``); resolved under that subdir.
_THEME_PACK_HTML_SRC_RE = re.compile(r"^(?:(overlays|topbar)/)?([a-z0-9_-]{1,64})\.html$")
_THEME_TOPBAR_HEIGHT_RE = re.compile(r"^([0-9]{1,4})(px|rem|em)$")
_THEME_TOPBAR_DEFAULT_HEIGHT = "28px"
# A topbar is a thin strip, never a viewport-consuming surface. The regex bounds
# syntax (≤4 digits); this bounds MAGNITUDE so a pack cannot declare e.g.
# "9999rem" and turn its pointer-enabled sandboxed topbar iframe into a
# full-viewport interaction-intercepting / UI-redress surface — the same
# containment class the overrides.css validator already enforces (viewport-
# covering position:fixed rules and z-index > _THEME_OVERLAY_MAX_ZINDEX are
# rejected). px-equivalent ceiling; rem/em approximated at 16px per unit.
_THEME_TOPBAR_MAX_PX = 200


def _topbar_height_ok(height: Any) -> bool:
    """True iff ``height`` is a valid topbar height string AND its magnitude
    stays within the thin-strip ceiling (px-equivalent ≤ ``_THEME_TOPBAR_MAX_PX``).
    Rejects viewport-consuming values that would breach topbar containment.
    """
    if not isinstance(height, str):
        return False
    m = _THEME_TOPBAR_HEIGHT_RE.fullmatch(height)
    if not m:
        return False
    px = int(m.group(1)) * (1 if m.group(2) == "px" else 16)
    return px <= _THEME_TOPBAR_MAX_PX


# ── Audio manifest (audio/manifest.json, §3.3) ──
# 7-name trigger taxonomy plus one ``category:<name>`` trigger per notification
# sound category; the per-trigger duration caps (seconds) bound how long a
# one-shot cue may run. ``ambient`` is the looping bed (no upper cap).
# The category names mirror SOUND_CATEGORIES in
# website/src/hooks/useNotificationSound.ts (minus its ``all`` fallback, which
# the plain ``notification`` trigger plays); a category trigger is capped like
# ``notification``, the sound it replaces.
_THEME_AUDIO_NOTIFICATION_CATEGORIES = (
    "turn",
    "dictation",
    "agent",
    "cron",
    "approval",
    "hook",
    "heartbeat",
    "subagent",
    "taskrunner",
    "skills",
)
_THEME_AUDIO_TRIGGER_CAPS = {
    "activate": 5,
    "deactivate": 2,
    "message-sent": 1,
    "message-received": 1,
    "error": 3,
    "notification": 2,
    **{f"category:{c}": 2 for c in _THEME_AUDIO_NOTIFICATION_CATEGORIES},
}
_THEME_AUDIO_TRIGGERS = frozenset({"ambient", *_THEME_AUDIO_TRIGGER_CAPS})
_THEME_AUDIO_SRC_RE = re.compile(r"^(?:audio/)?([a-z0-9_-]{1,64}\.(?:mp3|ogg|wav))$")


def _installed_theme_dir(slug: str) -> Path:
    """Directory for an *installed* theme: ``_themes_dir()/<slug>/``."""
    return _themes_dir() / slug


#: Packs that ship with Kiro Crew, read-only, under ``kiro_crew/official_themes/<slug>/``.
_OFFICIAL_THEMES_DIR = Path(__file__).resolve().parent.parent / "official_themes"
_OFFICIAL_THEME_SLUGS = ("kiro-christmas", "kiro-new-year")


def _theme_pack_dir(slug: str) -> Path:
    """Directory to READ a pack from: the person's own copy, else the official one.

    A pack installed under an official slug wins, so installing one keeps working
    and deleting it brings the official pack back. Their copy counts when it has a
    manifest, as in the theme list, so a half-deleted one does not. Writes use
    :func:`_installed_theme_dir`, never this.
    """
    own = _installed_theme_dir(slug)
    if slug in _OFFICIAL_THEME_SLUGS and not (own / _THEME_MANIFEST_NAME).is_file():
        return _OFFICIAL_THEMES_DIR / slug
    return own


def _read_json_file(path: Path, max_bytes: int) -> tuple[Any, str | None]:
    """Read + parse a JSON file with a byte cap. Returns ``(data, error)``."""
    try:
        raw = path.read_bytes()
    except OSError as e:
        return None, f"cannot read {path.name}: {e}"
    if len(raw) > max_bytes:
        return None, f"{path.name} too large (max {max_bytes} bytes)"
    try:
        return loads_user_json(raw.decode("utf-8")), None
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        return None, f"{path.name} is not valid JSON: {e}"


def _sniff_audio(head: bytes) -> bool:
    """Lightweight magic-byte check that ``head`` looks like MP3/OGG/WAV.

    Anti-polyglot: rejects files that don't start with a known audio signature.
    """
    if len(head) < 4:
        return False
    if head[:3] == b"ID3" or head[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
        return True  # MP3
    if head[:4] == b"OggS":
        return True  # OGG
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return True  # WAV
    return False


def _classify_theme_file(rel: str) -> tuple[str | None, int]:
    """Map a lowercased relative POSIX file path to ``(category, min_level)``.

    Returns ``(None, 0)`` for an unrecognized path (caller rejects it).
    """
    if rel == "theme.json":
        return "manifest", 0
    if rel in ("variables.json", "styles/variables.json"):
        return "variables", 0
    if rel == "readme.md":
        return "readme", 0
    if rel == "styles/overrides.css":
        return "overrides", 1
    if rel == "persona.md":
        return "persona", 2
    if rel == "audio/manifest.json":
        return "audio_manifest", 2
    parts = rel.split("/")
    ext = rel.rsplit(".", 1)[-1] if "." in rel else ""
    top = parts[0]
    if top == "styles" and len(parts) == 3 and parts[1] == "fonts" and ext in ("woff2", "ttf"):
        return "font", 1
    if top == "branding" and len(parts) == 2:
        stem = parts[1].rsplit(".", 1)[0]
        if stem == "logo" and ext in ("svg", "png"):
            return "logo", 1
        if stem == "favicon" and ext in ("ico", "png", "svg"):
            return "favicon", 1
        if stem == "wordmark" and ext in ("svg", "png"):
            return "wordmark", 1
        if stem == "welcome" and ext in ("svg", "png", "webp", "gif"):
            return "welcome", 1
        if stem == "splash" and ext in ("svg", "png"):
            return "splash", 1
        if stem == "preview" and ext in ("png", "webp"):
            return "preview", 1
    if top == "overlays" and len(parts) == 2 and ext == "html":
        return "overlay", 2
    if top == "topbar" and len(parts) == 2 and parts[1] in ("dark.html", "light.html"):
        return "topbar", 2
    if top == "loader" and len(parts) == 2:
        if ext in _THEME_LOADER_IMAGE_EXTS:
            return "loader_icon", 1
    if top == "audio" and len(parts) == 2 and ext in ("mp3", "ogg", "wav"):
        stem = parts[1].rsplit(".", 1)[0]
        return ("audio_ambient" if stem == "ambient" else "audio"), 2
    return None, 0


_THEME_LAYOUT_HINT = (
    "a pack may hold theme.json, variables.json, readme.md, persona.md (level 2) and "
    "the folders styles/, styles/fonts/ (level 1), branding/ (level 1), loader/ "
    "(level 1), overlays/, topbar/ and audio/ (level 2); see the theme-pack-authoring skill"
)
# The folders the optional manifest declaration checks read.
_DECL_DIRS = frozenset({"overlays", "topbar", "loader", "audio"})


def _refused_entry(rel: str, is_dir: bool) -> str:
    """The problem line for an unexpected pack entry, with where it belongs."""
    where = _theme_entry_hint(rel, is_dir)
    kind = "directory" if is_dir else "file"
    return f"unexpected {kind} in theme: '{rel}'" + (f" ({where})" if where else "")


def _theme_entry_hint(rel: str, is_dir: bool) -> str:
    """Say where a refused pack entry belongs, or ``""`` when no folder fits or it is there."""
    leaf = rel.rsplit("/", 1)[-1]
    ext = leaf.rsplit(".", 1)[-1] if "." in leaf else ""
    where = ""
    if is_dir:
        if leaf in ("sounds", "sound", "sfx", "music"):
            where = "sounds go in audio/ (level 2)"
        elif leaf in ("assets", "html"):
            where = "HTML overlays go in overlays/ and images in branding/ or loader/"
        elif leaf == "fonts":
            where = "fonts go in styles/fonts/ (level 1)"
    elif rel.startswith("topbar/"):
        where = "topbar/ holds only dark.html and light.html"
    elif ext in ("mp3", "ogg", "wav"):
        where = "sounds go in audio/ (level 2)"
    elif ext == "html":
        where = "HTML overlays go in overlays/ (level 2)"
    elif ext in ("woff2", "ttf"):
        where = "fonts go in styles/fonts/ (level 1)"
    elif leaf.startswith("loader."):
        where = "loader art goes in loader/ (level 1)"
    elif rel.startswith("branding/"):
        where = "branding/ holds logo, favicon, wordmark, welcome, splash and preview images"
    return "" if f" in {rel.rpartition('/')[0]}/ " in where else where


def _css_skip_string(text: str, i: int) -> int:
    """Return the index just past a quoted string starting at ``text[i]``.

    Handles backslash escapes; an unterminated string runs to end-of-text.
    """
    quote = text[i]
    n = len(text)
    i += 1
    while i < n:
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c == quote:
            return i + 1
        i += 1
    return i


def _css_skip_url(text: str, i: int) -> int:
    """Return the index just past a ``url(...)`` token starting at ``text[i]``.

    Assumes ``text[i:i+4].lower() == 'url('``. Balances nested parens and skips
    quoted strings inside so that braces/semicolons within a (possibly
    data-URI) argument are treated as opaque.
    """
    n = len(text)
    i += 4  # past 'url('
    depth = 1
    while i < n and depth > 0:
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c in "\"'":
            i = _css_skip_string(text, i)
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        i += 1
    return i


def _css_read_block_body(text: str, i: int) -> tuple[str, int]:
    """Read a brace block body starting just after its opening ``{``.

    ``i`` is the index of the first char inside the block (brace depth 1).
    Returns ``(body_text, index_after_close)``; string/url/nested-brace aware so
    a ``}`` inside a string or ``url()`` does not close the block.
    """
    n = len(text)
    start = i
    depth = 1
    while i < n:
        c = text[i]
        if c in "\"'":
            i = _css_skip_string(text, i)
            continue
        if (c in "uU") and text[i:i + 4].lower() == "url(":
            i = _css_skip_url(text, i)
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return text[start:i], i + 1
        i += 1
    return text[start:i], i


def _scan_css_blocks(text: str):
    """Yield ``(prelude, body, body_start)`` for each top-level ``{...}`` block.

    ``prelude`` is the raw text since the previous block/brace; ``body`` is the
    raw block content, which starts at offset ``body_start`` of ``text``.
    String/url/comment-stripped text is expected; braces
    inside strings or ``url()`` are ignored so splitting happens on real
    top-level braces only.
    """
    i = 0
    n = len(text)
    prelude_start = 0
    while i < n:
        c = text[i]
        if c in "\"'":
            i = _css_skip_string(text, i)
            continue
        if (c in "uU") and text[i:i + 4].lower() == "url(":
            i = _css_skip_url(text, i)
            continue
        if c == "{":
            prelude = text[prelude_start:i]
            body_start = i + 1
            body, i = _css_read_block_body(text, body_start)
            prelude_start = i
            yield prelude, body, body_start
            continue
        if c == "}":
            # Stray/unbalanced close brace — reset the prelude and move on.
            i += 1
            prelude_start = i
            continue
        i += 1


def _css_has_top_level_brace(text: str) -> bool:
    """True if ``text`` contains a ``{`` outside of strings/``url()``."""
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c in "\"'":
            i = _css_skip_string(text, i)
            continue
        if (c in "uU") and text[i:i + 4].lower() == "url(":
            i = _css_skip_url(text, i)
            continue
        if c == "{":
            return True
        i += 1
    return False


def _css_split_top_level(text: str, sep: str) -> list[str]:
    """Split ``text`` on ``sep`` occurrences at the top nesting level.

    Skips strings, ``url()`` args, and any ``{}``/``[]``/``()`` nesting so that
    a separator inside a quoted string or a function/bracket group does not
    split. Used for both selector-group (``,``) and declaration (``;``)
    splitting so both are string-aware.
    """
    parts: list[str] = []
    i = 0
    n = len(text)
    start = 0
    depth = 0
    while i < n:
        c = text[i]
        if c in "\"'":
            i = _css_skip_string(text, i)
            continue
        if (c in "uU") and text[i:i + 4].lower() == "url(":
            i = _css_skip_url(text, i)
            continue
        if c in "{[(":
            depth += 1
            i += 1
            continue
        if c in "}])":
            if depth > 0:
                depth -= 1
            i += 1
            continue
        if c == sep and depth == 0:
            parts.append(text[start:i])
            i += 1
            start = i
            continue
        i += 1
    parts.append(text[start:i])
    return parts


def _iter_css_rules(text: str):
    """Yield ``(selectors, decls, offset, head)`` for each flat CSS rule in ``text``.

    Comments are stripped first. ``selectors`` is the comma-split, lowercased
    selector group; ``decls`` is a list of ``(prop, value)`` with prop
    lowercased and value lowered + stripped of a trailing ``!important``.
    ``head`` is the rule's own selector text, without a ``;``-ended statement
    (``@charset "x";``) before it, and ``offset`` is where ``head`` starts in
    the comment-stripped text (``_css_line_of`` turns it into a line of ``text``).

    The tokenizer is a string-aware state machine: it splits on real top-level
    braces only, treating ``{``/``}``/``;`` inside quoted strings and ``url()``
    (e.g. data-URIs) as opaque — so a value like ``content:"}"`` does not
    truncate a rule, and legit values containing braces are not false-rejected.
    At-rule groups whose body contains nested rules (``@media``) are flattened:
    their inner rules are yielded and the group prelude itself is not, so a
    consumer only ever sees leaf rules. A style rule that nests rules (CSS
    Nesting) yields its own declarations, then each inner rule under the
    selector the browser resolves it to.
    """
    stripped = _css_strip_comments(text)
    yield from _iter_css_rules_level(stripped)


# `! important` with whitespace between the two tokens is valid CSS priority.
_CSS_IMPORTANT_RE = re.compile(r"!\s*important\s*$")


def _css_parse_decls(body: str) -> list[tuple[str, str]]:
    decls: list[tuple[str, str]] = []
    for chunk in _css_split_top_level(body, ";"):
        if ":" not in chunk:
            continue
        prop, _, val = chunk.partition(":")
        prop = prop.strip().lower()
        val = _CSS_IMPORTANT_RE.sub("", val.strip().lower()).strip()
        if prop and val:
            decls.append((prop, val))
    return decls


def _css_own_decls(body: str) -> list[tuple[str, str]]:
    """The declarations of a block that also holds blocks: the text outside them."""
    own: list[str] = []
    pos = 0
    for _inner_prelude, inner_body, inner_start in _scan_css_blocks(body):
        own.append(";".join(_css_split_top_level(body[pos:inner_start - 1], ";")[:-1]))
        pos = inner_start + len(inner_body) + 1
    own.append(body[pos:])
    return _css_parse_decls(";".join(own))


# Caps on what nested selectors resolve to: each level multiplies the list (comma
# lists) and copies the parent once per `&`, so both the count and the total text
# would otherwise grow per level past what a 100 KB file should cost. No legit
# pack comes near either cap.
_CSS_NESTED_SELECTOR_CAP = 256
_CSS_NESTED_SELECTOR_TEXT_CAP = 16 * 1024


class _CssNestingTooWide(ValueError):
    """Nested selectors resolved past ``_CSS_NESTED_SELECTOR_CAP`` or its text cap."""


def _css_resolve_nested(parents: list[str] | None, selectors: list[str]) -> list[str]:
    """A CSS Nesting selector as the browser reads it: ``&`` is the parent, and an
    inner selector without ``&`` is a descendant of it (``.x`` → ``parent .x``)."""
    if not parents:
        return selectors
    if len(parents) * len(selectors) > _CSS_NESTED_SELECTOR_CAP:
        raise _CssNestingTooWide("overrides.css nests selector lists too deeply")
    # Projected size before any string is built.
    total = sum(
        len(s) + s.count("&") * (len(p) - 1) if "&" in s else len(p) + 1 + len(s)
        for p in parents
        for s in selectors
    )
    if total > _CSS_NESTED_SELECTOR_TEXT_CAP:
        raise _CssNestingTooWide("overrides.css nests selector lists too deeply")
    return [s.replace("&", p) if "&" in s else f"{p} {s}" for p in parents for s in selectors]


def _iter_css_rules_level(text: str, base: int = 0, parents: list[str] | None = None):
    for prelude, body, body_start in _scan_css_blocks(text):
        head = _css_split_top_level(prelude, ";")[-1].lstrip()
        offset = base + body_start - 1 - len(head)
        nested = _css_has_top_level_brace(body)
        if head.startswith("@"):
            if parents:
                # A conditional group straight inside a style rule holds the
                # parent's own declarations (`.x { @media … { display:none } }`),
                # beside any rules it nests.
                yield parents, (_css_own_decls(body) if nested else _css_parse_decls(body)), offset, head
            if nested:
                # At-rule group (e.g. @media): recurse into its nested rules and do
                # not emit the group prelude, so a consumer only sees leaf rules.
                yield from _iter_css_rules_level(body, base + body_start, parents)
            elif not parents:
                at_sel = [s.strip().lower() for s in _css_split_top_level(head, ",") if s.strip()]
                yield at_sel, _css_parse_decls(body), offset, head
            continue
        selectors = [s.strip().lower() for s in _css_split_top_level(head, ",") if s.strip()]
        selectors = _css_resolve_nested(parents, selectors)
        if not selectors:
            continue
        if not nested:
            yield selectors, _css_parse_decls(body), offset, head
            continue
        # CSS Nesting: a style rule holding rules is still a style rule, and the
        # browser applies its OWN declarations (the text outside the inner
        # blocks) as well as the inner rules. Check both.
        yield selectors, _css_own_decls(body), offset, head
        yield from _iter_css_rules_level(body, base + body_start, selectors)


def _refusal_excerpt(s: str) -> str:
    """Pack text quoted in a refusal: one line, at most 80 characters."""
    s = " ".join(s.split())
    return s if len(s) <= 80 else s[:77] + "..."


def _css_line_of(text: str, offset: int) -> int:
    """1-based line of ``text`` at ``offset`` of ``_css_strip_comments(text)``."""
    for start, end in _css_comment_spans(text):
        if start >= offset:
            break
        offset += end - start - 1  # the comment was replaced by one space
    return text.count("\n", 0, offset) + 1


def _overrides_font_violation(
    selectors: list[str], decls: list[tuple[str, str]]
) -> str | None:
    """Return an error if an overrides.css rule pins the UI font.

    Fonts are declared in theme.json's role-tagged ``fonts`` list, which routes a
    face to the matching Font Family option (Sans / Mono) and leaves System on the
    OS face. A pin here would instead land the font on a surface *below* where the
    preference is applied, so the user's Mono/System choice would stop working with
    nothing on screen explaining why. Rejecting it keeps the manifest the single
    route, so the preference holds for every pack.
    """
    # Decode CSS escapes, THEN lowercase. A browser resolves `--font-b\6f dy` to
    # `--font-body` while tokenizing, and property names are ASCII
    # case-insensitive, so `f\4F nt` is `font` to the browser too. Lowercasing
    # only before the decode leaves `fOnt` unmatched and the pin walks through.
    names = [_decode_css_escapes(prop).lower() for prop, _val in decls]
    for name in names:
        if name in _THEME_FONT_PIN_PROPS:
            return (
                f"overrides.css declares {name}; declare fonts in theme.json's "
                "'fonts' list (with a role of sans or mono) so the user's Font "
                "Family preference keeps working"
            )
    # The `font` shorthand sets the family too, so gating only the longhand would
    # leave the whole guarantee one keyword away from being bypassed.
    if any(name in ("font-family", "font") for name in names):
        for sel in selectors:
            # Decode the selector for the same reason as the property name: a
            # browser resolves `b\6f dy` to `body`, so comparing the raw text
            # would accept at install a pin the runtime layer then drops — the
            # author gets no error and the two layers disagree.
            sel_decoded = _decode_css_escapes(sel).lower()
            # Strip one leading [data-theme=…] scoping prefix and any pseudo tail
            # so `[data-theme="custom-x-dark"] body` and `body:lang(ja)` are both
            # recognized as the broad surface they are. The pseudo strip only
            # applies when something remains in front of it — otherwise it would
            # consume a bare `:root`, which IS one of the broad surfaces.
            base = re.sub(r'^(?:html)?\s*\[data-theme[^\]]*\]\s*', "", sel_decoded).strip()
            without_pseudo = re.sub(r"::?[a-z-]+(?:\([^)]*\))?$", "", base).strip()
            if without_pseudo:
                base = without_pseudo
            if base in _THEME_FONT_PIN_SELECTORS:
                return (
                    f"overrides.css sets a font on '{sel}'; declare fonts in "
                    "theme.json's 'fonts' list so the user's Font Family preference "
                    "keeps working (a narrower surface such as .topbar is still fine)"
                )
    return None


def _validate_overrides_css(text: str, *, enforce_font_pins: bool = False) -> str | None:
    """Content denylist for ``overrides.css`` (§4.2) — install and read paths.

    Three layers: (1) the injection denylist (@import / external url() /
    expression() / javascript: / -moz-binding) and forbidden selectors, then
    (2) a per-rule *layout* denylist (§4.2/§5.1) that rejects rules which could
    hijack the viewport or block interaction — z-index>9999, display:none,
    pointer-events:none, and viewport-covering position:fixed — with an
    exemption for purely decorative ``body::before``/``body::after`` pseudo-
    elements (the decorative-scanline idiom), and (3) a font-pin denylist that
    keeps theme.json's role-tagged ``fonts`` list the only route to the UI font.

    ``enforce_font_pins`` gates layer 3 alone, and defaults to OFF because this
    function also runs when an ALREADY-INSTALLED pack is re-read: a pack that
    predates the font-pin rule installed legitimately, and failing it here would
    turn the theme-detail route into a 500, dropping that pack out of the theme
    map — losing its colours as well as its font. The runtime scoper still drops
    the pin, so the preference is protected either way; refusing the *install* is
    what keeps the manifest the single route for new packs.
    """
    m = _THEME_CSS_DENY_RE.search(text)
    if m:
        line = text.count("\n", 0, m.start()) + 1
        found = _refusal_excerpt(m.group(0))
        return f"overrides.css uses a forbidden pattern on line {line}: {found}"
    m = next(
        filter(None, (_THEME_CSS_DENY_RE.search(n) for n in _css_denylist_normalize(text))),
        None,
    )
    if m:
        return (
            "overrides.css uses a forbidden pattern written with CSS comments or "
            f"escapes: {_refusal_excerpt(m.group(0))}"
        )
    # String boundaries are read on the raw (comment-stripped) text, so an escaped
    # quote cannot move them; a function name written with escapes is refused.
    stripped = _css_strip_comments(text)
    bad = _css_bad_token(stripped)
    if bad:
        return f"overrides.css holds {bad}; the browser would read it differently"
    image_found = _css_external_image_set(stripped)
    if image_found:
        return (
            "overrides.css loads an image through image-set() it cannot check: "
            f"{_refusal_excerpt(image_found)}"
        )
    low = text.lower()
    for sel in _THEME_CSS_FORBIDDEN:
        at = low.find(sel)
        if at != -1:
            line = low.count("\n", 0, at) + 1
            return f"overrides.css targets a forbidden selector on line {line}: {sel}"
    try:
        for selectors, decls, offset, head in _iter_css_rules(text):
            violation = _overrides_layout_violation(selectors, decls)
            if not violation and enforce_font_pins:
                violation = _overrides_font_violation(selectors, decls)
            if violation:
                rule = _refusal_excerpt(head)
                return f"{violation}, in '{rule}' on line {_css_line_of(text, offset)}"
    except _CssNestingTooWide as exc:
        return str(exc)
    return None


def _validate_overlay_html(text: str, name: str) -> str | None:
    """Advisory install-time HTML denylist for overlays/topbar (§5.2 step 5).

    Defense-in-depth only — the runtime CSP + sandboxed iframe are the real
    control (see the _THEME_HTML_DENY_RE note). Rejects the obvious mistakes.
    """
    m = _THEME_HTML_DENY_RE.search(text)
    if m:
        line = text.count("\n", 0, m.start()) + 1
        return f"'{name}' uses a forbidden pattern on line {line}: {_refusal_excerpt(m.group(0))}"
    return None


def _read_pack_text(entry: Path, rel: str, *, installing: bool) -> tuple[str, str | None]:
    """A pack text file as ``(text, error)``; *error* is set only when installing.

    A file saved as UTF-16 or UTF-32 (Windows PowerShell 5.1's ``>`` writes
    UTF-16LE with a mark) decodes as UTF-8 into text with a NUL after every
    character, which the content validators then judge on its wording. An
    install is refused naming the file and the encoding instead. A pack that
    is already installed keeps loading on read, so the refusal is opt-in like
    the other install-only rules (see ``_validate_theme_dir``).
    """
    raw = entry.read_bytes()
    reason = wide_bom_reason(raw) if installing else None
    # ``read_text`` translated CRLF and a lone CR to LF, which the persona length
    # cap counted; keep that so a pack that fit the cap still does.
    text = raw.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    return text, (f"{rel}: {reason}" if reason is not None else None)


def _validate_persona(text: str) -> str | None:
    """Persona-file bounds (§6.5)."""
    if len(text) > _THEME_PERSONA_MAX_CHARS:
        return f"persona.md too long (max {_THEME_PERSONA_MAX_CHARS} chars)"
    low = text.lower()
    if "drop" not in low or "persona" not in low:
        return "persona.md must include an explicit 'drop persona on request' instruction"
    if "security" not in low and "accuracy" not in low:
        return "persona.md must state that security/accuracy override the persona"
    return None


def _walk_theme_entries(root: Path):
    """Yield theme dir/file paths, streaming, never following directory symlinks.

    Replaces ``sorted(root.rglob("*"))`` which buffered the entire tree up front
    (and could be walked into via a symlinked directory / cycle before any cap
    fired). ``os.walk(followlinks=False)`` streams so the caller's entry-count
    cap bounds the work, and meta directories (``.git`` …) are pruned so we
    never descend into them. Directories are yielded before their contents so
    the caller's per-dir level/allowlist gate still runs first.
    """
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dp = Path(dirpath)
        kept: list[str] = []
        for d in sorted(dirnames):
            rel = (dp / d).relative_to(root).as_posix().lower()
            top = rel.split("/", 1)[0]
            if top in _THEME_META_IGNORE or rel in _THEME_META_IGNORE:
                continue  # skip + don't descend into meta dirs (.git, .github)
            kept.append(d)
            yield dp / d
        dirnames[:] = kept  # prune descent to accepted dirs only
        for f in sorted(filenames):
            yield dp / f


def _resolve_pack_html_src(src: Any, theme_dir: Path, subdir: str) -> tuple[str | None, str | None]:
    """Resolve a declared overlay/topbar HTML ``src`` to a rel path under ``subdir``.

    Accepts ``<name>.html`` or ``<subdir>/<name>.html``; returns
    ``("<subdir>/<name>.html", None)`` when the file exists in the pack, else an
    error. Rejects unsafe / mismatched-subdir / missing files.
    """
    if not isinstance(src, str) or not src.strip():
        return None, "'src' is required"
    m = _THEME_PACK_HTML_SRC_RE.fullmatch(src.strip().lower())
    if not m:
        return None, f"invalid 'src' (expected {subdir}/<name>.html)"
    prefix, stem = m.group(1), m.group(2)
    if prefix is not None and prefix != subdir:
        return None, f"'src' must live under {subdir}/"
    rel = f"{subdir}/{stem}.html"
    if not (theme_dir / rel).is_file():
        return None, f"'src' references a missing file: {rel}"
    return rel, None


def _validate_overlay_decls(manifest: dict[str, Any], theme_dir: Path) -> str | None:
    """Validate the OPTIONAL ``overlays`` list in theme.json (§3.1).

    Absent key -> no-op (filesystem-derived behaviour is preserved). When
    present: a list of <=5 entries, each ``{id, src, ...}`` where ``id`` is a
    unique ``^[a-z0-9-]{1,64}$`` token equal to the ``src`` file stem (so the
    ``/overlay/{id}`` route serves it) and the optional placement/behaviour
    fields respect their enums/bounds.
    """
    overlays = manifest.get("overlays")
    if overlays is None:
        return None
    if not isinstance(overlays, list):
        return "theme.json 'overlays' must be a list"
    if len(overlays) > _THEME_MAX_OVERLAYS:
        return f"too many overlay declarations (max {_THEME_MAX_OVERLAYS})"
    seen: set[str] = set()
    for entry in overlays:
        if not isinstance(entry, dict):
            return "each overlay declaration must be an object"
        oid = entry.get("id")
        if not isinstance(oid, str) or not _THEME_OVERLAY_ID_RE.fullmatch(oid):
            return "overlay 'id' must match ^[a-z0-9-]{1,64}$"
        if oid in seen:
            return f"duplicate overlay id: {oid}"
        seen.add(oid)
        rel, err = _resolve_pack_html_src(entry.get("src"), theme_dir, "overlays")
        if err:
            return f"overlay '{oid}': {err}"
        if rel != f"overlays/{oid}.html":
            return f"overlay '{oid}' 'src' must be overlays/{oid}.html"
        pos = entry.get("position", _THEME_OVERLAY_DEFAULT_POSITION)
        if not isinstance(pos, str) or pos not in _THEME_OVERLAY_POSITIONS:
            return f"overlay '{oid}' has invalid position: {pos!r}"
        z = entry.get("zIndex", _THEME_OVERLAY_DEFAULT_ZINDEX)
        if not isinstance(z, int) or isinstance(z, bool) or not (0 <= z <= _THEME_OVERLAY_MAX_ZINDEX):
            return f"overlay '{oid}' zIndex must be an int 0..{_THEME_OVERLAY_MAX_ZINDEX}"
        pe = entry.get("pointerEvents", False)
        if not isinstance(pe, bool):
            return f"overlay '{oid}' pointerEvents must be a boolean"
        layer = entry.get("layer", _THEME_OVERLAY_DEFAULT_LAYER)
        if not isinstance(layer, str) or layer not in _THEME_OVERLAY_LAYERS:
            return f"overlay '{oid}' has invalid layer: {layer!r}"
        if layer == "behind" and pe:
            return f"overlay '{oid}' on the behind layer must not set pointerEvents"
        anim = entry.get("animation", _THEME_OVERLAY_DEFAULT_ANIMATION)
        if not isinstance(anim, str) or anim not in _THEME_OVERLAY_ANIMATIONS:
            return f"overlay '{oid}' has invalid animation: {anim!r}"
        trig = entry.get("trigger", _THEME_OVERLAY_DEFAULT_TRIGGER)
        if not isinstance(trig, str) or not _THEME_OVERLAY_TRIGGER_RE.fullmatch(trig):
            return f"overlay '{oid}' has invalid trigger: {trig!r}"
    return None


def _validate_topbar_decls(manifest: dict[str, Any], theme_dir: Path) -> str | None:
    """Validate the OPTIONAL ``topbar`` object in theme.json (§3.1).

    Absent key -> no-op. When present: ``dark``/``light`` optional strings that
    must resolve to existing topbar files, ``height`` a ``^[0-9]{1,4}(px|rem|
    em)$`` string, ``hideOnMobile`` a boolean.
    """
    topbar = manifest.get("topbar")
    if topbar is None:
        return None
    if not isinstance(topbar, dict):
        return "theme.json 'topbar' must be an object"
    for mode in ("dark", "light"):
        if mode in topbar:
            _rel, err = _resolve_pack_html_src(topbar.get(mode), theme_dir, "topbar")
            if err:
                return f"topbar '{mode}': {err}"
    height = topbar.get("height", _THEME_TOPBAR_DEFAULT_HEIGHT)
    if not _topbar_height_ok(height):
        return (
            "topbar 'height' must match ^[0-9]{1,4}(px|rem|em)$ and stay within "
            f"{_THEME_TOPBAR_MAX_PX}px (px-equivalent) — a topbar is a thin strip"
        )
    if "hideOnMobile" in topbar and not isinstance(topbar.get("hideOnMobile"), bool):
        return "topbar 'hideOnMobile' must be a boolean"
    return None


def _resolve_audio_src(src: Any, theme_dir: Path) -> tuple[str | None, str | None]:
    """Resolve a declared audio ``src`` to ``audio/<file>`` if present + valid.

    Accepts ``<file>`` or ``audio/<file>`` (mp3/ogg/wav); the file must exist
    under ``audio/`` and pass the magic-byte sniff.
    """
    if not isinstance(src, str) or not src.strip():
        return None, "'src' is required"
    m = _THEME_AUDIO_SRC_RE.fullmatch(src.strip().lower())
    if not m:
        return None, "invalid audio 'src' (expected audio/<name>.mp3|ogg|wav)"
    rel = f"audio/{m.group(1)}"
    fpath = theme_dir / rel
    if not fpath.is_file():
        return None, f"'src' references a missing file: {rel}"
    try:
        with fpath.open("rb") as fh:
            head = fh.read(16)
    except OSError:
        return None, f"cannot read {rel}"
    if not _sniff_audio(head):
        return None, f"{rel} is not a valid audio file"
    return rel, None


def _validate_audio_manifest(theme_dir: Path) -> tuple[dict[str, Any] | None, str | None]:
    """Parse + validate the OPTIONAL ``audio/manifest.json`` (§3.3).

    Returns ``(audio_desc, None)`` on success, ``(None, None)`` when no manifest
    file exists (backward-compat: ``hasAudio`` stays False, no ``desc['audio']``),
    or ``(None, error)`` on a malformed manifest. ``audio_desc`` has shape
    ``{"triggers": {<name>: {src, volume, maxDuration}}, "ambient": {...}|None}``.
    Unknown top-level keys are tolerated (older sample manifests carry
    ``version``/``sounds``), so an existing pack keeps validating.
    """
    mpath = theme_dir / "audio" / "manifest.json"
    if not mpath.is_file():
        return None, None
    data, err = _read_json_file(mpath, _THEME_FILE_CAPS["audio_manifest"])
    if err:
        return None, err
    if not isinstance(data, dict):
        return None, "audio/manifest.json must be a JSON object"
    out: dict[str, Any] = {"triggers": {}, "ambient": None}

    triggers = data.get("triggers")
    if triggers is not None:
        if not isinstance(triggers, dict):
            return None, "audio 'triggers' must be an object"
        for tname, tval in triggers.items():
            if tname not in _THEME_AUDIO_TRIGGERS:
                return None, f"unknown audio trigger: {tname!r}"
            if not isinstance(tval, dict):
                return None, f"audio trigger '{tname}' must be an object"
            rel, e = _resolve_audio_src(tval.get("src"), theme_dir)
            if e:
                return None, f"audio trigger '{tname}': {e}"
            vol = tval.get("volume", 1.0)
            if not isinstance(vol, (int, float)) or isinstance(vol, bool) or not (0 <= vol <= 1):
                return None, f"audio trigger '{tname}' volume must be a number 0..1"
            cap = _THEME_AUDIO_TRIGGER_CAPS.get(tname)  # None => ambient (uncapped)
            md = tval.get("maxDuration")
            if md is None:
                md = cap if cap is not None else 0  # 0 == unlimited (ambient trigger)
            else:
                if not isinstance(md, (int, float)) or isinstance(md, bool) or md <= 0:
                    return None, f"audio trigger '{tname}' maxDuration must be > 0"
                if cap is not None and md > cap:
                    return None, f"audio trigger '{tname}' maxDuration exceeds cap ({cap}s)"
            out["triggers"][tname] = {
                "src": rel,
                "volume": float(vol),
                "maxDuration": md,
            }

    ambient = data.get("ambient")
    if ambient is not None:
        if not isinstance(ambient, dict):
            return None, "audio 'ambient' must be an object"
        rel, e = _resolve_audio_src(ambient.get("src"), theme_dir)
        if e:
            return None, f"audio ambient: {e}"
        vol = ambient.get("volume", 1.0)
        if not isinstance(vol, (int, float)) or isinstance(vol, bool) or not (0 <= vol <= 1):
            return None, "audio ambient volume must be a number 0..1"
        loop = ambient.get("loop", True)
        if not isinstance(loop, bool):
            return None, "audio ambient loop must be a boolean"
        fade = ambient.get("fadeIn", 0)
        if not isinstance(fade, (int, float)) or isinstance(fade, bool) or fade < 0:
            return None, "audio ambient fadeIn must be a number >= 0"
        out["ambient"] = {
            "src": rel,
            "volume": float(vol),
            "loop": loop,
            "fadeIn": float(fade),
        }
    return out, None


def _validate_loader_icons(manifest: dict[str, Any], level: int) -> str | None:
    """Validate optional stock loader artwork selected by an installed theme."""
    if "loaderIcons" not in manifest:
        return None
    icons = manifest["loaderIcons"]
    if level < 1:
        return "theme.json 'loaderIcons' requires level 1"
    if not isinstance(icons, list):
        return "theme.json 'loaderIcons' must be an array of stock symbol names"
    if not (_THEME_LOADER_ICONS_MIN <= len(icons) <= _THEME_LOADER_ICONS_MAX):
        return (
            "theme.json 'loaderIcons' must contain "
            f"{_THEME_LOADER_ICONS_MIN}..{_THEME_LOADER_ICONS_MAX} symbols"
        )
    if any(not isinstance(icon, str) for icon in icons):
        return "theme.json 'loaderIcons' entries must be strings"
    unknown = sorted(set(icons) - _THEME_LOADER_ICONS)
    if unknown:
        return f"theme.json 'loaderIcons' contains unknown symbol: {unknown[0]!r}"
    if len(set(icons)) != len(icons):
        return "theme.json 'loaderIcons' entries must be unique"
    return None


def _loader_image_names(theme_dir: Path) -> list[str]:
    """Sorted file names of the pack's own loader images (png/webp/gif/svg)."""
    d = theme_dir / "loader"
    if not d.is_dir():
        return []
    return sorted(
        p.name
        for p in d.iterdir()
        if p.is_file() and p.suffix.lower().lstrip(".") in _THEME_LOADER_IMAGE_EXTS
    )


def _validate_loader_images(theme_dir: Path) -> str | None:
    """A pack shipping its own loader art may ship at most 8 images.

    Presence-based (like topbar dark/light) — no manifest key. One image renders
    on its own; 2..8 are cycled by the carousel. Too many fails install so the
    loader always has a bounded pool.
    """
    names = _loader_image_names(theme_dir)
    if len(names) > _THEME_LOADER_IMAGE_MAX:
        return (
            f"loader/ must contain at most {_THEME_LOADER_IMAGE_MAX} "
            ".png/.webp/.gif/.svg images"
        )
    return None


def _validate_theme_dir(
    path: Path, *, installing: bool = False
) -> tuple[dict[str, Any] | None, str | None]:
    """Validate an installed theme **directory** (structure + data) for L0/L1/L2.

    On success returns ``(summary, None)`` where ``summary`` is the record to
    register (``slug``/``name``/``emoji``/``level``/``source``/``dark``/
    ``light``); on any failure returns ``(None, error)``. The declared ``level``
    in ``theme.json`` gates which asset tiers may be present, and it must bound
    the actual payload (no higher-tier asset than the declared level). Reuses
    ``_validate_theme_data`` for the colour values so the 43-var allowlist and
    per-value CSS sanitisation match editor-created themes.

    ``installing`` marks the install path, where a pack may still be REFUSED
    for pinning the UI font in ``overrides.css``, for a ``fonts`` entry
    declaring an unrecognised ``role``, or for a text file saved as UTF-16 or
    UTF-32. This function also runs when an already-installed pack is re-read
    (the theme-detail route), and a pack that predates any of these rules must
    keep loading there — so each layer is opt-in rather than applied to every
    read. See ``_validate_overrides_css``
    and ``_theme_asset_descriptor``.

    Layout problems (a missing ``formatVersion``, a refused folder or file, a
    missing ``variables.json``) do not stop the walk: every one found is
    reported in the same error, joined with ``"; "``, so an author fixes the
    pack in one pass.
    """
    problems: list[str] = []
    summary, err = _check_theme_dir(path, installing=installing, problems=problems)
    if err:
        problems.append(err)
    if problems:
        if any(p.startswith("unexpected ") for p in problems):
            problems.append(_THEME_LAYOUT_HINT)
        return None, "; ".join(dict.fromkeys(problems))
    return summary, None


def _check_pack_file_content(entry: Path, rel: str, category: str, installing: bool) -> str | None:
    """Run the security-sensitive content check for one classified pack file."""
    if category in ("overrides", "overlay", "topbar", "persona"):
        text, c_err = _read_pack_text(entry, rel, installing=installing)
        if c_err:
            return c_err
        if category == "overrides":
            return _validate_overrides_css(text, enforce_font_pins=installing)
        if category == "persona":
            return _validate_persona(text)
        return _validate_overlay_html(text, rel)
    if category in ("audio", "audio_ambient"):
        try:
            with entry.open("rb") as fh:
                head = fh.read(16)
        except OSError:
            return f"cannot read '{rel}'"
        if not _sniff_audio(head):
            return f"'{rel}' is not a valid audio file"
    return None


def _check_theme_dir(
    path: Path, *, installing: bool, problems: list[str]
) -> tuple[dict[str, Any] | None, str | None]:
    """Run ``_validate_theme_dir``'s checks, appending layout problems to ``problems``."""
    if not path.is_dir() or is_link_or_junction(path):
        return None, "theme path is not a directory"
    root = path.resolve()

    # Manifest first — the declared level gates the rest of the walk.
    manifest_path = path / _THEME_MANIFEST_NAME
    if not manifest_path.is_file():
        return None, "missing theme.json manifest"
    manifest, err = _read_json_file(manifest_path, _THEME_FILE_CAPS["manifest"])
    if err:
        return None, err
    if not isinstance(manifest, dict):
        return None, "theme.json must be a JSON object"
    # formatVersion FIRST (before any other schema check) so a pack authored
    # for a newer KiroCrew gets the honest version message, not an opaque
    # downstream schema error. Must be a positive integer; a major above the
    # supported one is a forward-incompatible pack.
    fmt = manifest.get("formatVersion")
    if not isinstance(fmt, int) or isinstance(fmt, bool):
        problems.append(
            f'theme.json must declare "formatVersion" '
            f"(integer; current version is {_THEME_FORMAT_VERSION})"
        )
    elif fmt > _THEME_FORMAT_VERSION:
        return None, (
            f"this pack requires a newer version of Kiro Crew "
            f"(pack formatVersion {fmt}, supported {_THEME_FORMAT_VERSION})"
        )
    elif fmt < 1:
        problems.append('theme.json "formatVersion" must be a positive integer (>= 1)')
    level = manifest.get("level", 0)
    if (
        not isinstance(level, int)
        or isinstance(level, bool)
        or not (0 <= level <= _THEME_MAX_LEVEL)
    ):
        problems.append(f"theme.json 'level' must be 0, 1, or 2 (got {level!r})")
        # Walk as the top level, so only the bad value is reported, not every tier gate.
        level = _THEME_MAX_LEVEL
    name = manifest.get("name", "")
    if not isinstance(name, str) or not name.strip():
        problems.append("theme.json 'name' is required")
    emoji = manifest.get("emoji", _THEME_DEFAULT_EMOJI)
    if not isinstance(emoji, str):
        problems.append("theme.json 'emoji' must be a string")
    # Refused at install only, like a bad font role below: the read path keeps an
    # unknown value loading and treats it as "fixed" (`api_theme_detail`).
    tiles = manifest.get("settingsTiles", _THEME_SETTINGS_TILES[0])
    if installing and not (isinstance(tiles, str) and tiles in _THEME_SETTINGS_TILES):
        problems.append(f"theme.json 'settingsTiles' must be 'fixed' or 'palette' (got {tiles!r})")
    loader_err = _validate_loader_icons(manifest, level)
    if loader_err:
        problems.append(loader_err)

    # Font role: reject an unrecognised value at INSTALL time only. The read
    # path (`_theme_asset_descriptor`, which this function also feeds when an
    # already-installed pack is re-read by the theme-detail route) stays
    # lenient and coerces an unknown role to "sans" -- only an absent `role`
    # is the deliberate default case; an explicit ``null`` is rejected.
    # Rejecting it only at install keeps an already-installed pack loading,
    # matching the font-pin check below. "monospace" (the CSS keyword) is the
    # likeliest typo for exactly the role most likely to be mistyped, and the
    # failure is otherwise silent: the mono face quietly renders as Sans while
    # Mono keeps the built-in JetBrains Mono.
    if installing:
        fonts_manifest = manifest.get("fonts")
        if isinstance(fonts_manifest, list):
            for f in fonts_manifest:
                if not isinstance(f, dict):
                    continue
                # Skip only a genuinely ABSENT role (the deliberate
                # default case). An explicit JSON `null` is a present,
                # non-string value and falls through to rejection like any
                # other bad role, instead of silently coercing to "sans".
                if "role" not in f:
                    continue
                role = f["role"]
                # isinstance FIRST, same as the read path: `role in
                # _THEME_FONT_ROLES` against an unhashable value (a list, a
                # dict) raises TypeError before the membership test runs.
                if isinstance(role, str) and role in _THEME_FONT_ROLES:
                    continue
                fam = f.get("family")
                fam_label = fam if isinstance(fam, str) and fam else "<unnamed>"
                problems.append(
                    f"font entry '{fam_label}' has role {role!r}; "
                    "valid roles are 'sans' and 'mono'"
                )
        # Splash fit: refused at install only, like the font role, so a pack
        # installed before the key existed keeps loading; the read path drops
        # an unknown value and the splash keeps its centre box.
        branding_manifest = manifest.get("branding")
        if isinstance(branding_manifest, dict) and "splashFit" in branding_manifest:
            fit = branding_manifest["splashFit"]
            if not isinstance(fit, str) or fit not in _THEME_SPLASH_FITS:
                problems.append(
                    f"theme.json 'branding.splashFit' is {fit!r}; "
                    "valid values are 'contain' and 'cover'"
                )

    max_entries = _THEME_ENTRIES_BY_LEVEL.get(level, 160)
    max_total = _THEME_TOTAL_BYTES_BY_LEVEL.get(level, 5 * 1024 * 1024)

    # Walk the tree: reject symlinks / escaping paths, skip meta, classify every
    # entry, gate by declared level, enforce per-file + total caps + count caps,
    # and run content checks on the security-sensitive categories.
    total = 0
    entries = 0
    fonts = 0
    overlays = 0
    content_err: str | None = None
    # Refused folders: their contents are not reported again, one by one.
    refused: list[str] = []
    for entry in _walk_theme_entries(path):
        rel = entry.relative_to(path).as_posix().lower()
        top = rel.split("/", 1)[0]
        if top in _THEME_META_IGNORE or rel in _THEME_META_IGNORE:
            continue
        entries += 1
        if entries > max_entries:
            return None, f"too many files in theme (max {max_entries})"
        # Counted above, so a refused folder cannot outrun the entry cap.
        if any(rel.startswith(f"{d}/") for d in refused):
            continue
        if is_link_or_junction(entry):
            return None, f"symlinks are not allowed: {entry.name}"
        try:
            entry.resolve().relative_to(root)
        except (OSError, ValueError):
            return None, "path escapes theme directory"
        if entry.is_dir():
            if rel not in _THEME_ALLOWED_DIRS:
                refused.append(rel)
                problems.append(_refused_entry(rel, True))
            elif _THEME_ALLOWED_DIRS[rel] > level:
                refused.append(rel)
                problems.append(
                    f"'{rel}/' requires level {_THEME_ALLOWED_DIRS[rel]}; "
                    f"theme declares level {level}"
                )
            continue
        category, min_level = _classify_theme_file(rel)
        if category is None:
            problems.append(_refused_entry(rel, False))
            continue
        if min_level > level:
            problems.append(f"'{rel}' is a Level {min_level} asset; theme declares level {level}")
            continue
        cap = _THEME_FILE_CAPS.get(category, _THEME_MAX_FILE_BYTES)
        try:
            sz = entry.stat().st_size
        except OSError:
            content_err = content_err or f"cannot stat '{rel}'"
            continue
        if sz > cap:
            content_err = content_err or f"'{rel}' too large (max {cap} bytes)"
            continue
        total += sz
        if category == "font":
            fonts += 1
            if fonts > _THEME_MAX_FONTS:
                content_err = content_err or f"too many fonts (max {_THEME_MAX_FONTS})"
        elif category == "overlay":
            overlays += 1
            if overlays > _THEME_MAX_OVERLAYS:
                content_err = content_err or f"too many overlays (max {_THEME_MAX_OVERLAYS})"
        # Only the first content error is kept; the walk goes on for layout problems.
        if content_err is None:
            content_err = _check_pack_file_content(entry, rel, category, installing)
    if total > max_total:
        content_err = content_err or f"theme too large (max {max_total} bytes total)"
    # Variables (required at every level), looked up before the declaration
    # checks so a missing file is reported beside the walk's problems.
    var_path: Path | None = None
    for var_rel in _THEME_VARIABLES_REL:
        cand = path / var_rel
        if cand.is_file():
            var_path = cand
            break
    if var_path is None:
        problems.append("missing variables.json (top-level or under styles/)")
    if content_err:
        problems.append(content_err)

    # OPTIONAL manifest declarations (§3.1/§3.3). Each returns None when its key
    # is absent, so a pack that declares nothing (e.g. the bikini sample) keeps
    # validating purely from its on-disk layout. Skipped when the walk refused a
    # folder they read or failed a content check: they would read unchecked files.
    if not content_err and not {d.split("/")[0] for d in refused} & _DECL_DIRS:
        problems.extend(
            e
            for e in (
                _validate_overlay_decls(manifest, path),
                _validate_topbar_decls(manifest, path),
                _validate_loader_images(path),
                _validate_audio_manifest(path)[1],
            )
            if e
        )

    # Variables — reuse the colour-data validator. A bad name or emoji is
    # already listed, so a stand-in keeps it from hiding the colour errors.
    # Not read after a content error: the file may be past its size cap.
    theme_data: dict[str, Any] = {}
    if var_path is not None and not content_err:
        variables, err = _read_json_file(var_path, _THEME_FILE_CAPS["variables"])
        if err:
            problems.append(err)
        elif not isinstance(variables, dict):
            problems.append("variables.json must be a JSON object")
        else:
            theme_data = {
                "name": (name.strip() if isinstance(name, str) else "")[:_THEME_NAME_MAX_LEN]
                or "pack",
                "emoji": emoji if isinstance(emoji, str) else "",
                "dark": variables.get("dark", {}),
                "light": variables.get("light", {}),
            }
            data_err = _validate_theme_data(theme_data)
            if data_err:
                problems.append(data_err)
    if problems or not theme_data:
        return None, None

    identity = _theme_identity_source(manifest)
    slug = _slugify_theme_name(identity)
    return {
        "slug": slug,
        # The string ``slug`` derives from, carried so the install path can ask
        # whether an already-installed pack is THIS pack without re-parsing the
        # manifest. Consumers read named fields, so this key reaches no response.
        "identity": identity,
        "name": theme_data["name"],
        "emoji": emoji.strip()[:_THEME_EMOJI_MAX_LEN] or _THEME_DEFAULT_EMOJI,
        "level": level,
        "source": "installed",
        "dark": _strip_to_allowed_vars(variables.get("dark", {})),
        "light": _strip_to_allowed_vars(variables.get("light", {})),
    }, None


def _theme_asset_descriptor(
    theme_dir: Path, manifest: dict[str, Any], level: int
) -> dict[str, Any]:
    """Build the frontend asset descriptor for an installed L1/L2 theme.

    Read-only: references only files that actually exist on disk and classify
    at/below ``level``. Font families and the bot name are sanitised to
    CSS/text-safe tokens; a manifest that names a missing/oversized asset simply
    yields no entry (the loader degrades gracefully). L0 themes return ``{}``.
    """
    desc: dict[str, Any] = {}
    if level < 1:
        return desc

    # Branding — bot name (plain text) + logo/favicon/wordmark/welcome/splash by file
    # presence, + the splash fit when the pack ships a splash.
    branding = manifest.get("branding")
    branding = branding if isinstance(branding, dict) else {}
    bres: dict[str, str] = {}
    bot = branding.get("botName")
    if isinstance(bot, str):
        bot = bot.strip()[:_THEME_BOTNAME_MAX]
        if bot and bot.isprintable():
            bres["botName"] = bot
    for role, exts in (
        ("logo", ("svg", "png")),
        ("favicon", ("ico", "png", "svg")),
        ("wordmark", ("svg", "png")),
        ("welcome", ("svg", "png", "webp", "gif")),
        ("splash", ("svg", "png")),
    ):
        for ext in exts:
            rel = f"branding/{role}.{ext}"
            cat, min_level = _classify_theme_file(rel)
            if cat is not None and min_level <= level and (theme_dir / rel).is_file():
                bres[role] = rel
                break
    fit = branding.get("splashFit")
    if "splash" in bres and isinstance(fit, str) and fit in _THEME_SPLASH_FITS:
        bres["splashFit"] = fit
    if bres:
        desc["branding"] = bres

    # Fonts — validated @font-face specs (family token + existing woff2 file).
    fonts = manifest.get("fonts")
    out_fonts: list[dict[str, Any]] = []
    if isinstance(fonts, list):
        for f in fonts[:_THEME_MAX_FONTS]:
            if not isinstance(f, dict):
                continue
            fam, file = f.get("family"), f.get("file")
            if not isinstance(fam, str) or not isinstance(file, str):
                continue
            fam = fam.strip()
            if not re.fullmatch(r"[A-Za-z0-9 _-]{1,40}", fam):
                continue
            file_l = file.lower()
            if re.sub(r"[^a-z0-9._-]", "", file_l) != file_l or not file_l.endswith(
                (".woff2", ".ttf")
            ):
                continue
            rel = f"styles/fonts/{file_l}"
            if not (theme_dir / rel).is_file():
                continue
            weight = f.get("weight", 400)
            if not isinstance(weight, int) or isinstance(weight, bool) or not (100 <= weight <= 900):
                weight = 400
            style = f.get("style") if f.get("style") in ("normal", "italic") else "normal"
            font_role = f.get("role")
            # Guard the type before the membership test: `role` is untrusted
            # manifest JSON, and an unhashable value (a list, a dict) raises
            # TypeError against a frozenset, which would fail the theme-detail
            # route for EVERY installed pack, not just the malformed one.
            if not isinstance(font_role, str) or font_role not in _THEME_FONT_ROLES:
                font_role = _THEME_FONT_DEFAULT_ROLE
            fmt = "truetype" if file_l.endswith(".ttf") else "woff2"
            out_fonts.append(
                {
                    "family": fam,
                    "src": rel,
                    "weight": weight,
                    "style": style,
                    "format": fmt,
                    "role": font_role,
                }
            )
    if out_fonts:
        desc["fonts"] = out_fonts

    if (theme_dir / "styles" / "overrides.css").is_file():
        desc["hasOverrides"] = True

    loader_icons = manifest.get("loaderIcons")
    if isinstance(loader_icons, list):
        resolved_loader_icons = [
            icon for icon in loader_icons
            if isinstance(icon, str) and icon in _THEME_LOADER_ICONS
        ]
        if len(resolved_loader_icons) >= _THEME_LOADER_ICONS_MIN:
            desc["loaderIcons"] = resolved_loader_icons[:_THEME_LOADER_ICONS_MAX]

    # The code views' Shiki scheme per mode. The dashboard keeps its own pair for
    # a mode left out or a name its build does not bundle, so only shape is checked.
    code_theme = manifest.get("codeTheme")
    if isinstance(code_theme, dict):
        modes = {m: code_theme[m] for m in ("dark", "light") if isinstance(code_theme.get(m), str)}
        if modes:
            desc["codeTheme"] = modes

    # Pack-supplied loader artwork (Level 1): the pack's own images, as relative
    # asset paths the frontend resolves against the theme's asset route. One
    # image renders on its own; 2..8 are cycled by the carousel.
    loader_images = _loader_image_names(theme_dir)
    if loader_images and len(loader_images) <= _THEME_LOADER_IMAGE_MAX:
        desc["loaderImages"] = [f"loader/{name}" for name in loader_images]

    if level >= 2:
        overlays_dir = theme_dir / "overlays"
        declared = manifest.get("overlays")
        overlays_out: list[dict[str, Any]] = []
        if isinstance(declared, list) and declared:
            # Manifest-declared placement/behaviour (§3.1). ``id`` == file stem,
            # so ``/overlay/{id}`` still serves it; defaults fill any omitted
            # field. Entries were validated at install; re-check defensively.
            for entry in declared[:_THEME_MAX_OVERLAYS]:
                if not isinstance(entry, dict):
                    continue
                oid = entry.get("id")
                if not isinstance(oid, str) or not _THEME_OVERLAY_ID_RE.fullmatch(oid):
                    continue
                if not (overlays_dir / f"{oid}.html").is_file():
                    continue
                pos = entry.get("position")
                z = entry.get("zIndex")
                anim = entry.get("animation")
                trig = entry.get("trigger")
                overlays_out.append(
                    {
                        "id": oid,
                        "position": (
                            pos if pos in _THEME_OVERLAY_POSITIONS
                            else _THEME_OVERLAY_DEFAULT_POSITION
                        ),
                        "zIndex": (
                            z if isinstance(z, int) and not isinstance(z, bool)
                            and 0 <= z <= _THEME_OVERLAY_MAX_ZINDEX
                            else _THEME_OVERLAY_DEFAULT_ZINDEX
                        ),
                        "pointerEvents": bool(entry.get("pointerEvents", False)),
                        "layer": (
                            "behind" if entry.get("layer") == "behind"
                            and not entry.get("pointerEvents", False)
                            else _THEME_OVERLAY_DEFAULT_LAYER
                        ),
                        "animation": (
                            anim if anim in _THEME_OVERLAY_ANIMATIONS
                            else _THEME_OVERLAY_DEFAULT_ANIMATION
                        ),
                        "trigger": (
                            trig if isinstance(trig, str)
                            and _THEME_OVERLAY_TRIGGER_RE.fullmatch(trig)
                            else _THEME_OVERLAY_DEFAULT_TRIGGER
                        ),
                    }
                )
        elif overlays_dir.is_dir():
            # No declaration -> today's glob behaviour, emitted with a uniform
            # shape (default fullscreen placement) so the loader sees one type.
            stems = sorted(
                p.stem
                for p in overlays_dir.glob("*.html")
                if p.is_file() and _safe_theme_slug(p.stem.lower()) == p.stem.lower()
            )
            for stem in stems[:_THEME_MAX_OVERLAYS]:
                overlays_out.append(
                    {
                        "id": stem,
                        "position": _THEME_OVERLAY_DEFAULT_POSITION,
                        "zIndex": _THEME_OVERLAY_DEFAULT_ZINDEX,
                        "pointerEvents": False,
                        "layer": _THEME_OVERLAY_DEFAULT_LAYER,
                        "animation": _THEME_OVERLAY_DEFAULT_ANIMATION,
                        "trigger": _THEME_OVERLAY_DEFAULT_TRIGGER,
                    }
                )
        if overlays_out:
            desc["overlays"] = overlays_out

        # Topbar — dark/light presence from files; height/hideOnMobile from the
        # optional manifest declaration (defaults otherwise).
        tb_manifest = manifest.get("topbar")
        tb_manifest = tb_manifest if isinstance(tb_manifest, dict) else {}
        dark_present = (theme_dir / "topbar" / "dark.html").is_file()
        light_present = (theme_dir / "topbar" / "light.html").is_file()
        if tb_manifest or dark_present or light_present:
            height = tb_manifest.get("height")
            if not _topbar_height_ok(height):
                height = _THEME_TOPBAR_DEFAULT_HEIGHT
            desc["topbar"] = {
                "dark": dark_present,
                "light": light_present,
                "height": height,
                "hideOnMobile": bool(tb_manifest.get("hideOnMobile", False)),
            }

        # Audio — keep the ``hasAudio`` flag (manifest file presence) and add the
        # parsed trigger/ambient map when the manifest is well-formed.
        if (theme_dir / "audio" / "manifest.json").is_file():
            desc["hasAudio"] = True
        audio_desc, _au_err = _validate_audio_manifest(theme_dir)
        if audio_desc is not None:
            desc["audio"] = audio_desc
        persona_path = theme_dir / "persona.md"
        if persona_path.is_file():
            desc["hasPersona"] = True
            # Surface persona hash + text so the frontend can key user consent
            # to this exact content. Persona is <=2000 chars,
            # so including the full text is cheap; only expose it when it still
            # passes the install-time persona validation.
            # Read persona.md through the hooks chokepoint, NOT read_text: the
            # installed-theme dir is influenced, and a plain reopen after the
            # validation walk leaves a symlink-swap window (persona.md -> a short
            # sensitive file like ~/.aws/credentials, exposed via personaInfo.text).
            # safe_read_file_bytes_nolink opens O_NOFOLLOW, pins the fstat/inode,
            # requires the opened fd's real path to stay inside theme_dir, and
            # rejects sensitive paths — returning None on any of those, in which
            # case personaInfo is simply not surfaced (consent can't be keyed, so
            # no persona is injected: fail-safe).
            _pbytes = safe_read_file_bytes_nolink(
                str(persona_path), within_root=str(theme_dir)
            )
            # A UTF-16/UTF-32 file never reaches here from an install (refused
            # by _read_pack_text); one placed on disk by hand is not surfaced.
            # Line endings fold as the injector's safe_read_file folds them, so
            # the consent hash covers the text that is injected.
            _ptext = (
                _pbytes.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
                if _pbytes is not None and wide_bom_reason(_pbytes) is None
                else None
            )
            if _ptext is not None and _validate_persona(_ptext) is None:
                desc["personaInfo"] = {
                    "sha256": hashlib.sha256(_ptext.encode("utf-8")).hexdigest(),
                    "chars": len(_ptext),
                    "text": _ptext,
                }
    return desc


_THEME_ASSET_CT = {
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".ico": "image/x-icon",
    ".mp3": "audio/mpeg",
    ".ogg": "audio/ogg",
    ".wav": "audio/wav",
    ".json": "application/json",
    ".css": "text/css",
}
# ``sandbox`` (no allow-same-origin) makes a DIRECT top-level navigation to an
# overlay/topbar URL run in an opaque origin — pack script can never execute in
# the dashboard origin (same stored-XSS class as the static-asset CSP below).
# The intended embedding (<iframe sandbox="allow-scripts">) is unaffected: the
# frame is already opaque-origin, and ``allow-scripts`` here keeps its inline
# script working under the response CSP too.
_THEME_OVERLAY_CSP = (
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
    "img-src data:; media-src 'self'; connect-src 'none'; form-action 'none'; "
    "sandbox allow-scripts"
)
# Static theme assets (fonts/images/audio/css/json) are inert data, but an
# installed SVG opened as a TOP-LEVEL document would otherwise inherit the app's
# permissive base CSP and could run inline <script>/onload= in the dashboard
# origin (stored XSS via a direct asset link). Serve every static asset under a
# maximally-restrictive CSP: no script, no network, fully sandboxed. This only
# governs direct-document loads — embedding as <img>/<link>/@font-face/<audio>
# is unaffected.
_THEME_ASSET_CSP = "default-src 'none'; sandbox"


def _resolve_theme_asset(slug: str, subpath: str) -> tuple[Path | None, str | None]:
    """Resolve an installed-theme file by (slug, subpath), containment-checked.

    Returns ``(path, None)`` for an existing regular file inside the theme dir,
    or ``(None, error)``. Rejects unsafe slugs, absolute/`..` paths, symlinks,
    and anything resolving outside the theme directory. A subpath that names a
    root, a drive or a UNC share on either platform is refused before any
    filesystem call, by the rule the dist resolver's ``_is_anchored`` applies:
    on Windows, resolving a UNC subpath would already reach for that share.
    """
    safe = _safe_theme_slug(slug)
    if not safe:
        return None, "invalid theme slug"
    if subpath.startswith(("/", "\\")) or PureWindowsPath(subpath).anchor:
        return None, "invalid path"
    if not subpath or subpath.startswith("/") or ".." in subpath.split("/"):
        return None, "invalid path"
    base = _theme_pack_dir(safe).resolve()
    if not base.is_dir():
        return None, "not found"
    target = (base / subpath).resolve()
    try:
        target.relative_to(base)
    except ValueError:
        return None, "invalid path"
    if not target.is_file() or target.is_symlink():
        return None, "not found"
    return target, None
