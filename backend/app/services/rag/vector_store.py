"""
Vector Store & Hybrid Retrieval Engine.

Ranking is Okapi BM25 over the stored chunks (Latin + Bengali tokens, light English stemming,
IDF computed over the documents being searched). Chunks are also written to a ChromaDB
collection so the index persists alongside the document store.

Why not the dense vectors alone: the local embedding is a hashed bag of words, which cannot
capture meaning and, at 128 slots, made unrelated words collide. Ranking with it returned
passages from the wrong document whenever a query shared no words with the right one.
"""

import re
import math
import zlib
import numpy as np
from collections import Counter
from typing import List, Dict, Any, Optional, Tuple
from app.models.schemas import DocumentChunk
from app.core.config import settings

_TOKEN_RE = re.compile(r"[A-Za-z0-9\u0980-\u09FF]+")
_STOP = set("""the and for with that this from are was were have has had into onto over under than then also its their
they them what when where which who how why does did can could will would should about your you our not but all any
been being some such only very more most much many each other these those there here just like make made use used
using via per one two""".split())
_SUFFIXES = ("ational", "ations", "ation", "ments", "ment", "ness", "ings", "ing", "ies", "ied", "ers", "es", "ed", "er", "ly", "s")

BM25_K1 = 1.4
BM25_B = 0.75


def tokenize(text: str) -> List[str]:
    """Lower-cased word tokens (Latin + Bengali), punctuation stripped, stopwords removed."""
    return [w for w in _TOKEN_RE.findall((text or "").lower()) if len(w) > 2 and w not in _STOP]


def _stem(w: str) -> str:
    if not w.isascii() or len(w) <= 4 or w.isdigit():
        return w
    for suf in _SUFFIXES:
        if w.endswith(suf) and len(w) - len(suf) >= 3:
            base = w[: -len(suf)]
            if suf in ("ies", "ied"):
                base += "y"
            return base
    return w


def terms(text: str) -> List[str]:
    """Index terms: tokens, lightly stemmed, so 'gradients' matches 'gradient'."""
    return [_stem(w) for w in tokenize(text)]


class FastLocalEmbeddingFunction:
    """Local hashed bag-of-words embedding for the ChromaDB collection (no model download)."""
    dim = 128

    def __call__(self, input: Any) -> List[List[float]]:
        if isinstance(input, str):
            items = [input]
        elif isinstance(input, (list, tuple)):
            items = [" ".join(str(x) for x in it) if isinstance(it, (list, tuple)) else str(it) for it in input]
        else:
            items = [str(input)]
        embeddings = []
        for text in items:
            vec = np.zeros(self.dim, dtype=np.float32)
            for w in terms(text):
                vec[zlib.crc32(w.encode("utf-8")) % self.dim] += 1.0   # crc32: stable across restarts
            norm = np.linalg.norm(vec)
            embeddings.append((vec / norm if norm > 0 else vec).tolist())
        return embeddings

    def name(self) -> str:
        return "fast_local_embedding"

    def embed_query(self, input=None, query=None, *args, **kwargs) -> List[float]:
        val = input if input is not None else (query if query is not None else (args[0] if args else ""))
        if isinstance(val, (list, tuple)):
            val = val[0] if val else ""
        return self([str(val)])[0] if val else [0.0] * self.dim

    def embed_documents(self, input=None, documents=None, *args, **kwargs) -> List[List[float]]:
        docs = input if input is not None else (documents if documents is not None else (args[0] if args else []))
        return self(docs) if docs else []


