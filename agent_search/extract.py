"""HTML page -> metadata + main content as Markdown -> searchable passages.

Standard library only. The main content is the page's <main> element, else its <article>
elements, else <body>; navigation, headers, footers, forms, scripts and hidden elements
are left out.
"""

import hashlib
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser

VOID = {
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param",
    "source", "track", "wbr",
}
SKIP = {
    "script", "style", "noscript", "template", "svg", "nav", "header", "footer", "aside",
    "form", "iframe", "button", "select", "textarea", "canvas", "dialog", "object", "head",
}
BLOCK = {
    "p", "div", "section", "article", "main", "ul", "ol", "dl", "dt", "dd", "table", "thead",
    "tbody", "tr", "blockquote", "figure", "figcaption", "details", "summary", "address",
    "body", "li", "pre", "hr",
}
PARAGRAPH = {"p", "blockquote", "table", "section", "article", "figure", "details", "ul", "ol", "dl"}
MIN_WORDS = 4
# Inline elements that sites often style as blocks or badges: a space at their edges keeps
# "Tidy My Mac<span>Cleanup</span>" from becoming "Tidy My MacCleanup".
SPACED = {"span", "small", "label", "time", "badge"}
HEADINGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}


@dataclass
class Document:
    title: str = ""
    description: str = ""
    lang: str = ""
    canonical: str = ""
    noindex: bool = False
    markdown: str = ""


@dataclass
class Passage:
    heading: str
    text: str
    hash: str = field(init=False)

    def __post_init__(self):
        self.hash = hashlib.md5(re.sub(r"\s+", " ", self.text).strip().lower().encode()).hexdigest()


def _hidden(attrs):
    if "hidden" in attrs:
        return True
    if (attrs.get("aria-hidden") or "").lower() == "true":
        return True
    style = (attrs.get("style") or "").replace(" ", "").lower()
    return "display:none" in style or "visibility:hidden" in style


class _Parser(HTMLParser):
    def __init__(self, root):
        super().__init__(convert_charrefs=True)
        self.root = root  # "main", "article" or "body"
        self.doc = Document()
        self.stack = []  # [tag, skips, is_root]
        self.skip = 0
        self.in_root = 0
        self.in_title = False
        self.title_parts = []
        self.out = []  # finished lines
        self.line = []  # current inline text
        self.prefix = ""  # "## ", "- " ... for the current line
        self.pre = 0
        self.og_title = ""

    # -- helpers
    def _flush(self):
        text = "".join(self.line)
        if not self.pre:
            text = re.sub(r"[ \t\r\n\f\v ]+", " ", text).strip()
        if text.strip():
            self.out.append(self.prefix + text)
        self.line = []
        self.prefix = ""

    def _blank(self):
        self._flush()
        if self.out and self.out[-1] != "":
            self.out.append("")

    @property
    def capturing(self):
        return self.in_root > 0 and self.skip == 0

    # -- parser callbacks
    def handle_starttag(self, tag, attrs_list):
        attrs = {k: (v or "") for k, v in attrs_list}
        if tag == "html" and attrs.get("lang"):
            self.doc.lang = attrs["lang"].strip()
        elif tag == "title" and not self.in_root:
            self.in_title = True
        elif tag == "meta":
            name = (attrs.get("name") or attrs.get("property") or "").lower()
            content = attrs.get("content", "").strip()
            if name == "description" and not self.doc.description:
                self.doc.description = content
            elif name == "og:title":
                self.og_title = content
            elif name == "robots" and "noindex" in content.lower():
                self.doc.noindex = True
        elif tag == "link" and "canonical" in (attrs.get("rel") or "").lower().split():
            self.doc.canonical = attrs.get("href", "").strip()

        if tag in VOID:
            if self.capturing:
                if tag == "br":
                    if self.pre:
                        self.line.append("\n")
                    else:
                        self._flush()
                elif tag == "hr":
                    self._blank()
                elif tag == "img" and attrs.get("alt", "").strip() and self.line:
                    self.line.append(" ")
            return

        skips = tag in SKIP or _hidden(attrs)
        is_root = tag == self.root
        self.stack.append([tag, skips, is_root])
        if skips:
            self.skip += 1
        if is_root:
            self.in_root += 1
        if not self.capturing:
            return
        if tag in HEADINGS:
            self._blank()
            self.prefix = "#" * HEADINGS[tag] + " "
        elif tag == "li":
            self._flush()
            self.prefix = "- "
        elif tag == "pre":
            self._blank()
            self.out.append("```")
            self.pre += 1
        elif tag in ("td", "th"):
            if self.line:
                self.line.append(" | ")
        elif tag == "code" and not self.pre:
            self.line.append("`")
        elif tag in SPACED and not self.pre:
            self.line.append(" ")
        elif tag in BLOCK:
            if tag in PARAGRAPH:
                self._blank()
            else:
                self._flush()

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
        if tag in VOID:
            return
        if not any(entry[0] == tag for entry in self.stack):
            return  # stray end tag
        while self.stack:
            name, skips, is_root = self.stack.pop()
            capturing = self.capturing
            if capturing:
                self._close(name)
            if skips:
                self.skip -= 1
            if is_root:
                self._flush()
                self.in_root -= 1
            if name == tag:
                break

    def _close(self, tag):
        if tag in HEADINGS:
            self._flush()
            self.out.append("")
        elif tag == "pre":
            self._flush()
            self.out.append("```")
            self.out.append("")
            self.pre = max(0, self.pre - 1)
        elif tag == "code" and not self.pre:
            self.line.append("`")
        elif tag in SPACED and not self.pre:
            self.line.append(" ")
        elif tag in PARAGRAPH:
            self._blank()
        elif tag in BLOCK:
            self._flush()

    def handle_data(self, data):
        if self.in_title:
            self.title_parts.append(data)
        if self.capturing:
            self.line.append(data)

    def close(self):
        super().close()
        self._flush()
        title = re.sub(r"\s+", " ", "".join(self.title_parts)).strip()
        self.doc.title = title or self.og_title
        md = "\n".join(self.out)
        md = re.sub(r"\n{3,}", "\n\n", md).strip()
        self.doc.markdown = md
        return self.doc


