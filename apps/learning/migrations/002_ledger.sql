CREATE TABLE IF NOT EXISTS llm_attempts (
    attempt_id TEXT PRIMARY KEY,
    logical_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    provider TEXT NOT NULL,
    purpose TEXT NOT NULL,
    request_model TEXT NOT NULL,
    response_model TEXT,
    response_id TEXT,
    status TEXT NOT NULL CHECK (status IN ('in_flight', 'succeeded', 'failed')),
    error_code TEXT,
    http_status INTEGER,
    created_at TIMESTAMPTZ NOT NULL,
    finished_at TIMESTAMPTZ,
    latency_ms BIGINT,
    price_version TEXT NOT NULL,
    price_tier TEXT NOT NULL,
    prompt_tokens BIGINT,
    uncached_tokens BIGINT,
    cache_read_tokens BIGINT,
    cache_write_tokens BIGINT,
    completion_tokens BIGINT,
    total_tokens BIGINT,
    reasoning_tokens BIGINT,
    safety_tokens BIGINT,
    cost_uncached_nano BIGINT,
    cost_cache_read_nano BIGINT,
    cost_cache_write_nano BIGINT,
    cost_output_nano BIGINT,
    total_cost_nano BIGINT
);

CREATE INDEX IF NOT EXISTS idx_llm_attempts_user_created
    ON llm_attempts (user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_llm_attempts_provider_created
    ON llm_attempts (provider, created_at);
CREATE INDEX IF NOT EXISTS idx_llm_attempts_logical
    ON llm_attempts (logical_id);
