# -*- coding: utf-8 -*-
"""并发查询隔离回归测试：请求级状态不能挂到共享单例上。"""

import ast
import re
import time
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENGINE_PATH = ROOT / "src" / "rag" / "engine.py"
SERVICE_PATH = ROOT / "src" / "rag" / "service.py"


def _load_method(path: Path, class_name: str, method_name: str, namespace: dict):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    cls = next(
        n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == class_name
    )
    fn = next(
        n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == method_name
    )
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(path), "exec"), namespace)
    return namespace[method_name]


def _load_class(path: Path, class_name: str, namespace: dict):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    cls = next(
        n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == class_name
    )
    exec(compile(ast.Module(body=[cls], type_ignores=[]), str(path), "exec"), namespace)
    return namespace[class_name]


class QueryAnalysis:
    def __init__(self, retrieval_query, user_intent, presentation_intent):
        self.question_type = "RAG"
        self.retrieval_query = retrieval_query
        self.user_intent = user_intent
        self.presentation_intent = presentation_intent


class FakeNavigator:
    def __init__(self, analyses):
        self.analyses = analyses

    def analyze_query(self, question, engine):
        return self.analyses[question]


class FakeEngine:
    def __init__(self, analyses):
        self.navigator = FakeNavigator(analyses)
        self.retriever = types.SimpleNamespace(retrieve=lambda q: [])
        self.reranker = types.SimpleNamespace(
            postprocess_nodes=lambda nodes, query_str=None: list(nodes)
        )
        self.usage = object()

    def dedup_nodes(self, nodes, sources=None):
        return list(nodes)

    def exact_search(self, *args, **kwargs):
        return []

    def normalize_nodes_metadata(self, nodes):
        return list(nodes)

    def dynamic_rerank_select(self, **kwargs):
        return []


def _build_query_fn(answer_cache):
    def count_tokens(text):
        return {
            "english_count": len(re.findall(r"[A-Za-z]+", text)),
            "chinese_count": len(re.findall(r"[\u4e00-\u9fff]", text)),
        }

    ns = {
        "time": time,
        "QueryMode": types.SimpleNamespace(
            NORMAL="normal", CONFIRM_RAG="confirm_rag", QUOTED="quoted"
        ),
        "QueryAnalysis": QueryAnalysis,
        "log": lambda *a, **k: None,
        "analyze_tokens": count_tokens,
        "answer_cache": answer_cache,
        "settings": types.SimpleNamespace(
            rag_llm=object(),
            retrieval_rerank_top_n=5,
            retrieval_rerank_top_n_max=10,
        ),
        "rewrite_image_paths": lambda text, path: text,
        "NodeWithScore": type("NodeWithScore", (), {}),
        "stream_with_usage": lambda llm, prompt, usage, eng: iter([]),
        "pangu_no_think": "",
    }
    return _load_method(ENGINE_PATH, "RagEngine", "query", ns), ns["QueryMode"]


def test_concurrent_queries_do_not_share_cache_state():
    answer_cache = types.SimpleNamespace(search=lambda **kwargs: None)
    query_fn, query_mode = _build_query_fn(answer_cache)

    analyses = {
        "QA": QueryAnalysis("alpha", "查配置", "intro"),
        "QB": QueryAnalysis("beta gamma", "", "intro"),
    }
    engine = FakeEngine(analyses)

    gens = {
        "A": query_fn(engine, "QA", query_mode.NORMAL),
        "B": query_fn(engine, "QB", query_mode.NORMAL),
    }
    events = {"A": [], "B": []}
    active = dict(gens)
    while active:
        for key in list(active):
            try:
                events[key].append(next(active[key]))
            except StopIteration:
                del active[key]

    resp_a = next(e for e in events["A"] if e["type"] == "response")
    resp_b = next(e for e in events["B"] if e["type"] == "response")

    assert resp_a["last_retrieval_query"] == "alpha"
    assert resp_a["last_user_intent"] == "查配置"
    assert resp_a["last_presentation_intent"] == "intro"
    assert resp_a["need_cache"] is True

    assert resp_b["last_retrieval_query"] == "beta gamma"
    assert resp_b["last_user_intent"] == "获取信息"
    assert resp_b["last_presentation_intent"] == "intro"
    assert resp_b["need_cache"] is False


