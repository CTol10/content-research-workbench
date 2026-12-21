"""Chunk immutable post snapshots and index their original evidence."""

import hashlib
import math
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal, Protocol

from pydantic import BaseModel

EvidenceKind = Literal["body", "narration", "comment"]
CHUNK_SIZE = 600
CHUNK_OVERLAP = 100
INDEX_VERSION = "post-evidence-v1"


class Evidence(BaseModel):
    id: str
    kind: EvidenceKind
    title: str
    url: str
    text: str


@dataclass(frozen=True)
class Corpus:
    scope: str
    revision: str
    embedding_version: str


class EvidenceIndex(Protocol):
    def is_current(self, corpus: Corpus) -> int | None: ...

    def replace(self, corpus: Corpus, entries: Iterable[tuple[Evidence, list[float]]]) -> int: ...

    def search(
        self, corpus: Corpus, vector: list[float], *, kind: EvidenceKind | None, limit: int
    ) -> list[Evidence]: ...

    def read(self, corpus: Corpus, evidence_id: str) -> Evidence | None: ...


class ManagedEvidenceIndex(EvidenceIndex, Protocol):
    """Evidence index with explicit connection lifecycle management."""

    def open(self) -> None: ...

    def close(self) -> None: ...


class EvidenceEmbedder(Protocol):
    version: str

    def __call__(self, text: str) -> list[float]: ...

    def semantic_batch(self, texts: list[str]) -> list[list[float]]: ...


def chunks(text: str) -> Iterable[str]:
    text = re.sub(r"[\t\r ]+", " ", text.strip())
    start = 0
    while start < len(text):
        end = min(start + CHUNK_SIZE, len(text))
        if end < len(text):
            boundary = max(text.rfind(separator, start + CHUNK_SIZE // 2, end) for separator in "。！？\n!?")
            if boundary != -1:
                end = boundary + 1
        yield text[start:end].strip()
        if end == len(text):
            break
        start = end - CHUNK_OVERLAP


def corpus_for(scope: str, snapshots: list, embedding_version: str) -> Corpus:
    ids = "\n".join(sorted(snapshot_id for snapshot_id, _, _ in snapshots))
    revision = hashlib.sha256(f"{INDEX_VERSION}\n{ids}".encode()).hexdigest()
    return Corpus(scope, revision, embedding_version)


def post_evidence(snapshots: list) -> Iterable[Evidence]:
    for snapshot_id, post, rows in snapshots:
        title, url = post.get("title") or "未命名帖子", post.get("resolved_url") or post["url"]
        sources: tuple[tuple[EvidenceKind, Iterable[str]], ...] = (
            ("body", (post.get("body") or "",)),
            ("narration", (post.get("narration") or "",)),
            ("comment", dict.fromkeys(row["text"] for row, _, _ in rows)),
        )
        for kind, texts in sources:
            for source_index, text in enumerate(texts):
                for chunk_index, chunk in enumerate(chunks(text)):
                    key = f"{snapshot_id}:{kind}:{source_index}:{chunk_index}"
                    evidence_id = hashlib.sha256(key.encode()).hexdigest()[:24]
                    yield Evidence(id=evidence_id, kind=kind, title=title, url=url, text=chunk)


def validate_vector(vector: list[float]) -> list[float]:
    if not 1 <= len(vector) <= 16000 or not all(math.isfinite(value) for value in vector) or not any(vector):
        raise ValueError("嵌入向量必须包含 1 到 16000 个有限数值，且模长大于零")
    return vector


def embed_evidence(evidence: list[Evidence], embed: EvidenceEmbedder) -> list[tuple[Evidence, list[float]]]:
    entries: list[tuple[Evidence, list[float]]] = []
    for start in range(0, len(evidence), 32):
        batch = evidence[start : start + 32]
        texts = [f"{item.title}\n{item.text}" for item in batch]
        vectors = embed.semantic_batch(texts) or [embed(text) for text in texts]
        entries.extend((item, validate_vector(vector)) for item, vector in zip(batch, vectors, strict=True))
    if len({len(vector) for _, vector in entries}) > 1:
        raise ValueError("同一证据索引的嵌入向量维度必须一致")
    return entries
