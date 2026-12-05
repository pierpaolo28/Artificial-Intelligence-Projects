"""Layer 4 silent failures: post-filter starvation, 512-token truncation, BM25 code tokens, and prefix drift."""
from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any


# --- Tokenizers (Bug 6A) ---

def tokenize_natural(text: str) -> list[str]:
    """Naive natural-language analyzer that strips punctuation and merges camelCase tokens."""
    # Splits strictly on whitespace/punctuation; drops short digits/codes awkwardly.
    raw = re.split(r"[^a-zA-Z]+", text.lower())
    return [t for t in raw if len(t) >= 3]


def tokenize_code_aware(text: str) -> list[str]:
    """Preserve exact error codes/identifiers AND split camelCase / snake_case parts."""
    tokens: list[str] = []
    # Preserve error codes such as KS-4021 and exact dotted/underscored identifiers.
    for match in re.finditer(r"[A-Za-z]+-\d+|[A-Za-z_][A-Za-z0-9_]*", text):
        raw = match.group(0)
        low = raw.lower()
        tokens.append(low)
        if "-" in raw:
            for part in low.split("-"):
                if part:
                    tokens.append(part)
        if "_" in raw:
            for part in low.split("_"):
                if part:
                    tokens.append(part)
        # Split camelCase subwords (e.g. handleWebSocketUpgrade -> handle, web, socket, upgrade)
        camel_parts = re.findall(r"[A-Z]+(?=[A-Z][a-z]|\d|\b)|[A-Z]?[a-z]+|\d+", raw)
        if len(camel_parts) > 1:
            tokens.extend(p.lower() for p in camel_parts if p)
    return tokens


# --- Deterministic lightweight bag-of-hash dense embedding (supports asymmetric prefixes) ---

def _embed(text: str, *, prefix: str, dim: int = 128) -> list[float]:
    """Deterministic unit-norm vector simulating asymmetric query vs. document instruction prefixes.

    Using mismatched prefixes (for example, passing 'search_document:' for a query when documents
    were indexed with 'search_document:' and expected 'search_query:') mimics the coordinate-space
    shift seen in BGE/E5 asymmetric embeddings without requiring GPU weights.
    """
    vec = [0.0] * dim
    toks = tokenize_code_aware(text)
    # Apply a canonical space alignment when prefix is a valid asymmetric pair:
    # documents live in 'aligned' space when prefixed 'search_document:';
    # queries align to it ONLY when prefixed 'search_query:'.
    role_salt = "aligned" if prefix in ("search_query:", "search_document:") else f"bad:{prefix}"
    if prefix == "misconfigured_doc_on_query:":
        role_salt = "misaligned_space"
    for tok in toks:
        # Use stable FNV-1a index so results are identical across Python processes.
        acc = 2166136261
        for ch in f"{role_salt}|{tok}".encode("utf-8"):
            acc = ((acc ^ ch) * 16777619) & 0xFFFFFFFF
        idx = acc % dim
        sign = 1.0 if (acc >> 31) == 0 else -1.0
        vec[idx] += sign
    norm = math.sqrt(sum(x * x for x in vec)) or 1.0
    return [x / norm for x in vec]


def _cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


# --- Bug 5A: Silent 512-token tail truncation during indexing ---

def chunk_document(text: str, *, max_tokens: int = 512, overlap: int = 60, fixed: bool = False) -> list[str]:
    """Split text into chunks respecting a model's 512-token ceiling."""
    words = text.split()
    if not fixed:
        # Silent bug: drops everything past token 512 without warning or error.
        return [" ".join(words[:max_tokens])]

    safe_limit = min(380, max_tokens)
    chunks: list[str] = []
    step = max(1, safe_limit - overlap)
    for i in range(0, len(words), step):
        piece = words[i : i + safe_limit]
        assert len(piece) <= max_tokens, "Chunk exceeded embedding token limit"
        chunks.append(" ".join(piece))
        if i + safe_limit >= len(words):
            break
    return chunks


