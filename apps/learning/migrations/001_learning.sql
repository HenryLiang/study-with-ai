CREATE TABLE IF NOT EXISTS learning_users (
    user_id TEXT PRIMARY KEY,
    token_hash TEXT NOT NULL UNIQUE CHECK (char_length(token_hash) = 64),
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE IF NOT EXISTS learning_goals (
    goal_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL REFERENCES learning_users(user_id),
    original_text TEXT NOT NULL,
    text TEXT NOT NULL,
    locale TEXT NOT NULL DEFAULT 'zh-CN',
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'paused')),
    revision BIGINT NOT NULL DEFAULT 1 CHECK (revision >= 1),
    current_task_id TEXT NULL,
    current_task_version INTEGER NULL,
    resume_task_id TEXT NULL,
    return_stack JSONB NOT NULL DEFAULT '[]'::jsonb,
    last_checkpoint_id TEXT NULL,
    message TEXT NOT NULL DEFAULT '',
    mode TEXT NOT NULL DEFAULT 'replay',
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (owner_id, goal_id)
);

CREATE INDEX IF NOT EXISTS learning_goals_owner_idx
    ON learning_goals (owner_id, created_at, goal_id);

CREATE TABLE IF NOT EXISTS learning_tasks (
    task_id TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version >= 1),
    owner_id TEXT NOT NULL,
    goal_id TEXT NOT NULL,
    skill TEXT NOT NULL DEFAULT 'K1',
    kind TEXT NOT NULL DEFAULT 'assessment',
    purpose TEXT NOT NULL DEFAULT 'initial',
    prompt TEXT NOT NULL,
    controls JSONB NOT NULL,
    condition_fingerprint TEXT NOT NULL,
    knowledge_version TEXT NOT NULL,
    rubric_version TEXT NOT NULL,
    private_spec JSONB NOT NULL,
    source TEXT NOT NULL DEFAULT 'replay',
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (task_id, version),
    UNIQUE (owner_id, goal_id, task_id, version),
    UNIQUE (owner_id, goal_id, task_id),
    FOREIGN KEY (owner_id, goal_id) REFERENCES learning_goals(owner_id, goal_id)
);

CREATE INDEX IF NOT EXISTS learning_tasks_fingerprint_idx
    ON learning_tasks (owner_id, condition_fingerprint);
CREATE INDEX IF NOT EXISTS learning_tasks_goal_fingerprint_idx
    ON learning_tasks (owner_id, goal_id, condition_fingerprint);

CREATE TABLE IF NOT EXISTS learning_events (
    owner_id TEXT NOT NULL,
    event_id TEXT NOT NULL,
    goal_id TEXT NOT NULL,
    route TEXT NOT NULL,
    event_type TEXT NOT NULL,
    request_hash TEXT NOT NULL CHECK (char_length(request_hash) = 64),
    payload JSONB NOT NULL,
    expected_revision BIGINT NULL,
    accepted_revision BIGINT NULL,
    run_id TEXT NULL,
    response_status INTEGER NOT NULL,
    response_body JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (owner_id, event_id),
    FOREIGN KEY (owner_id, goal_id) REFERENCES learning_goals(owner_id, goal_id)
);

CREATE INDEX IF NOT EXISTS learning_events_goal_idx
    ON learning_events (owner_id, goal_id, created_at);

CREATE TABLE IF NOT EXISTS learning_runs (
    run_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    goal_id TEXT NOT NULL,
    event_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'received'
        CHECK (status IN ('received', 'running', 'committed', 'failed', 'cancelled', 'superseded')),
    base_revision BIGINT NOT NULL CHECK (base_revision >= 1),
    committed_revision BIGINT NULL,
    task_id TEXT NULL,
    task_version INTEGER NULL,
    attempt_id TEXT NULL,
    retry_of_run_id TEXT NULL,
    input_snapshot JSONB NOT NULL DEFAULT '{}'::jsonb,
    steps JSONB NOT NULL DEFAULT '[]'::jsonb,
    lease_owner TEXT NULL,
    lease_token TEXT NULL,
    lease_expires_at TIMESTAMPTZ NULL,
    claim_count INTEGER NOT NULL DEFAULT 0,
    max_claims INTEGER NOT NULL DEFAULT 8 CHECK (max_claims >= 1),
    retryable BOOLEAN NOT NULL DEFAULT FALSE,
    error_code TEXT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    started_at TIMESTAMPTZ NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    finished_at TIMESTAMPTZ NULL,
    UNIQUE (owner_id, run_id),
    UNIQUE (owner_id, event_id),
    FOREIGN KEY (owner_id, goal_id) REFERENCES learning_goals(owner_id, goal_id)
);

CREATE INDEX IF NOT EXISTS learning_runs_claim_idx
    ON learning_runs (status, lease_expires_at, created_at, run_id);
CREATE INDEX IF NOT EXISTS learning_runs_goal_status_idx
    ON learning_runs (owner_id, goal_id, status);
CREATE INDEX IF NOT EXISTS learning_runs_retry_of_idx
    ON learning_runs (retry_of_run_id)
    WHERE retry_of_run_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS learning_drafts (
    owner_id TEXT NOT NULL,
    goal_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    task_version INTEGER NOT NULL,
    draft_revision INTEGER NOT NULL DEFAULT 1 CHECK (draft_revision >= 1),
    text TEXT NOT NULL,
    last_event_id TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (owner_id, goal_id, task_id),
    FOREIGN KEY (owner_id, goal_id, task_id, task_version)
        REFERENCES learning_tasks (owner_id, goal_id, task_id, version)
);

