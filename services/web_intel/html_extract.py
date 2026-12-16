"""Plain-text, headings and links from an HTML page (standard library only)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit, urlunsplit

_SKIP = {"script", "style", "noscript", "svg", "template", "iframe", "head"}
_BLOCK = {
    "p", "div", "br", "li", "ul", "ol", "tr", "td", "th", "table", "section", "article", "header",
    "footer", "nav", "aside", "h1", "h2", "h3", "h4", "h5", "h6", "address", "dd", "dt", "main", "form",
}
_HEADINGS = {"h1", "h2", "h3"}
# Accessibility toolbars and cookie banners add their own headings ("Color
# Modules", "Select your accessibility profile", "Cookie settings") to every
# page; they say nothing about the company. Their containers are recognised
# by id or class. html/body/main/article never count: themes put plugin
# classes there (onetap-body-class on <body>, December 2026).
_WIDGET = re.compile(r"(?:^|[\s_-])(?:accessib|a11y|onetap|userway|acsb|cookie|consent|gdpr|cmplz|cky)", re.IGNORECASE)
_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
_NEVER_WIDGET = {"html", "body", "main", "article"} | _VOID
_SPACES = re.compile(r"[ \t\r\f\v ]+")
_LINES = re.compile(r"\n\s*\n+")


@dataclass
class Page:
    url: str
    title: str = ""
    description: str = ""
    text: str = ""
    main_text: str = ""  # text inside <article> (or <main>) when the page has one
    headings: list[str] = field(default_factory=list)
    links: list[tuple[str, str]] = field(default_factory=list)  # (absolute URL, anchor text)


class _Parser(HTMLParser):
    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.skip_depth = 0
        self.in_title = False
        self.title: list[str] = []
        self.description = ""
        self.parts: list[str] = []
        self.heading_tag: str | None = None
        self.heading: list[str] = []
        self.heading_ignored = False
        self.headings: list[str] = []
        self.widget_tag: str | None = None  # outermost open widget element, counted by tag name
        self.widget_depth = 0
        self.link_href: str | None = None
        self.link_text: list[str] = []
        self.links: list[tuple[str, str]] = []
        self.main_depth = {"article": 0, "main": 0}
        self.main_parts = {"article": [], "main": []}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {key.lower(): value or "" for key, value in attrs}
        if tag == "base" and values.get("href"):
            self.base_url = urljoin(self.base_url, values["href"])
        if tag == "meta" and values.get("name", "").lower() == "description":
            self.description = values.get("content", "").strip()
        if tag in _SKIP and tag != "head":
            self.skip_depth += 1
            return
        if tag == "title":
            self.in_title = True
        marked = bool(_WIDGET.search(f" {values.get('id', '')} {values.get('class', '')}"))
        if self.widget_tag is not None:
            if tag == self.widget_tag:
                self.widget_depth += 1
        elif marked and tag not in _NEVER_WIDGET:
            self.widget_tag, self.widget_depth = tag, 1
        if self.heading_tag and marked:
            self.heading_ignored = True
        if tag in self.main_depth:
            self.main_depth[tag] += 1
        if tag in _BLOCK:
            self._emit("\n")
        if tag in _HEADINGS:
            self.heading_tag, self.heading = tag, []
            self.heading_ignored = self.widget_tag is not None
        if tag == "a" and values.get("href"):
            self.link_href, self.link_text = values["href"], []
        if tag == "img" and self.link_href is not None and values.get("alt"):
            self.link_text.append(values["alt"])

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP and tag != "head":
            self.skip_depth = max(0, self.skip_depth - 1)
            return
        if tag == "title":
            self.in_title = False
        if tag in _BLOCK:
            self._emit("\n")
        if tag in self.main_depth:
            self.main_depth[tag] = max(0, self.main_depth[tag] - 1)
        if tag == self.heading_tag:
            text = _SPACES.sub(" ", "".join(self.heading)).strip()
            if text and not self.heading_ignored:
                self.headings.append(text)
            self.heading_tag = None
        if tag == self.widget_tag:
            self.widget_depth -= 1
            if self.widget_depth <= 0:
                self.widget_tag = None
        if tag == "a" and self.link_href is not None:
            href = absolute_link(self.base_url, self.link_href)
            if href:
                self.links.append((href, _SPACES.sub(" ", "".join(self.link_text)).strip()))
            self.link_href = None

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.title.append(data)
            return
        if self.skip_depth:
            return
        self._emit(data)
        if self.heading_tag:
            self.heading.append(data)
        if self.link_href is not None:
            self.link_text.append(data)


    def _emit(self, data: str) -> None:
        self.parts.append(data)
        for tag, depth in self.main_depth.items():
            if depth:
                self.main_parts[tag].append(data)


def _clean(parts: list[str]) -> str:
    text = _SPACES.sub(" ", "".join(parts))
    text = "\n".join(line.strip() for line in text.split("\n"))
    return _LINES.sub("\n", text).strip()


def absolute_link(base_url: str, href: str) -> str | None:
    href = href.strip()
    if not href or href.startswith(("#", "mailto:", "tel:", "javascript:", "data:")):
        return None
    url = urljoin(base_url, href)
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        return None
    return urlunsplit((parts.scheme, parts.netloc, parts.path or "/", parts.query, ""))


def parse_html(html: str, url: str) -> Page:
    parser = _Parser(url)
    try:
        parser.feed(html)
        parser.close()
    except Exception:  # malformed markup: keep what was parsed
        pass
    return Page(
        url=url,
        title=_SPACES.sub(" ", "".join(parser.title)).strip(),
        description=parser.description,
        text=_clean(parser.parts),
        main_text=_clean(parser.main_parts["article"]) or _clean(parser.main_parts["main"]),
        headings=parser.headings,
        links=list(dict.fromkeys(parser.links)),
    )
