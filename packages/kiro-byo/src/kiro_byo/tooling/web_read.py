"""Bounded, dependency-free static web document extraction (no network access).

Metadata and links are publisher claims, not validated facts. Network requests
remain exclusively in SafeWebClient and are approved by Crew.
"""
from __future__ import annotations

import codecs
import ipaddress
import re
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit


class _EncodingHint(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.charset = ''

    def handle_starttag(self, tag, attrs):
        if tag != 'meta' or self.charset:
            return
        a = dict(attrs)
        self.charset = a.get('charset') or ''
        if not self.charset and (a.get('http-equiv') or '').lower() == 'content-type':
            self.charset = _charset(a.get('content') or '')


def _charset(content_type: str) -> str:
    match = re.search(r'(?:^|;)\s*charset\s*=\s*["\']?([^;\s"\']+)', content_type, re.I)
    return match.group(1) if match else ''


def decode_document(raw: bytes, content_type: str) -> tuple[str, str]:
    # BOM is authoritative; transport charset outranks in-page declarations.
    if raw.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        hint = 'utf-32'
    elif raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        hint = 'utf-16'
    elif raw.startswith(codecs.BOM_UTF8):
        hint = 'utf-8-sig'
    else:
        hint = _charset(content_type)
        if not hint and 'html' in content_type.split(';', 1)[0].lower():
            parser = _EncodingHint()
            parser.feed(raw[:8192].decode('latin-1'))
            hint = parser.charset
    for encoding in (hint or 'utf-8', 'utf-8'):
        try:
            return raw.decode(encoding, errors='replace'), codecs.lookup(encoding).name
        except (LookupError, UnicodeError, TypeError, ValueError):
            continue
    return raw.decode('utf-8', errors='replace'), 'utf-8'


def _plain(parts: list[str]) -> str:
    lines = (' '.join(line.split()) for line in ''.join(parts).splitlines())
    return '\n'.join(line for line in lines if line)


def validate_url_text(value: str) -> None:
    """Reject text that urllib silently changes before parsing a URL."""
    # Ordinary internal spaces and Unicode remain eligible for percent
    # encoding at the actual network boundary.
    if (not value or value != value.strip()
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in value)):
        raise ValueError("invalid whitespace or control character in URL")


def resolve_url_reference(base: str, reference: str) -> str:
    """Resolve a redirect/link without replaying an explicitly cleared query."""
    validate_url_text(reference)
    target = urljoin(base, reference)
    # urllib's urljoin inherits the base query for a query-only "?".
    # Clear it only when the first query delimiter has no value, not when a
    # real value happens to end in a question mark.
    _, marker, query = reference.split('#', 1)[0].partition('?')
    if marker and not query:
        target = urlsplit(target)._replace(query='').geturl()
    return target


def _url(base: str, value: str) -> str:
    if not value or value.startswith('#') or len(value) > 2048:
        return ''
    try:
        url = resolve_url_reference(base, value)
        p = urlsplit(url)
        if p.scheme not in ('http', 'https') or not p.hostname or p.username is not None or p.password is not None:
            return ''
        if p.port is not None and not 1 <= p.port <= 65535:
            return ''
        host = p.hostname.lower().rstrip('.')
        if host == 'localhost' or host.endswith(('.localhost', '.local', '.internal')):
            return ''
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            if '.' not in host:
                return ''
        else:
            if not ip.is_global or ip.is_multicast or ip.is_reserved:
                return ''
        return url if len(url) <= 2048 else ''
    except ValueError:
        return ''


