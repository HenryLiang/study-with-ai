import type { Direction, EventEnvelope, GoalCreateBody } from './types';

const SESSION_TOKEN_KEY = 'swa.sessionToken';
export const NEW_GOAL_TEXT_KEY = 'swa.newGoalText';

export type StoredUnconfirmedOp = {
  event_id: string;
  scope: 'goal.create' | 'goal.event';
  label: string;
  taskId: string | null;
  startedAt: number;
  state: 'sending' | 'unknown';
  body: GoalCreateBody | EventEnvelope;
};

export type StoredUnsavedDraft = {
  text: string;
  baseDraftRevision: number;
  taskVersion: number;
  savedAt: number;
};

function getStorage(): Storage | null {
  try {
    return window.sessionStorage;
  } catch {
    return null;
  }
}

function readJson<T>(key: string): T | null {
  const store = getStorage();
  if (!store) return null;
  try {
    const raw = store.getItem(key);
    if (!raw) return null;
    return JSON.parse(raw) as T;
  } catch {
    return null;
  }
}

function writeJson(key: string, value: unknown): void {
  const store = getStorage();
  if (!store) return;
  try {
    store.setItem(key, JSON.stringify(value));
  } catch {
    // Storage full or unavailable: in-memory state still preserves text.
  }
}

function removeKey(key: string): void {
  const store = getStorage();
  if (!store) return;
  try {
    store.removeItem(key);
  } catch {
    // Ignore storage errors.
  }
}

export function loadSessionToken(): string {
  const store = getStorage();
  if (!store) return '';
  try {
    return store.getItem(SESSION_TOKEN_KEY) ?? '';
  } catch {
    return '';
  }
}

export function readSessionText(key: string): string {
  const store = getStorage();
  if (!store) return '';
  try {
    return store.getItem(key) ?? '';
  } catch {
    return '';
  }
}

export function writeSessionText(key: string, value: string): void {
  const store = getStorage();
  if (!store) return;
  try {
    store.setItem(key, value);
  } catch {
    // Ignore storage errors.
  }
}

export function saveSessionToken(token: string): void {
  const store = getStorage();
  if (!store) return;
  try {
    if (token) store.setItem(SESSION_TOKEN_KEY, token);
    else store.removeItem(SESSION_TOKEN_KEY);
  } catch {
    // Ignore storage errors.
  }
}

export function clearSessionToken(): void {
  removeKey(SESSION_TOKEN_KEY);
}

export function clearNewGoalText(): void {
  removeKey(NEW_GOAL_TEXT_KEY);
}

export function clearAppSessionStorage(): void {
  const store = getStorage();
  if (!store) return;
  try {
    const appKeys: string[] = [];
    for (let i = 0; i < store.length; i += 1) {
      const key = store.key(i);
      if (key && key.startsWith('swa.')) appKeys.push(key);
    }
    for (const key of appKeys) store.removeItem(key);
  } catch {
    // Ignore storage errors.
  }
}

function unsavedDraftKey(goalId: string, taskId: string): string {
  return `swa.unsavedDraft:${goalId}:${taskId}`;
}

export function loadUnsavedDraft(goalId: string, taskId: string): StoredUnsavedDraft | null {
  return readJson<StoredUnsavedDraft>(unsavedDraftKey(goalId, taskId));
}

export function saveUnsavedDraft(goalId: string, taskId: string, value: StoredUnsavedDraft): void {
  writeJson(unsavedDraftKey(goalId, taskId), value);
}

export function clearUnsavedDraft(goalId: string, taskId: string): void {
  removeKey(unsavedDraftKey(goalId, taskId));
}

const CREATE_OP_KEY = 'swa.unconfirmedCreate';

export function loadUnconfirmedCreate(): StoredUnconfirmedOp | null {
  return readJson<StoredUnconfirmedOp>(CREATE_OP_KEY);
}

export function saveUnconfirmedCreate(op: StoredUnconfirmedOp): void {
  writeJson(CREATE_OP_KEY, op);
}

export function clearUnconfirmedCreate(): void {
  removeKey(CREATE_OP_KEY);
}

function unconfirmedOpsKey(goalId: string): string {
  return `swa.unconfirmedOps:${goalId}`;
}

export function loadUnconfirmedOps(goalId: string): Record<string, StoredUnconfirmedOp> {
  return readJson<Record<string, StoredUnconfirmedOp>>(unconfirmedOpsKey(goalId)) ?? {};
}

export function putUnconfirmedOp(goalId: string, op: StoredUnconfirmedOp): void {
  const all = loadUnconfirmedOps(goalId);
  all[op.event_id] = op;
  writeJson(unconfirmedOpsKey(goalId), all);
}

export function removeUnconfirmedOp(goalId: string, eventId: string): void {
  const all = loadUnconfirmedOps(goalId);
  if (!(eventId in all)) return;
  delete all[eventId];
  writeJson(unconfirmedOpsKey(goalId), all);
}

export function clearUnconfirmedOps(goalId: string): void {
  removeKey(unconfirmedOpsKey(goalId));
}

function activeRunsKey(goalId: string): string {
  return `swa.activeRuns:${goalId}`;
}

export function loadActiveRunIds(goalId: string): string[] {
  const raw = readJson<unknown>(activeRunsKey(goalId));
  return Array.isArray(raw) ? raw.filter((x): x is string => typeof x === 'string') : [];
}

export function saveActiveRunIds(goalId: string, runIds: string[]): void {
  writeJson(activeRunsKey(goalId), Array.from(new Set(runIds)));
}

function askDraftKey(goalId: string): string {
  return `swa.askDraft:${goalId}`;
}

export function loadAskDraft(goalId: string): string {
  const store = getStorage();
  if (!store) return '';
  try {
    return store.getItem(askDraftKey(goalId)) ?? '';
  } catch {
    return '';
  }
}

export function saveAskDraft(goalId: string, text: string): void {
  const store = getStorage();
  if (!store) return;
  try {
    store.setItem(askDraftKey(goalId), text);
  } catch {
    // Ignore storage errors.
  }
}

function answerPrefsKey(goalId: string, taskId: string): string {
  return `swa.answerPrefs:${goalId}:${taskId}`;
}

export type AnswerPrefs = {
  direction?: Direction;
  declaredHelp?: 'none' | 'guessed' | 'external_help';
};

export function loadAnswerPrefs(goalId: string, taskId: string): AnswerPrefs {
  return readJson<AnswerPrefs>(answerPrefsKey(goalId, taskId)) ?? {};
}

export function saveAnswerPrefs(goalId: string, taskId: string, prefs: AnswerPrefs): void {
  writeJson(answerPrefsKey(goalId, taskId), prefs);
}
