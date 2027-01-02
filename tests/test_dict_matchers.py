# -*- coding: utf-8 -*-
"""DictEngine 回归测试：正则预编译后匹配语义保持不变。"""

import ast
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DICT_SOURCE = ROOT / "src" / "rag" / "dict.py"


def _load_dict_engine(tmp_path):
    (tmp_path / "terms.txt").write_text(
        "MSISDN\t移动用户号码\n"
        "ISDN\t综合业务数字网\n"
        "IMSI\t国际移动用户识别码\n"
        "STN-SR\t会话转移号码\n"
        "会话转移\t中文术语\n",
        encoding="utf-8",
    )
    tree = ast.parse(DICT_SOURCE.read_text(encoding="utf-8"))
    cls = next(
        n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "DictEngine"
    )
    ns = {
        "os": os,
        "re": re,
        "log": lambda *a, **k: None,
        "DICT_PATH": str(tmp_path),
    }
    exec(
        compile(ast.Module(body=[cls], type_ignores=[]), str(DICT_SOURCE), "exec"),
        ns,
    )
    return ns["DictEngine"]


def test_dict_matchers_are_precompiled_and_keep_matching_semantics(tmp_path):
    DictEngine = _load_dict_engine(tmp_path)
    engine = DictEngine(str(tmp_path))

    assert len(engine._matchers) == len(engine.dict_map) == 5
    for key, pattern, entries in engine._matchers:
        assert entries is engine.dict_map[key]
        if re.fullmatch(r"[a-zA-Z0-9_-]+", key):
            assert isinstance(pattern, re.Pattern)
        else:
            assert pattern is None

    # 长词优先覆盖短词（MSISDN 不应再命中 ISDN），短横线可有可无
    result = engine.query("MSISDN和IMSI和STNSR")
    assert result is not None
    terms = [entry["term"] for entry in result["entries"]]
    assert len(terms) == 3
    assert set(terms) == {"MSISDN", "IMSI", "STN-SR"}

    # 英文词边界：windows 不应命中短缩写（这里不存在 WIN，但验证不误命中 ISDN 片段）
    assert engine.query("MSISDNX") is None