def test_presentation_fallback_preserves_user_intent():
    answer_cache = types.SimpleNamespace(search=lambda **kwargs: None)
    query_fn, query_mode = _build_query_fn(answer_cache)

    analyses = {
        "Q": QueryAnalysis("alpha", "查配置", ""),
    }
    engine = FakeEngine(analyses)
    events = _collect(query_fn(engine, "Q", query_mode.NORMAL))
    resp = next(e for e in events if e["type"] == "response")

    assert resp["last_user_intent"] == "查配置"
    assert resp["last_presentation_intent"] == "intro"


def _build_service_fn(fake_engine, answer_cache):
    ns = {
        "time": time,
        "traceback": __import__("traceback"),
        "log": lambda *a, **k: None,
        "detect_quoted_query": lambda q: False,
        "sanitize_query": lambda q: q,
        "QueryMode": types.SimpleNamespace(NORMAL="normal", QUOTED="quoted"),
        "dict_engine": types.SimpleNamespace(
            query=lambda q: None, format_markdown=lambda entries: ""
        ),
        "engine": fake_engine,
        "answer_cache": answer_cache,
    }
    _load_class(SERVICE_PATH, "ThinkStreamParser", ns)
    return _load_method(SERVICE_PATH, "RagService", "_stream_answer", ns)


class FakeUsage:
    def __init__(self):
        self.reset_called = False

    def reset(self):
        self.reset_called = True

    def to_dict(self):
        return {
            "rewrite": {
                "source": "none",
                "model": "none",
                "prompt_tokens": 0,
                "completion_tokens": 0,
            },
            "answer": {
                "source": "none",
                "model": "none",
                "prompt_tokens": 0,
                "completion_tokens": 0,
            },
            "total": {"total_tokens": 0},
        }


def _collect(gen):
    out = []
    while True:
        try:
            out.append(next(gen))
        except StopIteration:
            return out


def _run_service(event_need_cache, shared_engine_need_cache):
    saved = []

    def save(**kwargs):
        saved.append(kwargs)
        return True

    def query(question, mode):
        yield {
            "type": "response",
            "question_type": "RAG",
            "stream": iter(["answer"]),
            "source_nodes": [],
            "need_cache": event_need_cache,
            "last_retrieval_query": "retrieval-key",
            "last_presentation_intent": "intro",
            "last_user_intent": "查配置",
        }

    fake_engine = types.SimpleNamespace(
        query=query,
        need_cache=shared_engine_need_cache,  # 共享字段已不应再被读取
    )
    answer_cache = types.SimpleNamespace(save=save)
    stream_answer = _build_service_fn(fake_engine, answer_cache)
    svc = types.SimpleNamespace()
    events = _collect(stream_answer(svc, "问题", "normal", FakeUsage()))
    return events, saved


def test_service_uses_response_need_cache_not_shared_engine_attribute():
    events, saved = _run_service(event_need_cache=False, shared_engine_need_cache=True)
    assert [e for e in events if e["type"] == "status"][0]["source"] == "llm"
    assert saved == []

    events, saved = _run_service(event_need_cache=True, shared_engine_need_cache=False)
    assert len(saved) == 1
    # 缓存键来自本次 response，而不是共享单例上的字段
    assert saved[0]["retrieval_query"] == "retrieval-key"
    assert saved[0]["presentation_intent"] == "intro"
    assert saved[0]["user_intent"] == "查配置"


def test_non_rag_debug_event_carries_usage_snapshot():
    def query(question, mode):
        yield {
            "type": "response",
            "question_type": "CHAT",
            "message": "你好",
            "stream": None,
            "source_nodes": [],
            "original_question": question,
        }

    fake_engine = types.SimpleNamespace(query=query)
    stream_answer = _build_service_fn(
        fake_engine, types.SimpleNamespace(save=lambda **kw: True)
    )
    events = _collect(
        stream_answer(types.SimpleNamespace(), "你好", "normal", FakeUsage())
    )
    debug = next(e for e in events if e["type"] == "debug")
    assert debug["usage"]["rewrite"]["source"] == "none"
    assert debug["usage"]["total"]["total_tokens"] == 0