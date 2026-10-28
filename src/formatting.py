import html
import logging
import re
import unicodedata
import uuid
from typing import Optional

logger = logging.getLogger(__name__)

__all__ = [
    "clean_agent_response",
    "extract_transient_status",
    "markdown_to_telegram_html",
    "render_markdown_table_box",
    "repair_telegram_html",
    "split_markdown_chunks",
    "_strip_md",
]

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
RE_FENCED_CODE_BLOCK = re.compile(r"(?P<fence>`{3,}+|~{3,}+)[^\n]*\n?[\s\S]*?(?P=fence)")
RE_INLINE_CODE = re.compile(r"`([^`\n]+)`")
RE_BLOCKQUOTE = re.compile(r"(?:^&gt;[^\n]*(?:\n|$))+", flags=re.MULTILINE)
RE_HEADER = re.compile(r"^(#{1,6})\s+(.+)$", flags=re.MULTILINE)
RE_BULLET = re.compile(r"(?:^|(?<=>))([ \t]*)[\*\-\+]\s+", flags=re.MULTILINE)
RE_WEB_LINK = re.compile(r"\[([^\]]+)\]\((https?://(?:[^\s()]|\([^\s()]*\))+)\)")
RE_LOCAL_LINK = re.compile(r"\[([^\]]+)\]\(((?:file|conversation)://(?:[^\s()]|\([^\s()]*\))+)\)")

# Internal assistant tokens and thinking tags to strip from user-facing chat
RE_INTERNAL_TAGS = [
    re.compile(
        r"<WAITING_FOR_MESSAGES(?:\s+[^>]*)?>[\s\S]*?(?:</WAITING_FOR_MESSAGES>|$)", re.IGNORECASE
    ),
    re.compile(r"<thinking(?:\s+[^>]*)?>[\s\S]*?(?:</thinking>|$)", re.IGNORECASE),
    re.compile(r"<thought(?:\s+[^>]*)?>[\s\S]*?(?:</thought>|$)", re.IGNORECASE),
    re.compile(r"<think(?:\s+[^>]*)?>[\s\S]*?(?:</think>|$)", re.IGNORECASE),
    re.compile(
        r"<context(?:\s+(?:(?!/\s*>)[^>])*)?>(?:(?!<context(?=[\s/>]|$))[\s\S])*?</\s*context\s*>",
        re.IGNORECASE,
    ),
    re.compile(r"<context(?=[\s/>]|$)[^>]*>", re.IGNORECASE),
    re.compile(
        r"<context(?=[\s/>]|$)[^\n>]*?(?:\n[ \t]+[a-zA-Z0-9_\-]+(?:\s*[:=][^\n>]*)?)*[^\n>]*?(?:\n|$)",
        re.IGNORECASE,
    ),
    re.compile(r"</(?:WAITING_FOR_MESSAGES|thinking|thought|think)>", re.IGNORECASE),
    re.compile(
        r"^\s*Thinking Process:\s*\n(?:\s*(?:\d+[\.\)]|[-*•])\s+[^\n]+(?:\n|$))+",
        re.IGNORECASE | re.MULTILINE,
    ),
]

RE_CONTEXT_STRAY_CLOSING = re.compile(r"([ \t]*</\s*context\s*>[ \t]*)+", re.IGNORECASE)
RE_REPLY_CONTEXT_BLOCK = re.compile(
    r"<reply_context(?:\s+(?:(?!/\s*>)[^>])*)?>(?:(?!<reply_context(?=[\s/>]|$))[\s\S])*?</\s*reply_context\s*>",
    re.IGNORECASE,
)
RE_REPLY_CONTEXT_OPENING = re.compile(
    r"<reply_context(?=[\s/>]|$)[^>]*>", re.IGNORECASE
)
RE_REPLY_CONTEXT_UNCLOSED = re.compile(
    r"<reply_context(?=[\s/>]|$)[^\n>]*?(?:\n[ \t]+[a-zA-Z0-9_\-]+(?:\s*[:=][^\n>]*)?)*[^\n>]*?(?:\n|$)",
    re.IGNORECASE,
)
RE_REPLY_CONTEXT_STRAY_CLOSING = re.compile(
    r"([ \t]*<\s*/\s*reply_context\s*>[ \t]*)+", re.IGNORECASE
)

RE_WAITING_BLOCK = re.compile(
    r"<WAITING_FOR_MESSAGES(?:\s+[^>]*)?>([\s\S]*?)(?:</WAITING_FOR_MESSAGES>|$)", re.IGNORECASE
)
RE_THINKING_BLOCK = re.compile(
    r"<(?:thinking|thought|think)(?:\s+[^>]*)?>([\s\S]*?)(?:</(?:thinking|thought|think)>|$)",
    re.IGNORECASE,
)
RE_STANDALONE_THINKING = re.compile(
    r"(?:^|\n)\s*Thinking Process:\s*\n?([\s\S]*?)(?=\n\n[^\d\s\*\-]|\Z)", re.IGNORECASE
)

