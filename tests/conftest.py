"""加载 rag_webui.py 中的纯函数用于单元测试。

rag_webui.py 顶层会实例化 Settings（加载 .env、模型、向量库）并启动 NiceGUI，
因此这里只提取无外部副作用的顶层常量与函数，避免测试依赖运行环境。
"""

import ast
import html
import importlib.util
import os
import re
from pathlib import Path
from urllib.parse import quote

import markdown
import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
WEBUI_PATH = PROJECT_ROOT / "src" / "rag_webui.py"

PURE_NAMES = {
    "PROJECT_ROOT",
    "_UNSAFE_URL_RE",
    "_EVENT_ATTR_RE",
    "_UNSAFE_TAG_RE",
    "_MARK_TAG_RE",
    "_HTML_ENTITY_RE",
    "_FENCE_OPEN_RE",
    "_INLINE_CODE_RE",
    "_escape_preserving_entities",
    "_protect_code_spans",
    "_sanitize_rendered_html",
    "render_markdown_html",
    "client_is_alive",
    "run_client_js",
    "auto_scroll_chat",
    "get_speed_str",
    "build_pdf_preview_url",
    "auth_guard",
    "_is_path_allowed",
    "read_file_by_path",
}


def load_webui_helpers():
    source = WEBUI_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(WEBUI_PATH))
    ns = {
        "__file__": str(WEBUI_PATH),
        "Path": Path,
        "re": re,
        "html": html,
        "os": os,
        "markdown": markdown,
        "quote": quote,
    }
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id in PURE_NAMES
            for target in node.targets
        ):
            exec(compile(ast.Module(body=[node], type_ignores=[]), str(WEBUI_PATH), "exec"), ns)
        elif isinstance(node, ast.FunctionDef) and node.name in PURE_NAMES:
            exec(compile(ast.Module(body=[node], type_ignores=[]), str(WEBUI_PATH), "exec"), ns)
    missing = PURE_NAMES - ns.keys()
    assert not missing, f"rag_webui.py 缺少测试所需定义: {sorted(missing)}"
    return ns


def load_module_from_path(name: str, path: Path):
    """按文件路径加载无副作用的纯模块（不触发 src 包的其余导入）。"""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="session")
def webui():
    return load_webui_helpers()


@pytest.fixture(scope="session")
def formatter():
    return load_module_from_path(
        "llamarkdown_formatter", PROJECT_ROOT / "src" / "rag" / "formatter.py"
    )
