ALTER TABLE document_pages ADD COLUMN tables JSONB NOT NULL DEFAULT '[]';
CREATE TABLE document_chunks (
    id UUID PRIMARY KEY,
    document_id UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    page_id UUID NOT NULL REFERENCES document_pages(id) ON DELETE CASCADE,
    page_number INTEGER NOT NULL,
    chunk_index INTEGER NOT NULL,
    text TEXT NOT NULL,
    text_sha256 TEXT NOT NULL,
    embedding DOUBLE PRECISION[],
    embedding_model TEXT,
    embedded_at TIMESTAMPTZ,
    UNIQUE(page_id, chunk_index)
);
CREATE INDEX ix_chunks_document ON document_chunks(document_id);
CREATE INDEX ix_chunks_pending_embedding ON document_chunks(embedding_model) WHERE embedding IS NULL;
GRANT SELECT, INSERT, UPDATE, DELETE ON document_chunks TO procintel_app;

CREATE FUNCTION procintel_cosine(a DOUBLE PRECISION[], b DOUBLE PRECISION[])
RETURNS DOUBLE PRECISION LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE AS $$
    SELECT CASE WHEN cardinality(a) = cardinality(b) THEN
        sum(a[i] * b[i]) / NULLIF(sqrt(sum(a[i]*a[i])) * sqrt(sum(b[i]*b[i])), 0)
        ELSE NULL END
    FROM generate_subscripts(a, 1) AS i
$$;
