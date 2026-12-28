# -*- coding: utf-8 -*-
"""metadata.py 应基于项目根定位 metadata_rules.yaml，而不是当前工作目录。"""

import importlib.util
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
METADATA_PATH = ROOT / "src" / "indexing" / "metadata.py"


def test_metadata_rules_loaded_from_project_root_regardless_of_cwd(tmp_path, monkeypatch):
    fake_yaml = types.ModuleType("yaml")
    fake_yaml.safe_load = lambda f: {"header_rules": [], "text_rules": []}
    monkeypatch.setitem(sys.modules, "yaml", fake_yaml)
    monkeypatch.chdir(tmp_path)

    spec = importlib.util.spec_from_file_location(
        "llamarkdown_metadata_under_test", METADATA_PATH
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert module.METADATA_RULES_PATH == ROOT / "metadata_rules.yaml"
    assert module.RULES == {"header_rules": [], "text_rules": []}