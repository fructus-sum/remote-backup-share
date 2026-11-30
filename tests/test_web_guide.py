"""The small Markdown converter for the restore guide, and the guide file itself."""

from pathlib import Path

from rbs.sender import web_guide as g

GUIDE = Path(__file__).resolve().parent.parent / "docs" / "restore.md"


def test_the_pieces_the_guide_uses():
    out = g.to_html(
        "# Title\n\nSome **bold**, *slanted* and `code` text\nover two lines.\n\n"
        "1. First:\n   - inner\n   ```\n   run --now\n   ```\n2. Second\n\n- a\n- b\n\n## Next\n"
    )
    assert "<h2>Title</h2>" in out and "<h3>Next</h3>" in out
    assert "<p>Some <strong>bold</strong>, <em>slanted</em> and <code>code</code> text" in out
    assert "over two lines.</p>" in out
    assert (
        "<ol><li><p>First:</p><ul><li>inner</li></ul><pre><code>run --now</code></pre></li>" in out
    )
    assert "<li>Second</li></ol>" in out and "<ul><li>a</li><li>b</li></ul>" in out


def test_everything_is_escaped_and_no_html_gets_through():
    out = g.to_html(
        "# <script>alert(1)</script>\n\n<img src=x onerror=alert(1)> **<b>x</b>** `<i>`\n\n"
        "```\n<script>alert(2)</script>\n```\n- <u>item</u>\n"
    )
    assert "<script" not in out and "<img" not in out and "<b>" not in out and "<u>" not in out
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in out
    assert "<code>&lt;i&gt;</code>" in out
    assert "&lt;script&gt;alert(2)&lt;/script&gt;" in out


def test_only_safe_links_stay_links():
    out = g.inline(
        "[ok](https://example.org/a?b=1&c=2) [bad](javascript:alert(1)) "
        '[data](data:text/html,x) [proto](//evil.example/x) [quote](https://x/"onmouseover=y) '
        "[tick](https://x/`y`) [home](/restore-help)"
    )
    assert '<a href="https://example.org/a?b=1&amp;c=2" rel="noopener noreferrer">ok</a>' in out
    assert 'href="javascript' not in out and 'href="data' not in out and 'href="//' not in out
    assert "&quot;onmouseover" in out and 'onmouseover="' not in out
    assert 'href="https://x/<code>' not in out
    assert '<a href="/restore-help"' in out
    assert ">bad<" not in out and "ok</a> bad" in out  # the text stays, the link goes


def test_odd_input_does_not_break_it():
    assert g.to_html("") == ""
    assert g.to_html("\x00 `a\x00b`") == "<p> <code>ab</code></p>"
    assert "<pre><code>open" in g.to_html("```\nopen fence")
    assert g.to_html("####### seven").startswith("<p>")


def test_the_real_guide_renders_with_its_parts():
    text = GUIDE.read_text(encoding="utf-8")
    out = g.to_html(text)
    for part in ("Option A", "Option B", "Option C", "If something goes wrong", "Part 1"):
        assert part in out
    assert "docker run --rm -it --device /dev/fuse" in out
    assert "ghcr.io/fructus-sum/rbs-sender:latest" in out
    assert "draft" not in text.lower() and "Check in testing" not in text
    assert "<script" not in out and "```" not in out


def test_loading(tmp_path):
    assert g.load(tmp_path / "missing.md") is None
    (tmp_path / "e.md").write_text("  \n")
    assert g.load(tmp_path / "e.md") is None
    (tmp_path / "bad.md").write_bytes(b"\xff\xfe")
    assert g.load(tmp_path / "bad.md") is None
    (tmp_path / "g.md").write_text("# Hi\r\nthere\x00\n")
    assert g.load(tmp_path / "g.md") == "# Hi\nthere\n"
