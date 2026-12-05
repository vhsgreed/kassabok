"""Minimal markdown -> HTML för de juridiska sidorna (docs/legal/*.md).

Stödjer bara det dokumenten använder: #-rubriker, **fet**, [länk](url),
- listor, blockquote-klipp, stycken. Ingen generell md-parser — håll
dokumenten i det här delmängden.
"""
from __future__ import annotations

import html
import re
from pathlib import Path

LEGAL_DIR = Path(__file__).resolve().parent.parent / "docs" / "legal"


def _inline(s: str) -> str:
    s = html.escape(s)
    s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"\[(.+?)\]\((https?://[^)\s]+)\)", r'<a href="\2" rel="noopener">\1</a>', s)
    s = re.sub(r"\[(.+?)\]\((/[^)\s]+)\)", r'<a href="\2">\1</a>', s)
    return s


def md_to_html(md: str) -> str:
    out: list[str] = []
    in_list = False
    for raw in md.splitlines():
        line = raw.rstrip()
        if not line.strip():
            if in_list:
                out.append("</ul>")
                in_list = False
            continue
        if in_list and not line.startswith("- "):
            out.append("</ul>")
            in_list = False
        if line.startswith("### "):
            out.append(f"<h3>{_inline(line[4:])}</h3>")
        elif line.startswith("## "):
            out.append(f"<h2>{_inline(line[3:])}</h2>")
        elif line.startswith("# "):
            out.append(f"<h1>{_inline(line[2:])}</h1>")
        elif line.startswith("> "):
            out.append(f"<blockquote>{_inline(line[2:])}</blockquote>")
        elif line.startswith("- "):
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{_inline(line[2:])}</li>")
        else:
            out.append(f"<p>{_inline(line)}</p>")
    if in_list:
        out.append("</ul>")
    return "\n".join(out)


def load_legal(name: str) -> str:
    """name: 'villkor' | 'integritetspolicy' -> HTML. Fil: docs/legal/<name>.md"""
    path = LEGAL_DIR / f"{name}.md"
    if not path.exists():
        return "<p>Dokumentet saknas.</p>"
    return md_to_html(path.read_text(encoding="utf-8"))
