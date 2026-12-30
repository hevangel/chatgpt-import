# -*- coding: utf-8 -*-
"""ChatGPT message HTML -> markdown, and the cleanup every imported report gets.

Standard library only. The converter covers what a research report is made of (headings,
paragraphs, emphasis, lists, tables, links, code, quotes) and ignores page furniture such
as buttons, citation chips and icons.

    html_to_markdown("<h2>Summary</h2><p>First <b>point</b>.</p>")  -> "## Summary\n\nFirst **point**."
    text, stats = clean_markdown(text)   # strips chat-export artifacts (citeturn..., turn0search...)
"""

from __future__ import annotations

import re
from html.parser import HTMLParser

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
# never rendered: controls, icons, and <cite>, whose chips are links to sources (their tokens are stripped again below)
SKIPPED = {"button", "svg", "style", "script", "noscript", "template", "cite", "canvas", "video", "audio",
           "iframe", "select", "textarea", "option"}
BLOCKS = {"address", "article", "aside", "blockquote", "dd", "details", "div", "dl", "dt", "fieldset", "figcaption",
          "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hgroup", "hr", "li", "main",
          "nav", "ol", "p", "pre", "section", "summary", "table", "ul"}
HEADINGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}
BREAK = "\x00"          # stands for a hard line break until the text is finished
SPACE = re.compile(r"[ \t\r\n\f ]+")


class Node:
    __slots__ = ("tag", "attrs", "children")

    def __init__(self, tag, attrs=None):
        self.tag = tag
        self.attrs = attrs or {}
        self.children = []


