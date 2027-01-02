import sqlite3
import json
import hashlib
import time
import threading
from pathlib import Path
import numpy as np
from utils.settings import settings, CACHE_DB_PATH, REF_MD_DIR
from utils.logger import logger

log = logger.log

MAX_CACHE_ENTRIES = 2000
KNOWLEDGE_HASH_TTL = 30.0


def serialize_source_nodes(nodes):
    result = []

    for node in nodes:
        metadata = node.metadata or {}

        result.append(
            {
                "score": round(
                    node.score or 0,
                    4,
                ),
                "file_name": metadata.get(
                    "file_name",
                    "",
                ),
                "file_path": metadata.get(
                    "file_path",
                    "",
                ),
                "header_path": metadata.get(
                    "header_path",
                    "",
                ),
                "line_start": metadata.get(
                    "line_start",
                ),
                "line_end": metadata.get(
                    "line_end",
                ),
            }
        )

    return result


class AnswerCache:
    # 有界 embedding 记忆缓存大小（搜索结果与写入共用同一份向量）
    EMBEDDING_MEMO_SIZE = 128

    def __init__(self):
        Path(CACHE_DB_PATH).parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        self._lock = threading.RLock()
        self._hash_lock = threading.Lock()
        self._embedding_lock = threading.Lock()
        self._embedding_memo = {}
        self._knowledge_hash_cache = None

        self.conn = sqlite3.connect(
            CACHE_DB_PATH,
            check_same_thread=False,
            timeout=30,
        )

        with self._lock:
            # 并发读写：WAL + busy_timeout，避免多线程同时查询/写入时 database is locked
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA busy_timeout=30000")
            self.conn.execute(
                """
                CREATE TABLE IF NOT EXISTS answer_cache (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,

                    cache_key TEXT,
                    retrieval_query TEXT,
                    presentation_intent TEXT,
                    user_intent TEXT,

                    answer TEXT,

                    source_nodes TEXT,

                    embedding TEXT,

                    knowledge_hash TEXT,

                    created_at INTEGER
                )
                """
            )
            # 清理历史重复项后建立唯一索引，防止同一问题重复写入导致表无限增长
            self.conn.execute(
                """
                DELETE FROM answer_cache
                WHERE id NOT IN (
                    SELECT MAX(id)
                    FROM answer_cache
                    GROUP BY knowledge_hash, cache_key
                )
                """
            )
            self.conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_answer_cache_key
                ON answer_cache (knowledge_hash, cache_key)
                """
            )
            self.conn.commit()

        self.embed_model = settings.get_query_embed_model()

        self.knowledge_hash = self.build_knowledge_hash()
        self._knowledge_hash_cache = (time.monotonic(), self.knowledge_hash)
        deleted = self.invalidate_old_cache()
        cache_delete_msg = "" if deleted == 0 else f", {deleted} old entries removed"
        log(f"[Cache] ready{cache_delete_msg}")

    # build cache query
    def build_cache_query(
        self,
        retrieval_query: str,
        presentation_intent: str,
        user_intent: str,
    ):
        return f"""
检索问题:
{retrieval_query}

用户意图:
{user_intent}

