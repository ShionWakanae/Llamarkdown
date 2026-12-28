# -*- coding: utf-8 -*-
"""MarkdownTextCleaner 回归测试：全文清洗不能破坏代码块/OCR 块/front matter/分隔线。"""

from indexing.MarkdownTextCleaner import MarkdownTextCleaner


def _clean(text: str, **kwargs) -> str:
    return MarkdownTextCleaner.clean(text, ensure_heading=False, **kwargs)


def test_fenced_code_block_is_preserved():
    md = "# T\n\n```yaml\n---\nkey:    value\npath: a\\_b\n---\n```\n"
    out = _clean(md)
    assert "```yaml\n---\nkey:    value\npath: a\\_b\n---\n```" in out


def test_ocr_block_is_preserved():
    md = (
        "# T\n\n"
        "*[Image OCR]*\n"
        "line    with    spaces\n"
        "-----\n"
        "a\\_b\n"
        "*[End OCR]*\n"
    )
    out = _clean(md)
    assert "line    with    spaces\n-----\na\\_b" in out


def test_front_matter_and_separators_are_preserved():
    md = (
        "---\n"
        "title: test\n"
        "---\n"
        "# H\n\n"
        "---\n\n"
        "| a | b |\n"
        "| --- | :---: |\n"
        "| 1 | 2 |\n"
    )
    out = _clean(md)
    assert out.startswith("---\ntitle: test\n---\n")
    assert "\n---\n" in out
    assert "| --- | :---: |" in out


def test_plain_text_still_normalized():
    md = "# H\n\n正文   多空格 和 a\\_b 以及 x-----y\n"
    out = _clean(md)
    assert "正文  多空格" in out
    assert "a_b" in out
    assert "x--y" in out