CREATE TABLE IF NOT EXISTS learning_checkpoints (
    checkpoint_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    goal_id TEXT NOT NULL,
    ref TEXT NULL,
    task_id TEXT NULL,
    task_version INTEGER NULL,
    draft_revision INTEGER NOT NULL DEFAULT 0,
    draft_text TEXT NOT NULL DEFAULT '',
    return_task_id TEXT NULL,
    context JSONB NOT NULL DEFAULT '{}'::jsonb,
    event_id TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (owner_id, event_id),
    UNIQUE (owner_id, goal_id, checkpoint_id),
    FOREIGN KEY (owner_id, goal_id) REFERENCES learning_goals(owner_id, goal_id)
);

CREATE INDEX IF NOT EXISTS learning_checkpoints_ref_idx
    ON learning_checkpoints (owner_id, goal_id, ref, created_at);
CREATE INDEX IF NOT EXISTS learning_checkpoints_goal_idx
    ON learning_checkpoints (owner_id, goal_id, created_at);

CREATE TABLE IF NOT EXISTS learning_attempts (
    attempt_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    goal_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    task_version INTEGER NOT NULL,
    event_id TEXT NOT NULL,
    seq INTEGER NOT NULL CHECK (seq >= 1),
    is_first BOOLEAN NOT NULL,
    direction TEXT NOT NULL CHECK (direction IN ('up', 'down')),
    text TEXT NOT NULL,
    declared_help TEXT NOT NULL,
    help_state TEXT NOT NULL,
    help_exposure_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
    condition_fingerprint TEXT NOT NULL,
    novel BOOLEAN NOT NULL,
    rubric_version TEXT NOT NULL,
    knowledge_version TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (owner_id, event_id),
    UNIQUE (owner_id, attempt_id),
    UNIQUE (owner_id, goal_id, attempt_id),
    UNIQUE (owner_id, task_id, seq),
    FOREIGN KEY (owner_id, goal_id, task_id, task_version)
        REFERENCES learning_tasks (owner_id, goal_id, task_id, version)
);

CREATE INDEX IF NOT EXISTS learning_attempts_fingerprint_idx
    ON learning_attempts (owner_id, condition_fingerprint);
CREATE INDEX IF NOT EXISTS learning_attempts_goal_task_idx
    ON learning_attempts (owner_id, goal_id, task_id, seq);

CREATE TABLE IF NOT EXISTS learning_help_exposures (
    exposure_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    goal_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    task_version INTEGER NOT NULL,
    condition_fingerprint TEXT NOT NULL,
    event_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('hint', 'example', 'review', 'ask')),
    origin TEXT NOT NULL DEFAULT 'help' CHECK (origin IN ('help', 'ask')),
    delivery_status TEXT NOT NULL
        CHECK (delivery_status IN ('requested', 'delivered', 'unknown', 'failed')),
    content_text TEXT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    delivered_at TIMESTAMPTZ NULL,
    UNIQUE (owner_id, event_id),
    UNIQUE (owner_id, exposure_id),
    FOREIGN KEY (owner_id, goal_id, task_id, task_version)
        REFERENCES learning_tasks (owner_id, goal_id, task_id, version)
);

CREATE INDEX IF NOT EXISTS learning_help_task_idx
    ON learning_help_exposures (owner_id, task_id, delivery_status);
CREATE INDEX IF NOT EXISTS learning_help_fingerprint_idx
    ON learning_help_exposures (owner_id, condition_fingerprint, delivery_status);

CREATE TABLE IF NOT EXISTS learning_corrections (
    correction_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    goal_id TEXT NOT NULL,
    attempt_id TEXT NOT NULL,
    event_id TEXT NOT NULL,
    reason TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (owner_id, event_id),
    FOREIGN KEY (owner_id, goal_id, attempt_id)
        REFERENCES learning_attempts (owner_id, goal_id, attempt_id)
);

CREATE INDEX IF NOT EXISTS learning_corrections_attempt_idx
    ON learning_corrections (owner_id, attempt_id);

CREATE TABLE IF NOT EXISTS learning_assessments (
    assessment_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    goal_id TEXT NOT NULL,
    attempt_id TEXT NOT NULL,
    rubric_version TEXT NOT NULL,
    task_version INTEGER NOT NULL,
    mode TEXT NOT NULL DEFAULT 'replay',
    items JSONB NOT NULL,
    classification TEXT NOT NULL CHECK (classification IN ('pending', 'partial', 'review')),
    valid BOOLEAN NOT NULL DEFAULT TRUE,
    uncertainty TEXT NULL,
    run_id TEXT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (owner_id, attempt_id),
    FOREIGN KEY (owner_id, goal_id, attempt_id)
        REFERENCES learning_attempts (owner_id, goal_id, attempt_id)
);

CREATE TABLE IF NOT EXISTS learning_assertions (
    assertion_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    goal_id TEXT NOT NULL,
    attempt_id TEXT NOT NULL,
    skill TEXT NOT NULL DEFAULT 'K1',
    state TEXT NOT NULL CHECK (state IN ('pending', 'partial', 'review')),
    basis JSONB NOT NULL DEFAULT '[]'::jsonb,
    rubric_version TEXT NOT NULL,
    condition_fingerprint TEXT NOT NULL,
    valid BOOLEAN NOT NULL DEFAULT TRUE,
    withdrawn_at TIMESTAMPTZ NULL,
    run_id TEXT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (owner_id, attempt_id, skill),
    FOREIGN KEY (owner_id, goal_id, attempt_id)
        REFERENCES learning_attempts (owner_id, goal_id, attempt_id)
);

CREATE INDEX IF NOT EXISTS learning_assertions_progress_idx
    ON learning_assertions (owner_id, goal_id, skill, valid);
