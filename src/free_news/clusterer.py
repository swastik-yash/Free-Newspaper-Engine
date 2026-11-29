"""BGE-M3 embedding generation, UMAP reduction, and HDBSCAN clustering."""

from __future__ import annotations

import logging
import time
from collections import Counter
from typing import Any

import numpy as np
from langchain_ollama import OllamaEmbeddings
from sklearn.cluster import HDBSCAN
from sklearn.decomposition import PCA
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.preprocessing import normalize
from umap import UMAP

from free_news.config import ClusteringConfig
from free_news.filter import is_transport_error


def _create_default_embedder(config: ClusteringConfig, ollama_base_url: str) -> OllamaEmbeddings:
    return OllamaEmbeddings(
        model=config.embedding_model,
        base_url=ollama_base_url,
        keep_alive=0,
    )


def embed_texts(
    texts: list[str],
    config: ClusteringConfig,
    ollama_base_url: str,
    embedder: Any | None = None,
    logger: logging.Logger | None = None,
) -> np.ndarray:
    """Embed non-empty article texts in batches via Ollama BGE-M3 (or injected embedder)."""
    if not texts:
        return np.empty((0, 0), dtype=np.float32)

    active_logger = logger or logging.getLogger("free_news")
    active_embedder = embedder if embedder is not None else _create_default_embedder(config, ollama_base_url)

    truncated = [t[: config.embed_max_chars] for t in texts]
    vectors: list[list[float]] = []
    total_batches = (len(truncated) + config.embed_batch_size - 1) // config.embed_batch_size

    for batch_idx, start in enumerate(range(0, len(truncated), config.embed_batch_size), start=1):
        batch = truncated[start : start + config.embed_batch_size]
        batch_vecs = None
        for attempt in range(config.embed_transport_retries + 1):
            if attempt > 0 and config.embed_transport_retry_delay_sec > 0:
                time.sleep(min(8.0, config.embed_transport_retry_delay_sec * attempt))
            try:
                batch_vecs = active_embedder.embed_documents(batch)
                break
            except Exception as exc:  # noqa: BLE001
                if not is_transport_error(exc) or attempt >= config.embed_transport_retries:
                    raise
                active_logger.warning(
                    "Embedding batch %d/%d transport error (try %d/%d): %s",
                    batch_idx,
                    total_batches,
                    attempt + 1,
                    config.embed_transport_retries + 1,
                    exc,
                )
        assert batch_vecs is not None
        if len(batch_vecs) != len(batch):
            raise ValueError(
                f"Embedding count mismatch in batch {batch_idx}/{total_batches}: "
                f"expected {len(batch)}, got {len(batch_vecs)}"
            )
        vectors.extend(batch_vecs)
        active_logger.info(
            "Embedded batch %d/%d (%d/%d articles) with model='%s'",
            batch_idx,
            total_batches,
            len(vectors),
            len(truncated),
            config.embedding_model,
        )

    matrix = np.asarray(vectors, dtype=np.float32)
    if matrix.ndim != 2 or matrix.shape[0] != len(texts) or matrix.shape[1] == 0:
        raise ValueError(f"Unexpected embedding matrix shape: {matrix.shape}")
    return matrix


