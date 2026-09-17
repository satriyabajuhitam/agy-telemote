from src.formatting import markdown_to_telegram_html

def test_markdown_bold_and_italic():
    text = "Here is **bold** text and *italic* text."
    html = markdown_to_telegram_html(text)
    assert "<b>bold</b>" in html
    assert "<i>italic</i>" in html

def test_markdown_code_block_preserved_and_escaped():
    text = "Check this code:\n```python\ndef test(x):\n    return x < 10\n```"
    html = markdown_to_telegram_html(text)
    assert "<pre><code>" in html
    assert "&lt;" in html  # verify < is escaped inside code block
    assert "def test(x):" in html

def test_markdown_inline_code():
    text = "Use `kill -9 <pid>` to stop."
    html = markdown_to_telegram_html(text)
    assert "<code>kill -9 &lt;pid&gt;</code>" in html

def test_markdown_header_conversion():
    text = "# Main Header\n## Sub Header"
    html = markdown_to_telegram_html(text)
    assert "<b>Main Header</b>" in html
    assert "<b>Sub Header</b>" in html

def test_markdown_blockquote():
    text = "> This is a quote"
    html = markdown_to_telegram_html(text)
    assert "<blockquote>This is a quote</blockquote>" in html

def test_markdown_bullet_points():
    text = "- item 1\n* item 2"
    html = markdown_to_telegram_html(text)
    assert "• item 1" in html
    assert "• item 2" in html
