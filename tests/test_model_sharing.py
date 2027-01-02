# -*- coding: utf-8 -*-
"""模型实例复用回归测试：reranker 与 query embedding 在进程内只初始化一次。"""

import ast
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SETTINGS_PATH = ROOT / "src" / "utils" / "settings.py"
ENGINE_PATH = ROOT / "src" / "rag" / "engine.py"
CACHE_PATH = ROOT / "src" / "rag" / "cache.py"


def _load_settings_class():
    tree = ast.parse(SETTINGS_PATH.read_text(encoding="utf-8"))
    cls = next(
        n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Settings"
    )

    created = {"reranker": 0, "embedding": 0}
    env = {
        "LLM_API_BASE": "http://localhost",
        "LLM_API_KEY": "k",
        "LLM_MODEL": "m",
        "EMBEDDING_MODEL": "embed",
        "RERANKER_MODEL": "rerank",
        "STORAGE_SECRET": "s",
    }

    class FakeReranker:
        def __init__(self, **kwargs):
            created["reranker"] += 1

    class FakeEmbedding:
        def __init__(self, **kwargs):
            created["embedding"] += 1

    ns = {
        "os": types.SimpleNamespace(getenv=lambda key, default=None: env.get(key, default)),
        "load_dotenv": lambda path: None,
        "PROJECT_ROOT": ROOT,
        "MyLLM": lambda **kwargs: types.SimpleNamespace(**kwargs),
        "FlagEmbeddingReranker": FakeReranker,
        "HuggingFaceEmbedding": FakeEmbedding,
    }
    exec(compile(ast.Module(body=[cls], type_ignores=[]), str(SETTINGS_PATH), "exec"), ns)
    return ns["Settings"], created


def test_settings_creates_single_shared_embedding_and_reranker():
    Settings, created = _load_settings_class()
    s = Settings()
    # 懒加载：仅导入配置不应创建任何模型
    assert created["reranker"] == 0
    assert created["embedding"] == 0

    reranker1 = s.get_reranker()
    reranker2 = s.get_reranker()
    assert reranker1 is reranker2
    assert created["reranker"] == 1

    model1 = s.get_query_embed_model()
    model2 = s.get_query_embed_model()
    assert model1 is model2
    assert created["embedding"] == 1


def test_engine_and_cache_reuse_shared_models():
    engine_src = ENGINE_PATH.read_text(encoding="utf-8")
    cache_src = CACHE_PATH.read_text(encoding="utf-8")
    assert "HuggingFaceEmbedding(" not in engine_src
    assert "FlagEmbeddingReranker(" not in engine_src
    assert "settings.get_reranker()" in engine_src
    assert "settings.reranker" not in engine_src
    assert "settings.get_query_embed_model()" in engine_src
    assert "HuggingFaceEmbedding(" not in cache_src
    assert "settings.get_query_embed_model()" in cache_src