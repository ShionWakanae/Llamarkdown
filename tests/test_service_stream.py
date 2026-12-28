# -*- coding: utf-8 -*-
"""service.py 流式输出回归测试：raw chunk 容错与 <think> 标签跨包解析。"""

import ast
import time
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVICE_PATH = ROOT / "src" / "rag" / "service.py"


def _parse_service():
    return ast.parse(SERVICE_PATH.read_text(encoding="utf-8"))


def _load_stream_helpers():
    tree = _parse_service()
    nodes = [
        n
        for n in tree.body
        if (isinstance(n, ast.ClassDef) and n.name == "ThinkStreamParser")
    ]
    assert nodes, "ThinkStreamParser not found"
    ns = {}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(SERVICE_PATH), "exec"), ns)
    return ns["ThinkStreamParser"]


def test_think_parser_handles_split_tags_and_mixed_content():
    Parser = _load_stream_helpers()

    p = Parser()
    r1, a1 = p.feed("前文<think>推理")
    assert (r1, a1) == ("推理", "前文")
    r2, a2 = p.feed("</thi")
    assert (r2, a2) == ("", "")
    r3, a3 = p.feed("nk>后文")
    assert (r3, a3) == ("", "后文")
    assert p.flush() == ("", "")


def test_think_parser_char_by_char_and_case_insensitive():
    Parser = _load_stream_helpers()
    p = Parser()
    reasoning = []
    answer = []
    for ch in "<THINK>ABC</THINK>XYZ":
        r, a = p.feed(ch)
        if r:
            reasoning.append(r)
        if a:
            answer.append(a)
    r_tail, a_tail = p.flush()
    assert "".join(reasoning) + r_tail == "ABC"
    assert "".join(answer) + a_tail == "XYZ"


def test_think_parser_flushes_unclosed_or_partial_tag():
    Parser = _load_stream_helpers()
    p = Parser()
    assert p.feed("abc<thi") == ("", "abc")
    assert p.flush() == ("", "<thi")

    p2 = Parser()
    assert p2.feed("<think>only reasoning") == ("only reasoning", "")
    assert p2.flush() == ("", "")


def _load_stream_answer(fake_engine):
    tree = _parse_service()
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
        "answer_cache": types.SimpleNamespace(save=lambda **kw: True),
    }
    # ThinkStreamParser + RagService._stream_answer
    class_nodes = [
        n
        for n in tree.body
        if isinstance(n, ast.ClassDef) and n.name == "ThinkStreamParser"
    ]
    service_cls = next(
        n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "RagService"
    )
    method = next(
        n for n in service_cls.body if isinstance(n, ast.FunctionDef) and n.name == "_stream_answer"
    )
    exec(
        compile(
            ast.Module(body=class_nodes + [method], type_ignores=[]),
            str(SERVICE_PATH),
            "exec",
        ),
        ns,
    )
    return ns["_stream_answer"]


class _FakeUsage:
    def reset(self):
        pass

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


def _chunk(text="", raw=None):
    return types.SimpleNamespace(text=text, raw=raw)


def test_stream_answer_handles_raw_none_dict_and_split_think_tags():
    chunks = [
        _chunk(text="", raw=None),
        _chunk(text="", raw={"choices": []}),
        _chunk(text="", raw={"choices": [{"delta": {"reasoning_content": "思考A"}}]}),
        _chunk(
            text="",
            raw=types.SimpleNamespace(
                choices=[
                    types.SimpleNamespace(
                        delta=types.SimpleNamespace(reasoning="思考B")
                    )
                ]
            ),
        ),
        _chunk(text="<thi"),
        _chunk(text="nk>内部</thi"),
        _chunk(text="nk>答案<thi"),
        _chunk(text="nk>尾巴"),
    ]

    def query(question, mode):
        yield {
            "type": "response",
            "question_type": "RAG",
            "stream": iter(chunks),
            "source_nodes": [],
            "need_cache": False,
            "last_retrieval_query": "q",
            "last_presentation_intent": "intro",
            "last_user_intent": "u",
        }

    stream_answer = _load_stream_answer(types.SimpleNamespace(query=query))
    events = list(stream_answer(types.SimpleNamespace(), "q", "normal", _FakeUsage()))

    reasoning = "".join(e["text"] for e in events if e["type"] == "reasoning")
    answer = "".join(e["text"] for e in events if e["type"] == "token")
    assert reasoning == "思考A思考B内部尾巴"
    assert answer == "答案"
    status = next(e for e in events if e["type"] == "status")
    assert status["got_answer"] is True