def _reduce_for_clustering(normalized: np.ndarray, config: ClusteringConfig) -> np.ndarray:
    n_samples, n_features = normalized.shape
    if n_samples >= max(15, config.umap_n_components + 3):
        adaptive_neighbors = max(3, n_samples // 5)
        n_neighbors = min(config.umap_n_neighbors, adaptive_neighbors, n_samples - 2)
        n_components = min(config.umap_n_components, n_samples - 2, n_features)
        for init_mode in ("spectral", "random"):
            try:
                reducer = UMAP(
                    n_components=n_components,
                    n_neighbors=n_neighbors,
                    min_dist=0.0,
                    metric="cosine",
                    init=init_mode,
                    n_jobs=1,
                    compatibility_layout=False,
                    random_state=config.random_state,
                )
                return np.asarray(reducer.fit_transform(normalized), dtype=np.float32)
            except Exception:  # noqa: BLE001
                if init_mode == "random":
                    break

    if n_samples > 3 and n_features > config.umap_n_components:
        n_components = min(config.umap_n_components, n_samples - 1, n_features)
        return np.asarray(
            PCA(n_components=n_components, random_state=config.random_state).fit_transform(normalized),
            dtype=np.float32,
        )
    return normalized


def reduce_and_cluster(
    embeddings: np.ndarray,
    config: ClusteringConfig,
) -> tuple[np.ndarray, np.ndarray]:
    """L2-normalize embeddings, reduce with UMAP/PCA, and cluster via HDBSCAN."""
    n_samples = embeddings.shape[0]
    if n_samples < config.min_cluster_size:
        return (
            np.full(n_samples, -1, dtype=np.int64),
            np.zeros(n_samples, dtype=np.float32),
        )

    normalized = normalize(embeddings, norm="l2")
    reduced = _reduce_for_clustering(normalized, config)

    effective_min_samples = (
        min(config.min_samples, n_samples) if config.min_samples is not None else None
    )
    clusterer = HDBSCAN(
        min_cluster_size=config.min_cluster_size,
        min_samples=effective_min_samples,
        metric="euclidean",
        cluster_selection_method=config.cluster_selection_method,
        copy=True,
    )
    labels = clusterer.fit_predict(reduced)
    probs = getattr(clusterer, "probabilities_", None)
    if probs is None:
        probs = np.where(labels >= 0, 1.0, 0.0)
    return np.asarray(labels, dtype=np.int64), np.asarray(probs, dtype=np.float32)


def extract_cluster_keywords(
    texts: list[str],
    labels: np.ndarray,
    top_n: int = 4,
) -> dict[int, str]:
    """Compute representative TF-IDF terms for each discovered cluster ID."""
    cluster_ids = sorted({int(lbl) for lbl in labels if int(lbl) >= 0})
    if not cluster_ids:
        return {}

    try:
        vectorizer = TfidfVectorizer(
            stop_words="english",
            max_features=2000,
            ngram_range=(1, 2),
        )
        tfidf = vectorizer.fit_transform(texts)
        feature_names = vectorizer.get_feature_names_out()
    except ValueError:
        return {}

    keywords: dict[int, str] = {}
    for cid in cluster_ids:
        member_indices = np.where(labels == cid)[0]
        if member_indices.size == 0:
            continue
        mean_scores = np.asarray(tfidf[member_indices].mean(axis=0)).ravel()
        top_indices = np.argsort(mean_scores)[::-1][:top_n]
        terms = [str(feature_names[idx]) for idx in top_indices if mean_scores[idx] > 0]
        keywords[cid] = ", ".join(terms)
    return keywords


def _with_cluster_fields(
    row: dict,
    cluster_id: int,
    cluster_status: str,
    probability: float,
    cluster_size: int,
    keywords: str,
) -> dict:
    return {
        **row,
        "cluster_id": cluster_id,
        "cluster_status": cluster_status,
        "cluster_probability": round(float(probability), 4),
        "cluster_size": cluster_size,
        "cluster_keywords": keywords,
    }


def cluster_articles(
    articles: list[dict],
    config: ClusteringConfig,
    ollama_base_url: str,
    embedder: Any | None = None,
    logger: logging.Logger | None = None,
) -> tuple[list[dict], dict[str, int]]:
    """Embed extracted article_text with BGE-M3 and assign HDBSCAN clusters."""
    active_logger = logger or logging.getLogger("free_news")
    if not articles:
        return [], {
            "total": 0,
            "embedded": 0,
            "clusters_found": 0,
            "clustered": 0,
            "noise": 0,
            "no_text": 0,
            "embed_error": 0,
        }

    text_indices: list[int] = []
    texts_to_embed: list[str] = []
    for idx, row in enumerate(articles):
        text = str(row.get("article_text") or "").strip()
        if text:
            text_indices.append(idx)
            texts_to_embed.append(text)

    if not text_indices:
        enriched = [
            _with_cluster_fields(row, -1, "no_text", 0.0, 0, "")
            for row in articles
        ]
        summary = {
            "total": len(articles),
            "embedded": 0,
            "clusters_found": 0,
            "clustered": 0,
            "noise": 0,
            "no_text": len(articles),
            "embed_error": 0,
        }
        active_logger.info("Skipped clustering (0 articles with extracted text)")
        return enriched, summary

    try:
        embeddings = embed_texts(
            texts=texts_to_embed,
            config=config,
            ollama_base_url=ollama_base_url,
            embedder=embedder,
            logger=active_logger,
        )
        labels, probs = reduce_and_cluster(embeddings=embeddings, config=config)
    except Exception as exc:  # noqa: BLE001
        active_logger.error("Embedding/clustering failed (%s); preserving extracted CSV without clusters.", exc)
        index_set = set(text_indices)
        enriched = [
            _with_cluster_fields(
                row,
                -1,
                "embed_error" if idx in index_set else "no_text",
                0.0,
                0,
                "",
            )
            for idx, row in enumerate(articles)
        ]
        summary = {
            "total": len(articles),
            "embedded": 0,
            "clusters_found": 0,
            "clustered": 0,
            "noise": 0,
            "no_text": len(articles) - len(text_indices),
            "embed_error": len(text_indices),
        }
        return enriched, summary

    cluster_counts = Counter(int(lbl) for lbl in labels if int(lbl) >= 0)
    keyword_map = extract_cluster_keywords(texts=texts_to_embed, labels=labels)
    pos_by_article_idx = {article_idx: pos for pos, article_idx in enumerate(text_indices)}

    enriched = []
    clustered_count = 0
    noise_count = 0
    for idx, row in enumerate(articles):
        pos = pos_by_article_idx.get(idx)
        if pos is None:
            enriched.append(_with_cluster_fields(row, -1, "no_text", 0.0, 0, ""))
            continue
        cid = int(labels[pos])
        prob = float(probs[pos])
        if cid >= 0:
            clustered_count += 1
            enriched.append(
                _with_cluster_fields(
                    row,
                    cid,
                    "clustered",
                    prob,
                    cluster_counts[cid],
                    keyword_map.get(cid, ""),
                )
            )
        else:
            noise_count += 1
            enriched.append(_with_cluster_fields(row, -1, "noise", prob, 0, ""))

    summary = {
        "total": len(articles),
        "embedded": len(text_indices),
        "clusters_found": len(cluster_counts),
        "clustered": clustered_count,
        "noise": noise_count,
        "no_text": len(articles) - len(text_indices),
        "embed_error": 0,
    }
    active_logger.info("Finished %s + HDBSCAN clustering | summary=%s", config.embedding_model, summary)
    return enriched, summary
