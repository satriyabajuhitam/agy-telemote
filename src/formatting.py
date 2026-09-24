import html
import re
import unicodedata
import uuid

__all__ = ["markdown_to_telegram_html", "render_markdown_table_box"]

# Precompiled regexes for performance
RE_STRIP_BOLD = re.compile(r"\*\*(.+?)\*\*")
RE_STRIP_UNDERSCORE_BOLD = re.compile(r"__(.+?)__")
RE_STRIP_STRIKE = re.compile(r"~~(.+?)~~")
RE_STRIP_CODE = re.compile(r"`([^`]+)`")
RE_STRIP_LINK = re.compile(r"\[([^\]]+)\]\((?:[^()\s]+|(?:\([^()\s]*\)))*\)")
RE_STRIP_UNDERSCORE_ITALIC = re.compile(r"(?<![a-zA-Z0-9])_([^_]+)_(?![a-zA-Z0-9])")
RE_STRIP_STAR_ITALIC = re.compile(r"(?<!\*)\*(?!\s)([^\*\n]+?)(?<!\s)\*(?!\*)")
RE_SEPARATOR_CELL = re.compile(r"^:?-+:?$")
RE_TABLE_LINE = re.compile(r"^\s*\|.*\|\s*$")
RE_EXPANDABLE_MARKER = re.compile(r"^\[!EXPANDABLE\](?::\s*|\s*)", re.IGNORECASE)
RE_FENCED_CODE = re.compile(r"```(?:[a-zA-Z0-9_\-\+\.]+)?\n?([\s\S]*?)```")
RE_INLINE_CODE = re.compile(r"`([^`\n]+)`")
RE_BLOCKQUOTE = re.compile(r"(?:^&gt;[^\n]*(?:\n|$))+", flags=re.MULTILINE)
RE_HEADER = re.compile(r"^(#{1,6})\s+(.+)$", flags=re.MULTILINE)
RE_BULLET = re.compile(r"(?:^|(?<=>))[\*\-]\s+", flags=re.MULTILINE)
RE_WEB_LINK = re.compile(r"\[([^\]]+)\]\((https?://(?:[^\s()]|\([^\s()]*\))+)\)")
RE_LOCAL_LINK = re.compile(r"\[([^\]]+)\]\(((?:file|conversation)://(?:[^\s()]|\([^\s()]*\))+)\)")


def _strip_md(s: str) -> str:
    """
    Strips inline markdown formatting from text to enable accurate
    visual display width calculations for table alignment.
    """
    if not s:
        return ""
    s = RE_STRIP_BOLD.sub(r"\1", s)
    s = RE_STRIP_UNDERSCORE_BOLD.sub(r"\1", s)
    s = RE_STRIP_STRIKE.sub(r"\1", s)
    s = RE_STRIP_CODE.sub(r"\1", s)
    s = RE_STRIP_LINK.sub(r"\1", s)
    s = RE_STRIP_UNDERSCORE_ITALIC.sub(r"\1", s)
    s = RE_STRIP_STAR_ITALIC.sub(r"\1", s)
    return s.strip()


def _char_display_width(s: str) -> int:
    """
    Calculates visual display width of a string, taking into account
    East Asian wide and fullwidth characters (CJK, emojis).
    """
    if not s:
        return 0
    clean = _strip_md(s)
    return sum(2 if unicodedata.east_asian_width(c) in ("W", "F") else 1 for c in clean)


def render_markdown_table_box(table_lines: list[str]) -> str:
    """
    Converts markdown pipe-table lines into an aligned Unicode box table string.
    Returns the original lines joined by newlines if the table is malformed.
    """
    if not table_lines:
        return ""

    rows: list[list[str]] = []
    has_separator = False

    for line in table_lines:
        raw = line.strip()
        # 1. Mask escaped pipes \|
        raw = raw.replace(r"\|", "\x01")
        # 2. Mask unescaped pipes inside inline code spans `...`
        raw = re.sub(r"(`[^`\n]+`)", lambda m: m.group(1).replace("|", "\x02"), raw)
        if raw.startswith("|"):
            raw = raw[1:]
        if raw.endswith("|"):
            raw = raw[:-1]
        cells = [_strip_md(c.replace("\x02", "|").replace("\x01", "|")) for c in raw.split("|")]
        # Delimiter row must immediately follow the header row (len(rows) == 1),
        # match its column count, and contain only non-empty delimiter cells.
        if (
            not has_separator
            and len(rows) == 1
            and len(cells) == len(rows[0])
            and all(RE_SEPARATOR_CELL.match(c.replace(" ", "")) for c in cells)
        ):
            has_separator = True
            continue
        rows.append(cells)

    if not rows or not has_separator:
        return "\n".join(table_lines)

    num_cols = max(len(r) for r in rows)
    if num_cols == 0:
        return "\n".join(table_lines)

    for r in rows:
        r.extend([""] * (num_cols - len(r)))

    col_widths = [max(max(_char_display_width(r[col]) for r in rows), 1) for col in range(num_cols)]

    def format_row(cells: list[str]) -> str:
        return "  ".join(f'{c}{" " * max(0, w - _char_display_width(c))}' for c, w in zip(cells, col_widths))

    formatted = [format_row(rows[0])]
    formatted.append("  ".join("─" * w for w in col_widths))
    for row in rows[1:]:
        formatted.append(format_row(row))
    return "\n".join(formatted)


