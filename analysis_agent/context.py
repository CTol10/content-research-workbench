import math
import re
from collections import Counter
from itertools import zip_longest

import requests

_CHINESE = re.compile(r"[\u3400-\u9fff]+")
_WORDS = re.compile(r"[a-z]+[0-9]*|[0-9]+(?:\.[0-9]+)?")
_PASSAGE = 650
_OVERLAP = 100
_GAP = "\n[…]\n"
_VECTOR_ERRORS = (requests.RequestException, ValueError, KeyError, TypeError, IndexError)


def unit(vector):
    norm = math.hypot(*vector)
    return tuple(value / norm for value in vector) if norm else ()


def terms(text):
    normalized = text.casefold()
    tokens = set(_WORDS.findall(normalized))
    for run in _CHINESE.findall(normalized):
        tokens.update(run[index : index + 2] for index in range(len(run) - 1))
    return tokens


class PostSource:
    """Keep short sources intact and retrieve original passages from longer sources."""

    def __init__(self, text):
        self.text = text
        self.passages = []
        self.frequency = Counter()
        self.vectors = None

    def _index(self):
        step = _PASSAGE - _OVERLAP
        for start in range(0, max(1, len(self.text) - _OVERLAP), step):
            end = min(start + _PASSAGE, len(self.text))
            keywords = terms(self.text[start:end])
            self.passages.append((start, end, keywords))
            self.frequency.update(keywords)

    def overview(self, limit):
        if len(self.text) <= limit:
            return self.text
        # Include the beginning and later passages when building the shared context.
        width = (limit - 2 * len(_GAP)) // 3
        middle = (len(self.text) - width) // 2
        return _GAP.join((self.text[:width], self.text[middle : middle + width], self.text[-width:]))

    def semantic_ranks(self, query, batch):
        if not query:
            return []
        if self.vectors is None:
            self.vectors = []
            try:
                vectors = []
                for start in range(0, len(self.passages), 32):
                    passages = self.passages[start : start + 32]
                    result = batch([self.text[left:right] for left, right, _ in passages])
                    if len(result) != len(passages):
                        return []
                    vectors.extend(unit(vector) for vector in result)
                self.vectors = vectors
            except _VECTOR_ERRORS:
                return []
        scored = [
            (sum(a * b for a, b in zip(query, vector, strict=False)), index)
            for index, vector in enumerate(self.vectors)
            if len(vector) == len(query)
        ]
        return [index for score, index in sorted(scored, key=lambda item: (-item[0], item[1])) if score >= 0.35]

    def for_comment(self, text, limit, *, query_vector=(), batch=None):
        if len(self.text) <= limit:
            return self.text
        if not self.passages:
            self._index()
        query = terms(text)
        scores = [
            (sum(math.log1p(len(self.passages) / self.frequency[token]) for token in query & keywords), index)
            for index, (_, _, keywords) in enumerate(self.passages)
        ]
        lexical = [index for score, index in sorted(scores, key=lambda item: (-item[0], item[1])) if score > 0]
        semantic = self.semantic_ranks(query_vector, batch) if batch else []
        ranked = dict.fromkeys(
            index for pair in zip_longest(lexical, semantic[:4]) for index in pair if index is not None
        )
        if not ranked:
            return self.overview(limit)
        ranges = [(0, min(400, limit))]
        for index in ranked:
            start, end, _ = self.passages[index]
            if any(start < previous_end and end > previous_start for previous_start, previous_end in ranges):
                continue
            size = sum(previous_end - previous_start for previous_start, previous_end in ranges)
            if size + end - start + len(ranges) * len(_GAP) > limit:
                continue
            ranges.append((start, end))
        if len(ranges) == 1:
            return self.overview(limit)
        return _GAP.join(self.text[start:end] for start, end in sorted(ranges))


class CommentContext:
    def __init__(self, post, embed):
        self.body = PostSource(post.get("body") or "")
        self.narration = PostSource(post.get("narration") or "")
        self.batch = getattr(embed, "semantic_batch", None)
        self.query_failed = False

    def for_comment(self, text, body_limit=2500, narration_limit=3500):
        query = ()
        if (
            self.batch
            and not self.query_failed
            and text.strip()
            and (len(self.body.text) > body_limit or len(self.narration.text) > narration_limit)
        ):
            try:
                vectors = self.batch([text[:2400]])
                if vectors:
                    query = unit(vectors[0])
                else:
                    self.query_failed = True
            except _VECTOR_ERRORS:
                self.query_failed = True
        return {
            "body": self.body.for_comment(text, body_limit, query_vector=query, batch=self.batch),
            "narration": self.narration.for_comment(text, narration_limit, query_vector=query, batch=self.batch),
        }
