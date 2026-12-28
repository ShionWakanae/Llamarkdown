# -*- coding: utf-8 -*-
"""convert_cli 回归测试：失败统计、导出 PDF 目录结构与日志目标路径。"""

import ast
import shutil
import subprocess
import traceback
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONVERT_PATH = ROOT / "src" / "convert_cli.py"


class _Document:
    def export_to_markdown(self, image_mode=None):
        return "# converted"

    def iterate_items(self):
        return []


class _Result:
    def __init__(self):
        self.document = _Document()


class _FakeConverter:
    def convert(self, path):
        if "bad" in Path(path).name:
            raise RuntimeError("convert boom")
        return _Result()


def _load_converter_class(tmp_path, logs, printed, fake_run=None):
    tree = ast.parse(CONVERT_PATH.read_text(encoding="utf-8"))
    cls = next(
        n
        for n in tree.body
        if isinstance(n, ast.ClassDef) and n.name == "DoclingDirectoryConverter"
    )
    ns = {
        "Path": Path,
        "log": lambda msg, *a, **k: logs.append(str(msg)),
        "print": lambda *a, **k: printed.append(" ".join(str(x) for x in a)),
        "traceback": traceback,
        "shutil": shutil,
        "subprocess": types.SimpleNamespace(
            run=fake_run or subprocess.run,
            DEVNULL=subprocess.DEVNULL,
        ),
        "DocumentConverter": lambda: _FakeConverter(),
        "ref_md_path": (tmp_path / "ref_md").resolve(),
        "ori_pdf_path": (tmp_path / "ori_pdf").resolve(),
        "SUPPORTED_EXTS": {".pdf", ".docx", ".xlsx", ".pptx"},
        "is_valid_office_file": lambda p: True,
        "sanitize_text": lambda s: s,
        "ImageRefMode": types.SimpleNamespace(REFERENCED="ref"),
        "PictureItem": type("PictureItem", (), {}),
        "Image": types.SimpleNamespace(
            Resampling=types.SimpleNamespace(LANCZOS=1),
            ADAPTIVE=2,
        ),
    }
    exec(compile(ast.Module(body=[cls], type_ignores=[]), str(CONVERT_PATH), "exec"), ns)
    return ns, ns["DoclingDirectoryConverter"]


def test_failed_conversion_is_counted_and_skips_export(tmp_path):
    logs, printed = [], []
    ns, Converter = _load_converter_class(tmp_path, logs, printed)
    input_dir = tmp_path / "input"
    input_dir.mkdir()
    (input_dir / "good.pdf").write_bytes(b"%PDF-1.4")
    (input_dir / "bad.docx").write_bytes(b"broken")

    conv = Converter(str(input_dir), save_original_pdf=False)
    conv.output_dir = (tmp_path / "ref_md").resolve()
    conv.run()

    assert (conv.output_dir / "good.md").exists()
    assert not (conv.output_dir / "bad.md").exists()
    assert "Success: 1" in printed
    assert "Failed : 1" in printed


def test_export_pdf_keeps_relative_dirs_and_logs_pdf_target(tmp_path):
    logs, printed = [], []
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        outdir = Path(cmd[cmd.index("--outdir") + 1])
        src = Path(cmd[-1])
        (outdir / f"{src.stem}.pdf").write_bytes(b"%PDF-converted")

    ns, Converter = _load_converter_class(tmp_path, logs, printed, fake_run)
    input_dir = tmp_path / "input"
    (input_dir / "a").mkdir(parents=True)
    (input_dir / "b").mkdir(parents=True)
    docx = input_dir / "a" / "doc.docx"
    pdf = input_dir / "b" / "doc.pdf"
    docx.write_bytes(b"docx")
    pdf.write_bytes(b"%PDF-original")

    conv = object.__new__(Converter)
    conv.input_dir = input_dir.resolve()
    conv.export_pdf_copy(docx)
    conv.export_pdf_copy(pdf)

    assert (ns["ori_pdf_path"] / "a" / "doc.pdf").read_bytes() == b"%PDF-converted"
    assert (ns["ori_pdf_path"] / "b" / "doc.pdf").read_bytes() == b"%PDF-original"
    assert any(str(ns["ori_pdf_path"] / "a" / "doc.pdf") in m for m in logs)
    assert not any("doc.docx" in m for m in logs)
    assert calls and calls[0][-1] == str(docx)