def markdown_to_telegram_html(text: str) -> str:
    """
    Converts standard Markdown (output by LLMs) to Telegram-supported HTML.
    Uses unique nonces to prevent placeholder collisions with user code.
    """
    if not text:
        return ""

    nonce = uuid.uuid4().hex[:8]
    code_blocks: list[str] = []

    def save_code_block(m: re.Match[str]) -> str:
        idx = len(code_blocks)
        code_blocks.append(m.group(1))
        return f"\x00CB_{nonce}_{idx}\x00"

    # 1. Fenced code blocks ```lang ... ```
    text = RE_FENCED_CODE.sub(save_code_block, text)

    # 2. Markdown tables -> Unicode box tables (wrapped in code_blocks)
    lines = text.split("\n")
    rebuilt: list[str] = []
    li = 0
    while li < len(lines):
        line = lines[li]
        if RE_TABLE_LINE.match(line):
            tbl: list[str] = []
            while li < len(lines) and RE_TABLE_LINE.match(lines[li]):
                tbl.append(lines[li])
                li += 1
            box = render_markdown_table_box(tbl)
            if box != "\n".join(tbl):
                idx = len(code_blocks)
                code_blocks.append(box)
                rebuilt.append(f"\x00CB_{nonce}_{idx}\x00")
            else:
                rebuilt.extend(tbl)
        else:
            rebuilt.append(line)
            li += 1
    text = "\n".join(rebuilt)

    # 3. Inline code `...`
    inline_codes: list[str] = []

    def save_inline_code(m: re.Match[str]) -> str:
        idx = len(inline_codes)
        inline_codes.append(m.group(1))
        return f"\x00IC_{nonce}_{idx}\x00"

    text = RE_INLINE_CODE.sub(save_inline_code, text)

    # 4. Escape HTML entities in general text
    text = html.escape(text)

    # 5. Native blockquotes: > line -> <blockquote>line</blockquote> or <blockquote expandable>
    def repl_quote(m: re.Match[str]) -> str:
        block = m.group(0).rstrip("\n")
        raw_lines = block.split("\n")
        lines: list[str] = []
        is_expandable = False

        for raw_line in raw_lines:
            if raw_line.startswith("&gt; "):
                content = raw_line[5:]
            elif raw_line.startswith("&gt;"):
                content = raw_line[4:]
            else:
                content = raw_line

            clean_content = content.strip()
            if clean_content.upper().startswith("[!EXPANDABLE]"):
                is_expandable = True
                content = RE_EXPANDABLE_MARKER.sub("", clean_content)
                if content:
                    lines.append(content)
            else:
                lines.append(content)

        if len(raw_lines) > 4:
            is_expandable = True

        if not lines:
            lines = [""]

        tag = "blockquote expandable" if is_expandable else "blockquote"
        inner = "\n".join(lines)
        return f"<{tag}>{inner}</{tag.split()[0]}>\n"

    text = RE_BLOCKQUOTE.sub(repl_quote, text)

    # 6. Bold: **text** or __text__
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"__(.+?)__", r"<b>\1</b>", text)

    # 7. Italic: *text*
    text = re.sub(r"(?<!\*)\*([^\*\n]+)\*(?!\*)", r"<i>\1</i>", text)

    # 8. Headers: # Header -> <b>Header</b>
    text = RE_HEADER.sub(r"<b>\2</b>", text)

    # 9. Bullet lists (- item or * item) -> • item
    text = RE_BULLET.sub(r"• ", text)

    # 10. Clickable web links: [text](http...) -> <a href="http...">text</a>
    text = RE_WEB_LINK.sub(r'<a href="\2">\1</a>', text)

    # 11. Local file/system links that Telegram doesn't support: [text](file://...) -> <code>text</code>
    text = RE_LOCAL_LINK.sub(r'<code>\1</code>', text)

    # 12. Restore inline code with HTML escaping
    for idx, code in enumerate(inline_codes):
        escaped_code = html.escape(code)
        text = text.replace(f"\x00IC_{nonce}_{idx}\x00", f"<code>{escaped_code}</code>")

    # 13. Restore code blocks with HTML escaping
    for idx, code_content in enumerate(code_blocks):
        escaped_code = html.escape(code_content)
        text = text.replace(f"\x00CB_{nonce}_{idx}\x00", f"<pre><code>{escaped_code}</code></pre>")

    return text
