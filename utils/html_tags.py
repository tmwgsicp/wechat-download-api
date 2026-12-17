#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 tmwgsicp
# Licensed under the GNU Affero General Public License v3.0
# See LICENSE file in the project root for full license text.
# SPDX-License-Identifier: AGPL-3.0-only
"""Linear-time helpers for reading tags out of untrusted article HTML.

Article pages come from the network, so a hostile page must not be able to
stall a worker with backtracking (ReDoS, CWE-1333). Every HTML regex in
this codebase follows three rules:

1. A character class inside a tag never crosses ``<``: write ``[^<>]*`` instead
   of ``[^>]*``, and ``[^"<]*`` / ``[^"'<]*`` for attribute values. Otherwise
   each ``<tag`` start rescans the rest of the page and the page is quadratic.
2. Two open-ended gaps in one tag (``<meta[^<>]+property=...[^<>]+content=``)
   are still quadratic inside one huge tag. Find the tag with ``iter_tags`` and
   read its attributes instead.
3. "Lazy until a closing tag" (``<script>.*?</script>``) is quadratic when many
   openers have no closer. Use ``strip_elements`` / ``element_inner`` here: the
   closer is searched once and a missing closer stops the search.

Check a new pattern by timing it on ``"<div " * 4000`` and similar repeated
fragments: doubling the input must roughly double the time, not quadruple it.
"""

import re
from typing import Dict, Iterator, Optional, Tuple

# Quote-aware so ``>`` inside a quoted value does not end the tag; no class
# crosses ``<``, so each candidate start scans at most up to the next ``<``.
_TAG_BODY = r'(?:[^<>"\']|"[^"<]*"|\'[^\'<]*\')*'
_ATTR_RE = re.compile(
    r'([^\s"\'<>/=]+)(?:\s*=\s*(?:"([^"<]*)"|\'([^\'<]*)\'|([^\s"\'<>=`]+)))?')

_TAG_CACHE: Dict[str, "re.Pattern[str]"] = {}


def _tag_re(name: str) -> "re.Pattern[str]":
    rx = _TAG_CACHE.get(name)
    if rx is None:
        rx = re.compile(r'<' + re.escape(name) + r'(?![\w:-])(' + _TAG_BODY + r')>', re.IGNORECASE)
        _TAG_CACHE[name] = rx
    return rx


def parse_attrs(tag_body: str) -> Dict[str, str]:
    """Attributes of one start tag, names lower-cased; the first occurrence wins."""
    attrs: Dict[str, str] = {}
    for m in _ATTR_RE.finditer(tag_body):
        name = m.group(1).lower()
        if name not in attrs:
            value = m.group(2)
            if value is None:
                value = m.group(3)
            if value is None:
                value = m.group(4) or ""
            attrs[name] = value
    return attrs


def iter_tags(html: str, name: str, start: int = 0) -> Iterator[Tuple["re.Match[str]", Dict[str, str]]]:
    """Yield ``(match, attrs)`` for every ``<name ...>`` start tag, in order."""
    for m in _tag_re(name).finditer(html, start):
        yield m, parse_attrs(m.group(1))


def has_class(attrs: Dict[str, str], cls: str) -> bool:
    return cls in attrs.get("class", "")


def meta_content(html: str, key: str, attr: str = "property") -> Optional[str]:
    """``content`` of the first ``<meta {attr}="{key}">``, attribute order free."""
    key = key.lower()
    for _, attrs in iter_tags(html, "meta"):
        if attrs.get(attr, "").lower() == key and "content" in attrs:
            return attrs["content"]
    return None


def _close_re(name: str) -> "re.Pattern[str]":
    key = "/" + name
    rx = _TAG_CACHE.get(key)
    if rx is None:
        rx = re.compile(r'</' + re.escape(name) + r'\s*>', re.IGNORECASE)
        _TAG_CACHE[key] = rx
    return rx


def element_inner(html: str, name: str, predicate=None) -> Optional[str]:
    """Raw inner HTML of the first ``<name>`` whose attrs satisfy ``predicate``.

    Like ``<name ...>([\\s\\S]*?)</name>``: no nesting awareness, up to the
    first closer. Returns None when no such element is closed.
    """
    for m, attrs in iter_tags(html, name):
        if predicate is None or predicate(attrs):
            c = _close_re(name).search(html, m.end())
            return html[m.end():c.start()] if c else None
    return None


def element_text(html: str, name: str, predicate=None) -> Optional[str]:
    """Like ``<name ...>([^<]+)</name>``: tag text with no markup inside."""
    text_re = re.compile(r'([^<]+)</' + re.escape(name) + r'>', re.IGNORECASE)
    for m, attrs in iter_tags(html, name):
        if predicate is None or predicate(attrs):
            t = text_re.match(html, m.end())
            if t:
                return t.group(1)
    return None


def strip_elements(html: str, names: Tuple[str, ...], comments: bool = False) -> str:
    """Remove ``<name ...>...</name>`` blocks (and ``<!-- -->`` if asked).

    Same result as ``re.sub(r'<!--.*?-->|<(name)\\b[^<>]*>.*?</\\1\\s*>', '', s,
    flags=re.S | re.I)`` but linear: an opener whose closer is missing is left
    in place and that kind of block is not looked for again.
    """
    alts = []
    if comments:
        alts.append(r'(<!--)')
    alts.append(r'<(' + '|'.join(re.escape(n) for n in names) + r')\b[^<>]*>')
    opener = re.compile('|'.join(alts), re.IGNORECASE)
    missing = set()
    out = []
    pos = 0
    scan = 0
    while True:
        m = opener.search(html, scan)
        if m is None:
            break
        if comments and m.group(1):
            kind, end = "<!--", html.find("-->", m.end())
            end = end + 3 if end != -1 else -1
        else:
            kind = m.group(m.lastindex).lower()
            if kind in missing:
                scan = m.start() + 1
                continue
            c = _close_re(kind).search(html, m.end())
            end = c.end() if c else -1
        if end == -1:
            missing.add(kind)
            if comments and kind == "<!--":
                comments = False
                opener = re.compile(alts[-1], re.IGNORECASE)
            scan = m.start() + 1
            continue
        out.append(html[pos:m.start()])
        pos = scan = end
    out.append(html[pos:])
    return "".join(out)


def first_line_enclosed(html: str, name: str) -> Optional[str]:
    """Like ``re.search(r'<name>(.*?)</name>', html, re.I)`` (no DOTALL), linear."""
    opener = re.compile(r'<' + re.escape(name) + r'>', re.IGNORECASE)
    closer = _close_re(name)
    close_at = newline_at = -1
    for m in opener.finditer(html):
        start = m.end()
        if close_at < start:
            c = closer.search(html, start)
            if c is None:
                return None
            close_at = c.start()
        if newline_at < start:
            newline_at = html.find("\n", start)
            if newline_at == -1:
                newline_at = len(html)
        if newline_at >= close_at:
            return html[start:close_at]
    return None
