import html
import re

def markdown_to_telegram_html(text: str) -> str:
    """
    Converts standard Markdown (output by LLMs) to Telegram-supported HTML.
    """
    if not text:
        return ""

    code_blocks = []
    def save_code_block(m):
        code_blocks.append(m.group(0))
        return f"%%CODE_BLOCK_{len(code_blocks)-1}%%"

    # Fenced code blocks ```lang ... ```
    text = re.sub(r"```(?:[a-zA-Z0-9_\-\+\.]+)?\n?([\s\S]*?)```", save_code_block, text)

    # Inline code `...`
    inline_codes = []
    def save_inline_code(m):
        inline_codes.append(m.group(1))
        return f"%%INLINE_CODE_{len(inline_codes)-1}%%"
    text = re.sub(r"`([^`\n]+)`", save_inline_code, text)

    # Escape HTML entities in general text
    text = html.escape(text)

    # Bold: **text** or __text__
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"__(.+?)__", r"<b>\1</b>", text)

    # Italic: *text*
    text = re.sub(r"(?<!\*)\*([^\*\n]+)\*(?!\*)", r"<i>\1</i>", text)

    # Headers: # Header -> <b>Header</b>
    text = re.sub(r"^(#{1,6})\s+(.+)$", r"<b>\2</b>", text, flags=re.MULTILINE)

    # Bullet lists (- item or * item) -> • item
    text = re.sub(r"^[\*\-]\s+", r"• ", text, flags=re.MULTILINE)

    # Clickable web links: [text](http...) -> <a href="http...">text</a>
    text = re.sub(r"\[([^\]]+)\]\((https?://[^\s\)]+)\)", r'<a href="\2">\1</a>', text)

    # Local file/system links that Telegram doesn't support: [text](file://...) -> <code>text</code>
    text = re.sub(r"\[([^\]]+)\]\((?:file|conversation)://[^\s\)]+\)", r'<code>\1</code>', text)

    # Restore inline code with HTML escaping
    for idx, code in enumerate(inline_codes):
        escaped_code = html.escape(code)
        text = text.replace(f"%%INLINE_CODE_{idx}%%", f"<code>{escaped_code}</code>")

    # Restore code blocks with HTML escaping
    for idx, block in enumerate(code_blocks):
        m = re.match(r"```(?:[a-zA-Z0-9_\-\+\.]+)?\n?([\s\S]*?)```", block)
        code_content = m.group(1) if m else block
        escaped_code = html.escape(code_content)
        text = text.replace(f"%%CODE_BLOCK_{idx}%%", f"<pre><code>{escaped_code}</code></pre>")

    return text