class VectorStore:
    def __init__(self):
        self.chroma_client = None
        self.collection = None
        self.in_memory_chunks: Dict[str, DocumentChunk] = {}
        self._tf: Dict[str, Tuple[Counter, int]] = {}      # chunk id -> (term counts, length)
        self.embedding_fn = FastLocalEmbeddingFunction()
        self._init_chroma()

    def _init_chroma(self):
        try:
            import chromadb
            persist_dir = str(settings.CHROMA_DIR)
            self.chroma_client = chromadb.PersistentClient(path=persist_dir)
            self.collection = self.chroma_client.get_or_create_collection(
                name="study_vault_v4",  # v4: chunker v3 + stemmed terms
                embedding_function=self.embedding_fn,
                metadata={"hnsw:space": "cosine"}
            )
            print("[VectorStore] ChromaDB initialized successfully at", persist_dir)
        except Exception as e:
            print(f"[VectorStore] ChromaDB unavailable, in-memory index only: {e}")
            self.chroma_client = None
            self.collection = None

    def _ensure_hydrated(self):
        # Load every stored document once per process, before the first add or search.
        if not getattr(self, "_hydrated", False):
            self._hydrated = True
            self.hydrate_from_storage()

    def _index(self, c: DocumentChunk):
        self.in_memory_chunks[c.id] = c
        t = terms(f"{(c.metadata or {}).get('section') or ''} {c.content}")
        self._tf[c.id] = (Counter(t), len(t))

    def _chroma_upsert(self, chunks: List[DocumentChunk]):
        if not self.collection or not chunks:
            return
        try:
            for i in range(0, len(chunks), 500):
                part = chunks[i:i + 500]
                self.collection.upsert(ids=[c.id for c in part], documents=[c.content for c in part],
                                       metadatas=[{k: v for k, v in (c.metadata or {}).items()
                                                   if isinstance(v, (str, int, float, bool))} for c in part])
        except Exception as e:
            print(f"[VectorStore] Chroma upsert warning: {e}")

    def add_chunks(self, chunks: List[DocumentChunk]):
        self._ensure_hydrated()
        # A re-upload replaces the document: drop chunks it no longer has
        for doc_id in {c.doc_id for c in chunks}:
            keep = {c.id for c in chunks if c.doc_id == doc_id}
            stale = [cid for cid, c in self.in_memory_chunks.items() if c.doc_id == doc_id and cid not in keep]
            for cid in stale:
                self.in_memory_chunks.pop(cid, None)
                self._tf.pop(cid, None)
            if self.collection and stale:
                try:
                    self.collection.delete(ids=stale)
                except Exception:
                    pass
        for c in chunks:
            self._index(c)
        self._chroma_upsert(chunks)

    def remove_chunks(self, doc_id: str):
        """Remove all chunks belonging to a document from the index and ChromaDB."""
        self._ensure_hydrated()
        chunk_ids = [cid for cid, c in self.in_memory_chunks.items() if c.doc_id == doc_id]
        for cid in chunk_ids:
            self.in_memory_chunks.pop(cid, None)
            self._tf.pop(cid, None)
        if self.collection and chunk_ids:
            try:
                self.collection.delete(ids=chunk_ids)
            except Exception as e:
                print(f"[VectorStore] Chroma delete warning: {e}")

    def hydrate_from_storage(self):
        try:
            from app.db.storage import storage
            from app.services.rag.ingestion import rechunk_outdated_documents, backfill_sections
            n = rechunk_outdated_documents(storage)
            if n:
                print(f"[VectorStore] Re-chunked {n} stored document(s) with the current chunker")
            n = backfill_sections(storage)
            if n:
                print(f"[VectorStore] Added section labels to {n} stored document(s)")
            for c in storage.chunks.values():
                self._index(c)
            self._chroma_upsert(list(storage.chunks.values()))
        except Exception as e:
            print(f"[VectorStore] Hydration warning: {e}")

    def query(self, query_text: str, top_k: int = 4, doc_ids: Optional[List[str]] = None,
              min_coverage: float = 0.0) -> List[DocumentChunk]:
        """Best-matching chunks for the query, restricted to doc_ids when given.

        Returns nothing when no chunk shares a meaningful term with the query (never unrelated
        passages). min_coverage (0..1) additionally requires that share of the query's distinct
        terms to appear in a chunk."""
        return [c for _, c in self.scored_query(query_text, top_k, doc_ids, min_coverage)]

    def scored_query(self, query_text: str, top_k: int = 4, doc_ids: Optional[List[str]] = None,
                     min_coverage: float = 0.0) -> List[Tuple[float, DocumentChunk]]:
        self._ensure_hydrated()
        allowed = set(doc_ids) if doc_ids else None
        pool = [cid for cid, c in self.in_memory_chunks.items() if allowed is None or c.doc_id in allowed]
        q_terms = list(dict.fromkeys(terms(query_text)))
        if not pool or not q_terms:
            return []

        n = len(pool)
        avg_len = (sum(self._tf[cid][1] for cid in pool) / n) or 1.0
        df = Counter()
        for cid in pool:
            tf = self._tf[cid][0]
            for t in q_terms:
                if t in tf:
                    df[t] += 1
        idf = {t: math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5)) for t in q_terms if df[t]}
        if not idf:
            return []
        need = max(1, math.ceil(min_coverage * len(q_terms))) if min_coverage else 1

        scored = []
        for cid in pool:
            tf, length = self._tf[cid]
            matched = [t for t in idf if t in tf]
            if len(matched) < need:
                continue
            s = 0.0
            for t in matched:
                f = tf[t]
                s += idf[t] * f * (BM25_K1 + 1) / (f + BM25_K1 * (1 - BM25_B + BM25_B * length / avg_len))
            scored.append((s, self.in_memory_chunks[cid]))
        scored.sort(key=lambda x: -x[0])
        if not scored:
            return []
        best = scored[0][0]
        # Drop the long tail of weak matches (e.g. one common word) once a strong match exists.
        return [(s, c) for s, c in scored[:top_k] if s >= best * 0.25]

    # Kept for callers that used the old name
    def _keyword_search(self, query: str, top_k: int = 4, doc_ids: Optional[List[str]] = None) -> List[DocumentChunk]:
        return self.query(query, top_k=top_k, doc_ids=doc_ids)


vector_store = VectorStore()