ALLOWED_TELEGRAM_HTML_TAGS = {
    "b",
    "strong",
    "i",
    "em",
    "u",
    "ins",
    "s",
    "strike",
    "del",
    "tg-spoiler",
    "a",
    "code",
    "pre",
    "blockquote",
}

RE_HTML_TAG = re.compile(r"(</?([a-zA-Z0-9_\-]+)(?:\s+[^>]*)?>)")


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
        return "  ".join(
            f"{c}{' ' * max(0, w - _char_display_width(c))}" for c, w in zip(cells, col_widths)
        )

    formatted = [format_row(rows[0])]
    formatted.append("  ".join("─" * w for w in col_widths))
    for row in rows[1:]:
        formatted.append(format_row(row))
    return "\n".join(formatted)


def _clean_summary_line(line: str, max_len: int = 65) -> str:
    """Helper to clean and truncate a single-line summary from thinking/waiting blocks."""
    line = re.sub(r"^(?:\d+[\.\)]|[-*•])\s+", "", line.strip())
    line = line.replace("`", "").replace("**", "").replace("*", "").replace("_", "")
    line = " ".join(line.split()).strip()
    if not line:
        return ""
    if len(line) > max_len:
        line = line[:max_len].rstrip()
        if not line.endswith("..."):
            line += "..."
    return line


def extract_transient_status(text: str) -> Optional[str]:
    """
    Extracts a clean, single-line ephemeral status message for Telegram live updates
    when an agent is in a waiting or thinking process.
    Returns None if no internal waiting or thinking process is detected.
    """
    if not text:
        return None

    # 1. Reactive waiting block (<WAITING_FOR_MESSAGES>)
    m_wait = RE_WAITING_BLOCK.search(text)
    if m_wait:
        body = m_wait.group(1).strip()
        lines = [line.strip() for line in body.splitlines() if line.strip()]
        summary = ""
        for line in lines:
            if re.match(r"^Thinking Process:?", line, re.IGNORECASE):
                continue
            cleaned = _clean_summary_line(line)
            if cleaned:
                summary = cleaned
                break
        if not summary:
            summary = "menunggu proses latar belakang..."
        elif not summary.endswith("..."):
            summary += "..."
        return f"⏳ Menunggu proses: {summary}"

    # 2. Model reasoning (<thinking>, <thought>, <think>)
    m_think = RE_THINKING_BLOCK.search(text)
    if m_think:
        body = m_think.group(1).strip()
        lines = [line.strip() for line in body.splitlines() if line.strip()]
        summary = ""
        for line in lines:
            if re.match(r"^Thinking Process:?", line, re.IGNORECASE):
                continue
            cleaned = _clean_summary_line(line)
            if cleaned:
                summary = cleaned
                break
        if not summary:
            summary = "menganalisis langkah selanjutnya..."
        elif not summary.endswith("..."):
            summary += "..."
        return f"💭 Berpikir: {summary}"

    # 3. Standalone Thinking Process: block
    m_stand = RE_STANDALONE_THINKING.search(text)
    if m_stand:
        body = m_stand.group(1).strip()
        lines = [line.strip() for line in body.splitlines() if line.strip()]
        summary = ""
        for line in lines:
            cleaned = _clean_summary_line(line)
            if cleaned:
                summary = cleaned
                break
        if summary:
            if not summary.endswith("..."):
                summary += "..."
            return f"💭 Berpikir: {summary}"

    return None


def _strip_stray_closing_tag(pattern: re.Pattern[str], text: str) -> str:
    def repl(m: re.Match[str]) -> str:
        start, end = m.span()
        at_start = start == 0 or text[start - 1] in ("\r", "\n")
        at_end = end == len(text) or text[end] in ("\r", "\n")
        if at_start or at_end:
            return ""
        return " "

    return pattern.sub(repl, text)


def _clean_stray_closing_context(text: str) -> str:
    return _strip_stray_closing_tag(RE_CONTEXT_STRAY_CLOSING, text)


def _clean_stray_closing_reply_context(text: str) -> str:
    return _strip_stray_closing_tag(RE_REPLY_CONTEXT_STRAY_CLOSING, text)


