ALTER TABLE learning_assessments
    DROP CONSTRAINT IF EXISTS learning_assessments_classification_check;
ALTER TABLE learning_assessments
    ADD CONSTRAINT learning_assessments_classification_check
    CHECK (classification IN ('pending', 'partial', 'review', 'assisted', 'independent'));

ALTER TABLE learning_assertions
    DROP CONSTRAINT IF EXISTS learning_assertions_state_check;
ALTER TABLE learning_assertions
    ADD CONSTRAINT learning_assertions_state_check
    CHECK (state IN ('pending', 'partial', 'review', 'assisted', 'independent'));

CREATE TABLE IF NOT EXISTS learning_live_configs (
    goal_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    provider TEXT NULL,
    deepseek_tier TEXT NULL,
    kimi_cache_ttl TEXT NULL,
    hold_reason TEXT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (owner_id, goal_id),
    FOREIGN KEY (owner_id, goal_id) REFERENCES learning_goals(owner_id, goal_id)
);
