from src.formatting import (
    _char_display_width,
    _strip_md,
    markdown_to_telegram_html,
    render_markdown_table_box,
)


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


def test_strip_md_inline_formatting():
    assert _strip_md("**bold**") == "bold"
    assert _strip_md("__bold__") == "bold"
    assert _strip_md("*italic*") == "italic"
    assert _strip_md("_italic_") == "italic"
    assert _strip_md("~~strike~~") == "strike"
    assert _strip_md("`inline_code`") == "inline_code"
    assert _strip_md("[link title](https://example.com)") == "link title"
    assert _strip_md("var_name_with_underscores") == "var_name_with_underscores"
    assert _strip_md("2 * 3 * 4") == "2 * 3 * 4"
    assert _strip_md("") == ""


def test_char_display_width_ascii_and_unicode():
    assert _char_display_width("") == 0
    assert _char_display_width("abc") == 3
    # East asian wide characters (CJK) count as 2
    assert _char_display_width("你好") == 4
    # Emojis count as 2
    assert _char_display_width("⚡") == 2
    assert _char_display_width("🚀 Fast") == 7  # 2 + 1 + 4
    # Strips markdown before calculating width
    assert _char_display_width("**bold**") == 4
    assert _char_display_width("`code`") == 4


def test_table_with_plain_text():
    table_lines = [
        "| ID | Name | Role |",
        "| --- | --- | --- |",
        "| 1 | Alice | Admin |",
        "| 2 | Bob | User |",
    ]
    box = render_markdown_table_box(table_lines)
    lines = box.split("\n")
    assert len(lines) == 4  # Header, separator, 2 data rows
    assert "─" in lines[1]
    assert "ID  Name   Role " in lines[0]
    assert "──  ─────  ─────" in lines[1]
    assert "1   Alice  Admin" in lines[2]
    assert "2   Bob    User " in lines[3]


def test_table_with_inline_markdown():
    table_lines = [
        "| **Feature** | `Status` | Note |",
        "| :--- | :--- | :--- |",
        "| Table | `OK` | Working |",
        "| Media | **Done** | Complete |",
    ]
    box = render_markdown_table_box(table_lines)
    lines = box.split("\n")
    # Tags should be stripped in the box table output
    assert "**" not in box
    assert "`" not in box
    # Column widths align on stripped content
    assert "Feature  Status  Note    " in lines[0]
    assert "───────  ──────  ────────" in lines[1]
    assert "Table    OK      Working " in lines[2]
    assert "Media    Done    Complete" in lines[3]


def test_table_with_emojis_and_cjk():
    table_lines = [
        "| Item | Status | Detail |",
        "| :--- | :--- | :--- |",
        "| 🚀 Fast | ✅ Ready | 日本語 |",
        "| ⚡ Zap | ❌ Stop | 한국어 |",
    ]
    box = render_markdown_table_box(table_lines)
    lines = box.split("\n")
    # All rendered lines must have the exact same visual display width
    widths = [_char_display_width(line) for line in lines]
    assert len(set(widths)) == 1, f"Lines have unequal display widths: {widths}"
    assert "🚀 Fast" in lines[2]
    assert "✅ Ready" in lines[2]
    assert "日本語" in lines[2]


def test_table_malformed_fallback():
    # Missing separator row -> return original text unchanged
    malformed = [
        "| Col 1 | Col 2 |",
        "| Val 1 | Val 2 |",
    ]
    assert render_markdown_table_box(malformed) == "\n".join(malformed)

    # Empty table lines
    assert render_markdown_table_box([]) == ""


def test_table_with_escaped_pipe_and_empty_cells():
    table_lines = [
        "| Col 1 | Col 2 |",
        "| --- | --- |",
        r"| `a \| b` | |",
        "| | end |",
    ]
    box = render_markdown_table_box(table_lines)
    lines = box.split("\n")
    assert len(lines) == 4
    assert "a | b" in lines[2]
    assert "end" in lines[3]


def test_markdown_to_telegram_html_table_integration():
    text = (
        "Here is the summary:\n"
        "| Name | Age |\n"
        "| :--- | :--- |\n"
        "| Alice | 30 |\n"
        "| Bob <br> | 25 |\n"
        "\nAll done!"
    )
    html_output = markdown_to_telegram_html(text)
    assert "<pre><code>" in html_output
    assert "</code></pre>" in html_output
    assert "Alice" in html_output
    assert "─────" in html_output
    # HTML entities in table cells must be escaped inside pre/code
    assert "&lt;br&gt;" in html_output
    assert "<br>" not in html_output
    assert "Here is the summary:" in html_output
    assert "All done!" in html_output


def test_markdown_to_telegram_html_table_in_fenced_code_untouched():
    raw_table = "| Col 1 | Col 2 |\n| --- | --- |\n| Val 1 | Val 2 |"
    text = f"```markdown\n{raw_table}\n```"
    html_output = markdown_to_telegram_html(text)
    assert "<pre><code>" in html_output
    # The literal pipe table should remain inside the code block without box conversion
    assert "| Col 1 | Col 2 |" in html_output
    assert "─" not in html_output


