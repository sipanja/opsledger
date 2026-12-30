"""Hybrid Policy Retrieval Engine: BM25 + TF-IDF Cosine Vector + Reciprocal Rank Fusion (RRF)."""
import math
import re
from collections import Counter
from pathlib import Path
from typing import Literal, Optional

import numpy as np

from opsledger.config import POLICIES_DIR
from opsledger.models import RetrievedChunk

STOPWORDS = {
    "the", "a", "an", "and", "or", "for", "to", "of", "in", "on", "at", "by", "with",
    "is", "are", "was", "were", "be", "been", "being", "that", "this", "these", "those",
    "it", "its", "as", "from", "can", "may", "will", "would", "should", "could", "do",
    "does", "did", "have", "has", "had", "what", "which", "who", "whom", "how", "when",
    "where", "why", "if", "then", "than", "but", "not", "no", "yes", "my", "our", "your",
    "me", "we", "you", "they", "their", "i", "please", "about", "any", "some", "tell",
}

OUT_OF_DOMAIN_KEYWORDS = {
    "bitcoin", "crypto", "ethereum", "nft", "pet", "dog", "cat", "insurance", "payroll",
    "salary", "ceo", "stock", "dividend", "weather", "recipe", "flight", "hotel", "visa",
    "passport", "mortgage", "loan", "car", "medical", "prescription", "doctor", "franchise",
    "wholesale", "distributor", "affiliate", "internship", "job", "hiring", "ceo's", "phone",
}


def tokenize(text: str) -> list[str]:
    words = re.findall(r"[a-z0-9§$%\-]+", text.lower())
    return [w for w in words if len(w) > 1 and w not in STOPWORDS]


def _char_ngrams(text: str, n: int = 4) -> list[str]:
    cleaned = re.sub(r"\s+", " ", text.lower()).strip()
    if len(cleaned) < n:
        return [cleaned] if cleaned else []
    return [cleaned[i : i + n] for i in range(len(cleaned) - n + 1)]