class _Tree(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("root")
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        node = Node(tag, {key: value or "" for key, value in attrs})
        self.stack[-1].children.append(node)
        if tag not in VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                return

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def _inline(node: Node) -> str:
    tag, attrs = node.tag, node.attrs
    inner = "".join(child if isinstance(child, str) else ("" if child.tag in SKIPPED else _inline(child))
                    for child in node.children)
    content = inner.strip()
    if tag in ("strong", "b"):
        return f"**{content}**" if content else ""
    if tag in ("em", "i"):
        return f"*{content}*" if content else ""
    if tag in ("del", "s", "strike"):
        return f"~~{content}~~" if content else ""
    if tag in ("code", "kbd", "samp", "tt"):
        return _fence(inner.strip())
    if tag == "a":
        text = inner.strip()
        href = attrs.get("href", "").strip()
        if not text or not href or href.lower().startswith("javascript:"):
            return text
        title = attrs.get("title", "").strip()
        return f"[{text}]({href}{' ' + chr(34) + title + chr(34) if title else ''})"
    if tag == "br":
        return BREAK
    if tag == "img":
        src = attrs.get("src", "").strip()
        return f"![{attrs.get('alt', '').strip()}]({src})" if src else ""
    return inner


def _fence(code: str) -> str:
    longest = max((len(run) for run in re.findall(r"`+", code)), default=0)
    fence = "`" * (longest + 1)
    pad = " " if code.startswith("`") or code.endswith("`") else ""
    return f"{fence}{pad}{code}{pad}{fence}"


def _text(node: Node) -> str:
    return "".join(child if isinstance(child, str) else _text(child) for child in node.children)


def _is_block(node) -> bool:
    return isinstance(node, Node) and node.tag in BLOCKS


def _container(node: Node) -> list:
    """A node's content as markdown blocks (each a string, usually one paragraph)."""
    blocks, buffer = [], []

    def flush():
        text = SPACE.sub(" ", "".join(buffer)).strip()
        if text:
            # hard breaks become markdown backslashes here, so the block-level line
            # splitting below (blockquotes, list items) sees real lines
            blocks.append(text.replace(BREAK, "\\\n"))
        buffer.clear()

    for child in node.children:
        if isinstance(child, str):
            buffer.append(child)
        elif child.tag not in SKIPPED:
            if _is_block(child):
                flush()
                blocks.extend(_block(child))
            else:
                buffer.append(_inline(child))
    flush()
    return blocks


def _line(node: Node) -> str:
    """A node's inline text on one line (for headings and table cells)."""
    text = "".join(child if isinstance(child, str) else _inline(child) for child in node.children)
    return SPACE.sub(" ", text.replace(BREAK, " ")).strip()


def _list(node: Node) -> str:
    ordered = node.tag == "ol"
    number = int(node.attrs.get("start") or 1) if (ordered and str(node.attrs.get("start", "1")).isdigit()) else 1
    items = []
    for child in node.children:
        if not isinstance(child, Node):
            continue
        if child.tag == "li":
            marker = f"{number}. " if ordered else "- "
            number += 1
            lines = "\n".join(_container(child)).split("\n")
            pad = " " * len(marker)
            items.append("\n".join([marker + lines[0], *(pad + line if line else "" for line in lines[1:])]))
        elif child.tag in ("ul", "ol"):        # a list written straight into a list
            items.append("\n".join("  " + line if line else "" for line in _list(child).split("\n")))
    return "\n".join(items)


def _cell(cell: Node) -> str:
    text = "".join(child if isinstance(child, str) else _inline(child) for child in cell.children)
    return SPACE.sub(" ", text.replace(BREAK, " ")).strip().replace("|", "\\|")


def _table(node: Node) -> str:
    rows = []

    def collect(parent):
        for child in parent.children:
            if not isinstance(child, Node):
                continue
            if child.tag == "tr":
                rows.append(child)
            elif child.tag in ("thead", "tbody", "tfoot"):
                collect(child)

    collect(node)
    if not rows:
        return ""
    matrix = [[_cell(cell) for cell in row.children if isinstance(cell, Node) and cell.tag in ("td", "th")]
              for row in rows]
    width = max(len(cells) for cells in matrix)
    if not width:
        return ""
    matrix = [cells + [""] * (width - len(cells)) for cells in matrix]
    lines = ["| " + " | ".join(matrix[0]) + " |", "| " + " | ".join(["---"] * width) + " |"]
    lines += ["| " + " | ".join(cells) + " |" for cells in matrix[1:]]
    return "\n".join(lines)


def _indent(text: str, pad: str) -> str:
    return "\n".join(pad + line if line else "" for line in text.split("\n"))


def _block(node: Node) -> list:
    tag = node.tag
    if tag in HEADINGS:
        text = _line(node)
        return [f"{'#' * HEADINGS[tag]} {text}"] if text else []
    if tag == "hr":
        return ["---"]
    if tag == "pre":
        code = next((child for child in node.children if isinstance(child, Node) and child.tag == "code"), None)
        match = re.search(r"(?:language|lang)-([\w+-]+)", (code or node).attrs.get("class", ""))
        text = _text(code or node).strip("\n")
        fence = "`" * max(3, max((len(run) for run in re.findall(r"`+", text)), default=0) + 1)
        return [f"{fence}{match.group(1) if match else ''}\n{text}\n{fence}"] if text else []
    if tag in ("ul", "ol"):
        text = _list(node)
        return [text] if text else []
    if tag == "blockquote":
        text = "\n\n".join(_container(node))
        return ["\n".join("> " + line if line else ">" for line in text.split("\n"))] if text else []
    if tag == "table":
        text = _table(node)
        return [text] if text else []
    if tag == "dt":
        text = _line(node)
        return [f"**{text}**"] if text else []
    if tag == "dd":
        return [_indent(text, "    ") for text in _container(node)]
    if tag == "figcaption":
        text = _line(node)
        return [f"*{text}*"] if text else []
    return _container(node)


def html_to_markdown(html: str) -> str:
    """Markdown for a message's inner HTML."""
    parser = _Tree()
    parser.feed(html or "")
    parser.close()
    text = "\n\n".join(_container(parser.root))
    text = re.sub(r"[ \t]+\n", "\n", text)                 # hard breaks are backslashes, so trailing spaces are noise
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text + "\n" if text else ""


# ---- chat-export artifacts
CITE_WRAPPER = re.compile(r"[【\[]\s*cite\s*[:：]?\s*(?:citeturn|turn)\d[^】\]]*[】\]]", re.I)
CITE_TOKEN = re.compile(r"\bciteturn\w*")
TURN_TOKEN = re.compile(r"\bturn\d[a-z0-9]*\b")
PRIVATE_USE = re.compile(r"[\ue000-\uf8ff]")
MARK = "\x01"


def _mark(pattern, text, stats, key):
    def replace(_match):
        stats[key] += 1
        return MARK
    return pattern.sub(replace, text)


def clean_markdown(text: str):
    """The report without chat-export artifacts: citation tokens in both shapes ChatGPT
    produces (``citeturn0search0`` with invisible separators, ``【cite: turn0search0】``) and
    the private-use characters around them. Returns (text, {what was removed: how many})."""
    stats = {"cite_wrappers": 0, "cite_tokens": 0, "turn_tokens": 0, "private_use_chars": 0}
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    text = _mark(PRIVATE_USE, text, stats, "private_use_chars")
    text = _mark(CITE_WRAPPER, text, stats, "cite_wrappers")
    text = _mark(CITE_TOKEN, text, stats, "cite_tokens")
    text = _mark(TURN_TOKEN, text, stats, "turn_tokens")
    text = re.sub(r"[ \t]+(?=\x01)", "", text)             # no space before a removed token
    text = re.sub(r"\x01([ \t])", r"\1", text)              # one space where a word follows it
    text = re.sub(r"\x01+\s*\x01+", "\x01", text)
    text = text.replace(MARK, "")
    text = re.sub(r"[ \t]+$", "", text, flags=re.M)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip() + "\n", stats


def ensure_title(text: str, fallback_title: str) -> str:
    """The site's convention: line 1 is `# Title`. A report that opens with a heading keeps it."""
    lines = (text or "").lstrip("\n").split("\n")
    if lines and lines[0].startswith("# "):
        return text.lstrip("\n")
    title = (fallback_title or "Untitled").strip()
    return f"# {title}\n\n{text.lstrip()}" if text.strip() else f"# {title}\n"


def title_of(text: str) -> str:
    """The `# Title` line of a markdown file, or ""."""
    for line in (text or "").lstrip("\n").split("\n"):
        if line.startswith("# "):
            return line[2:].strip()
    return ""


def word_count(text: str) -> int:
    body = "\n".join(line for line in (text or "").split("\n") if not line.startswith("#"))
    return len(re.findall(r"[A-Za-z0-9\u00C0-\u024F\u4E00-\u9FFF\u3400-\u4DBF]+(?:['’-][A-Za-z0-9\u00C0-\u024F]+)*", body))


# ---- image files: what a downloaded cover really is
def image_format(data: bytes) -> str:
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    return ""


def image_size(data: bytes, kind: str):
    """(width, height) read from the file header of a PNG, JPEG or WEBP; None when unknown."""
    try:
        if kind == "png":
            return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
        if kind == "webp":
            if data[12:16] == b"VP8 ":
                return int.from_bytes(data[26:28], "little") & 0x3FFF, int.from_bytes(data[28:30], "little") & 0x3FFF
            if data[12:16] == b"VP8L":
                bits = int.from_bytes(data[21:25], "little")
                return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
            if data[12:16] == b"VP8X":
                return int.from_bytes(data[24:27], "little") + 1, int.from_bytes(data[27:30], "little") + 1
        if kind == "jpg":
            position = 2
            while position + 9 < len(data):
                if data[position] != 0xFF:
                    position += 1
                    continue
                marker = data[position + 1]
                if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    return int.from_bytes(data[position + 7:position + 9], "big"), int.from_bytes(data[position + 5:position + 7], "big")
                length = int.from_bytes(data[position + 2:position + 4], "big")
                position += 2 + length if length > 1 else 2
    except (ValueError, IndexError):
        return None
    return None
