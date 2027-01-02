# -*- coding: utf-8 -*-
"""FlagRerankerPostprocessor 回归测试：绕过 llama-index 包装器后的打分/排序语义。"""

import ast
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENGINE_PATH = ROOT / "src" / "rag" / "engine.py"


def _load_postprocessor_class():
    tree = ast.parse(ENGINE_PATH.read_text(encoding="utf-8"))
    cls = next(
        n
        for n in tree.body
        if isinstance(n, ast.ClassDef) and n.name == "FlagRerankerPostprocessor"
    )
    ns = {"MetadataMode": types.SimpleNamespace(EMBED="embed")}
    exec(
        compile(ast.Module(body=[cls], type_ignores=[]), str(ENGINE_PATH), "exec"),
        ns,
    )
    return ns["FlagRerankerPostprocessor"]


class _FakeNode:
    def __init__(self, text):
        self.node = types.SimpleNamespace(
            get_content=lambda metadata_mode=None, _t=text: _t
        )
        self.score = None


class _FakeModel:
    def __init__(self, scores):
        self.scores = scores
        self.calls = []

    def compute_score(self, pairs, batch_size=None):
        self.calls.append({"pairs": pairs, "batch_size": batch_size})
        if isinstance(self.scores, float):
            return self.scores
        return self.scores[: len(pairs)]


def test_postprocess_nodes_scores_sorts_and_truncates():
    Postprocessor = _load_postprocessor_class()
    model = _FakeModel([0.2, 0.9, 0.5])
    pp = Postprocessor(model=model, top_n=2, batch_size=16)

    nodes = [_FakeNode("doc-a"), _FakeNode("doc-b"), _FakeNode("doc-c")]
    result = pp.postprocess_nodes(nodes, query_str="q")

    assert model.calls[0]["batch_size"] == 16
    assert model.calls[0]["pairs"] == [
        ("q", "doc-a"),
        ("q", "doc-b"),
        ("q", "doc-c"),
    ]
    assert [n.node.get_content() for n in result] == ["doc-b", "doc-c"]
    assert [n.score for n in result] == [0.9, 0.5]


def test_postprocess_nodes_handles_empty_and_single_float_score():
    Postprocessor = _load_postprocessor_class()
    pp = Postprocessor(model=_FakeModel(0.7), top_n=5, batch_size=16)

    assert pp.postprocess_nodes([], query_str="q") == []

    result = pp.postprocess_nodes([_FakeNode("only")], query_str="q")
    assert result[0].score == 0.7
