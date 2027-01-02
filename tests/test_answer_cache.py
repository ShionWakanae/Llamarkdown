# -*- coding: utf-8 -*-
"""AnswerCache 回归测试：并发安全、去重、容量上限、知识库指纹缓存。"""

import ast
import hashlib
import json
import math
import sqlite3
import threading
import time
import types
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CACHE_PATH = ROOT / "src" / "rag" / "cache.py"


class _FakeArray(list):
    def tolist(self):
        return list(self)


def _fake_numpy():
    linalg = types.SimpleNamespace(
        norm=lambda v: math.sqrt(sum(float(x) * float(x) for x in v)),
        dot=lambda a, b: sum(float(x) * float(y) for x, y in zip(a, b)),
    )
    return types.SimpleNamespace(
        float32=float,
        ndarray=list,
        array=lambda v, dtype=None: _FakeArray(float(x) for x in v),
        linalg=linalg,
        dot=linalg.dot,
    )


class _FakeEmbeddingModel:
    def __init__(self, *args, **kwargs):
        pass

    def get_text_embedding(self, text):
        # 确定性向量：相同查询文本相似度为 1
        digest = hashlib.md5(text.encode("utf-8")).digest()
        return [float(digest[0]) + 1.0, float(digest[1]) + 1.0]


def _load_cache_class(tmp_path):
    ref_root = tmp_path / "ref_md"
    ref_root.mkdir()
    (ref_root / "a.md").write_text("# A\nhello", encoding="utf-8")

    tree = ast.parse(CACHE_PATH.read_text(encoding="utf-8"))
    nodes = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "serialize_source_nodes":
            nodes.append(node)
        elif isinstance(node, ast.ClassDef) and node.name == "AnswerCache":
            nodes.append(node)

    ns = {
        "sqlite3": sqlite3,
        "json": json,
        "hashlib": hashlib,
        "time": time,
        "threading": threading,
        "Path": Path,
        "np": _fake_numpy(),
        "HuggingFaceEmbedding": _FakeEmbeddingModel,
        "settings": types.SimpleNamespace(
            app_doc_path=str(tmp_path),
            embedding_model="fake",
            get_query_embed_model=lambda: _FakeEmbeddingModel(),
        ),
        "CACHE_DB_PATH": str(tmp_path / "cache.db"),
        "REF_MD_DIR": "ref_md",
        "log": lambda *a, **k: None,
        "MAX_CACHE_ENTRIES": 2000,
        "KNOWLEDGE_HASH_TTL": 30.0,
    }
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(CACHE_PATH), "exec"), ns)
    return ns, ns["AnswerCache"]


def test_save_is_idempotent_and_search_filters_by_exact_keys(tmp_path):
    ns, Cache = _load_cache_class(tmp_path)
    cache = Cache()
    node = types.SimpleNamespace(
        metadata={
            "file_name": "a.md",
            "file_path": "a.md",
            "header_path": "/A/",
            "line_start": 1,
            "line_end": 2,
        },
        score=0.9,
    )

    assert cache.save("query one", "intro", "查配置", "answer " * 5, [node])
    assert cache.save("query one", "intro", "查配置", "second answer " * 3, [node])

    count = cache.conn.execute("SELECT COUNT(*) FROM answer_cache").fetchone()[0]
    assert count == 1

    hit = cache.search("query one", "intro", "查配置")
    assert hit is not None
    assert hit["best"]["answer"] == ("second answer " * 3).strip()
    assert hit["best"]["source_nodes"][0]["file_name"] == "a.md"

    # 不同输出要求 / 不同检索词不应误命中
    assert cache.search("query one", "detailed", "查配置") is None
    assert cache.search("query two", "intro", "查配置") is None


def test_cache_concurrent_save_and_search_does_not_raise(tmp_path):
    ns, Cache = _load_cache_class(tmp_path)
    cache = Cache()

    def worker(i):
        for j in range(5):
            if (i + j) % 2 == 0:
                cache.save(
                    f"query {i % 4}",
                    "intro",
                    "u",
                    f"answer value {i}-{j} " * 3,
                    [],
                )
            else:
                cache.search(f"query {i % 4}", "intro", "u")
        return True

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert all(pool.map(worker, range(16)))

    count = cache.conn.execute("SELECT COUNT(*) FROM answer_cache").fetchone()[0]
    assert 1 <= count <= 4


def test_knowledge_hash_is_cached_within_ttl(tmp_path):
    ns, Cache = _load_cache_class(tmp_path)
    cache = Cache()
    calls = {"n": 0}
    original = cache.build_knowledge_hash

    def counting():
        calls["n"] += 1
        return original()

    cache.build_knowledge_hash = counting
    cache._knowledge_hash_cache = None
    cache.get_knowledge_hash()
    cache.get_knowledge_hash()
    assert calls["n"] == 1


def test_embedding_is_skipped_without_candidates_and_reused_between_search_and_save(
    tmp_path,
):
    ns, Cache = _load_cache_class(tmp_path)
    cache = Cache()

    class _CountingEmbeddingModel:
        def __init__(self, inner):
            self.inner = inner
            self.calls = 0

        def get_text_embedding(self, text):
            self.calls += 1
            return self.inner.get_text_embedding(text)

    counter = _CountingEmbeddingModel(cache.embed_model)
    cache.embed_model = counter

    # 无候选行：search 不应计算 embedding
    assert cache.search("query x", "intro", "u") is None
    assert counter.calls == 0

    # 首次 save 计算一次
    assert cache.save("query x", "intro", "u", "answer " * 5, [])
    assert counter.calls == 1

    # 同一问题的 search / save 复用已有向量，不重复计算
    assert cache.search("query x", "intro", "u") is not None
    assert counter.calls == 1
    assert cache.save("query x", "intro", "u", "another answer " * 3, [])
    assert counter.calls == 1


def test_save_prunes_rows_beyond_max_entries(tmp_path):
    ns, Cache = _load_cache_class(tmp_path)
    ns["MAX_CACHE_ENTRIES"] = 3
    cache = Cache()

    for i in range(5):
        assert cache.save(f"query {i}", "intro", "u", f"answer number {i} " * 3, [])

    count = cache.conn.execute("SELECT COUNT(*) FROM answer_cache").fetchone()[0]
    assert count == 3
    assert cache.search("query 0", "intro", "u") is None
    assert cache.search("query 4", "intro", "u") is not None