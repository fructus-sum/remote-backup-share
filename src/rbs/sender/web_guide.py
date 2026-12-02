"""The restore guide (`docs/restore.md`) for the web page and the recovery kit.

One file is the source: it is copied into the image and read at run time. The small Markdown
converter below knows only what the guide uses (headings, paragraphs, lists, code blocks, inline
code, bold, italic and links). Every character of the text is escaped; raw HTML is never passed
through, and a link is kept only when it goes to http, https or a page of this site.
"""

from __future__ import annotations

import html
import os
import re
from collections.abc import Callable
from pathlib import Path

GUIDE_PATH = Path("/usr/share/rbs/restore.md")
ENV_PATH = "RBS_RESTORE_GUIDE"
MAX_BYTES = 200_000
MISSING = (
    "The guide to getting your files back is not part of this copy of the Sender. You can read "
    "it in the project's online folder, in docs/restore.md."
)

_FENCE = re.compile(r"^\s*```")
_HEADING = re.compile(r"^(#{1,4})\s+(.+?)\s*#*\s*$")
_ITEM = re.compile(r"^([-*]|\d+\.)\s+(.*)$")
_CODE = re.compile(r"`([^`\n]+)`")
_LINK = re.compile(r"\[([^\]\n]+)\]\(([^)\s]+)\)")
_BOLD = re.compile(r"\*\*(.+?)\*\*")
_ITALIC = re.compile(r"(?<![\w*])\*([^*\s](?:[^*]*[^*\s])?)\*(?![\w*])")
_HOLE = re.compile("\x00(\\d+)\x00")


def load(path: Path | None = None) -> str | None:
    """The guide's text, or None when the file is missing or unreadable."""
    path = path or Path(os.environ.get(ENV_PATH) or GUIDE_PATH)
    try:
        with path.open("rb") as f:
            data = f.read(MAX_BYTES + 1)
        text = data[:MAX_BYTES].decode("utf-8")
    except (OSError, ValueError):
        return None
    return text.replace("\x00", "").replace("\r\n", "\n") if text.strip() else None


def _safe_link(target: str) -> bool:
    if "\x00" in target:
        return False
    url = html.unescape(target).strip()
    if url.startswith(("https://", "http://")):
        return True
    return url.startswith(("/", "#")) and not url.startswith("//")


def inline(text: str) -> str:
    """One line of Markdown to HTML. Escapes everything."""
    holes: list[str] = []

    def keep(match: re.Match) -> str:
        holes.append(f"<code>{html.escape(match[1], quote=True)}</code>")
        return f"\x00{len(holes) - 1}\x00"

    text = _CODE.sub(keep, text.replace("\x00", ""))
    text = html.escape(text, quote=True)

    def link(match: re.Match) -> str:
        label, target = match[1], match[2]
        if not _safe_link(target):
            return label
        holes.append(f'<a href="{target}" rel="noopener noreferrer">{label}</a>')
        return f"\x00{len(holes) - 1}\x00"

    text = _LINK.sub(link, text)
    text = _BOLD.sub(r"<strong>\1</strong>", text)
    text = _ITALIC.sub(r"<em>\1</em>", text)
    # A placeholder may sit inside another placeholder's text (code inside a link label).
    for _ in range(3):
        text = _HOLE.sub(lambda m: holes[int(m[1])], text)
    return text


def _starts_block(line: str) -> bool:
    return bool(_FENCE.match(line) or _HEADING.match(line) or _ITEM.match(line))


def _blocks(lines: list[str], shift: int, code_block: Callable[[str], str]) -> str:
    out: list[str] = []
    i, n = 0, len(lines)
    while i < n:
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        if _FENCE.match(line):
            indent = len(line) - len(line.lstrip())
            i += 1
            code = []
            while i < n and not _FENCE.match(lines[i]):
                code.append(lines[i][indent:] if not lines[i][:indent].strip() else lines[i])
                i += 1
            i += 1  # the closing fence
            out.append(code_block("\n".join(code)))
            continue
        heading = _HEADING.match(line)
        if heading:
            level = min(len(heading[1]) + shift, 6)
            out.append(f"<h{level}>{inline(heading[2])}</h{level}>")
            i += 1
            continue
        item = _ITEM.match(line)
        if item:
            ordered = item[1][0].isdigit()
            items = []
            while i < n:
                m = _ITEM.match(lines[i])
                if not m or m[1][0].isdigit() != ordered:
                    break
                body = [m[2]]
                i += 1
                rest: list[str] = []
                while i < n:
                    if lines[i].strip() and not lines[i].startswith((" ", "\t")):
                        break
                    rest.append(lines[i])
                    i += 1
                while rest and not rest[-1].strip():
                    rest.pop()
                filled = [r for r in rest if r.strip()]
                if filled:
                    cut = min(len(r) - len(r.lstrip()) for r in filled)
                    body += [r[cut:] if r.strip() else "" for r in rest]
                items.append(_item_html(body, shift, code_block))
                while i < n and not lines[i].strip():
                    i += 1
            tag = "ol" if ordered else "ul"
            out.append(f"<{tag}>" + "".join(f"<li>{x}</li>" for x in items) + f"</{tag}>")
            continue
        para = [line.strip()]
        i += 1
        while i < n and lines[i].strip() and not _starts_block(lines[i]):
            para.append(lines[i].strip())
            i += 1
        out.append(f"<p>{inline(' '.join(para))}</p>")
    return "".join(out)


def _item_html(body: list[str], shift: int, code_block: Callable[[str], str]) -> str:
    done = _blocks(body, shift, code_block)
    if done.startswith("<p>") and done.count("<p>") == 1 and done.find("</p>") == len(done) - 4:
        return done[3:-4]  # a plain item: no paragraph around it
    return done


def _pre(text: str) -> str:
    return f"<pre><code>{html.escape(text, quote=True)}</code></pre>"


def to_html(markdown: str, *, shift: int = 1, code_block: Callable[[str], str] = _pre) -> str:
    """Render the guide with its headings below the page title."""
    return _blocks(markdown.replace("\r\n", "\n").split("\n"), shift, code_block)
