import hashlib
import json
import math
import re
from collections import Counter

import config
from analysis_agent.json_utils import _extract_json_object
from analysis_agent.model_http import post_json
from analysis_agent.settings import encode


class ChatModel:
    """OpenAI-compatible chat provider with MiMo-compatible defaults."""

    def __init__(self):
        self.api_key = config._load_api_key("RESEARCH_CHAT_API_KEY") or config.MIMO_API_KEY
        self.base_url = (config._load_api_key("RESEARCH_CHAT_BASE_URL") or config.MIMO_BASE_URL).rstrip("/")
        self.model = config._load_api_key("RESEARCH_CHAT_MODEL") or config.MIMO_MODEL
        self.is_mimo = self.base_url == config.MIMO_BASE_URL.rstrip("/")

    def __call__(self, system: str, data: dict) -> dict:
        if not self.api_key:
            raise ValueError("请设置 MIMO_API_KEY 或 RESEARCH_CHAT_API_KEY")
        payload = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": encode(data)}],
            "response_format": {"type": "json_object"},
            "temperature": 0,
            "max_tokens": 1400,
        }
        if self.is_mimo:
            payload["thinking"] = {"type": "disabled"}
        response = post_json(
            f"{self.base_url}/chat/completions",
            headers={"Authorization": f"Bearer {self.api_key}"},
            payload=payload,
            timeout=30,
            model=self.model,
            endpoint="analysis_chat",
        )
        result = json.loads(_extract_json_object(response["choices"][0]["message"]["content"] or ""))
        if not isinstance(result, dict):
            raise ValueError("模型必须返回 JSON 对象")
        return result


def chat(system: str, data: dict) -> dict:
    return ChatModel()(system, data)


class Embeddings:
    def __init__(self):
        self.model = config._load_api_key("AGENT_EMBEDDING_MODEL")
        self.base_url = config._load_api_key("AGENT_EMBEDDING_BASE_URL").rstrip("/")
        self.key = config._load_api_key("AGENT_EMBEDDING_API_KEY")
        if bool(self.model) != bool(self.base_url):
            raise ValueError("请同时设置 AGENT_EMBEDDING_MODEL 和 AGENT_EMBEDDING_BASE_URL")
        self.version = f"{self.base_url}/{self.model}" if self.model else "character-ngram-v1"

    def __call__(self, text: str) -> list[float]:
        if self.model:
            return self._request(text, 1)[0]

        normalized = re.sub(r"\s+", "", text.casefold())
        grams = Counter(normalized[i : i + width] for width in (1, 2, 3) for i in range(len(normalized) - width + 1))
        vector = [0.0] * 512
        for gram, count in grams.items():
            index = int.from_bytes(hashlib.blake2b(gram.encode(), digest_size=4).digest()) % len(vector)
            vector[index] += math.log1p(count)
        return vector

    def semantic_batch(self, texts: list[str]) -> list[list[float]]:
        if not self.model or not texts:
            return []
        return self._request(texts, len(texts))

    def _request(self, value, count):
        response = post_json(
            f"{self.base_url}/embeddings",
            headers={"Authorization": f"Bearer {self.key}"} if self.key else {},
            payload={"model": self.model, "input": value},
            timeout=20,
            model=self.model,
            endpoint="embeddings",
        )
        data = response["data"]
        if count == 1 and len(data) == 1 and "index" not in data[0]:
            data = [{**data[0], "index": 0}]
        vectors = {}
        for entry in data:
            index = entry["index"]
            vector = entry["embedding"]
            if (
                type(index) is not int
                or index in vectors
                or not isinstance(vector, list)
                or not vector
                or not all(isinstance(item, (float, int)) and math.isfinite(item) for item in vector)
                or not any(vector)
            ):
                raise ValueError("向量服务返回了无效向量")
            vectors[index] = vector
        if set(vectors) != set(range(count)) or len({len(vector) for vector in vectors.values()}) != 1:
            raise ValueError("向量服务返回的数量或维度不一致")
        return [vectors[index] for index in range(count)]
