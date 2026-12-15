"""集中配置：所有可调参数都收在这里，便于写进技术文档与做消融实验。"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    """极简 .env 解析：不引入额外依赖，也避免 python-dotenv 的覆盖行为。"""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv(ROOT / ".env")


@dataclass(frozen=True)
class Price:
    """计价单位：人民币元 / 百万 token。"""

    input: float
    output: float


# 云端价格表（元/百万 token）。数值以 2026-10 官方公示价存档，评审若不认可可在此单点替换。
DEFAULT_PRICES: Dict[str, Price] = {
    "deepseek-chat": Price(input=2.0, output=8.0),
    "qwen-plus": Price(input=0.8, output=2.0),
    "glm-4-flash": Price(input=0.0, output=0.0),
}


@dataclass
class Settings:
    # 推理端
    # 本地后端：ollama（开发，需守护进程）| llamacpp（部署，进程内推理）
    local_backend: str = os.getenv("LOCAL_BACKEND", "ollama")
    local_model_path: str = os.getenv("LOCAL_MODEL_PATH", "models/qwen2.5-1.5b-instruct-q4_k_m.gguf")
    local_base_url: str = os.getenv("LOCAL_BASE_URL", "http://127.0.0.1:8080/v1").rstrip("/")
    local_served_model: str = os.getenv("LOCAL_SERVED_MODEL", "qwen2.5-1.5b")
    local_model: str = os.getenv("LOCAL_MODEL", "qwen2.5:1.5b")
    ollama_host: str = os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434")
    cloud_model: str = os.getenv("CLOUD_MODEL", "deepseek-chat")
    cloud_base_url: str = os.getenv("CLOUD_BASE_URL", "https://api.deepseek.com/v1").rstrip("/")
    cloud_api_key: str = os.getenv("CLOUD_API_KEY", "")
    prices: Dict[str, Price] = field(default_factory=lambda: dict(DEFAULT_PRICES))

    # 国赛 Agent 规划器：auto=云端可用时走 Function Calling，否则规则回退
    agent_planner: str = os.getenv("AGENT_PLANNER", "auto")

    # 路由旋钮
    theta_local: float = float(os.getenv("THETA_LOCAL", "0.45"))
    tau_confidence: float = float(os.getenv("TAU_CONFIDENCE", "0.55"))
    enable_escalation: bool = os.getenv("ENABLE_ESCALATION", "1") == "1"
    budget_cny: float = float(os.getenv("BUDGET_CNY", "20.0"))

    # 路由策略：rule=可解释的题面规则；learned=预测本地答对概率
    router_mode: str = os.getenv("ROUTER_MODE", "rule")
    router_model_path: str = os.getenv("ROUTER_MODEL_PATH", "data/router_model.json")
    # 论文场景单独一份模型：它多了 4 维检索特征，和算术题的 14 维模型不能混用
    router_model_path_paper: str = os.getenv(
        "ROUTER_MODEL_PATH_PAPER", "data/router_model_paper.json"
    )
    # 学习型路由下，本地答对概率高于「阈值 + margin」时不再做置信度自评，
    # 避免把已经很有把握的简单题又送去云端
    escalation_margin: float = float(os.getenv("ESCALATION_MARGIN", "0.10"))

    # D5 检索：bm25=旧基线；dense=仅向量；hybrid=BM25+双语索引 与 英文原文 Dense 做 RRF
    # Dense 模型不可用时会自动回退 bm25，并在 /api/health 与评测 summary 里报告实际模式。
    retrieval_mode: str = os.getenv("RETRIEVAL_MODE", "hybrid")
    dense_model: str = os.getenv(
        "DENSE_MODEL", "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    )
    dense_model_cache: str = os.getenv("DENSE_MODEL_CACHE", "models/fastembed")
    dense_vector_cache: str = os.getenv("DENSE_VECTOR_CACHE", "data/papers/.cache/embeddings")
    dense_batch_size: int = int(os.getenv("DENSE_BATCH_SIZE", "16"))
    rrf_k: int = int(os.getenv("RRF_K", "60"))
    # 在 101 道可答题的检索消融上，BM25 权重 6.0 的 hit@5 0.950 优于纯 BM25 0.941
    # 与 1.5（0.911），因此默认保守地偏向已经很强的双语 BM25。
    rrf_bm25_weight: float = float(os.getenv("RRF_BM25_WEIGHT", "6.0"))
    rrf_dense_weight: float = float(os.getenv("RRF_DENSE_WEIGHT", "1.0"))

    # D6 Future Work：语义聚类阈值与「疑似已被更晚论文解决」阈值
    future_similarity_threshold: float = float(os.getenv("FUTURE_SIMILARITY_THRESHOLD", "0.72"))
    future_resolved_threshold: float = float(os.getenv("FUTURE_RESOLVED_THRESHOLD", "0.62"))

    # D7 arXiv 自动检索/推荐：默认只追 2024 年及以后，避免把早期同主题论文当「最新进展」
    arxiv_year_from: int = int(os.getenv("ARXIV_YEAR_FROM", "2024"))

    # 生成参数
    # 默认 256：本地 CPU 推理约 4 tok/s，上限过高只会让单次请求拖到一分钟
    max_tokens: int = int(os.getenv("MAX_TOKENS", "256"))
    temperature: float = float(os.getenv("TEMPERATURE", "0.2"))
    timeout_s: float = float(os.getenv("TIMEOUT_S", "60"))

    def price_of(self, model: str) -> Price:
        return self.prices.get(model, Price(input=0.0, output=0.0))

    @property
    def cloud_ready(self) -> bool:
        return bool(self.cloud_api_key)


settings = Settings()