输出要求:
{presentation_intent}
        """.strip()

    # embedding
    def embed_text(self, text: str):
        key = hashlib.md5(text.encode("utf-8")).hexdigest()

        with self._embedding_lock:
            cached = self._embedding_memo.get(key)
            if cached is not None:
                # LRU：命中后移到末尾，便于淘汰最久未用的向量
                del self._embedding_memo[key]
                self._embedding_memo[key] = cached
                return cached

        emb = np.array(
            self.embed_model.get_text_embedding(text),
            dtype=np.float32,
        )

        with self._embedding_lock:
            # 刷新位置后写入，并按上限淘汰最旧的条目
            self._embedding_memo.pop(key, None)
            self._embedding_memo[key] = emb
            while len(self._embedding_memo) > self.EMBEDDING_MEMO_SIZE:
                oldest_key = next(iter(self._embedding_memo))
                del self._embedding_memo[oldest_key]

        return emb

    # cosine similarity
    def cosine_similarity(
        self,
        a: np.ndarray,
        b: np.ndarray,
    ):
        denom = np.linalg.norm(a) * np.linalg.norm(b)

        if denom == 0:
            return 0.0

        return float(np.dot(a, b) / denom)

    # knowledge hash
    def build_knowledge_hash(self):
        base = []
        root = (Path(settings.app_doc_path) / REF_MD_DIR).resolve()
        if not root.exists():
            return "empty"

        for path in sorted(root.rglob("*")):
            if path.is_file():
                stat = path.stat()

                base.append(f"{path}:{stat.st_size}:{int(stat.st_mtime)}")

        joined = "\n".join(base)
        return hashlib.md5(joined.encode("utf-8")).hexdigest()

    def get_knowledge_hash(self):
        """带 TTL 的知识库指纹缓存，避免每次查询/写入都全量扫描 ref_md。"""
        now = time.monotonic()
        with self._hash_lock:
            cached = self._knowledge_hash_cache
            if cached is not None and (now - cached[0]) < KNOWLEDGE_HASH_TTL:
                return cached[1]
            value = self.build_knowledge_hash()
            self._knowledge_hash_cache = (now, value)
            return value

    # search cache
    def search(
        self,
        retrieval_query: str,
        presentation_intent: str,
        user_intent: str,
        threshold=0.93,
        top_k=5,
    ):
        knowledge_hash = self.get_knowledge_hash()

        with self._lock:
            rows = self.conn.execute(
                """
                SELECT
                    id,
                    answer,
                    source_nodes,
                    embedding,
                    retrieval_query,
                    presentation_intent,
                    user_intent
                FROM answer_cache
                WHERE knowledge_hash = ?
                  AND presentation_intent = ?
                  AND retrieval_query = ?
                ORDER BY id DESC
                LIMIT 1000
                """,
                (knowledge_hash, presentation_intent, retrieval_query),
            ).fetchall()

        # 没有任何候选行时无需在 CPU 上计算查询 embedding
        if not rows:
            return None

        cache_query = self.build_cache_query(
            retrieval_query=retrieval_query,
            presentation_intent=presentation_intent,
            user_intent=user_intent,
        )
        query_emb = self.embed_text(cache_query)

        scored = []
        for row in rows:
            (
                cache_id,
                answer,
                serialized_nodes,
                embedding_json,
                cached_query,
                cached_presentation,
                cached_user_intent,
            ) = row

            try:
                emb = np.array(
                    json.loads(embedding_json),
                    dtype=np.float32,
                )
                score = self.cosine_similarity(
                    query_emb,
                    emb,
                )

                # filter by presentation intent, like: brief vs detailed.
                if cached_presentation != presentation_intent:
                    continue
                # filter by keyword. like: 中兴 vs 华为
                if cached_query != retrieval_query:
                    continue

                scored.append(
                    {
                        "id": cache_id,
                        "score": score,
                        "answer": answer,
                        "_serialized_nodes": serialized_nodes,
                        "retrieval_query": cached_query,
                        "presentation_intent": cached_presentation,
                        "user_intent": cached_user_intent,
                    }
                )

            except Exception:
                continue

        scored.sort(
            key=lambda x: x["score"],
            reverse=True,
        )

        if not scored:
            return None

        top_results = scored[:top_k]
        best = top_results[0]
        if best["score"] < threshold:
            return None

        for item in top_results:
            serialized_nodes = item.pop("_serialized_nodes", None)
            source_nodes = []
            if serialized_nodes:
                try:
                    source_nodes = json.loads(serialized_nodes)
                except Exception:
                    pass
            item["source_nodes"] = source_nodes

        return {
            "best": best,
            "top_results": top_results,
        }

    # delete old cache
    def invalidate_old_cache(self):
        with self._lock:
            cursor = self.conn.execute(
                """
                DELETE FROM answer_cache
                WHERE knowledge_hash <> ?
                """,
                (self.knowledge_hash,),
            )
            deleted = cursor.rowcount
            self.conn.commit()
            if deleted > 0:
                self.conn.execute("VACUUM")
            return deleted

    # save cache
    def save(
        self,
        retrieval_query: str,
        presentation_intent: str,
        user_intent: str,
        answer: str,
        source_nodes: list = None,
    ):
        answer = (answer or "").strip()
        serialized_nodes = json.dumps(
            serialize_source_nodes(source_nodes),
            ensure_ascii=False,
        )
        # skip low quality
        if not answer:
            return False

        if len(answer) < 20:
            return False

        if answer.startswith(
            (
                "不知道",
                "我不知道",
                "无法回答",
            )
        ):
            return False

        knowledge_hash = self.get_knowledge_hash()
        cache_query = self.build_cache_query(
            retrieval_query=retrieval_query,
            presentation_intent=presentation_intent,
            user_intent=user_intent,
        )

        # 与 search 使用同一段 cache_query；embed_text 的有界缓存会直接复用
        # 搜索结果阶段算好的向量，避免同一问题重复做 CPU embedding。
        embedding = self.embed_text(cache_query)
        embedding_json = json.dumps(
            embedding.tolist(),
            ensure_ascii=False,
        )

        cache_key = hashlib.md5(cache_query.encode("utf-8")).hexdigest()
        with self._lock:
            self.conn.execute(
                """
                INSERT INTO answer_cache (
                    cache_key,
                    retrieval_query,
                    presentation_intent,
                    user_intent,
                    answer,
                    source_nodes,
                    embedding,
                    knowledge_hash,
                    created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(knowledge_hash, cache_key) DO UPDATE SET
                    retrieval_query = excluded.retrieval_query,
                    presentation_intent = excluded.presentation_intent,
                    user_intent = excluded.user_intent,
                    answer = excluded.answer,
                    source_nodes = excluded.source_nodes,
                    embedding = excluded.embedding,
                    created_at = excluded.created_at
                """,
                (
                    cache_key,
                    retrieval_query,
                    presentation_intent,
                    user_intent,
                    answer,
                    serialized_nodes,
                    embedding_json,
                    knowledge_hash,
                    int(time.time()),
                ),
            )
            # 仅保留最新 MAX_CACHE_ENTRIES 条，避免缓存表无限增长
            self.conn.execute(
                """
                DELETE FROM answer_cache
                WHERE id NOT IN (
                    SELECT id FROM answer_cache
                    ORDER BY id DESC
                    LIMIT ?
                )
                """,
                (MAX_CACHE_ENTRIES,),
            )
            self.conn.commit()
        return True


answer_cache = AnswerCache()