class PageReader(HTMLParser):
    """Prefer semantic main/article regions; body fallback is explicit.

    Keeps a second full-visible view for cases where heuristics omit useful
    content. No CSS evaluation, JavaScript, network, or canonical redirect.
    """
    VOID = frozenset('area base br col embed hr img input link meta param source track wbr'.split())
    SKIP = frozenset('script style noscript svg template iframe object canvas head title'.split())
    CHROME = frozenset('nav aside footer form'.split())
    BLOCK = frozenset('address article aside blockquote br dd div dl dt fieldset figcaption figure footer form h1 h2 h3 h4 h5 h6 header hr li main nav ol p pre section table tbody td th thead tr ul'.split())
    META = {'article:published_time': 'published', 'datepublished': 'published',
            'article:modified_time': 'modified', 'datemodified': 'modified',
            'og:site_name': 'site_name', 'author': 'author', 'description': 'description',
            'og:description': 'description'}

    def __init__(self, base: str):
        super().__init__(convert_charrefs=True)
        self.base = base
        self.stack: list[tuple[str, bool, bool, bool, bool]] = []
        self.parts: dict[str, list[str]] = {k: [] for k in ('full', 'body', 'main', 'article')}
        self.links: dict[str, list[dict[str, str]]] = {k: [] for k in self.parts}
        self.seen: dict[str, set[str]] = {k: set() for k in self.parts}
        self.title_parts: list[str] = []
        self.metadata: dict[str, str] = {}
        self.language = ''
        self.anchor: tuple[str, list[str], tuple[str, ...]] | None = None

    def _regions(self) -> tuple[str, ...]:
        _, hidden, chrome, main, article = self.stack[-1] if self.stack else ('', False, False, False, False)
        if hidden:
            return ()
        if chrome:
            return ('full',)
        return ('full', 'body') + (('main',) if main else ()) + (('article',) if article else ())

    def _append(self, text: str) -> None:
        for region in self._regions():
            self.parts[region].append(text)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == 'html':
            self.language = (a.get('lang') or a.get('xml:lang') or '')[:64]
        if tag == 'meta':
            key = (a.get('property') or a.get('itemprop') or a.get('name') or '').lower()
            if key in self.META and a.get('content'):
                self.metadata.setdefault(self.META[key], ' '.join(a['content'].split())[:500])
        if tag == 'link' and 'canonical' in (a.get('rel') or '').lower().split():
            candidate = _url(self.base, a.get('href') or '')
            if candidate:
                self.metadata.setdefault('canonical_url', candidate)
        if tag in self.BLOCK:
            self._append('\n')
        if tag in self.VOID:
            return
        if len(self.stack) >= 256:
            raise ValueError('web document nesting exceeds reader limit')
        _, hidden, chrome, main, article = self.stack[-1] if self.stack else ('', False, False, False, False)
        role = (a.get('role') or '').lower()
        main = main or tag == 'main' or role == 'main'
        article = article or tag == 'article' or role == 'article'
        # Inline hidden CSS only; external stylesheets are never loaded.
        hidden = hidden or tag in self.SKIP or 'hidden' in a or (a.get('aria-hidden') or '').lower() == 'true' or bool(re.search(r'(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)\s*(?:!important\s*)?(?:;|$)', a.get('style') or '', re.I))
        chrome = chrome or tag in self.CHROME or role in ('navigation', 'complementary', 'contentinfo', 'banner') or (tag == 'header' and not (main or article))
        self.stack.append((tag, hidden, chrome, main, article))
        if tag == 'a':
            self._finish_anchor()
            url = _url(self.base, a.get('href') or '')
            regions = self._regions()
            if url and regions:
                self.anchor = (url, [], regions)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in self.VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if tag == 'a':
            self._finish_anchor()
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                if self.anchor and any(frame[0] == 'a' for frame in self.stack[i:]):
                    self._finish_anchor()
                del self.stack[i:]
                break
        if tag in self.BLOCK:
            self._append('\n')

    def handle_data(self, data):
        if self.stack and self.stack[-1][0] == 'title':
            self.title_parts.append(data)
        regions = self._regions()
        for region in regions:
            self.parts[region].append(data)
        if self.anchor and regions:
            self.anchor[1].append(data)

    def _finish_anchor(self):
        if self.anchor is None:
            return
        url, parts, regions = self.anchor
        self.anchor = None
        text = ' '.join(_plain(parts).split())[:160]
        if not text:
            return
        for region in regions:
            # Cap metadata as well as body length; no link is auto-fetched.
            if len(self.links[region]) < 20 and url not in self.seen[region] and sum(len(x['url']) + len(x['text']) for x in self.links[region]) + len(url) + len(text) <= 8000:
                self.links[region].append({'url': url, 'text': text})
                self.seen[region].add(url)

    def document(self, view: str) -> tuple[str, str, str, list[dict[str, str]]]:
        self._finish_anchor()
        choices = ('full',) if view == 'full' else ('main', 'article', 'body')
        for region in choices:
            text = _plain(self.parts[region])
            if text:
                break
        return region, text, _plain(self.title_parts)[:300], self.links[region]