def clean_agent_response(text: str) -> str:
    """
    Strips internal assistant tags (e.g. <WAITING_FOR_MESSAGES>, <thinking>, <thought>, <think>),
    context envelopes (<context ... />), reply context (<reply_context>...</reply_context>),
    and thinking process blocks so internal assistant reasoning, reactive waiting blocks,
    or internal envelopes never leak to Telegram chat.
    Markdown fenced code blocks are protected during sanitization so envelope syntax
    in code examples remains intact.
    """
    if not text:
        return ""

    nonce = uuid.uuid4().hex
    code_blocks: list[str] = []

    def mask_code_block(m: re.Match[str]) -> str:
        idx = len(code_blocks)
        code_blocks.append(m.group(0))
        return f"\x00CB_{nonce}_{idx}\x00"

    text = RE_FENCED_CODE_BLOCK.sub(mask_code_block, text)
    text = RE_REPLY_CONTEXT_BLOCK.sub("", text)
    text = RE_REPLY_CONTEXT_OPENING.sub("", text)
    text = RE_REPLY_CONTEXT_UNCLOSED.sub("", text)

    for pat in RE_INTERNAL_TAGS:
        text = pat.sub("", text)
    text = _clean_stray_closing_context(text)
    text = _clean_stray_closing_reply_context(text)
    text = re.sub(r"\n{3,}", "\n\n", text)

    for idx, block in enumerate(code_blocks):
        text = text.replace(f"\x00CB_{nonce}_{idx}\x00", block)

    return text.strip()


def repair_telegram_html(text: str) -> str:
    """
    Ensures HTML tags are strictly balanced, properly nested,
    and valid for the Telegram Bot API.
    - Closes any unclosed tags at EOF.
    - Fixes mismatched/overlapping tags (e.g. <b><i></b></i> -> <b><i></i></b><i></i>).
    - Drops stray closing tags that have no matching open tag.
    - Escapes any tags not supported by Telegram.
    """
    if not text:
        return ""

    pos = 0
    stack: list[tuple[str, str]] = []  # (tag_name, full_start_tag)
    output: list[str] = []

    for m in RE_HTML_TAG.finditer(text):
        start_idx, end_idx = m.span()
        if start_idx > pos:
            output.append(text[pos:start_idx])
        pos = end_idx

        raw_tag = m.group(1)
        tag_name = m.group(2).lower()
        is_closing = raw_tag.startswith("</")

        if tag_name not in ALLOWED_TELEGRAM_HTML_TAGS:
            output.append(html.escape(raw_tag))
            continue

        if not is_closing:
            stack.append((tag_name, raw_tag))
            output.append(raw_tag)
        else:
            tag_indices = [i for i, (t, _) in enumerate(stack) if t == tag_name]
            if not tag_indices:
                # Stray closing tag with no open tag -> drop it
                continue
            idx = tag_indices[-1]
            reopen: list[tuple[str, str]] = []
            while len(stack) - 1 > idx:
                inter_tag, inter_start = stack.pop()
                output.append(f"</{inter_tag}>")
                reopen.append((inter_tag, inter_start))
            stack.pop()
            output.append(f"</{tag_name}>")
            for inter_tag, inter_start in reversed(reopen):
                stack.append((inter_tag, inter_start))
                output.append(inter_start)

    if pos < len(text):
        output.append(text[pos:])

    while stack:
        tag_name, _ = stack.pop()
        output.append(f"</{tag_name}>")

    return "".join(output)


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

    # 6. Bullet lists (- item or * item) -> • item
    # Processed before bold/italic so asterisks in bullet markers are not misinterpreted as italic
    text = RE_BULLET.sub(r"\1• ", text)

    # 7. Headers: # Header -> <b>Header</b>
    text = RE_HEADER.sub(r"<b>\2</b>", text)

    # 8. Bold: **text** or __text__
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"__(.+?)__", r"<b>\1</b>", text)

    # 9. Italic: *text* and _text_ (strictly non-whitespace bounded)
    text = re.sub(r"(?<!\*)\*(?!\s)([^\*\n]+?)(?<!\s)\*(?!\*)", r"<i>\1</i>", text)
    text = re.sub(r"(?<![a-zA-Z0-9_])_(?!\s)([^_\n]+?)(?<!\s)_(?![a-zA-Z0-9_])", r"<i>\1</i>", text)

    # 10. Clickable web links: [text](http...) -> <a href="http...">text</a>
    text = RE_WEB_LINK.sub(r'<a href="\2">\1</a>', text)

    # 11. Local file/system links that Telegram doesn't support: [text](file://...) -> <code>text</code>
    text = RE_LOCAL_LINK.sub(r"<code>\1</code>", text)

    # 12. Restore inline code with HTML escaping
    for idx, code in enumerate(inline_codes):
        escaped_code = html.escape(code)
        text = text.replace(f"\x00IC_{nonce}_{idx}\x00", f"<code>{escaped_code}</code>")

    # 13. Restore code blocks with HTML escaping
    for idx, code_content in enumerate(code_blocks):
        escaped_code = html.escape(code_content)
        text = text.replace(f"\x00CB_{nonce}_{idx}\x00", f"<pre><code>{escaped_code}</code></pre>")

    # 14. Repair and strictly balance HTML tags for Telegram Bot API
    return repair_telegram_html(text)


