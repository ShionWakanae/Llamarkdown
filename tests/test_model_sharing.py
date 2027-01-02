# -*- coding: utf-8 -*-
"""模型实例复用回归测试：reranker 与 query embedding 在进程内只初始化一次。"""

import ast
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SETTINGS_PATH = ROOT / "src" / "utils" / "settings.py"
ENGINE_PATH = ROOT / "src" / "rag" / "engine.py"
CACHE_PATH = ROOT / "src" / "rag" / "cache.py"


def _load_settings_class(env_overrides=None):
    tree = ast.parse(SETTINGS_PATH.read_text(encoding="utf-8"))
    cls = next(
        n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Settings"
    )

    created = {"reranker": 0, "reranker_kwargs": None, "embedding": 0}
    env = {
        "LLM_API_BASE": "http://localhost",
        "LLM_API_KEY": "k",
        "LLM_MODEL": "m",
        "EMBEDDING_MODEL": "embed",
        "RERANKER_MODEL": "rerank",
        "STORAGE_SECRET": "s",
    }
    if env_overrides:
        env.update(env_overrides)

    class FakeReranker:
        def __init__(self, model=None, **kwargs):
            created["reranker"] += 1
            created["reranker_kwargs"] = {"model": model, **kwargs}

    class FakeEmbedding:
        def __init__(self, **kwargs):
            created["embedding"] += 1

    ns = {
        "os": types.SimpleNamespace(getenv=lambda key, default=None: env.get(key, default)),
        "load_dotenv": lambda path: None,
        "PROJECT_ROOT": ROOT,
        "MyLLM": lambda **kwargs: types.SimpleNamespace(**kwargs),
        "FlagReranker": FakeReranker,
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
    # 未配置 RERANKER_DEVICE / RERANKER_BATCH_SIZE 时默认 cuda + fp16 + batch 16
    assert created["reranker_kwargs"] == {
        "model": "rerank",
        "use_fp16": True,
        "devices": "cuda",
        "batch_size": 16,
    }

    model1 = s.get_query_embed_model()
    model2 = s.get_query_embed_model()
    assert model1 is model2
    assert created["embedding"] == 1


def test_reranker_device_and_batch_size_from_env():
    Settings, created = _load_settings_class(
        {"RERANKER_DEVICE": "cpu", "RERANKER_BATCH_SIZE": "8"}
    )
    s = Settings()
    s.get_reranker()
    assert created["reranker_kwargs"]["devices"] == "cpu"
    assert created["reranker_kwargs"]["use_fp16"] is False
    assert created["reranker_kwargs"]["batch_size"] == 8


def test_engine_and_cache_reuse_shared_models():
    engine_src = ENGINE_PATH.read_text(encoding="utf-8")
    cache_src = CACHE_PATH.read_text(encoding="utf-8")
    assert "HuggingFaceEmbedding(" not in engine_src
    assert "FlagEmbeddingReranker(" not in engine_src
    assert "FlagReranker(" not in engine_src
    assert "settings.get_reranker()" in engine_src
    assert "settings.reranker =" not in engine_src
    assert "FlagRerankerPostprocessor(" in engine_src
    assert "batch_size=settings.reranker_batch_size" in engine_src
    assert "settings.get_query_embed_model()" in engine_src
    assert "HuggingFaceEmbedding(" not in cache_src
    assert "settings.get_query_embed_model()" in cache_src