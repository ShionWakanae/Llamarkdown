"""WebUI 判活、速度提示与项目根路径测试。"""

import ast
from pathlib import Path

import pytest

from conftest import PROJECT_ROOT, WEBUI_PATH


class FakeClient:
    def __init__(self, **attrs):
        self.calls = []
        for key, value in attrs.items():
            setattr(self, key, value)

    def run_javascript(self, code):
        self.calls.append(code)


class TestClientAlive:
    @pytest.mark.parametrize(
        "client",
        [
            None,
            FakeClient(is_deleted=True),
            FakeClient(_deleted=True),
        ],
    )
    def test_dead_or_none(self, webui, client):
        assert not webui["client_is_alive"](client)

    @pytest.mark.parametrize(
        "client",
        [
            FakeClient(),
            FakeClient(is_deleted=False, _deleted=False),
            FakeClient(is_deleted=False, _deleted=True),
        ],
    )
    def test_alive(self, webui, client):
        assert webui["client_is_alive"](client)

    def test_run_client_js_skips_deleted(self, webui):
        client = FakeClient(is_deleted=True)
        webui["run_client_js"](client, "alert(1)")
        assert client.calls == []

    def test_run_client_js_sends_to_alive(self, webui):
        client = FakeClient()
        webui["run_client_js"](client, "scrollToBottom()")
        assert client.calls == ["scrollToBottom()"]

    def test_auto_scroll_uses_guard(self, webui):
        client = FakeClient(is_deleted=True)
        webui["auto_scroll_chat"](client)
        assert client.calls == []


class TestGetSpeedStr:
    @pytest.mark.parametrize(
        "total_ms,expected",
        [
            (0, "⚡"),
            (499, "⚡"),
            (500, "🚀"),
            (2000, "✈️"),
            (5000, "🚅"),
            (10000, "🚗"),
            (20000, "🏃"),
            (40000, "🚶"),
            (60000, "🐢"),
        ],
    )
    def test_thresholds(self, webui, total_ms, expected):
        assert webui["get_speed_str"](total_ms) == expected


def test_build_pdf_preview_url_encodes_filename(webui):
    url = webui["build_pdf_preview_url"]("手册 #1")
    assert url == "/static/ori_pdf/%E6%89%8B%E5%86%8C%20%231.pdf"


def test_build_pdf_preview_url_encodes_relative_parent(webui):
    url = webui["build_pdf_preview_url"]("manual", "目录 A/sub")
    assert url == "/static/ori_pdf/%E7%9B%AE%E5%BD%95%20A/sub/manual.pdf"


def test_send_message_disables_quick_buttons_and_persists_error_history():
    src = WEBUI_PATH.read_text(encoding="utf-8")
    assert "quick_question_buttons" in src
    assert "btn.disable()" in src
    assert "btn.enable()" in src
    assert "history_saved" in src
    assert '"question": message' in src


def test_send_message_does_not_reset_passed_message():
    tree = ast.parse(WEBUI_PATH.read_text(encoding="utf-8"))
    send_fn = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "send_message"
    )
    # 不能在函数体顶层重新赋值 message，否则快捷提问传入的参数会被清空
    for stmt in send_fn.body:
        if isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                assert not (isinstance(target, ast.Name) and target.id == "message")


def load_settings_constants():
    tree = ast.parse((PROJECT_ROOT / "src/utils/settings.py").read_text(encoding="utf-8"))
    ns = {"Path": Path, "__file__": str(PROJECT_ROOT / "src/utils/settings.py")}
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name)
            and t.id in {"PROJECT_ROOT", "CACHE_DB_PATH", "CHROMA_DB_PATH", "DICT_PATH"}
            for t in node.targets
        ):
            exec(compile(ast.Module(body=[node], type_ignores=[]), "<settings>", "exec"), ns)
    return ns


class TestSettingsPaths:
    def test_storage_paths_are_absolute_and_under_project_root(self):
        constants = load_settings_constants()
        assert Path(constants["PROJECT_ROOT"]) == PROJECT_ROOT
        for key in ("CACHE_DB_PATH", "CHROMA_DB_PATH", "DICT_PATH"):
            path = Path(constants[key])
            assert path.is_absolute()
            assert path.is_relative_to(PROJECT_ROOT)

    def test_webui_project_root(self, webui):
        assert Path(webui["PROJECT_ROOT"]) == WEBUI_PATH.parent.parent