def split_markdown_chunks(text: str, chunk_size: int = 2800) -> list[str]:
    """
    Splits markdown text cleanly across paragraph (\\n\\n) and newline (\\n)
    boundaries without breaking into chunks larger than chunk_size.
    Preserves code blocks and formatting boundaries without breaking markdown elements.
    """
    if not text or not text.strip():
        return []

    # 1. Parse top-level blocks: separating code blocks from normal text paragraphs
    raw_lines = text.split("\n")
    blocks: list[tuple[str, bool]] = []  # (content, is_code_block)
    in_code = False
    code_lines: list[str] = []
    normal_lines: list[str] = []

    def flush_normal():
        nonlocal normal_lines
        if normal_lines:
            content = "\n".join(normal_lines).strip()
            if content:
                paras = re.split(r"\n\s*\n", content)
                for p in paras:
                    p = p.strip()
                    if p:
                        blocks.append((p, False))
            normal_lines = []

    for line in raw_lines:
        stripped = line.strip()
        if stripped.startswith("```"):
            if not in_code:
                flush_normal()
                in_code = True
                code_lines = [line]
            else:
                code_lines.append(line)
                in_code = False
                blocks.append(("\n".join(code_lines), True))
                code_lines = []
        else:
            if in_code:
                code_lines.append(line)
            else:
                normal_lines.append(line)

    if in_code and code_lines:
        code_lines.append("```")
        blocks.append(("\n".join(code_lines), True))
    else:
        flush_normal()

    # 2. Assemble blocks into chunks up to chunk_size
    chunks: list[str] = []
    current_chunk = ""

    def append_sub(sub: str):
        nonlocal current_chunk
        if not sub.strip():
            return
        if len(current_chunk) + len(sub) + 2 > chunk_size:
            if current_chunk:
                chunks.append(current_chunk)
                current_chunk = ""
            if len(sub) > chunk_size:
                _split_oversized(sub)
            else:
                current_chunk = sub
        else:
            if current_chunk:
                current_chunk += "\n\n" + sub
            else:
                current_chunk = sub

    def _split_oversized(sub: str):
        lines = sub.split("\n")
        line_chunk = ""
        for line in lines:
            if len(line_chunk) + len(line) + 1 > chunk_size:
                if line_chunk:
                    chunks.append(line_chunk)
                    line_chunk = ""
                if len(line) > chunk_size:
                    for i in range(0, len(line), chunk_size):
                        chunks.append(line[i : i + chunk_size])
                else:
                    line_chunk = line
            else:
                line_chunk = (line_chunk + "\n" + line) if line_chunk else line
        if line_chunk:
            chunks.append(line_chunk)

    for block_content, is_code in blocks:
        if not is_code:
            append_sub(block_content)
        else:
            if len(current_chunk) + len(block_content) + 2 <= chunk_size:
                if current_chunk:
                    current_chunk += "\n\n" + block_content
                else:
                    current_chunk = block_content
            else:
                if current_chunk:
                    chunks.append(current_chunk)
                    current_chunk = ""
                if len(block_content) <= chunk_size:
                    current_chunk = block_content
                else:
                    c_lines = block_content.split("\n")
                    open_fence = c_lines[0]
                    m_lang = re.match(r"^```([a-zA-Z0-9_\-\+\.]*)", open_fence)
                    lang = m_lang.group(1) if m_lang else ""
                    fence_open = f"```{lang}"
                    fence_close = "```"

                    inner = (
                        c_lines[1:-1]
                        if (len(c_lines) >= 2 and c_lines[-1].strip() == "```")
                        else c_lines[1:]
                    )
                    code_sub_lines: list[str] = []
                    overhead = len(fence_open) + len(fence_close) + 2

                    for cl in inner:
                        projected = overhead + sum(len(x) + 1 for x in code_sub_lines) + len(cl)
                        if projected > chunk_size and code_sub_lines:
                            chunks.append(
                                f"{fence_open}\n" + "\n".join(code_sub_lines) + f"\n{fence_close}"
                            )
                            code_sub_lines = [cl]
                        else:
                            code_sub_lines.append(cl)

                    if code_sub_lines:
                        chunks.append(
                            f"{fence_open}\n" + "\n".join(code_sub_lines) + f"\n{fence_close}"
                        )

    if current_chunk:
        chunks.append(current_chunk)

    return chunks

