export type Direction = 'up' | 'down';
export type HelpKind = 'hint' | 'example' | 'review';
export type DeclaredHelp =
  | 'none'
  | 'hint'
  | 'example'
  | 'review'
  | 'external'
  | 'external_help'
  | 'guessed'
  | 'unknown';

export type EventType =
  | 'ask'
  | 'change_goal'
  | 'help'
  | 'submit'
  | 'correct'
  | 'pause'
  | 'resume'
  | 'retry';

export interface HelpItem {
  kind: string;
  status: string;
  text: string | null;
}

export interface CurrentTask {
  id: string;
  version: number;
  kind: string;
  prompt: string;
  controls: string[];
  skill: string;
  task_id: string;
  task_version: number;
  purpose: string;
  mode: string;
  help_state: string;
  helps: HelpItem[];
  draft_revision: number;
  draft: string;
}

export interface ProgressItem {
  skill: string;
  state: string;
  basis: string[];
  quote: string | null;
}

export interface PendingRun {
  run_id: string;
  status: string;
  kind: string;
}

export interface LatestAttempt {
  attempt_id: string;
  task_id: string;
  task_version: number;
  text: string;
  direction: string;
  help_state: string;
  corrected: boolean;
}

export interface RetryableRun {
  run_id: string;
  kind: string;
  status: string;
  retryable: boolean;
}

export interface GoalSnapshot {
  goal_id: string;
  revision: number;
  goal: string;
  status: string;
  mode: string;
  current_task: CurrentTask | null;
  latest_attempt: LatestAttempt | null;
  progress: ProgressItem[];
  message: string;
  pending_runs: PendingRun[];
  resume_task_id: string | null;
  retryable_run: RetryableRun | null;
}

export interface GoalAccepted {
  goal_id: string;
  run_id: string;
  revision: number;
}

export interface EventAccepted {
  run_id: string;
  revision: number;
}

export interface RunStatus {
  run_id: string;
  goal_id: string;
  kind: string;
  status: string;
  retryable: boolean;
  committed_revision: number | null;
  committed_version: number | null;
  mode: string;
}

export interface DraftResult {
  draft_revision: number;
  task_version: number;
  task_id: string;
  goal_id: string;
}

export interface GoalCreateBody {
  event_id: string;
  text: string;
  locale?: string;
}

export interface EventEnvelope {
  event_id: string;
  type: EventType;
  expected_learning_revision: number;
  task_id?: string;
  task_version?: number;
  payload: Record<string, unknown>;
}

export interface DraftPutBody {
  event_id: string;
  task_version: number;
  draft_revision: number;
  text: string;
}

export interface ErrorBody {
  code: string;
  extras: Record<string, string | number | boolean | null>;
}

function str(value: unknown, fallback = ''): string {
  return typeof value === 'string' ? value : fallback;
}

function num(value: unknown, fallback = 0): number {
  return typeof value === 'number' && Number.isFinite(value) ? value : fallback;
}

function nullableStr(value: unknown): string | null {
  return typeof value === 'string' ? value : null;
}

