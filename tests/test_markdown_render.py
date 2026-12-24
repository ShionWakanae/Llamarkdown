"""Markdown 渲染、HTML 实体保留与 XSS 消毒测试。"""

import pytest


class TestEscapePreservingEntities:
    @pytest.mark.parametrize(
        "text,expected",
        [
            ("&lt;GaaAuthFlag&gt;", "&lt;GaaAuthFlag&gt;"),
            ("&#60;X&#62; &#x3C;Y&#x3E;", "&#60;X&#62; &#x3C;Y&#x3E;"),
            ("&nbsp; &amp;", "&nbsp; &amp;"),
            ("<GaaAuthFlag>", "&lt;GaaAuthFlag&gt;"),
            ("a & b", "a &amp; b"),
            ("**&lt;NafGroup&gt;**", "**&lt;NafGroup&gt;**"),
        ],
    )
    def test_escape(self, webui, text, expected):
        assert webui["_escape_preserving_entities"](text) == expected


class TestProtectCodeSpans:
    def test_fenced_code_with_language(self, webui):
        doc = "正文\n\n```python\nIMPI=<IMPI>\n```\n\n尾部"
        protected, placeholders = webui["_protect_code_spans"](doc)
        assert len(placeholders) == 1
        assert "<IMPI>" not in protected
        assert "\n" not in next(iter(placeholders))

    def test_tilde_fence(self, webui):
        doc = "~~~\nShared=< SHARED>\n~~~"
        protected, placeholders = webui["_protect_code_spans"](doc)
        assert len(placeholders) == 1
        assert "< SHARED>" not in protected

    def test_inline_code(self, webui):
        doc = "文本 `IMPI=<IMPI>` 与 ``a`b``"
        protected, placeholders = webui["_protect_code_spans"](doc)
        assert len(placeholders) == 2
        assert "<IMPI>" not in protected

    def test_unclosed_fence_is_single_span(self, webui):
        doc = "```\nA=<A>\nB=<B>"
        protected, placeholders = webui["_protect_code_spans"](doc)
        assert len(placeholders) == 1
        assert "<A>" not in protected

    def test_placeholder_prefix_avoids_collision(self, webui):
        prefix = "LLAMARKDOWNCODEPLACEHOLDER"
        doc = f"{prefix}0Z\n\n```\nA=<A>\n```"
        protected, placeholders = webui["_protect_code_spans"](doc)
        token = next(iter(placeholders))
        assert token.startswith(prefix + "X")
        assert prefix + "0Z" in protected


class TestSanitizeRenderedHtml:
    @pytest.mark.parametrize(
        "raw,forbidden",
        [
            ('<a href="javascript:alert(1)">x</a>', "javascript:"),
            ("<a href='data:text/html,x'>x</a>", "data:"),
            ('<img src="vbscript:msgbox(1)">', "vbscript:"),
            ('<img src=x onerror="alert(1)">', "onerror"),
            ('<svg onload="alert(1)">', "onload"),
            ("<script>alert(1)</script>", "<script>"),
            ("<iframe src=x></iframe>", "<iframe>"),
            ("<object data=x></object>", "<object>"),
            ("<link rel=x href=y>", "<link>"),
        ],
    )
    def test_blocks_xss_vectors(self, webui, raw, forbidden):
        assert forbidden not in webui["_sanitize_rendered_html"](raw)

    def test_keeps_safe_markup(self, webui):
        raw = '<p><a href="https://example.com">ok</a> <strong>粗体</strong></p>'
        assert webui["_sanitize_rendered_html"](raw) == raw


class TestRenderMarkdownHtml:
    def test_docling_entities_in_body_not_double_encoded(self, webui):
        md = "**&lt;GaaAuthFlag&gt;** S-GAA鉴权标志\n\n**&lt; MFlag &gt;** 主辅卡标识"
        result = webui["render_markdown_html"](md)
        assert "<strong>&lt;GaaAuthFlag&gt;</strong>" in result
        assert "<strong>&lt; MFlag &gt;</strong>" in result
        assert "&amp;lt;" not in result

    def test_fenced_code_single_escape(self, webui):
        md = "### 2.3 IMPU\n\n格式：IMPU=&lt;IMPU&gt;\n\n```\nIMPI=<IMPI>\n\nShared=< SHARED>\n```"
        result = webui["render_markdown_html"](md)
        assert "<p>格式：IMPU=&lt;IMPU&gt;</p>" in result
        assert "<pre><code>IMPI=&lt;IMPI&gt;" in result
        assert "Shared=&lt; SHARED&gt;" in result
        assert "&amp;lt;" not in result

    def test_inline_code_single_escape(self, webui):
        result = webui["render_markdown_html"]("**&lt;GaaAuthFlag&gt;** 与 `IMPI=<IMPI>`")
        assert "<strong>&lt;GaaAuthFlag&gt;</strong>" in result
        assert "<code>IMPI=&lt;IMPI&gt;</code>" in result
        assert "&amp;lt;" not in result

    def test_code_block_entity_shown_literally(self, webui):
        """代码块内源文档已有的 &lt; 应按源码原样展示，不被还原成尖括号。"""
        result = webui["render_markdown_html"]("```\nX=&lt;X&gt;\n```")
        assert "<pre><code>X=&amp;lt;X&amp;gt;" in result

    def test_mark_highlight_restored_only_when_allowed(self, webui):
        md = '==hit== <mark id="first-hit"/>'
        allowed = webui["render_markdown_html"](md, allow_mark=True)
        blocked = webui["render_markdown_html"](md)
        assert '<mark id="first-hit"/>' in allowed
        assert "<mark>hit</mark>" in allowed
        assert '<mark id="first-hit"/>' not in blocked
        assert "&lt;mark" in blocked

    def test_xss_in_body_blocked(self, webui):
        md = "<script>alert(1)</script> <img src=x onerror=alert(1)> [x](javascript:alert(1))"
        result = webui["render_markdown_html"](md)
        assert "<script>" not in result
        assert "<img" not in result
        assert "javascript:" not in result
        assert '<a href="#">x</a>' in result

    def test_xss_in_code_block_is_plain_text(self, webui):
        result = webui["render_markdown_html"]("```\n<script>alert(1)</script>\n```")
        assert "<pre><code>&lt;script&gt;alert(1)&lt;/script&gt;" in result
        assert "<script>" not in result

    def test_xss_in_entity_form_is_plain_text(self, webui):
        result = webui["render_markdown_html"]("&lt;script&gt;alert(1)&lt;/script&gt;")
        assert "<script>" not in result
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in result

    def test_class_name_applied(self, webui):
        result = webui["render_markdown_html"]("hello", class_name="markdown-preview-light")
        assert '<div class="markdown-preview-light">' in result
