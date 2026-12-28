# -*- coding: utf-8 -*-
"""rewrite_image_paths 回归测试：改写本地图片路径，但不破坏外链/相对引用。"""

import ast
import posixpath
import re
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SETTINGS_PATH = ROOT / "src" / "utils" / "settings.py"


def _load_rewrite(tmp_path):
    tree = ast.parse(SETTINGS_PATH.read_text(encoding="utf-8"))
    fn = next(
        n
        for n in tree.body
        if isinstance(n, ast.FunctionDef) and n.name == "rewrite_image_paths"
    )
    ns = {
        "Path": Path,
        "re": re,
        "posixpath": posixpath,
        "REF_MD_DIR": "ref_md",
        "settings": types.SimpleNamespace(app_doc_path=str(tmp_path)),
    }
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(SETTINGS_PATH), "exec"), ns)
    return ns["rewrite_image_paths"]


def test_rewrite_keeps_http_links_and_rewrites_local_images(tmp_path):
    rewrite = _load_rewrite(tmp_path)
    md_path = str(tmp_path / "ref_md" / "sub" / "doc.md")
    md = "详见 [官网](https://example.com/a) 与 ![图](images/x.png)"
    out = rewrite(md, md_path)
    assert "[官网](https://example.com/a)" in out
    assert "![图](/static/ref_md/sub/images/x.png)" in out
    assert "https:/example" not in out


def test_rewrite_handles_root_and_nested_relative_paths(tmp_path):
    rewrite = _load_rewrite(tmp_path)

    root_doc = str(tmp_path / "ref_md" / "doc.md")
    assert (
        rewrite("![a](images/a.png)", root_doc)
        == "![a](/static/ref_md/images/a.png)"
    )

    nested_doc = str(tmp_path / "ref_md" / "sub" / "deep" / "doc.md")
    assert (
        rewrite("![a](../images/a.png)", nested_doc)
        == "![a](/static/ref_md/sub/images/a.png)"
    )
    assert (
        rewrite(r"![a](img\a.png)", nested_doc)
        == "![a](/static/ref_md/sub/deep/img/a.png)"
    )


def test_rewrite_preserves_external_and_already_static_images(tmp_path):
    rewrite = _load_rewrite(tmp_path)
    doc = str(tmp_path / "ref_md" / "doc.md")
    samples = [
        "![a](https://cdn.example.com/a.png)",
        "![a](http://cdn.example.com/a.png?x=1)",
        "![a](data:image/png;base64,AAAA)",
        "![a](//cdn.example.com/a.png)",
        "![a](/static/ref_md/images/a.png)",
    ]
    for md in samples:
        assert rewrite(md, doc) == md


def test_rewrite_returns_original_md_when_path_outside_ref_md(tmp_path):
    rewrite = _load_rewrite(tmp_path)
    outside_doc = str(tmp_path / "other_dir" / "doc.md")
    md = "详见 [官网](https://example.com/a) 与 ![图](images/x.png)"
    assert rewrite(md, outside_doc) == md