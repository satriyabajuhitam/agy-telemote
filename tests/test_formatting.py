import ast
from pathlib import Path

from src.formatting import (
    _char_display_width,
    _strip_md,
    clean_agent_response,
    extract_transient_status,
    markdown_to_telegram_html,
    render_markdown_table_box,
    repair_telegram_html,
    split_markdown_chunks,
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
    text = "> [!EXPANDABLE]\n> Result is **success**\n> See `config.json`"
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
    assert "Python</a>)" not in html_output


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


def test_clean_agent_response():
    # Only waiting marker
    raw1 = "<WAITING_FOR_MESSAGES>\nThinking Process:\n1. Task is running.\n</WAITING_FOR_MESSAGES>"
    assert clean_agent_response(raw1) == ""

    # Real text preceding waiting marker
    raw2 = (
        "Starting task now.\n\n<WAITING_FOR_MESSAGES>\nWait for subagent.\n</WAITING_FOR_MESSAGES>"
    )
    assert clean_agent_response(raw2) == "Starting task now."

    # Thinking tags
    raw3 = "<thinking>Internal chain of thought</thinking>\nHere is your solution."
    assert clean_agent_response(raw3) == "Here is your solution."

    raw4 = "<thought>\nPlanning next action\n</thought>All done!"
    assert clean_agent_response(raw4) == "All done!"

    # Unclosed tag at end of string
    raw5 = "Wait...\n<WAITING_FOR_MESSAGES>\nBackground job"
    assert clean_agent_response(raw5) == "Wait..."


def test_clean_agent_response_ECHO_01_self_closing():
    raw = (
        '<context source="telegram" sender="@alice" chat_type="supergroup" topic="General" message_id="101" />\n'
        "Here is the implementation plan you requested:\n"
        "- Step 1: Initialize database"
    )
    expected = "Here is the implementation plan you requested:\n- Step 1: Initialize database"
    assert clean_agent_response(raw) == expected

    multiline_raw = (
        '<context\n'
        '    source="telegram"\n'
        '    sender="@carol"\n'
        '    chat_type="private"\n'
        '    message_id="500"\n'
        '/>\n'
        "All tests passed."
    )
    assert clean_agent_response(multiline_raw) == "All tests passed."


def test_clean_agent_response_ECHO_02_paired_block():
    raw = (
        '<context source="telegram">\n'
        "sender=@bob chat_type=supergroup\n"
        "</context>\n"
        "The deployment completed successfully."
    )
    expected = "The deployment completed successfully."
    assert clean_agent_response(raw) == expected

    stray_closing = "Task completed.</context>"
    assert clean_agent_response(stray_closing) == "Task completed."


def test_clean_agent_response_ECHO_03_multiline_whitespace():
    multiline_self_closing = (
        "<context\n"
        '    source="telegram"\n'
        '    sender="@carol"\n'
        '    chat_type="private"\n'
        '    message_id="500"\n'
        "/>\n"
        "All tests passed."
    )
    assert clean_agent_response(multiline_self_closing) == "All tests passed."

    multiline_spaced_closing = (
        "<context\n"
        '    source = "telegram"\n'
        '    sender = "@carol"\n'
        '    chat_type = "private"\n'
        '    message_id = "500"\n'
        "/ >\n"
        "All tests passed."
    )
    assert clean_agent_response(multiline_spaced_closing) == "All tests passed."

    multiline_paired = (
        "<context\n"
        '    source="telegram"\n'
        '    sender="@bob"\n'
        ">\n"
        "sender=@bob chat_type=supergroup\n"
        "</context>\n"
        "The deployment completed successfully."
    )
    assert clean_agent_response(multiline_paired) == "The deployment completed successfully."


def test_clean_agent_response_reply_context_ECHO_04():
    raw = (
        '<reply_context id="101" sender="@alice">\n'
        "def calculate_total(): return items[0]\n"
        "</reply_context>\n"
        "I have fixed the indexing issue by checking if items is non-empty first."
    )
    expected = "I have fixed the indexing issue by checking if items is non-empty first."
    assert clean_agent_response(raw) == expected

    raw_trailing = (
        "I have fixed the indexing issue by checking if items is non-empty first.\n"
        '<reply_context id="101" sender="@alice">\n'
        "def calculate_total(): return items[0]\n"
        "</reply_context>"
    )
    assert clean_agent_response(raw_trailing) == expected

    raw_middle = (
        "First sentence.\n\n"
        '<reply_context id="101" sender="@alice">\n'
        "def calculate_total(): return items[0]\n"
        "</reply_context>\n\n"
        "Second sentence."
    )
    assert clean_agent_response(raw_middle) == "First sentence.\n\nSecond sentence."

    raw_pure = (
        '<reply_context id="101" sender="@alice">\n'
        "def calculate_total(): return items[0]\n"
        "</reply_context>"
    )
    assert clean_agent_response(raw_pure) == ""


def test_clean_agent_response_reply_context_ECHO_06_multiline():
    multiline_raw = (
        "<reply_context\n"
        '    id="101"\n'
        '    sender="@alice"\n'
        ">\n"
        "def calculate_total(): return items[0]\n"
        "</reply_context>\n"
        "Operation completed successfully."
    )
    expected = "Operation completed successfully."
    assert clean_agent_response(multiline_raw) == expected

    multiline_spacing = (
        "<reply_context\n"
        '    id  =  "101"\n'
        '    sender  =  "@alice"\n'
        '    topic="Dev"\n'
        " >\n"
        "def calculate_total(): return items[0]\n"
        "</reply_context>\n"
        "Operation completed successfully."
    )
    assert clean_agent_response(multiline_spacing) == expected

    multiline_closing = (
        "<reply_context\n"
        '    id="101"\n'
        '    sender="@alice"\n'
        ">\n"
        "def calculate_total(): return items[0]\n"
        "</  reply_context  >\n"
        "Operation completed successfully."
    )
    assert clean_agent_response(multiline_closing) == expected

    case_insensitive = (
        "<REPLY_CONTEXT\n"
        '    id="101"\n'
        '    sender="@alice"\n'
        ">\n"
        "def calculate_total(): return items[0]\n"
        "</REPLY_CONTEXT>\n"
        "Operation completed successfully."
    )
    assert clean_agent_response(case_insensitive) == expected

    multiple_blocks = (
        '<reply_context id="101">\n'
        "quoted 1\n"
        "</reply_context>\n"
        "Message body.\n"
        '<reply_context id="102">\n'
        "quoted 2\n"
        "</reply_context>"
    )
    assert clean_agent_response(multiple_blocks) == "Message body."


def test_clean_agent_response_reply_context_regex_export():
    from src.formatting import RE_REPLY_CONTEXT_BLOCK

    sample = '<reply_context id="101">\ncode\n</reply_context>'
    match = RE_REPLY_CONTEXT_BLOCK.search(sample)
    assert match is not None
    assert match.group(0) == sample


def test_code_block_and_stray_reply_tags_ECHO_05_fenced_code_disambiguation():
    raw_with_fenced_code = (
        "Here is how the gateway passes quoted messages:\n"
        "```xml\n"
        '<reply_context id="101" sender="@alice">\n'
        "quoted text\n"
        "</reply_context>\n"
        "```\n"
        "This provides context to the agent."
    )
    expected = (
        "Here is how the gateway passes quoted messages:\n"
        "```xml\n"
        '<reply_context id="101" sender="@alice">\n'
        "quoted text\n"
        "</reply_context>\n"
        "```\n"
        "This provides context to the agent."
    )
    assert clean_agent_response(raw_with_fenced_code) == expected

    raw_with_top_level_and_code = (
        '<reply_context id="999" sender="@mallory">\n'
        "echoed text outside code block\n"
        "</reply_context>\n"
        "Here is how the gateway passes quoted messages:\n"
        "```xml\n"
        '<reply_context id="101" sender="@alice">\n'
        "quoted text\n"
        "</reply_context>\n"
        "```\n"
        "This provides context to the agent."
    )
    assert clean_agent_response(raw_with_top_level_and_code) == expected

    raw_without_lang = (
        "Example:\n"
        "```\n"
        '<reply_context id="101" sender="@alice">quoted text</reply_context>\n'
        "```"
    )
    expected_without_lang = (
        "Example:\n"
        "```\n"
        '<reply_context id="101" sender="@alice">quoted text</reply_context>\n'
        "```"
    )
    assert clean_agent_response(raw_without_lang) == expected_without_lang

    raw_4_backticks = (
        "Example with 4 backticks:\n"
        "````xml\n"
        '<reply_context id="101" sender="@alice">quoted text</reply_context>\n'
        "````"
    )
    assert clean_agent_response(raw_4_backticks) == raw_4_backticks

    raw_tildes = (
        "Example with tildes:\n"
        "~~~xml\n"
        '<reply_context id="101" sender="@alice">quoted text</reply_context>\n'
        "~~~"
    )
    assert clean_agent_response(raw_tildes) == raw_tildes

    stray_inside_and_outside_code = (
        "</reply_context>\n"
        "Here is the reference format:\n"
        "```xml\n"
        "</reply_context>\n"
        "```\n\n"
        "</reply_context>\n\n"
        "All tags sanitized."
    )
    expected_stray_code = (
        "Here is the reference format:\n"
        "```xml\n"
        "</reply_context>\n"
        "```\n\n"
        "All tags sanitized."
    )
    assert clean_agent_response(stray_inside_and_outside_code) == expected_stray_code

    unclosed_inside_code = (
        "```xml\n"
        '<reply_context id="101" sender="@alice">\n'
        "```\n"
        "Follow the documentation."
    )
    assert clean_agent_response(unclosed_inside_code) == unclosed_inside_code


def test_code_block_and_stray_reply_tags_ERR_08_stray_closing_and_unclosed():
    middle_stray = "Previous message was delivered. </reply_context> Here is the next update."
    assert clean_agent_response(middle_stray) == "Previous message was delivered. Here is the next update."

    whitespace_stray = "Error log processed. </ reply_context > System running."
    assert clean_agent_response(whitespace_stray) == "Error log processed. System running."

    leading_and_trailing_stray = "</reply_context> Starting task now. </reply_context>\nAll done."
    assert clean_agent_response(leading_and_trailing_stray) == "Starting task now.\nAll done."

    newline_surrounded_stray = "Paragraph one.\n\n</reply_context>\n\nParagraph two."
    assert clean_agent_response(newline_surrounded_stray) == "Paragraph one.\n\nParagraph two."

    sentence_stray = "Task completed.</reply_context> Next task."
    assert clean_agent_response(sentence_stray) == "Task completed. Next task."

    consecutive_stray = "Hello </reply_context> </reply_context> world"
    assert clean_agent_response(consecutive_stray) == "Hello world"

    glued_stray = "Word1</reply_context>Word2"
    assert clean_agent_response(glued_stray) == "Word1 Word2"

    pure_stray = "   </reply_context>   "
    assert clean_agent_response(pure_stray) == ""

    unclosed_with_attributes = (
        '<reply_context id="101" sender="@alice">\n'
        "Here is the implementation plan you requested:\n"
        "- Step 1: Initialize database"
    )
    expected_unclosed = "Here is the implementation plan you requested:\n- Step 1: Initialize database"
    assert clean_agent_response(unclosed_with_attributes) == expected_unclosed

    unclosed_simple = (
        '<reply_context id="101">\n'
        "Here is the implementation plan you requested:\n"
        "- Step 1: Initialize database"
    )
    assert clean_agent_response(unclosed_simple) == expected_unclosed

    unclosed_same_line = '<reply_context id="101">Here is the quick fix.'
    assert clean_agent_response(unclosed_same_line) == "Here is the quick fix."

    unclosed_multiline = (
        "<reply_context\n"
        '    id="101"\n'
        '    sender="@alice"\n'
        ">\n"
        "Here is the implementation plan you requested:\n"
        "- Step 1: Initialize database"
    )
    assert clean_agent_response(unclosed_multiline) == expected_unclosed

    case_insensitive_stray = "Completed. </REPLY_CONTEXT> Next."
    assert clean_agent_response(case_insensitive_stray) == "Completed. Next."

    case_insensitive_unclosed = (
        '<REPLY_CONTEXT id="101">\n'
        "Here is the implementation plan you requested:\n"
        "- Step 1: Initialize database"
    )
    assert clean_agent_response(case_insensitive_unclosed) == expected_unclosed

    unclosed_before_closed = (
        '<reply_context id="101">\n'
        "Here is my explanation of the bug.\n"
        '<reply_context id="102">\n'
        "some quoted code\n"
        "</reply_context>\n"
        "And here is the fix."
    )
    expected_unclosed_before_closed = (
        "Here is my explanation of the bug.\n\nAnd here is the fix."
    )
    assert clean_agent_response(unclosed_before_closed) == expected_unclosed_before_closed

    multiple_unclosed_before_closed = (
        '<reply_context id="101">\n'
        '<reply_context id="102">\n'
        "Conversational text between tags.\n"
        '<reply_context id="103">\n'
        "quoted code\n"
        "</reply_context>\n"
        "Final remarks."
    )
    expected_multiple_unclosed = "Conversational text between tags.\n\nFinal remarks."
    assert clean_agent_response(multiple_unclosed_before_closed) == expected_multiple_unclosed

    self_closing_pure = '<reply_context id="101" sender="@alice" />'
    assert clean_agent_response(self_closing_pure) == ""

    self_closing_multiline = (
        "Start.\n"
        '<reply_context id="101" sender="@alice" />\n'
        "End."
    )
    assert clean_agent_response(self_closing_multiline) == "Start.\n\nEnd."

    spaced_stray = "System ready. < / reply_context > All components active."
    assert clean_agent_response(spaced_stray) == "System ready. All components active."

    for sample in (
        middle_stray,
        whitespace_stray,
        leading_and_trailing_stray,
        newline_surrounded_stray,
        sentence_stray,
        unclosed_with_attributes,
        unclosed_simple,
        unclosed_same_line,
        unclosed_multiline,
        pure_stray,
        unclosed_before_closed,
        multiple_unclosed_before_closed,
        self_closing_pure,
        self_closing_multiline,
        spaced_stray,
    ):
        first_pass = clean_agent_response(sample)
        second_pass = clean_agent_response(first_pass)
        assert second_pass == first_pass
        assert clean_agent_response(second_pass) == first_pass


def test_code_block_and_stray_reply_tags_regex_export():
    from src.formatting import RE_REPLY_CONTEXT_STRAY_CLOSING

    assert RE_REPLY_CONTEXT_STRAY_CLOSING.search("</reply_context>") is not None
    assert RE_REPLY_CONTEXT_STRAY_CLOSING.search("</ reply_context >") is not None
    assert RE_REPLY_CONTEXT_STRAY_CLOSING.search("< / reply_context >") is not None
    assert RE_REPLY_CONTEXT_STRAY_CLOSING.search("</REPLY_CONTEXT>") is not None


def test_clean_agent_response_ERR_02_stray_and_malformed_boundaries():
    middle_stray = "Previous message was delivered. </context> Here is the next update."
    assert clean_agent_response(middle_stray) == "Previous message was delivered. Here is the next update."

    whitespace_stray = "Error log processed. </ context > System running."
    assert clean_agent_response(whitespace_stray) == "Error log processed. System running."

    leading_and_trailing_stray = "</context> Starting task now. </context>\nAll done."
    assert clean_agent_response(leading_and_trailing_stray) == "Starting task now.\nAll done."

    unclosed_paired_tag = (
        '<context source="telegram" sender="@alice">\n'
        "Here is the implementation plan you requested:\n"
        "- Step 1: Initialize database"
    )
    expected_unclosed = "Here is the implementation plan you requested:\n- Step 1: Initialize database"
    assert clean_agent_response(unclosed_paired_tag) == expected_unclosed

    unclosed_fragment = (
        '<context source="telegram"\n'
        "Here is the implementation plan you requested:\n"
        "- Step 1: Initialize database"
    )
    assert clean_agent_response(unclosed_fragment) == expected_unclosed

    multiline_unclosed_fragment = (
        "<context\n"
        '    source="telegram"\n'
        '    sender="@carol"\n'
        "Here is the implementation plan you requested:\n"
        "- Step 1: Initialize database"
    )
    assert clean_agent_response(multiline_unclosed_fragment) == expected_unclosed

    newline_surrounded_stray = "Paragraph one.\n\n</context>\n\nParagraph two."
    assert clean_agent_response(newline_surrounded_stray) == "Paragraph one.\n\nParagraph two."

    sentence_stray = "Task completed.</context> Next task."
    assert clean_agent_response(sentence_stray) == "Task completed. Next task."

    consecutive_stray = "Hello </context> </context> world"
    assert clean_agent_response(consecutive_stray) == "Hello world"

    glued_stray = "Word1</context>Word2"
    assert clean_agent_response(glued_stray) == "Word1 Word2"

    multiline_unclosed_complex = (
        "<context\n"
        '    source="telegram"\n'
        '    metadata={"foo": "bar"}\n'
        '    extra="test"\n'
        "Here is the implementation plan you requested:\n"
        "- Step 1: Initialize database"
    )
    assert clean_agent_response(multiline_unclosed_complex) == expected_unclosed

    multiline_unclosed_colon_boolean = (
        "<context\n"
        '    source="telegram"\n'
        "    topic: general\n"
        "    is_admin\n"
        "Here is the implementation plan you requested:\n"
        "- Step 1: Initialize database"
    )
    assert clean_agent_response(multiline_unclosed_colon_boolean) == expected_unclosed


def test_clean_agent_response_EDGE_04_code_block_disambiguation():
    raw_with_fenced_code = (
        "To inspect metadata, observe the incoming header format:\n"
        "```xml\n"
        '<context source="telegram" sender="@alice" chat_type="supergroup" topic="General" message_id="101" />\n'
        "```\n"
        "That header is injected on every turn."
    )
    expected = (
        "To inspect metadata, observe the incoming header format:\n"
        "```xml\n"
        '<context source="telegram" sender="@alice" chat_type="supergroup" topic="General" message_id="101" />\n'
        "```\n"
        "That header is injected on every turn."
    )
    assert clean_agent_response(raw_with_fenced_code) == expected

    raw_with_top_level_and_code = (
        '<context source="telegram" sender="@alice" chat_type="supergroup" topic="General" message_id="101" />\n'
        "To inspect metadata, observe the incoming header format:\n"
        "```xml\n"
        '<context source="telegram" sender="@alice" chat_type="supergroup" topic="General" message_id="101" />\n'
        "```\n"
        "That header is injected on every turn."
    )
    assert clean_agent_response(raw_with_top_level_and_code) == expected

    raw_without_lang = (
        "Example:\n"
        "```\n"
        '<context source="telegram" />\n'
        "```"
    )
    expected_without_lang = (
        "Example:\n"
        "```\n"
        '<context source="telegram" />\n'
        "```"
    )
    assert clean_agent_response(raw_without_lang) == expected_without_lang


def test_clean_agent_response_EDGE_07_pure_envelope_echo():
    raw_self_closing = (
        '<context source="telegram" sender="@alice" chat_type="supergroup" topic="General" message_id="101" />'
    )
    assert clean_agent_response(raw_self_closing) == ""

    raw_multiline = (
        "<context\n"
        '    source="telegram"\n'
        '    sender="@alice"\n'
        '    chat_type="supergroup"\n'
        '    topic="General"\n'
        '    message_id="101"\n'
        "/>"
    )
    assert clean_agent_response(raw_multiline) == ""

    raw_paired = (
        '<context source="telegram" sender="@alice">\n'
        "</context>"
    )
    assert clean_agent_response(raw_paired) == ""

    raw_with_whitespace = (
        "   \n\n"
        '<context source="telegram" sender="@alice" />\n\n  '
    )
    assert clean_agent_response(raw_with_whitespace) == ""


def test_clean_agent_response_ERR_06_idempotency_and_repeated_passes():
    # Scenario: [ERR-06] Idempotency Under Repeated Sanitization Passes
    # Agent response with echoed envelopes, thinking tags, markdown, and code blocks
    raw_response = (
        '<context source="telegram" sender="@alice" chat_type="supergroup" topic="General" message_id="101" />\n'
        "<thinking>\n"
        "1. Understand user request\n"
        "2. Formulate code solution\n"
        "</thinking>\n"
        "# Project Status & Guidelines\n\n"
        "Here is the solution with **bold text**, *italic text*, and `inline_code()`.\n\n"
        "> Important note regarding service configuration\n\n"
        "```python\n"
        "# The following context envelope is inside a code block and must be preserved:\n"
        '<context source="telegram" sender="@alice" />\n'
        "def run_job() -> bool:\n"
        '    """Returns True when job finishes."""\n'
        "    return True\n"
        "```\n\n"
        "~~~bash\n"
        "# Secondary code block with tildes\n"
        "systemctl restart telemote\n"
        "~~~\n\n"
        "- Item 1: Complete setup\n"
        "- Item 2: Verify idempotency\n\n"
        "<thought>\n"
        "Ensure no internal metadata is leaked\n"
        "</thought>\n\n"
        '<context source="telegram" sender="@bot" topic="General" />\n'
        "Closing remarks and summary."
    )

    expected_sanitized = (
        "# Project Status & Guidelines\n\n"
        "Here is the solution with **bold text**, *italic text*, and `inline_code()`.\n\n"
        "> Important note regarding service configuration\n\n"
        "```python\n"
        "# The following context envelope is inside a code block and must be preserved:\n"
        '<context source="telegram" sender="@alice" />\n'
        "def run_job() -> bool:\n"
        '    """Returns True when job finishes."""\n'
        "    return True\n"
        "```\n\n"
        "~~~bash\n"
        "# Secondary code block with tildes\n"
        "systemctl restart telemote\n"
        "~~~\n\n"
        "- Item 1: Complete setup\n"
        "- Item 2: Verify idempotency\n\n"
        "Closing remarks and summary."
    )

    # First pass strips envelopes & thinking tags
    pass1 = clean_agent_response(raw_response)
    assert pass1 == expected_sanitized

    # Second pass must produce identical string without degradation
    pass2 = clean_agent_response(pass1)
    assert pass2 == pass1

    # Third pass must remain strictly identical
    pass3 = clean_agent_response(pass2)
    assert pass3 == pass1

    # Multi-pass loop (5 consecutive passes)
    current = raw_response
    for _ in range(5):
        current = clean_agent_response(current)
    assert current == expected_sanitized

    # Resilience on pure envelope echo across repeated passes
    pure_envelope = '<context source="telegram" sender="@alice" />'
    assert clean_agent_response(clean_agent_response(pure_envelope)) == ""

    # Resilience on text containing stray context tags across repeated passes
    stray_text = "Before tag.</context>\nAfter tag."
    first_stray = clean_agent_response(stray_text)
    assert clean_agent_response(first_stray) == first_stray

    # Resilience on code block containing internal blank lines across repeated passes
    code_with_blank_lines = (
        "```python\n"
        "def func_a():\n"
        "    return 1\n\n\n"
        "def func_b():\n"
        "    return 2\n"
        "```"
    )
    first_code = clean_agent_response(code_with_blank_lines)
    assert clean_agent_response(first_code) == first_code
    assert clean_agent_response(first_code) == code_with_blank_lines

    # Resilience on standalone thinking process across repeated passes
    standalone_thinking = (
        "Thinking Process:\n"
        "1. Step A\n"
        "2. Step B\n\n"
        "Final operational response."
    )
    first_standalone = clean_agent_response(standalone_thinking)
    assert first_standalone == "Final operational response."
    assert clean_agent_response(first_standalone) == "Final operational response."

    # Resilience on empty and whitespace inputs
    assert clean_agent_response(clean_agent_response("")) == ""
    assert clean_agent_response(clean_agent_response("   \n\n  \t")) == ""


def test_compound_sanitization_idempotency():
    # Scenario: [ERR-10] Mixed Multi-Tag Reflection and Multi-Pass Sanitization Idempotency
    compound_payload = (
        '<context source="telegram" sender="@alice" chat_type="supergroup" topic="General" message_id="101" />\n'
        '<reply_context id="101" sender="@alice">\n'
        "def calculate_total(): return items[0]\n"
        "</reply_context>\n"
        "<thinking>\n"
        "1. Understand user instruction.\n"
        "2. Formulate code block demonstrating reply_context.\n"
        "</thinking>\n"
        "```python\n"
        "# Legitimate reply_context documentation block:\n"
        '<reply_context id="101" sender="@alice">\n'
        "def calculate_total(): return items[0]\n"
        "</reply_context>\n"
        "```\n\n"
        "Task complete."
    )

    expected_output = (
        "```python\n"
        "# Legitimate reply_context documentation block:\n"
        '<reply_context id="101" sender="@alice">\n'
        "def calculate_total(): return items[0]\n"
        "</reply_context>\n"
        "```\n\n"
        "Task complete."
    )

    pass1 = clean_agent_response(compound_payload)
    assert pass1 == expected_output

    pass2 = clean_agent_response(pass1)
    assert pass2 == pass1

    pass3 = clean_agent_response(pass2)
    assert pass3 == pass1
    assert clean_agent_response(clean_agent_response(clean_agent_response(compound_payload))) == expected_output

    compound_with_strays = (
        '<context source="telegram" sender="@alice" chat_type="supergroup" topic="General" message_id="101" />\n'
        "</reply_context>\n"
        '<reply_context id="101" sender="@alice">\n'
        "echoed reply content\n"
        "</reply_context>\n"
        "<thinking>\n"
        "Internal thinking trace\n"
        "</thinking>\n"
        "```python\n"
        '<reply_context id="101" sender="@alice">\n'
        "code_block_content = 42\n"
        "</reply_context>\n"
        "```\n"
        "</context>\n\n"
        "Task complete.\n"
        '<reply_context id="102"\n'
    )

    expected_with_strays = (
        "```python\n"
        '<reply_context id="101" sender="@alice">\n'
        "code_block_content = 42\n"
        "</reply_context>\n"
        "```\n\n"
        "Task complete."
    )

    stray_pass1 = clean_agent_response(compound_with_strays)
    assert stray_pass1 == expected_with_strays
    stray_pass2 = clean_agent_response(stray_pass1)
    assert stray_pass2 == stray_pass1
    stray_pass3 = clean_agent_response(stray_pass2)
    assert stray_pass3 == stray_pass1

    interleaved_payload = (
        '<context source="telegram" sender="@alice" />\n'
        "<thought>Evaluate query parameters</thought>\n"
        "Preliminary observation.\n\n"
        '<reply_context id="50">\n'
        "prior quote\n"
        "</reply_context>\n"
        "~~~bash\n"
        "# Shell script snippet with reply tag:\n"
        'echo "<reply_context>sample</reply_context>"\n'
        "~~~\n\n"
        "<think>Sanitize remaining tokens</think>\n"
        "Task complete."
    )

    expected_interleaved = (
        "Preliminary observation.\n\n"
        "~~~bash\n"
        "# Shell script snippet with reply tag:\n"
        'echo "<reply_context>sample</reply_context>"\n'
        "~~~\n\n"
        "Task complete."
    )

    inter_pass1 = clean_agent_response(interleaved_payload)
    assert inter_pass1 == expected_interleaved
    assert clean_agent_response(inter_pass1) == inter_pass1
    assert clean_agent_response(clean_agent_response(inter_pass1)) == inter_pass1

    pure_compound = (
        '<context source="telegram" sender="@alice" />\n'
        '<reply_context id="101" sender="@alice">\n'
        "echoed text\n"
        "</reply_context>\n"
        "<thinking>\n"
        "thought trace\n"
        "</thinking>\n"
        "</reply_context>\n"
        "</context>"
    )
    assert clean_agent_response(pure_compound) == ""
    assert clean_agent_response(clean_agent_response(pure_compound)) == ""


def test_repair_telegram_html():
    # 1. Overlapping mismatched tags (e.g. <b><i></b></i>)
    bad_nesting = "<b>bold <i>italic</b> still italic</i>"
    repaired = repair_telegram_html(bad_nesting)
    assert repaired == "<b>bold <i>italic</i></b><i> still italic</i>"

    # 2. Unclosed tags at EOF
    unclosed = "<b>bold <i>italic</i>"
    assert repair_telegram_html(unclosed) == "<b>bold <i>italic</i></b>"

    # 3. Stray closing tags with no open tag
    stray = "plain text</i> and more"
    assert repair_telegram_html(stray) == "plain text and more"

    # 4. Disallowed HTML tags escaped
    disallowed = "<script>alert(1)</script> <div>box</div> <b>bold</b>"
    rep = repair_telegram_html(disallowed)
    assert "&lt;script&gt;" in rep
    assert "&lt;div&gt;" in rep
    assert "<b>bold</b>" in rep


def test_markdown_bullet_and_italic_nesting_no_corruption():
    # Line starting with bullet followed by bold and italic must not have bullet asterisk eaten by italic
    text = "* 🚨 **Faktor Latensi Geografis**: Pada panggilan pertama (*cold start*), latensi mencapai ~970ms."
    html_out = markdown_to_telegram_html(text)
    assert html_out.startswith(
        "• 🚨 <b>Faktor Latensi Geografis</b>: Pada panggilan pertama (<i>cold start</i>)"
    )
    # Must not contain broken nesting like <i>🚨<b>
    assert "<i>🚨" not in html_out
    assert "<i> 🚨" not in html_out


def test_indented_bullet_conversion():
    text = "* Top level\n  * Nested level 1\n    - Nested level 2\n  + Nested level 1 plus"
    html_out = markdown_to_telegram_html(text)
    assert "• Top level" in html_out
    assert "  • Nested level 1" in html_out
    assert "    • Nested level 2" in html_out
    assert "  • Nested level 1 plus" in html_out


def test_step_94_real_world_transcript_formatting():
    # Real payload from conversation 50de8ffc-5b8b-4c9e-b5fd-bfa1b4a08a03 step 94
    text = (
        "Verifikasi langsung ke API **TypeSafe AI (Jev)** menggunakan API key di `.env` berhasil **100%** dieksekusi oleh **Agyte** dan **Cody** dengan respons kilat **~335 milidetik**.\n\n"
        "**Key Deliverables**:\n"
        "* **Konektivitas Live Terverifikasi**: Pengujian langsung via `scripts/test_typesafe_jev.py` berhasil terkoneksi ke server TypeSafe AI. Laporan lengkap diperbarui di `drafts/research/typesafe-ai-system-one-jev.md` dan artifak [typesafe-ai-system-one-jev-report.md](file:///home/agyuser/.gemini/antigravity-cli/brain/50de8ffc-5b8b-4c9e-b5fd-bfa1b4a08a03/typesafe-ai-system-one-jev-report.md).\n"
        "* **Hasil Uji Coba Triage**:\n"
        '  * Input: *"Tolong buatkan riset mendalam tentang perkembangan autonomous AI agents di 2026..."*\n'
        "  * Keputusan `primary_agent` (Choice): Terpilih **`drew`** (Confidence: `0.900`, Probabilitas: `0.93` vs Alex `0.07`).\n"
        "  * Keputusan `needs_research` (Noul): Terdeteksi **`0.950`** (95% kepastian butuh riset).\n"
        "  * Skor urgensi: `2.00 / 3` (kompleksitas menengah).\n"
        "* **Efisiensi Terbukti**: Terpakai 549 input tokens dengan token output **gratis**, membuktikan klaim efisiensi biaya mereka valid.\n\n"
        "**Skeptical Review (Greg)**:\n"
        "* 🚨 **Faktor Latensi Geografis**: Pada panggilan pertama (*cold start*), latensi mencapai ~970ms akibat *handshake* SSL lintas benua (Jakarta ke US West Coast), namun langsung terpangkas ke **~335ms** pada koneksi *warm* (*HTTP keep-alive*).\n"
        "* ⚠️ **Kalibrasi Ambang Batas (*Thresholds*)**: Delegasi ke Drew sangat akurat untuk riset murni, namun untuk instruksi hibrida (misal: minta riset sekaligus kode otomatisasi), kita harus mendesain aturan skema cabang ganda agar tidak terjadi bias pemilihan satu subagent saja.\n\n"
        "**Bang Ben's Next Action**:\n"
        '* Balas **"Pasang Router"** jika Bang Ben ingin Cody membangun modul *pre-routing engine* permanen agar seluruh pesan masuk Telegram otomatis disortir oleh Jev sebelum dialirkan ke subagent.'
    )
    html_out = markdown_to_telegram_html(text)

    # Local file:/// link converted to <code> tag, no file:// leak
    assert "file:///" not in html_out
    assert "<code>typesafe-ai-system-one-jev-report.md</code>" in html_out

    # Headers and bolding properly rendered
    assert "<b>Key Deliverables</b>:" in html_out
    assert "<b>Skeptical Review (Greg)</b>:" in html_out
    assert "<b>Bang Ben&#x27;s Next Action</b>:" in html_out
    assert "<b>TypeSafe AI (Jev)</b>" in html_out
    assert "<code>.env</code>" in html_out

    # Bullets properly transformed
    assert "• <b>Konektivitas Live Terverifikasi</b>:" in html_out
    assert (
        "• 🚨 <b>Faktor Latensi Geografis</b>: Pada panggilan pertama (<i>cold start</i>)"
        in html_out
    )
    assert "• ⚠️ <b>Kalibrasi Ambang Batas (<i>Thresholds</i>)</b>:" in html_out
    assert (
        "• Balas <b>&quot;Pasang Router&quot;</b> jika Bang Ben ingin Cody membangun modul <i>pre-routing engine</i>"
        in html_out
    )

    # Strictly balanced tags
    from html.parser import HTMLParser

    class StrictChecker(HTMLParser):
        def __init__(self):
            super().__init__()
            self.stack = []
            self.errors = []

        def handle_starttag(self, tag, attrs):
            self.stack.append(tag)

        def handle_endtag(self, tag):
            if not self.stack:
                self.errors.append(f"Unexpected end tag </{tag}>")
            elif self.stack[-1] != tag:
                self.errors.append(f"Mismatched: expected </{self.stack[-1]}>, got </{tag}>")
            else:
                self.stack.pop()

    checker = StrictChecker()
    checker.feed(f"<root>{html_out}</root>")
    assert not checker.errors, f"HTML parse errors: {checker.errors}"
    assert not checker.stack, f"Unclosed tags: {checker.stack}"


def test_extract_transient_status():
    # 1. Waiting block extraction
    wait_text = "<WAITING_FOR_MESSAGES>\nThinking Process:\n1. Command checking repo contents is running.\n2. Under reactive wakeup policy.\n</WAITING_FOR_MESSAGES>"
    wait_status = extract_transient_status(wait_text)
    assert wait_status is not None
    assert wait_status.startswith("⏳ Menunggu proses:")
    assert "Command checking repo" in wait_status

    # 2. Thinking block extraction
    think_text = (
        "<thinking>\nAnalyzing AST tree for syntax errors.\nChecking next function.\n</thinking>"
    )
    think_status = extract_transient_status(think_text)
    assert think_status is not None
    assert think_status.startswith("💭 Berpikir:")
    assert "Analyzing AST tree" in think_status

    # 3. Standalone thinking process
    stand_text = "Thinking Process:\n1. Resolving dependency tree.\n\nFinal answer here."
    stand_status = extract_transient_status(stand_text)
    assert stand_status is not None
    assert stand_status.startswith("💭 Berpikir:")
    assert "Resolving dependency tree" in stand_status

    # 4. Normal text without thinking
    normal_text = "Here is the summary of the work."
    assert extract_transient_status(normal_text) is None
    assert extract_transient_status("") is None


def test_split_markdown_chunks_preserves_code_blocks_with_blank_lines():
    code_block = (
        "```python\ndef first_func():\n    return 1\n\ndef second_func():\n    return 2\n```"
    )
    # Even though there is a blank line inside the code block, it shouldn't be split
    chunks = split_markdown_chunks(code_block, chunk_size=2000)
    assert len(chunks) == 1
    assert chunks[0] == code_block


def test_split_markdown_chunks_paragraphs_and_newlines():
    p1 = "Paragraph 1: " + "a" * 1500
    p2 = "Paragraph 2: " + "b" * 1500
    text = f"{p1}\n\n{p2}"

    chunks = split_markdown_chunks(text, chunk_size=2000)
    assert len(chunks) == 2
    assert chunks[0] == p1
    assert chunks[1] == p2

    # Single paragraph with lines exceeding chunk size
    l1 = "Line 1: " + "x" * 1200
    l2 = "Line 2: " + "y" * 1200
    single_p = f"{l1}\n{l2}"
    chunks_line = split_markdown_chunks(single_p, chunk_size=2000)
    assert len(chunks_line) == 2
    assert chunks_line[0] == l1
    assert chunks_line[1] == l2


def test_split_markdown_chunks_splits_oversized_code_block():
    # A single code block exceeding chunk size should split at newlines and repair fences
    lines = ["```python"] + [f"    x_{i} = {i}" for i in range(100)] + ["```"]
    big_code = "\n".join(lines)

    chunks = split_markdown_chunks(big_code, chunk_size=500)
    assert len(chunks) > 1

    for chunk in chunks:
        # Each chunk must be a properly closed code block or valid markdown
        assert chunk.startswith("```")
        assert chunk.strip().endswith("```")
        html_out = markdown_to_telegram_html(chunk)
        assert "<pre><code>" in html_out
        assert "</code></pre>" in html_out


def test_formatting_has_zero_telegram_imports():
    """Verify that src/formatting.py contains zero imports from the telegram package."""
    formatting_path = Path(__file__).resolve().parent.parent / "src" / "formatting.py"
    assert formatting_path.is_file(), f"formatting.py not found at {formatting_path}"

    tree = ast.parse(formatting_path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("telegram"), (
                    f"Forbidden telegram import found in src/formatting.py: {alias.name}"
                )
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            assert not mod.startswith("telegram"), (
                f"Forbidden telegram from-import found in src/formatting.py: from {mod} import ..."
            )