class PolicyKnowledgeBase:
    def __init__(self, policies_dir: Optional[Path] = None):
        self.policies_dir = policies_dir or POLICIES_DIR
        self.chunks: list[dict] = []
        self.valid_citations: set[str] = set()
        self.doc_tokens: list[list[str]] = []
        self.doc_freqs: Counter = Counter()
        self.avg_dl: float = 1.0
        self.vocab: dict[str, int] = {}
        self.idf_vec: Optional[np.ndarray] = None
        self.tfidf_matrix: Optional[np.ndarray] = None
        self._load_and_index()

    def _load_and_index(self) -> None:
        self.chunks = []
        self.valid_citations = set()
        if not self.policies_dir.exists():
            return

        for md_file in sorted(self.policies_dir.glob("*.md")):
            doc_id = md_file.name
            raw = md_file.read_text(encoding="utf-8")
            doc_title_match = re.search(r"^#\s+(.+)$", raw, re.MULTILINE)
            doc_title = doc_title_match.group(1).strip() if doc_title_match else doc_id

            # Split on ## §N sections
            sections = re.split(r"(?m)^##\s+", raw)
            for idx, sec in enumerate(sections):
                if idx == 0:
                    continue
                lines = sec.strip().splitlines()
                if not lines:
                    continue
                heading = lines[0].strip()
                body = "\n".join(lines[1:]).strip()
                sec_match = re.search(r"(§\d+)", heading)
                sec_code = sec_match.group(1) if sec_match else f"§{idx}"
                chunk_id = f"{doc_id}:{sec_code}"

                # Register valid doc+section and all subsections (§2.1 etc.)
                self.valid_citations.add(f"{doc_id} {sec_code}")
                for sub_m in re.findall(r"(§\d+\.\d+)", body):
                    self.valid_citations.add(f"{doc_id} {sub_m}")

                self.chunks.append({
                    "chunk_id": chunk_id,
                    "doc_id": doc_id,
                    "section": sec_code,
                    "title": f"{doc_title} — {heading}",
                    "text": f"{heading}\n{body}",
                    "full_for_index": f"{doc_id} {doc_title} {heading} {body}",
                })

        if not self.chunks:
            return

        # BM25 statistics
        self.doc_tokens = [tokenize(c["full_for_index"]) for c in self.chunks]
        self.doc_freqs = Counter()
        total_len = 0
        for toks in self.doc_tokens:
            total_len += len(toks)
            for t in set(toks):
                self.doc_freqs[t] += 1
        self.avg_dl = total_len / max(len(self.doc_tokens), 1)

        # Combined word + char 4-gram TF-IDF vector index for dense-like cosine matching
        combined_docs = [
            tokenize(c["full_for_index"]) + [f"c:{g}" for g in _char_ngrams(c["full_for_index"], 4)[:250]]
            for c in self.chunks
        ]
        df_vec: Counter = Counter()
        for toks in combined_docs:
            for t in set(toks):
                df_vec[t] += 1

        self.vocab = {t: i for i, t in enumerate(df_vec.keys())}
        n_docs = len(combined_docs)
        self.idf_vec = np.array(
            [math.log((n_docs + 1) / (df_vec[t] + 1)) + 1.0 for t in self.vocab.keys()],
            dtype=np.float32,
        )
        mat = np.zeros((n_docs, len(self.vocab)), dtype=np.float32)
        for d_i, toks in enumerate(combined_docs):
            counts = Counter(toks)
            for t, cnt in counts.items():
                v_i = self.vocab.get(t)
                if v_i is not None:
                    mat[d_i, v_i] = (1.0 + math.log(cnt)) * self.idf_vec[v_i]
            norm = np.linalg.norm(mat[d_i])
            if norm > 0:
                mat[d_i] /= norm
        self.tfidf_matrix = mat

    def _bm25_scores(self, query_tokens: list[str], k1: float = 1.5, b: float = 0.75) -> list[float]:
        n_docs = len(self.doc_tokens)
        scores = [0.0] * n_docs
        if not query_tokens or n_docs == 0:
            return scores
        for q in query_tokens:
            df = self.doc_freqs.get(q, 0)
            if df == 0:
                continue
            idf = math.log((n_docs - df + 0.5) / (df + 0.5) + 1.0)
            for i, dtoks in enumerate(self.doc_tokens):
                tf = dtoks.count(q)
                if tf == 0:
                    continue
                dl = len(dtoks)
                denom = tf + k1 * (1.0 - b + b * dl / self.avg_dl)
                scores[i] += idf * (tf * (k1 + 1.0)) / denom
        return scores

    def _vector_scores(self, query: str) -> list[float]:
        if self.tfidf_matrix is None or self.idf_vec is None or len(self.vocab) == 0:
            return [0.0] * len(self.chunks)
        qtoks = tokenize(query) + [f"c:{g}" for g in _char_ngrams(query, 4)[:120]]
        qvec = np.zeros(len(self.vocab), dtype=np.float32)
        counts = Counter(qtoks)
        for t, cnt in counts.items():
            v_i = self.vocab.get(t)
            if v_i is not None:
                qvec[v_i] = (1.0 + math.log(cnt)) * self.idf_vec[v_i]
        norm = np.linalg.norm(qvec)
        if norm == 0:
            return [0.0] * len(self.chunks)
        qvec /= norm
        sims = self.tfidf_matrix @ qvec
        return [float(s) for s in sims]

    def search(
        self,
        query: str,
        top_k: int = 5,
        mode: Literal["hybrid_rrf", "bm25_only"] = "hybrid_rrf",
        enable_addendum_boost: bool = True,
    ) -> list[RetrievedChunk]:
        qtoks = tokenize(query)
        bm25 = self._bm25_scores(qtoks)
        vec = self._vector_scores(query) if mode == "hybrid_rrf" else [0.0] * len(self.chunks)

        n = len(self.chunks)
        bm25_rank = {idx: rank for rank, idx in enumerate(sorted(range(n), key=lambda i: bm25[i], reverse=True), start=1)}
        vec_rank = {idx: rank for rank, idx in enumerate(sorted(range(n), key=lambda i: vec[i], reverse=True), start=1)}

        q_lower = query.lower()
        wants_addendum = enable_addendum_boost and any(
            kw in q_lower
            for kw in ["addendum", "2026-09", "september 2026", "october 2026", "november 2026", "december 2026", "20%", "21 day", "21-day", "after sept", "pro tier"]
        )

        results: list[RetrievedChunk] = []
        k_rrf = 60.0
        for i, c in enumerate(self.chunks):
            rrf = 1.0 / (k_rrf + bm25_rank[i])
            if mode == "hybrid_rrf":
                rrf += 1.0 / (k_rrf + vec_rank[i])

            if mode == "bm25_only":
                final = bm25[i]
            else:
                # Combine normalized RRF with raw signal strength for interpretable score
                final = rrf * 30.0 + (bm25[i] * 0.08) + (vec[i] * 0.45)

            if wants_addendum and c["doc_id"] == "10_addendum_2026_09.md":
                final *= 1.35

            results.append(
                RetrievedChunk(
                    chunk_id=c["chunk_id"],
                    doc_id=c["doc_id"],
                    section=c["section"],
                    title=c["title"],
                    text=c["text"],
                    bm25_score=round(bm25[i], 4),
                    vector_score=round(vec[i], 4),
                    rrf_score=round(rrf, 5),
                    final_score=round(final, 4),
                )
            )

        results.sort(key=lambda r: r.final_score, reverse=True)
        return results[:top_k]

    def should_abstain(self, query: str, chunks: list[RetrievedChunk], mode: Literal["hybrid_rrf", "bm25_only"] = "hybrid_rrf") -> bool:
        q_lower = query.lower()
        q_words = set(re.findall(r"[a-z]+", q_lower))
        if not chunks:
            return True

        # Check explicit out-of-domain terms (even if generic words like "refund" or "cancel" appear)
        # Only bypass OOD check if the query references a concrete order ID (ORD-...)
        has_order_id = bool(re.search(r"\bord-[a-z0-9-]+\b", q_lower))
        has_ood = bool(q_words & OUT_OF_DOMAIN_KEYWORDS)
        if has_ood and not has_order_id:
            return True

        top = chunks[0]
        if mode == "bm25_only":
            return top.bm25_score < 2.2
        return top.bm25_score < 1.6 and top.vector_score < 0.14


_kb_singleton: Optional[PolicyKnowledgeBase] = None


def get_kb() -> PolicyKnowledgeBase:
    global _kb_singleton
    if _kb_singleton is None:
        _kb_singleton = PolicyKnowledgeBase()
    return _kb_singleton
