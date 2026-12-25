"""WEB 安全加固回归测试：认证守卫、调试面板转义、文件预览路径限定。"""

import ast
import sys
from types import SimpleNamespace

import pytest

from conftest import PROJECT_ROOT


class FakeNavigate:
    def __init__(self):
        self.targets = []

    def to(self, target):
        self.targets.append(target)


class FakeUI:
    def __init__(self):
        self.navigate = FakeNavigate()


class FakeStorage:
    def __init__(self):
        self.user = {}


class FakeApp:
    def __init__(self):
        self.storage = FakeStorage()


class TestAuthGuard:
    def test_unauthenticated_redirects_and_returns_false(self, webui):
        app, ui = FakeApp(), FakeUI()
        webui["app"], webui["ui"] = app, ui
        assert webui["auth_guard"]() is False
        assert ui.navigate.targets == ["/login"]

    def test_authenticated_returns_true_without_redirect(self, webui):
        app, ui = FakeApp(), FakeUI()
        app.storage.user["authenticated"] = True
        webui["app"], webui["ui"] = app, ui
        assert webui["auth_guard"]() is True
        assert ui.navigate.targets == []

    def test_main_returns_early_when_unauthenticated(self):
        """main() 必须在 auth_guard 返回 False 时立即 return，不构建页面。"""
        tree = ast.parse((PROJECT_ROOT / "src" / "rag_webui.py").read_text(encoding="utf-8"))
        main_fn = next(
            node
            for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name == "main"
        )
        first_stmt = main_fn.body[0]
        # 形如 `if not auth_guard(): return` 的守卫必须位于函数体最前
        assert isinstance(first_stmt, ast.If), "main() 首个语句应是认证守卫"
        assert isinstance(first_stmt.body[0], ast.Return), "守卫未登录分支必须 return"
        guard_call = first_stmt.test
        if isinstance(guard_call, ast.UnaryOp) and isinstance(guard_call.op, ast.Not):
            guard_call = guard_call.operand
        assert isinstance(guard_call, ast.Call)
        assert getattr(guard_call.func, "id", None) == "auth_guard"


class TestBuildDebugHtmlEscaping:
    def test_hostile_metadata_is_escaped(self, formatter):
        data = {
            "query_ms": 10,
            "llm_ms": 20,
            "total_ms": 30,
            "retrieval": [
                {
                    "rank": 1,
                    "score": 0.5,
                    "file_name": "<svg/onload=alert(1)>",
                    "header_path": "<img src=x onerror=alert(1)>",
                    "line_start": 1,
                    "line_end": 2,
                    "block_types": ["<script>alert(1)</script>"],
                }
            ],
        }
        out = formatter.build_debug_html(data)
        assert "<svg" not in out
        assert "<img" not in out
        assert "<script>" not in out
        assert "&lt;svg/onload=alert(1)&gt;" in out
        assert "&lt;img src=x onerror=alert(1)&gt;" in out
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in out

    def test_normal_metadata_display_unchanged(self, formatter):
        """转义实体在浏览器中渲染为原字符，常规文件名/标题展示不受影响。"""
        data = {
            "query_ms": 1,
            "llm_ms": 2,
            "total_ms": 3,
            "retrieval": [
                {
                    "rank": 1,
                    "score": 0.1234,
                    "file_name": "报告_2024(A&B).md",
                    "header_path": "第一章 > 数据定义",
                    "line_start": 10,
                    "line_end": 20,
                    "block_types": ["table"],
                }
            ],
        }
        out = formatter.build_debug_html(data)
        assert "报告_2024(A&amp;B).md" in out
        assert "第一章 &gt; 数据定义" in out
        assert "[&#x27;table&#x27;]" in out
        assert "0.1234" in out

    def test_missing_fields_keep_legacy_none_display(self, formatter):
        data = {"query_ms": 0, "llm_ms": 0, "total_ms": 0, "retrieval": [{}]}
        out = formatter.build_debug_html(data)
        assert "None" in out


class TestIsPathAllowed:
    def test_file_under_root_allowed(self, webui, tmp_path):
        f = tmp_path / "ref_md" / "a.md"
        f.parent.mkdir(parents=True)
        f.write_text("x", encoding="utf-8")
        assert webui["_is_path_allowed"](str(f), str(tmp_path))

    def test_parent_traversal_denied(self, webui, tmp_path):
        assert not webui["_is_path_allowed"](
            str(tmp_path / ".." / "secret.txt"), str(tmp_path)
        )

    def test_absolute_path_outside_denied(self, webui, tmp_path):
        assert not webui["_is_path_allowed"](
            str(PROJECT_ROOT / "README.md"), str(tmp_path)
        )

    def test_empty_inputs_denied(self, webui, tmp_path):
        assert not webui["_is_path_allowed"]("", str(tmp_path))
        assert not webui["_is_path_allowed"](str(tmp_path), "")

    @pytest.mark.skipif(sys.platform != "win32", reason="仅 Windows 路径不区分大小写")
    def test_case_insensitive_on_windows(self, webui, tmp_path):
        f = tmp_path / "a.md"
        f.write_text("x", encoding="utf-8")
        assert webui["_is_path_allowed"](str(f).upper(), str(tmp_path))


class TestReadFileByPath:
    @pytest.fixture
    def doc_root(self, tmp_path, webui):
        root = tmp_path / "app_doc"
        (root / "ref_md").mkdir(parents=True)
        (root / "ref_md" / "a.md").write_text("IMPI=<IMPI>", encoding="utf-8")
        (tmp_path / "secret.txt").write_text("TOPSECRET", encoding="utf-8")
        webui["settings"] = SimpleNamespace(app_doc_path=str(root))
        return root

    def test_reads_allowed_file(self, webui, doc_root):
        result = webui["read_file_by_path"](str(doc_root / "ref_md" / "a.md"))
        assert result == "IMPI=<IMPI>"

    def test_traversal_path_denied(self, webui, doc_root):
        result = webui["read_file_by_path"](str(doc_root / ".." / "secret.txt"))
        assert "TOPSECRET" not in result
        assert "读取失败" in result

    def test_absolute_outside_denied(self, webui, doc_root):
        result = webui["read_file_by_path"](str(doc_root.parent / "secret.txt"))
        assert "TOPSECRET" not in result
        assert "读取失败" in result

    def test_missing_doc_root_denies_everything(self, webui, tmp_path):
        webui["settings"] = SimpleNamespace(app_doc_path="")
        f = tmp_path / "x.md"
        f.write_text("hi", encoding="utf-8")
        result = webui["read_file_by_path"](str(f))
        assert "hi" not in result
        assert "读取失败" in result

    def test_empty_path_message(self, webui):
        assert webui["read_file_by_path"]("") == "文件不存在！"

    def test_missing_file_under_root_reports_read_failure(self, webui, doc_root):
        result = webui["read_file_by_path"](str(doc_root / "ref_md" / "nope.md"))
        assert "读取失败" in result