function nullableNum(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

function strArray(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((v): v is string => typeof v === 'string') : [];
}

function obj(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

export function parseGoalAccepted(raw: unknown): GoalAccepted {
  const r = obj(raw);
  return {
    goal_id: str(r.goal_id),
    run_id: str(r.run_id),
    revision: num(r.revision),
  };
}

export function parseEventAccepted(raw: unknown): EventAccepted {
  const r = obj(raw);
  return { run_id: str(r.run_id), revision: num(r.revision) };
}

export function parseRunStatus(raw: unknown): RunStatus {
  const r = obj(raw);
  return {
    run_id: str(r.run_id),
    goal_id: str(r.goal_id),
    kind: str(r.kind),
    status: str(r.status),
    retryable: r.retryable === true,
    committed_revision: nullableNum(r.committed_revision),
    committed_version: nullableNum(r.committed_version),
    mode: str(r.mode, 'replay'),
  };
}

export function parseDraftResult(raw: unknown): DraftResult {
  const r = obj(raw);
  return {
    draft_revision: num(r.draft_revision),
    task_version: num(r.task_version),
    task_id: str(r.task_id),
    goal_id: str(r.goal_id),
  };
}

function parseTask(raw: unknown): CurrentTask | null {
  if (raw === null || raw === undefined || typeof raw !== 'object') return null;
  const r = obj(raw);
  const id = str(r.id) || str(r.task_id);
  const version = num(r.version) || num(r.task_version, 1);
  return {
    id,
    version,
    kind: str(r.kind),
    prompt: str(r.prompt),
    controls: strArray(r.controls),
    skill: str(r.skill, 'K1'),
    task_id: str(r.task_id) || id,
    task_version: num(r.task_version, version),
    purpose: str(r.purpose, 'initial'),
    mode: str(r.mode, 'replay'),
    help_state: str(r.help_state, 'none'),
    helps: Array.isArray(r.helps)
      ? r.helps.map((item) => {
          const h = obj(item);
          return { kind: str(h.kind), status: str(h.status), text: nullableStr(h.text) };
        })
      : [],
    draft_revision: num(r.draft_revision, 0),
    draft: str(r.draft),
  };
}

export function parseSnapshot(raw: unknown): GoalSnapshot {
  const r = obj(raw);
  const latest = r.latest_attempt === null || r.latest_attempt === undefined ? null : obj(r.latest_attempt);
  const retryable = r.retryable_run === null || r.retryable_run === undefined ? null : obj(r.retryable_run);
  return {
    goal_id: str(r.goal_id),
    revision: num(r.revision),
    goal: str(r.goal),
    status: str(r.status),
    mode: str(r.mode, 'replay'),
    current_task: parseTask(r.current_task),
    latest_attempt: latest
      ? {
          attempt_id: str(latest.attempt_id),
          task_id: str(latest.task_id),
          task_version: num(latest.task_version, 1),
          text: str(latest.text),
          direction: str(latest.direction),
          help_state: str(latest.help_state, 'none'),
          corrected: latest.corrected === true,
        }
      : null,
    progress: Array.isArray(r.progress)
      ? r.progress.map((item) => {
          const p = obj(item);
          return {
            skill: str(p.skill),
            state: str(p.state),
            basis: strArray(p.basis),
            quote: nullableStr(p.quote),
          };
        })
      : [],
    message: str(r.message),
    pending_runs: Array.isArray(r.pending_runs)
      ? r.pending_runs.map((item) => {
          const p = obj(item);
          return { run_id: str(p.run_id), status: str(p.status), kind: str(p.kind) };
        })
      : [],
    resume_task_id: nullableStr(r.resume_task_id),
    retryable_run: retryable
      ? {
          run_id: str(retryable.run_id),
          kind: str(retryable.kind),
          status: str(retryable.status),
          retryable: retryable.retryable === true,
        }
      : null,
  };
}

const SAFE_EXTRA_KEYS = new Set([
  'revision',
  'current_revision',
  'task_version',
  'current_task_version',
  'task_id',
  'current_task_id',
  'draft_revision',
  'current_draft_revision',
  'text',
  'current_text',
  'status',
  'retryable',
]);

export function parseErrorBody(status: number, raw: unknown): ErrorBody {
  const r = obj(raw);
  const detail = typeof r.detail === 'string' && r.detail.length > 0 ? r.detail : `http_${status}`;
  const extras: Record<string, string | number | boolean | null> = {};
  for (const key of SAFE_EXTRA_KEYS) {
    const v = r[key];
    if (typeof v === 'string' || typeof v === 'number' || typeof v === 'boolean' || v === null) {
      extras[key] = v;
    }
  }
  return { code: detail, extras };
}