def test_expandable_blockquote_with_marker():
    text = "> [!EXPANDABLE]\n> First line\n> Second line"
    html_output = markdown_to_telegram_html(text)
    assert html_output.startswith("<blockquote expandable>")
    assert html_output.rstrip().endswith("</blockquote>")
    assert "First line\nSecond line" in html_output
    assert "[!EXPANDABLE]" not in html_output


def test_expandable_blockquote_case_insensitive_and_inline_title():
    text = "> [!expandable] Performance Metrics\n> CPU: 12%\n> Memory: 45%"
    html_output = markdown_to_telegram_html(text)
    assert "<blockquote expandable>" in html_output
    assert "Performance Metrics\nCPU: 12%\nMemory: 45%" in html_output
    assert "[!expandable]" not in html_output


def test_expandable_blockquote_long():
    lines = [f"> Line {i}" for i in range(1, 6)]
    text = "\n".join(lines)
    html_output = markdown_to_telegram_html(text)
    assert "<blockquote expandable>" in html_output
    assert "Line 1\nLine 2\nLine 3\nLine 4\nLine 5" in html_output


def test_normal_blockquote_short_not_expandable():
    # Exactly 4 lines without marker should NOT be expandable
    lines = [f"> Line {i}" for i in range(1, 5)]
    text = "\n".join(lines)
    html_output = markdown_to_telegram_html(text)
    assert "<blockquote expandable>" not in html_output
    assert "<blockquote>" in html_output
    assert "Line 1\nLine 2\nLine 3\nLine 4" in html_output


def test_expandable_blockquote_with_markdown_formatting():
    text = (
        "> [!EXPANDABLE]\n"
        "> Result is **success**\n"
        "> See `config.json`"
    )
    html_output = markdown_to_telegram_html(text)
    assert "<blockquote expandable>" in html_output
    assert "<b>success</b>" in html_output
    assert "<code>config.json</code>" in html_output


def test_table_with_pipes_in_inline_code():
    table_lines = [
        "| Command | Description |",
        "| --- | --- |",
        "| `cat file | grep text` | Pipeline |",
        "| `a || b` | Logical OR |",
    ]
    box = render_markdown_table_box(table_lines)
    lines = box.split("\n")
    assert len(lines) == 4
    # Columns must remain 2, not split into 3 or 4
    assert "cat file | grep text  Pipeline  " in lines[2]
    assert "a || b                Logical OR" in lines[3]


def test_table_with_escaped_pipe_without_trailing_pipe():
    table_lines = [
        "| Col 1 | Col 2",
        "| --- | ---",
        r"| Val 1 | End with pipe \|",
    ]
    box = render_markdown_table_box(table_lines)
    lines = box.split("\n")
    assert len(lines) == 3
    # The escaped pipe at the end must NOT be stripped or truncated to '\'
    assert "End with pipe |" in lines[2]
    assert "\\" not in lines[2]


def test_table_data_row_with_dashes_not_swallowed():
    table_lines = [
        "| Col 1 | Col 2 |",
        "| --- | --- |",
        "| --- | |",
        "| A | B |",
    ]
    box = render_markdown_table_box(table_lines)
    lines = box.split("\n")
    # 1 header, 1 separator, and 2 data rows (4 lines total)
    assert len(lines) == 4
    assert "---" in lines[2]
    assert "A" in lines[3]


def test_table_delimiter_with_empty_cell_rejected():
    table_lines = [
        "| Col 1 | Col 2 |",
        "| --- | |",
        "| Val 1 | Val 2 |",
    ]
    # Incomplete delimiter line must cause fallback to raw markdown
    assert render_markdown_table_box(table_lines) == "\n".join(table_lines)


def test_links_with_parentheses_in_url():
    url = "https://en.wikipedia.org/wiki/Python_(programming_language)"
    text = f"Read [Python]({url}) for details."
    assert _strip_md(f"[Python]({url})") == "Python"
    html_output = markdown_to_telegram_html(text)
    assert f'<a href="{url}">Python</a>' in html_output
    assert 'Python</a>)' not in html_output


def test_expandable_blockquote_with_colon():
    text = "> [!EXPANDABLE]: Overview\n> First item\n> Second item"
    html_output = markdown_to_telegram_html(text)
    assert "<blockquote expandable>" in html_output
    assert "Overview\nFirst item\nSecond item" in html_output
    assert "[!EXPANDABLE]" not in html_output
    assert ": Overview" not in html_output


def test_expandable_blockquote_bullet_conversion():
    text = "> - item 1\n> - item 2"
    html_output = markdown_to_telegram_html(text)
    assert "• item 1" in html_output
    assert "• item 2" in html_output