def parse(html):
    """Return a Document for an HTML string."""
    if re.search(r"<main[\s>]", html, re.I):
        root = "main"
    elif re.search(r"<article[\s>]", html, re.I):
        root = "article"
    else:
        root = "body"
    parser = _Parser(root)
    parser.feed(html)
    doc = parser.close()
    if not doc.markdown and root != "body":
        parser = _Parser("body")
        parser.feed(html)
        body = parser.close()
        doc.markdown = body.markdown
    return doc


def split(markdown, max_chars=2400, min_chars=200):
    """Split Markdown into passages at h1-h3 headings, then at paragraphs.

    A passage keeps the nearest heading. Passages shorter than ``min_chars`` are merged
    into the one before when the result still fits ``max_chars``.
    """
    sections = []  # (heading, [paragraphs])
    heading, paras = "", []
    for block in re.split(r"\n\s*\n", markdown):
        block = block.strip()
        if not block:
            continue
        m = re.match(r"^(#{1,3}) (.+)$", block)
        if m and "\n" not in block:
            if paras:
                sections.append((heading, paras))
            heading, paras = m.group(2).strip(), []
            continue
        paras.append(block)
    if paras:
        sections.append((heading, paras))

    passages = []
    for heading, paras in sections:
        current = []
        size = 0
        for para in paras:
            while len(para) > max_chars:  # one huge paragraph: cut at a sentence or space
                cut = max(para.rfind(". ", 0, max_chars), para.rfind(" ", 0, max_chars))
                cut = cut + 1 if cut > max_chars // 2 else max_chars
                if current:
                    passages.append(Passage(heading, "\n\n".join(current)))
                    current, size = [], 0
                passages.append(Passage(heading, para[:cut].strip()))
                para = para[cut:].strip()
            if not para:
                continue
            if size + len(para) > max_chars and current:
                passages.append(Passage(heading, "\n\n".join(current)))
                current, size = [], 0
            current.append(para)
            size += len(para) + 2
        if current:
            passages.append(Passage(heading, "\n\n".join(current)))

    merged = []
    for p in passages:
        if (
            merged
            and len(p.text) < min_chars
            and len(merged[-1].text) + len(p.text) + 2 <= max_chars
        ):
            prev = merged[-1]
            extra = (f"## {p.heading}\n\n" if p.heading and p.heading != prev.heading else "") + p.text
            merged[-1] = Passage(prev.heading, prev.text + "\n\n" + extra)
        else:
            merged.append(p)
    # Noise such as gallery counters ("1 / 1") or a lone button label: too few words to be
    # worth a search result. Real short passages were merged into their neighbour above
    # only when they fit, so drop what is left that has fewer than MIN_WORDS words.
    merged = [p for p in merged if len(re.findall(r"\w{2,}", p.text)) >= MIN_WORDS or len(merged) == 1]
    return merged
