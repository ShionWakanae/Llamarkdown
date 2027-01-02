import os
import posixpath
from dotenv import load_dotenv
from utils.myLLM import MyLLM
from FlagEmbedding import FlagReranker
from llama_index.embeddings.huggingface import HuggingFaceEmbedding
from pathlib import Path
import re

version_num = "0.3.1"

REF_MD_DIR = "ref_md"
ORI_PDF_DIR = "ori_pdf"

# 基于项目根推导绝对路径，避免不同工作目录启动导致读写错位
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
CACHE_DB_PATH = str(PROJECT_ROOT / "storage" / "cache" / "cache.db")
CHROMA_DB_PATH = str(PROJECT_ROOT / "storage" / "chroma_db")
DICT_PATH = str(PROJECT_ROOT / "storage" / "dict")


def rewrite_image_paths(md_str: str, path: str) -> str:
    ref_md_root = (Path(settings.app_doc_path) / REF_MD_DIR).resolve()
    try:
        relative_dir = Path(path).resolve().parent.relative_to(ref_md_root).as_posix()
    except ValueError:
        # 路径不在 ref_md 目录下时原样返回，避免整个查询/预览失败
        return md_str
    if relative_dir == ".":
        relative_dir = ""

    _EXTERNAL_URL_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")

    def repl(m):
        image_path = m.group(2).strip().replace("\\", "/")
        # 空路径、锚点、外链（https:// 等）、协议相对地址、已改写的静态路径保持原样
        if (
            not image_path
            or image_path.startswith("#")
            or image_path.startswith("//")
            or image_path.startswith("/static/ref_md/")
            or _EXTERNAL_URL_RE.match(image_path)
        ):
            return m.group(0)

        clean_path = image_path.lstrip("/")
        if relative_dir:
            clean_path = posixpath.join(relative_dir, clean_path)
        clean_path = posixpath.normpath(clean_path)
        return f"![{m.group(1)}](/static/ref_md/{clean_path})"

    return re.sub(
        r"!\[(.*?)\]\((.*?)\)",
        repl,
        md_str,
    )


class Settings:
    def __init__(self):
        # 显式指定 .env 路径，避免依赖启动时的当前工作目录
        load_dotenv(PROJECT_ROOT / ".env")
        self.webui_username = os.getenv("WEBUI_USERNAME")
        self.webui_password = os.getenv("WEBUI_PASSWORD")
        self.host = os.getenv("HOST", "127.0.0.1")
        # 仅监听本机时才允许空用户名/密码登录
        self.local_only = self.host in ("127.0.0.1", "localhost", "::1")
        self.port = int(os.getenv("PORT", "7860"))
        # LLM
        self.llm_api_base = self._required("LLM_API_BASE")
        self.llm_api_key = self._required("LLM_API_KEY")
        self.llm_model = self._required("LLM_MODEL")
        self.llm_model_small = (
            os.getenv("LLM_MODEL_SMALL", "").strip() or self.llm_model
        )
        self.vision_api_base = os.getenv("VISION_API_BASE", "")
        self.vision_api_key = os.getenv("VISION_API_KEY", "")
        self.vision_model = os.getenv("VISION_MODEL", "")

        # Embedding / Reranker
        self.embedding_model = self._required("EMBEDDING_MODEL")
        self.reranker_model = self._required("RERANKER_MODEL")
        # 可选：重排模型设备（默认 cuda，显存紧张时可临时设 cpu，但会慢很多）
        self.reranker_device = os.getenv("RERANKER_DEVICE", "cuda").strip() or "cuda"
        self.reranker_batch_size = int(os.getenv("RERANKER_BATCH_SIZE", "16") or 16)
        self.embedding_device_index = os.getenv("EMBEDDING_DEVICE", "cuda")
        self.embedding_device_query = (
            "cpu"  # Yes!!! fixed to CPU!!! do not change this!!!
        )

        # Chunk
        self.chunk_size = int(os.getenv("CHUNK_SIZE", "1000"))
        self.chunk_overlap = int(os.getenv("CHUNK_OVERLAP", "80"))

        # Retrieval
        self.retrieval_vector_top_k = int(os.getenv("RETRIEVAL_VECTOR_TOP_K", "15"))
        self.retrieval_bm25_top_k = int(os.getenv("RETRIEVAL_BM25_TOP_K", "15"))
        self.vector_similarity_top_k = int(os.getenv("VECTOR_SIMILARITY_TOP_K", "30"))
        self.retrieval_rerank_top_n = int(os.getenv("RETRIEVAL_RERANK_TOP_N", "5"))
        self.retrieval_rerank_top_n_max = int(
            os.getenv("RETRIEVAL_RERANK_TOP_N_MAX", "10")
        )

        # Other
        self.app_doc_path = os.getenv("APP_DOC_PATH", "")
        self.storage_secret = self._required("STORAGE_SECRET")  # you need this

        # Prompts
        self.rag_system_prompt = """
你是一个企业知识库问答助手。
""".strip()

        self.rewrite_system_prompt = """
你是一个分析用户输入的助手。
""".strip()

        # Initialize models
        self.rag_llm = MyLLM(
            base_url=self.llm_api_base,
            api_key=self.llm_api_key,
            model=self.llm_model,
            system_prompt=self.rag_system_prompt,
            temperature=0.0,
            extra_body={
                "repeat_penalty": 1.1,
            },
            max_tokens=5120,
        )

        self.rewrite_llm = MyLLM(
            base_url=self.llm_api_base,
            api_key=self.llm_api_key,
            model=self.llm_model_small,
            system_prompt=self.rewrite_system_prompt,
            temperature=0.0,
            max_tokens=2048,
        )

        self._reranker = None
        self._query_embed_model = None

    def get_reranker(self):
        """Lazily create and share the reranker model.

        Only query paths need it; convert/index CLIs import settings for
        paths and chunk sizes and should not pay for loading a reranker.
        Uses FlagReranker directly (not llama-index's wrapper) so device,
        fp16 and batch size are configurable via RERANKER_DEVICE /
        RERANKER_BATCH_SIZE.
        """
        if self._reranker is None:
            use_fp16 = not self.reranker_device.lower().startswith("cpu")
            self._reranker = FlagReranker(
                self.reranker_model,
                use_fp16=use_fp16,
                devices=self.reranker_device,
                batch_size=self.reranker_batch_size,
            )
        return self._reranker

    def get_query_embed_model(self):
        """Lazily create and share the query-side embedding model."""
        if self._query_embed_model is None:
            self._query_embed_model = HuggingFaceEmbedding(
                model_name=self.embedding_model,
                device=self.embedding_device_query,
                embed_batch_size=8,
            )
        return self._query_embed_model

    def _required(self, key: str):
        value = os.getenv(key)
        if not value:
            raise ValueError(f"Missing required environment variable: {key}")

        return value


settings = Settings()