# --- Bug 5B: HNSW-style post-filtering starvation vs. pre-filtering ---

def search_with_tenant_filter(
    docs: list[dict[str, Any]],
    query: str,
    *,
    tenant_id: str,
    top_k: int = 3,
    fixed: bool = False,
) -> list[dict[str, Any]]:
    """Retrieve top-k documents scoped to one tenant."""
    q_vec = _embed(query, prefix="search_query:")
    if not fixed:
        # Silent bug: fetch top_k globally first, THEN drop non-matching tenants (post-filter starvation).
        scored = [
            (_cosine(q_vec, _embed(d["text"], prefix="search_document:")), d)
            for d in docs
        ]
        scored.sort(key=lambda pair: pair[0], reverse=True)
        global_top = [d for _, d in scored[:top_k]]
        return [d for d in global_top if d["tenant_id"] == tenant_id]

    # Fixed: apply metadata pre-filtering before ranking so rare tenants are never starved.
    scoped = [d for d in docs if d["tenant_id"] == tenant_id]
    scored = [
        (_cosine(q_vec, _embed(d["text"], prefix="search_document:")), d)
        for d in scoped
    ]
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [d for _, d in scored[:top_k]]


# --- Bug 6A: BM25 sparse retrieval with naive vs. code-aware tokenization ---

def bm25_search(
    docs: list[dict[str, Any]],
    query: str,
    *,
    top_k: int = 3,
    fixed: bool = False,
) -> list[tuple[float, dict[str, Any]]]:
    """Minimal Okapi BM25 demonstrating natural-language vs. code-aware tokenization."""
    tok_fn = tokenize_code_aware if fixed else tokenize_natural
    doc_toks = [tok_fn(d["text"]) for d in docs]
    q_toks = tok_fn(query)
    n_docs = len(docs)
    avgdl = sum(len(dt) for dt in doc_toks) / max(1, n_docs)

    df: Counter[str] = Counter()
    for dt in doc_toks:
        for term in set(dt):
            df[term] += 1

    k1, b = 1.5, 0.75
    scored: list[tuple[float, dict[str, Any]]] = []
    for d, dt in zip(docs, doc_toks):
        tf = Counter(dt)
        dl = len(dt)
        score = 0.0
        for qt in q_toks:
            if qt not in tf:
                continue
            idf = math.log(1.0 + (n_docs - df[qt] + 0.5) / (df[qt] + 0.5))
            num = tf[qt] * (k1 + 1.0)
            den = tf[qt] + k1 * (1.0 - b + b * dl / max(1.0, avgdl))
            score += idf * (num / den)
        scored.append((round(score, 4), d))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return scored[:top_k]


# --- Bug 6B: Asymmetric embedding prefix mismatch guard ---

INDEX_MANIFEST = {
    "model_id": "demo-asymmetric-embed-v1",
    "doc_prefix": "search_document:",
    "query_prefix": "search_query:",
}


def asymmetric_dense_top1(
    docs: list[dict[str, Any]],
    query: str,
    *,
    query_prefix: str,
    fixed: bool = False,
) -> tuple[float, dict[str, Any]]:
    """Verify query prefix alignment against index manifest when fixed=True."""
    if fixed and query_prefix != INDEX_MANIFEST["query_prefix"]:
        raise ValueError(
            f"Asymmetric prefix mismatch: got {query_prefix!r}, expected {INDEX_MANIFEST['query_prefix']!r}"
        )
    effective_prefix = query_prefix if query_prefix == "search_query:" else "misconfigured_doc_on_query:"
    q_vec = _embed(query, prefix=effective_prefix)
    scored = [
        (round(_cosine(q_vec, _embed(d["text"], prefix=INDEX_MANIFEST["doc_prefix"])), 4), d)
        for d in docs
    ]
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return scored[0]
