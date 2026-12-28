# -*- coding: utf-8 -*-
"""ImageOCREnhancer 回归测试：图片引用路径必须限制在知识库根目录内。"""

import ast
import builtins
import hashlib
import os
import re
import traceback
import types
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OCR_PATH = ROOT / "src" / "indexing" / "ImageOCREnhancer.py"


class _ImageCtx:
    size = (200, 200)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _FakeImage:
    @staticmethod
    def open(path):
        return _ImageCtx()


class _FakeVision:
    def __init__(self):
        self.calls = []

    def analyze_image(self, image_path, prompt):
        self.calls.append(Path(image_path))
        return "测试图片摘要", "vision-model"


def _load_enhancer(logs):
    tree = ast.parse(OCR_PATH.read_text(encoding="utf-8"))
    cls = next(
        n
        for n in tree.body
        if isinstance(n, ast.ClassDef) and n.name == "ImageOCREnhancer"
    )
    ns = {
        "Path": Path,
        "os": os,
        "re": re,
        "hashlib": hashlib,
        "traceback": traceback,
        "Counter": Counter,
        "builtins": builtins,
        "Image": _FakeImage,
        "UnidentifiedImageError": OSError,
        "not_ocrable": "该图包含技术相关内容。",
        "log": lambda *a, **k: logs.append(" ".join(str(x) for x in a)),
        "print": lambda *a, **k: None,
    }
    exec(compile(ast.Module(body=[cls], type_ignores=[]), str(OCR_PATH), "exec"), ns)
    return ns, ns["ImageOCREnhancer"]


def test_external_and_traversal_image_paths_are_rejected(tmp_path):
    logs = []
    ns, Enhancer = _load_enhancer(logs)
    root = tmp_path / "ref_md"
    sub = root / "sub"
    sub.mkdir(parents=True)
    good = sub / "good.png"
    good.write_bytes(b"good-image")
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"outside-image")
    md_path = sub / "doc.md"
    md_path.write_text(
        "# Doc\n\n"
        "![safe](good.png)\n"
        "![evil](../../outside.png)\n"
        "![remote](https://example.com/a.png)\n",
        encoding="utf-8",
    )

    vision = _FakeVision()
    enhancer = Enhancer(vision, "vision-model", debug=False)
    enhancer.process_directory(str(root))

    assert enhancer.stats["md_files"] == 1
    assert enhancer.stats["images_total"] == 3
    assert enhancer.stats["invalid_path"] == 2
    assert enhancer.stats["images_meaningful"] == 1
    assert enhancer.stats["ocr_generated_success"] == 1
    assert vision.calls == [good.resolve()]
    assert outside.exists()
    assert not (tmp_path / "img_000001.png").exists()

    text = md_path.read_text(encoding="utf-8")
    assert "![safe](good.png)" in text
    assert "![evil](../../outside.png)" in text
    assert "![remote](https://example.com/a.png)" in text
    assert "*[Image OCR]*" in text

    # Direct normalization also refuses paths outside root.
    _, normalized_path, _ = enhancer._normalize_image_filename(
        md_path=md_path,
        image_rel_path="../../outside.png",
        rename_counter=1,
        rename_map={},
        root_dir=str(root),
    )
    assert normalized_path is None
    assert outside.exists()
    assert enhancer._resolve_image_path(
        md_path, str(outside), root_dir=str(root)
    ) is None
    assert enhancer._resolve_image_path(
        md_path, "good.png", root_dir=str(root)
    ) == good.resolve()