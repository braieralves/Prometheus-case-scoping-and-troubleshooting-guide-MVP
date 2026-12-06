"""Minimal Markdown to HTML converter (headings, lists, tables, fenced code, quotes, bold, inline code, links)."""
from __future__ import annotations

import base64
import html
import re
from pathlib import Path

_STYLE = """body{font-family:Segoe UI,Arial,sans-serif;max-width:1000px;margin:24px auto;padding:0 18px;color:#1b1b1b;line-height:1.55}
h1{border-bottom:3px solid #0078d4;padding-bottom:6px}h2{margin-top:34px;border-bottom:1px solid #ccc;padding-bottom:4px}h3{margin-bottom:4px}
table{border-collapse:collapse;width:100%;margin:10px 0}th,td{border:1px solid #d0d0d0;padding:6px 9px;text-align:left;vertical-align:top;font-size:14px}th{background:#f0f4f8}
pre{background:#f6f8fa;border:1px solid #ddd;padding:10px;overflow:auto;font-size:13px}code{font-family:Consolas,monospace;background:#f3f3f3;padding:1px 4px;border-radius:3px}
pre code{background:none;padding:0}blockquote{border-left:4px solid #0078d4;background:#eef6fc;margin:10px 0;padding:6px 12px}a{color:#0067b8}
img{max-width:100%;height:auto;border:1px solid #d0d0d0;border-radius:6px;margin:8px 0}"""


def _image(alt: str, url: str, base: Path | None) -> str:
    """An image of the report; a figure saved next to the report is embedded, so the HTML file stays complete when it is copied or sent."""
    if base is not None and not re.match(r"^(?:[a-z]+:|/)", url):
        file = (base / url).resolve()
        if base.resolve() in file.parents and file.is_file() and file.suffix.lower() == ".svg":
            url = "data:image/svg+xml;base64," + base64.b64encode(file.read_bytes()).decode("ascii")
    return f'<img src="{url}" alt="{alt.replace(chr(34), "&quot;")}">'


def _inline(text: str, base: Path | None = None) -> str:
    text = html.escape(text, quote=False)
    text = re.sub(r"`([^`]+)`", r"<code>\1</code>", text)
    text = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"(?<![\w*])_([^_\n]+)_(?![\w*])", r"<em>\1</em>", text)
    text = re.sub(r"!\[([^\]]*)\]\(([^)\s]+)\)", lambda m: _image(m.group(1), m.group(2), base), text)
    text = re.sub(r"(?<!!)\[([^\]]+)\]\(([^)\s]+)\)", r'<a href="\2" target="_blank" rel="noopener">\1</a>', text)
    return text


def convert(markdown: str, title: str = "Report", lang: str = "en", base: Path | None = None) -> str:
    rtl = lang in ("ar",)
    lines = markdown.splitlines()
    out: list[str] = []
    i = 0
    list_kind: str | None = None

    def inline(text: str) -> str:
        return _inline(text, base)

    def close_list() -> None:
        nonlocal list_kind
        if list_kind:
            out.append(f"</{list_kind}>")
            list_kind = None

    while i < len(lines):
        line = lines[i]
        if line.startswith("```"):
            close_list()
            i += 1
            block = []
            while i < len(lines) and not lines[i].startswith("```"):
                block.append(lines[i])
                i += 1
            out.append("<pre><code>" + html.escape("\n".join(block)) + "</code></pre>")
            i += 1
            continue
        if line.startswith("|") and i + 1 < len(lines) and re.match(r"^\|[\s:|-]+\|$", lines[i + 1]):
            close_list()
            header = [c.strip() for c in line.strip("|").split("|")]
            i += 2
            rows = []
            while i < len(lines) and lines[i].startswith("|"):
                rows.append([c.strip() for c in lines[i].strip("|").split("|")])
                i += 1
            out.append("<table><tr>" + "".join(f"<th>{inline(c)}</th>" for c in header) + "</tr>"
                       + "".join("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in row) + "</tr>" for row in rows) + "</table>")
            continue
        heading = re.match(r"^(#{1,4})\s+(.*)$", line)
        if heading:
            close_list()
            level = len(heading.group(1))
            out.append(f"<h{level}>{inline(heading.group(2))}</h{level}>")
        elif re.match(r"^\s*[-*]\s+", line):
            if list_kind != "ul":
                close_list()
                out.append("<ul>")
                list_kind = "ul"
            out.append(f"<li>{inline(re.sub(r'^\s*[-*]\s+', '', line))}</li>")
        elif re.match(r"^\s*\d+\.\s+", line):
            if list_kind != "ol":
                close_list()
                out.append("<ol>")
                list_kind = "ol"
            out.append(f"<li>{inline(re.sub(r'^\s*\d+\.\s+', '', line))}</li>")
        elif line.startswith(">"):
            close_list()
            out.append(f"<blockquote>{inline(line.lstrip('> '))}</blockquote>")
        elif not line.strip():
            close_list()
        else:
            close_list()
            out.append(f"<p>{inline(line)}</p>")
        i += 1
    close_list()
    direction = "<style>body{direction:rtl}th,td{text-align:right}blockquote{border-left:0;border-right:4px solid #0078d4}pre,code{direction:ltr;text-align:left;unicode-bidi:isolate}</style>" if rtl else ""
    return (f"<!DOCTYPE html><html lang='{html.escape(lang)}' dir='{'rtl' if rtl else 'ltr'}'><head><meta charset='utf-8'><title>{html.escape(title)}</title>"
            f"<style>{_STYLE}</style>{direction}</head><body>" + "\n".join(out) + "</body></html>")
