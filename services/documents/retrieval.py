"""Chunk embeddings and hybrid retrieval, scoped to the requested process."""
from __future__ import annotations

import hashlib
import math
import os
import uuid
from dataclasses import dataclass

import httpx
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from packages.domain.tables import document_chunks


def chunk_text(text: str, *, width: int = 1600, overlap: int = 180) -> list[str]:
    if width <= overlap or overlap < 0:
        raise ValueError('Invalid chunk window')
    return [text[start:start + width].strip() for start in range(0, len(text), width - overlap)
            if text[start:start + width].strip()]


@dataclass(frozen=True)
class EmbeddingConfig:
    endpoint: str
    api_key: str
    model: str

    @classmethod
    def from_env(cls):
        model = os.getenv('PROCINTEL_EMBEDDING_MODEL')
        key = os.getenv('PROCINTEL_EMBEDDING_API_KEY') or os.getenv('OPENAI_API_KEY')
        endpoint = os.getenv('PROCINTEL_EMBEDDING_ENDPOINT', 'https://api.openai.com/v1/embeddings')
        return cls(endpoint, key, model) if model and key else None

    @property
    def cache_key(self) -> str:
        # Different providers can expose the same model name with different vectors.
        return f'{self.model}:{hashlib.sha256(self.endpoint.encode()).hexdigest()[:16]}'


async def embed(client: httpx.AsyncClient, config: EmbeddingConfig, texts: list[str]) -> list[list[float]]:
    response = await client.post(config.endpoint, headers={'Authorization': f'Bearer {config.api_key}'},
                                 json={'model': config.model, 'input': texts, 'encoding_format': 'float'},
                                 follow_redirects=False)
    response.raise_for_status()
    data = sorted(response.json()['data'], key=lambda value: value['index'])
    if [value['index'] for value in data] != list(range(len(texts))):
        raise ValueError('Embedding response does not match input batch')
    vectors = [[float(number) for number in item['embedding']] for item in data]
    if not vectors or not vectors[0] or len(vectors[0]) > 8192:
        raise ValueError('Invalid embedding dimensions')
    if any(len(vector) != len(vectors[0]) or not all(math.isfinite(v) for v in vector)
           or not any(vector) for vector in vectors):
        raise ValueError('Invalid embedding values')
    return vectors


async def embed_pending_chunks(conn: AsyncConnection, client: httpx.AsyncClient, *, limit: int = 64) -> int:
    config = EmbeddingConfig.from_env()
    if not config:
        return 0
    rows = (await conn.execute(sa.select(document_chunks).where(sa.or_(
        document_chunks.c.embedding.is_(None), document_chunks.c.embedding_model != config.cache_key,
    )).order_by(document_chunks.c.id).limit(min(limit, 256)).with_for_update(skip_locked=True))).all()
    if not rows:
        return 0
    vectors = await embed(client, config, [row.text for row in rows])
    for row, vector in zip(rows, vectors, strict=True):
        await conn.execute(document_chunks.update().where(document_chunks.c.id == row.id,
            document_chunks.c.text_sha256 == row.text_sha256).values(embedding=vector,
            embedding_model=config.cache_key, embedded_at=sa.func.now()))
    await conn.commit()
    return len(rows)


async def semantic_hits(conn: AsyncConnection, client: httpx.AsyncClient, *, process_id: uuid.UUID,
                         query: str, limit: int) -> list[dict]:
    config = EmbeddingConfig.from_env()
    if not config:
        return []
    vector = (await embed(client, config, [query]))[0]
    rows = (await conn.execute(sa.text('''
        SELECT c.id, c.document_id, c.page_number, c.text, d.title, d.source_url,
               procintel_cosine(c.embedding, CAST(:vector AS double precision[])) AS rank
        FROM document_chunks c JOIN documents d ON d.id = c.document_id
        WHERE c.embedding_model = :model AND c.embedding IS NOT NULL
          AND EXISTS (SELECT 1 FROM document_act_links dal JOIN procurement_acts a ON a.id = dal.act_id
                      WHERE dal.document_id = c.document_id AND a.process_id = :process_id)
        ORDER BY rank DESC NULLS LAST, c.id LIMIT :limit
    '''), {'vector': vector, 'model': config.cache_key, 'process_id': process_id, 'limit': limit})).mappings().all()
    return [dict(row) for row in rows if row['rank'] is not None and row['rank'] > 0.25]
