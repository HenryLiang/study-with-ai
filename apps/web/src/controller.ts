import { ApiError, LearningApi } from './api';
import { errorMessage, helpKindLabel, TERMINAL_RUN_STATUSES } from './labels';
import {
  clearAppSessionStorage,
  clearNewGoalText,
  clearSessionToken,
  clearUnconfirmedCreate,
  clearUnsavedDraft,
  loadActiveRunIds,
  loadAnswerPrefs,
  loadAskDraft,
  loadSessionToken,
  loadUnconfirmedCreate,
  loadUnconfirmedOps,
  loadUnsavedDraft,
  putUnconfirmedOp,
  removeUnconfirmedOp,
  saveActiveRunIds,
  saveAnswerPrefs,
  saveAskDraft,
  saveSessionToken,
  saveUnconfirmedCreate,
  saveUnsavedDraft,
  type StoredUnconfirmedOp,
} from './storage';
import type {
  CurrentTask,
  Direction,
  DraftPutBody,
  EventEnvelope,
  EventType,
  GoalCreateBody,
  GoalSnapshot,
  HelpKind,
  LatestAttempt,
  RunStatus,
} from './types';

export interface DraftConflict {
  serverText: string;
  serverDraftRevision: number;
  serverTaskVersion: number;
}

export interface DraftSlot {
  taskId: string;
  text: string;
  baseDraftRevision: number;
  serverDraftText: string;
  dirty: boolean;
  saving: boolean;
  queuedSave: boolean;
  conflict: DraftConflict | null;
  networkError: boolean;
  lastRequest: DraftPutBody | null;
}

export interface UnconfirmedItem {
  event_id: string;
  scope: 'goal.create' | 'goal.event';
  label: string;
  taskId: string | null;
  startedAt: number;
  body: GoalCreateBody | EventEnvelope;
  likelyRecorded: boolean;
}

export type RetryDescriptor =
  | { kind: 'submit'; label: string; direction: Direction }
  | { kind: 'help'; label: string; helpKind: HelpKind }
  | { kind: 'ask'; label: string; text: string; intent?: 'advance' | 'recheck' }
  | { kind: 'correct'; label: string; attemptId: string; reason: string }
  | { kind: 'pause'; label: string }
  | { kind: 'resume'; label: string }
  | { kind: 'retry'; label: string; failedRunId: string }
  | { kind: 'change_goal'; label: string; text: string }
  | { kind: 'draft'; label: string };

export interface ConflictNotice {
  code: string;
  message: string;
  taskId: string | null;
  preservedText: string | null;
  retry: RetryDescriptor | null;
}

export interface WorkbenchState {
  token: string;
  hasSessionToken: boolean;
  browserOnline: boolean;
  networkDown: boolean;
  goalId: string | null;
  snapshot: GoalSnapshot | null;
  loadingGoal: boolean;
  goalError: { status: number; code: string; message: string } | null;
  authError: string | null;
  unconfirmed: UnconfirmedItem[];
  unconfirmedCreate: UnconfirmedItem | null;
  conflict: ConflictNotice | null;
  conflictRefreshing: boolean;
  drafts: Record<string, DraftSlot>;
  attemptFeedbackById: Record<string, string>;
  directionByTask: Record<string, Direction | undefined>;
  declaredHelpByTask: Record<string, 'none' | 'guessed' | 'external_help'>;
  askDraft: string;
  draftAutosave: boolean;
  busy: Record<string, boolean>;
  runStatuses: Record<string, RunStatus>;
  activeRunIds: string[];
  statusNote: string | null;
  mapOpenMobile: boolean;
  tutorOpenMobile: boolean;
  showGoalSwitcher: boolean;
  identityBlocked: boolean;
  identityGeneration: number;
}

export interface ControllerOptions {
  api?: LearningApi;
  pollIntervalMs?: number;
  draftDebounceMs?: number;
  initialGoalId?: string | null;
  autoLoad?: boolean;
}

const ACTIVE_RUN_STATUSES = new Set(['received', 'running']);

export function confirmedAttemptForTask(snap: GoalSnapshot, task: CurrentTask): LatestAttempt | null {
  const attempt = snap.latest_attempt;
  return attempt && attempt.task_id === task.id && attempt.task_version === task.version ? attempt : null;
}

const NON_FEEDBACK_MESSAGE_PREFIXES = [
  '回答已保存，正在核对',
  '问题已记录，正在处理',
  '复核换题请求已记录',
  '换题请求已记录',
  '正在安排复核新题',
  '正在安排下一道新题',
  '已受理重试，沿用已保存的事实继续',
  '已暂停',
  '已恢复学习',
  '（回放）已恢复学习',
];

function isTransientStatusMessage(message: string): boolean {
  const trimmed = message.trim();
  if (!trimmed) return true;
  return NON_FEEDBACK_MESSAGE_PREFIXES.some((prefix) => trimmed.startsWith(prefix));
}

const LIVE_AUTO_SWITCH_FEEDBACK_MESSAGES = new Set([
  '上一题方向与理由核对通过，本次记为独立表现。请继续完成这道新题。',
  '上一题方向与理由核对通过，但有已记录的帮助，记为辅导后表现。请换这道新题独立说明。',
  '上一题的方向或理由还未完整达到要求。请核对目标概率与损失的关系，再试这道新题。',
  '上一题理由依据暂记待核。请通过这道新题重新说明你的理由。',
  '上一题按规则记为待复核，不作为独立依据。请完成这道新题重新核对。',
]);

const REPLAY_SUBMIT_FEEDBACK_PREFIX = '（回放评分替身，非真实模型评分，不授予掌握）程序核对';

function isAutoSwitchFeedbackMessage(message: string): boolean {
  const trimmed = message.trim();
  if (!trimmed || isTransientStatusMessage(trimmed)) return false;
  return (
    LIVE_AUTO_SWITCH_FEEDBACK_MESSAGES.has(trimmed) ||
    trimmed.startsWith(REPLAY_SUBMIT_FEEDBACK_PREFIX)
  );
}

function previousAttemptFallbackExplanation(progressState: string | undefined): string {
  switch (progressState) {
    case 'independent':
      return '上一题方向与理由核对通过，本次记为独立表现；原答与结论以服务端记录为准。';
    case 'assisted':
      return '上一题有已记录的帮助，记为辅导后表现；原答与结论以服务端记录为准。';
    case 'partial':
      return '上一题结果记为部分达到，方向或理由还未完整达到要求；原答与结论以服务端记录为准。';
    case 'review':
      return '上一题按规则记为待复核，不作为独立依据；原答与结论以服务端记录为准。';
    case 'pending':
      return '上一题评估已完成，结论记为待核；原答与结论以服务端记录为准。';
    default:
      return '上一题已交卷并保存，结果与原答以服务端记录为准。';
  }
}

export function previousAttemptFeedbackText(
  snap: GoalSnapshot,
  attemptId: string,
  progressState: string | undefined,
  feedbackByAttempt: Record<string, string>,
): string {
  const locked = feedbackByAttempt[attemptId];
  if (locked && locked.trim()) return locked;
  if (isAutoSwitchFeedbackMessage(snap.message)) return snap.message;
  return previousAttemptFallbackExplanation(progressState);
}

function draftBaselineText(task: CurrentTask, confirmedAttempt: LatestAttempt | null): string {
  return task.draft_revision === 0 && confirmedAttempt ? confirmedAttempt.text : task.draft;
}

function defaultEventId(prefix: string): string {
  const uuid =
    typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
      ? crypto.randomUUID()
      : `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
  return `${prefix}-${uuid}`.slice(0, 120);
}

export function readGoalIdFromUrl(): string | null {
  if (typeof window === 'undefined') return null;
  try {
    const value = new URL(window.location.href).searchParams.get('goal_id');
    return value && value.trim() ? value : null;
  } catch {
    return null;
  }
}

export class WorkbenchController {
  private state: WorkbenchState;
  private readonly listeners = new Set<() => void>();
  private readonly api: LearningApi;
  private readonly pollIntervalMs: number;
  private readonly draftDebounceMs: number;
  private epoch = 0;
  private epochAbort = new AbortController();
  private snapshotSeq = 0;
  private lastAppliedSnapshotSeq = 0;
  private pollTimer: ReturnType<typeof setTimeout> | null = null;
  private pollInFlight = false;
  private pollSeq = 0;
  private pollFailureCount = 0;
  private draftTimers = new Map<string, ReturnType<typeof setTimeout>>();
  private activeRunIdsSet = new Set<string>();
  private busyTokens = new Map<string, number>();
  private busyCounter = 0;
  private windowBound = false;
  private disposed = false;
  private previousTaskForFeedback: { goalId: string; id: string; version: number } | null = null;

  constructor(options: ControllerOptions = {}) {
    this.api = options.api ?? new LearningApi();
    this.pollIntervalMs = options.pollIntervalMs ?? 1200;
    this.draftDebounceMs = options.draftDebounceMs ?? 1500;
    const sessionToken = loadSessionToken();
    const initialGoalId = options.initialGoalId ?? readGoalIdFromUrl();
    const storedCreate = loadUnconfirmedCreate();
    this.state = {
      token: sessionToken,
      hasSessionToken: Boolean(sessionToken),
      browserOnline: typeof navigator === 'undefined' ? true : navigator.onLine !== false,
      networkDown: false,
      goalId: initialGoalId,
      snapshot: null,
      loadingGoal: false,
      goalError: null,
      authError: null,
      unconfirmed: [],
      unconfirmedCreate: sessionToken && !initialGoalId && storedCreate
        ? this.toUnconfirmedItem(storedCreate, null)
        : null,
      conflict: null,
      conflictRefreshing: false,
      drafts: {},
      attemptFeedbackById: {},
      directionByTask: {},
      declaredHelpByTask: {},
      askDraft: '',
      draftAutosave: true,
      busy: {},
      runStatuses: {},
      activeRunIds: [],
      statusNote: null,
      mapOpenMobile: false,
      tutorOpenMobile: false,
      showGoalSwitcher: false,
      identityBlocked: Boolean(sessionToken && initialGoalId),
      identityGeneration: 0,
    };
    if (initialGoalId) {
      this.activeRunIdsSet = new Set(loadActiveRunIds(initialGoalId));
      this.state.activeRunIds = Array.from(this.activeRunIdsSet);
    }
    if (options.autoLoad !== false && sessionToken && initialGoalId) {
      void this.refreshSnapshot({ initial: true });
    }
  }

  getState = (): WorkbenchState => this.state;

  hasActiveAsk(): boolean {
    if (
      this.state.snapshot?.pending_runs.some(
        (run) => run.kind === 'ask' && ACTIVE_RUN_STATUSES.has(run.status),
      )
    ) {
      return true;
    }
    return this.state.activeRunIds.some((runId) => {
      const run = this.state.runStatuses[runId];
      return run?.kind === 'ask' && ACTIVE_RUN_STATUSES.has(run.status);
    });
  }

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  private emit(patch: Partial<WorkbenchState>): void {
    if (this.disposed) return;
    this.state = { ...this.state, ...patch };
    for (const listener of this.listeners) listener();
  }

  private updateDraftSlot(taskId: string, updater: (slot: DraftSlot) => DraftSlot): void {
    const current = this.state.drafts[taskId];
    if (!current) return;
    this.emit({ drafts: { ...this.state.drafts, [taskId]: updater(current) } });
  }

  bindWindowEvents(): () => void {
    if (this.windowBound || typeof window === 'undefined') return () => {};
    this.windowBound = true;
    const onOnline = () => {
      this.emit({ browserOnline: true, networkDown: false });
      if (this.state.goalId) {
        void this.refreshSnapshot().then(() => this.ensurePolling());
      }
    };
    const onOffline = () => {
      this.emit({ browserOnline: false });
      this.clearPollTimer();
    };
    const onPopState = () => {
      const nextGoalId = readGoalIdFromUrl();
      if (nextGoalId !== this.state.goalId) {
        if (nextGoalId) void this.openGoal(nextGoalId);
        else this.leaveGoal();
      }
    };
    window.addEventListener('online', onOnline);
    window.addEventListener('offline', onOffline);
    window.addEventListener('popstate', onPopState);
    return () => {
      window.removeEventListener('online', onOnline);
      window.removeEventListener('offline', onOffline);
      window.removeEventListener('popstate', onPopState);
      this.windowBound = false;
    };
  }

  dispose(): void {
    this.disposed = true;
    this.epoch += 1;
    this.epochAbort.abort();
    this.clearPollTimer();
    for (const timer of this.draftTimers.values()) clearTimeout(timer);
    this.draftTimers.clear();
    this.listeners.clear();
  }

  private beginEpoch(): number {
    this.epoch += 1;
    this.epochAbort.abort();
    this.epochAbort = new AbortController();
    this.previousTaskForFeedback = null;
    this.clearPollTimer();
    for (const timer of this.draftTimers.values()) clearTimeout(timer);
    this.draftTimers.clear();
    this.pollFailureCount = 0;
    this.pollInFlight = false;
    this.busyTokens.clear();
    this.emit({ busy: {} });
    return this.epoch;
  }

  private isCurrent(epoch: number, goalId?: string | null): boolean {
    if (this.disposed || epoch !== this.epoch) return false;
    if (goalId !== undefined && goalId !== this.state.goalId) return false;
    return true;
  }

  private updateUrl(goalId: string | null): void {
    if (typeof window === 'undefined') return;
    try {
      const url = new URL(window.location.href);
      if (goalId) url.searchParams.set('goal_id', goalId);
      else url.searchParams.delete('goal_id');
      window.history.replaceState(null, '', url.toString());
    } catch {
      // URL restore is best-effort.
    }
  }

  setToken(token: string): void {
    const clean = token.trim();
    if (!clean || /\s/.test(clean)) {
      this.emit({ authError: '请输入完整的本机 Bearer token（不含空格或换行）。' });
      return;
    }
    const tokenChanged = clean !== this.state.token;
    saveSessionToken(clean);
    this.beginEpoch();
    if (tokenChanged) {
      clearUnconfirmedCreate();
      clearNewGoalText();
    }
    this.lastAppliedSnapshotSeq = 0;
    const hasGoal = Boolean(this.state.goalId);
    this.emit({
      token: clean,
      hasSessionToken: true,
      authError: null,
      goalError: null,
      networkDown: false,
      busy: {},
      identityBlocked: hasGoal,
      unconfirmed: [],
      unconfirmedCreate: tokenChanged ? null : this.state.unconfirmedCreate,
      conflict: null,
      attemptFeedbackById: tokenChanged ? {} : this.state.attemptFeedbackById,
      statusNote: null,
      askDraft: tokenChanged ? '' : this.state.askDraft,
      identityGeneration: tokenChanged
        ? this.state.identityGeneration + 1
        : this.state.identityGeneration,
    });
    if (this.state.goalId) {
      void this.refreshSnapshot({ initial: true });
    }
  }

  clearToken(): void {
    this.beginEpoch();
    clearAppSessionStorage();
    clearSessionToken();
    clearUnconfirmedCreate();
    clearNewGoalText();
    this.activeRunIdsSet = new Set();
    this.lastAppliedSnapshotSeq = 0;
    this.updateUrl(null);
    this.emit({
      token: '',
      hasSessionToken: false,
      authError: null,
      goalId: null,
      snapshot: null,
      loadingGoal: false,
      goalError: null,
      unconfirmed: [],
      unconfirmedCreate: null,
      conflict: null,
      conflictRefreshing: false,
      drafts: {},
      attemptFeedbackById: {},
      directionByTask: {},
      declaredHelpByTask: {},
      askDraft: '',
      runStatuses: {},
      activeRunIds: [],
      statusNote: null,
      showGoalSwitcher: false,
      identityBlocked: false,
      identityGeneration: this.state.identityGeneration + 1,
      busy: {},
      networkDown: false,
    });
  }

  setShowGoalSwitcher(open: boolean): void {
    this.emit({ showGoalSwitcher: open });
  }

  toggleMapMobile(): void {
    this.emit({ mapOpenMobile: !this.state.mapOpenMobile });
  }

  toggleTutorMobile(): void {
    this.emit({ tutorOpenMobile: !this.state.tutorOpenMobile });
  }

  expandTutorMobile(): void {
    this.emit({ tutorOpenMobile: true });
  }

  toggleDraftAutosave(enabled: boolean): void {
    this.emit({ draftAutosave: enabled });
    if (enabled) {
      const task = this.state.snapshot?.current_task;
      const slot = task ? this.state.drafts[task.id] : null;
      if (task && slot && slot.dirty && !slot.conflict) this.scheduleDraftAutosave(task.id);
    }
  }

  private acquireBusy(key: string): number | null {
    if (this.busyTokens.has(key)) return null;
    const token = ++this.busyCounter;
    this.busyTokens.set(key, token);
    this.emit({ busy: { ...this.state.busy, [key]: true } });
    return token;
  }

  private releaseBusy(key: string, token: number): void {
    if (this.busyTokens.get(key) !== token) return;
    this.busyTokens.delete(key);
    const busy = { ...this.state.busy };
    delete busy[key];
    this.emit({ busy });
  }

  private toUnconfirmedItem(op: StoredUnconfirmedOp, snap: GoalSnapshot | null): UnconfirmedItem {
    return {
      event_id: op.event_id,
      scope: op.scope,
      label: op.label,
      taskId: op.taskId,
      startedAt: op.startedAt,
      body: op.body,
      likelyRecorded: snap ? this.isLikelyRecorded(snap, op.body) : false,
    };
  }

  private isLikelyRecorded(snap: GoalSnapshot, body: GoalCreateBody | EventEnvelope): boolean {
    if ('type' in body) {
      if (body.type === 'submit' && snap.latest_attempt) {
        const text = typeof body.payload.text === 'string' ? body.payload.text : null;
        if (
          snap.latest_attempt.task_id === body.task_id &&
          text !== null &&
          snap.latest_attempt.text === text
        ) {
          return true;
        }
      }
      if (snap.pending_runs.some((r) => r.kind === body.type)) return true;
    }
    return false;
  }

  private loadUnconfirmedForGoal(goalId: string, snap: GoalSnapshot | null): void {
    const stored = Object.values(loadUnconfirmedOps(goalId)).map((op) =>
      this.toUnconfirmedItem(op, snap),
    );
    this.emit({ unconfirmed: stored });
  }

  async openGoal(rawGoalId: string): Promise<void> {
    const goalId = rawGoalId.trim();
    if (!goalId) {
      this.emit({
        goalError: { status: 0, code: 'empty_goal_id', message: '请填写要打开的目标编号（goal_id）。' },
      });
      return;
    }
    this.beginEpoch();
    this.updateUrl(goalId);
    this.activeRunIdsSet = new Set(loadActiveRunIds(goalId));
    this.lastAppliedSnapshotSeq = 0;
    this.emit({
      goalId,
      snapshot: null,
      goalError: null,
      conflict: null,
      loadingGoal: Boolean(this.state.token),
      drafts: {},
      attemptFeedbackById: {},
      directionByTask: {},
      declaredHelpByTask: {},
      askDraft: '',
      runStatuses: {},
      activeRunIds: Array.from(this.activeRunIdsSet),
      showGoalSwitcher: true,
      unconfirmed: [],
      busy: {},
      identityBlocked: true,
    });
    if (!this.state.token) {
      this.emit({ identityBlocked: false });
      this.emit({ loadingGoal: false });
      return;
    }
    await this.refreshSnapshot({ initial: true });
  }

  leaveGoal(): void {
    this.beginEpoch();
    this.updateUrl(null);
    this.activeRunIdsSet = new Set();
    this.emit({
      goalId: null,
      snapshot: null,
      goalError: null,
      conflict: null,
      loadingGoal: false,
      drafts: {},
      attemptFeedbackById: {},
      directionByTask: {},
      declaredHelpByTask: {},
      askDraft: '',
      runStatuses: {},
      activeRunIds: [],
      unconfirmed: [],
      showGoalSwitcher: false,
      busy: {},
      identityBlocked: false,
    });
  }

  async refreshSnapshot(opts: { initial?: boolean; manual?: boolean } = {}): Promise<GoalSnapshot | null> {
    const { token, goalId } = this.state;
    if (!token || !goalId) return null;
    const epoch = this.epoch;
    const seq = ++this.snapshotSeq;
    this.emit({ loadingGoal: true });
    try {
      const snap = await this.api.getSnapshot(goalId, token, this.epochAbort.signal);
      if (!this.isCurrent(epoch, goalId)) return null;
      if (seq <= this.lastAppliedSnapshotSeq || snap.goal_id !== goalId) return this.state.snapshot;
      const currentRev = this.state.snapshot?.revision ?? 0;
      if (snap.revision < currentRev) {
        this.emit({ loadingGoal: false });
        return this.state.snapshot;
      }
      const hadSnapshot = this.state.snapshot !== null;
      this.lastAppliedSnapshotSeq = seq;
      this.applySnapshot(snap);
      if (!hadSnapshot && this.state.showGoalSwitcher) {
        this.emit({ showGoalSwitcher: false });
      }
      this.emit({
        loadingGoal: false,
        goalError: null,
        networkDown: false,
        authError: null,
        identityBlocked: false,
        ...(!hadSnapshot ? { askDraft: loadAskDraft(goalId) } : {}),
      });
      this.loadUnconfirmedForGoal(goalId, snap);
      this.mergePendingRuns(snap);
      this.ensurePolling();
      if (opts.manual) {
        this.emit({ statusNote: `快照已刷新（版本 ${snap.revision}，只读操作）` });
      }
      return snap;
    } catch (err) {
      if (!this.isCurrent(epoch, goalId)) return null;
      if (err instanceof ApiError && err.kind === 'aborted') return null;
      this.emit({ loadingGoal: false });
      if (err instanceof ApiError) {
        this.handleCommonApiError(err, { isSnapshotRead: true });
      }
      return null;
    }
  }

  private applySnapshot(snap: GoalSnapshot): void {
    const nextDrafts: Record<string, DraftSlot> = { ...this.state.drafts };
    const task = snap.current_task;
    if (task) {
      const existing = nextDrafts[task.id];
      const confirmedAttempt = confirmedAttemptForTask(snap, task);
      const baselineText = draftBaselineText(task, confirmedAttempt);
      const slot = existing ?? this.createSlotFromServer(snap.goal_id, task, confirmedAttempt);
      if (
        confirmedAttempt &&
        slot.text === confirmedAttempt.text &&
        task.draft_revision === slot.baseDraftRevision &&
        !slot.saving &&
        !slot.conflict
      ) {
        nextDrafts[task.id] = { ...slot, dirty: false };
        clearUnsavedDraft(snap.goal_id, task.id);
      } else if (!existing) {
        nextDrafts[task.id] = slot;
      } else if (!existing.dirty && !existing.saving && !existing.conflict) {
        if (task.draft_revision >= existing.baseDraftRevision) {
          nextDrafts[task.id] = {
            ...existing,
            text: baselineText,
            serverDraftText: baselineText,
            baseDraftRevision: task.draft_revision,
            dirty: false,
            networkError: false,
          };
          clearUnsavedDraft(snap.goal_id, task.id);
        }
      } else if (task.draft_revision > existing.baseDraftRevision && !existing.conflict && !existing.saving) {
        if (task.draft !== existing.text) {
          nextDrafts[task.id] = {
            ...existing,
            conflict: {
              serverText: task.draft,
              serverDraftRevision: task.draft_revision,
              serverTaskVersion: task.version,
            },
          };
          saveUnsavedDraft(snap.goal_id, task.id, {
            text: existing.text,
            baseDraftRevision: existing.baseDraftRevision,
            taskVersion: task.version,
            savedAt: Date.now(),
          });
        }
      }
    }

    const nextDirections = { ...this.state.directionByTask };
    const nextDeclared = { ...this.state.declaredHelpByTask };
    if (task) {
      const prefs = loadAnswerPrefs(snap.goal_id, task.id);
      if (nextDirections[task.id] === undefined && prefs.direction) {
        nextDirections[task.id] = prefs.direction;
      }
      if (nextDeclared[task.id] === undefined && prefs.declaredHelp) {
        nextDeclared[task.id] = prefs.declaredHelp;
      }
    }

    const attemptFeedbackById = { ...this.state.attemptFeedbackById };
    const latestAttempt = snap.latest_attempt;
    const prevTask = this.previousTaskForFeedback;
    if (
      task &&
      latestAttempt &&
      !latestAttempt.corrected &&
      snap.progress.some((p) => p.basis.includes(latestAttempt.attempt_id)) &&
      !snap.retryable_run
    ) {
      const belongsToCurrentTask =
        latestAttempt.task_id === task.id && latestAttempt.task_version === task.version;
      if (belongsToCurrentTask) {
        if (
          !snap.pending_runs.some((r) => ACTIVE_RUN_STATUSES.has(r.status)) &&
          !isTransientStatusMessage(snap.message)
        ) {
          attemptFeedbackById[latestAttempt.attempt_id] = snap.message;
        }
      } else if (
        prevTask &&
        prevTask.goalId === snap.goal_id &&
        prevTask.id === latestAttempt.task_id &&
        prevTask.version === latestAttempt.task_version &&
        !(latestAttempt.attempt_id in attemptFeedbackById) &&
        isAutoSwitchFeedbackMessage(snap.message)
      ) {
        attemptFeedbackById[latestAttempt.attempt_id] = snap.message;
      }
    }
    this.previousTaskForFeedback = task
      ? { goalId: snap.goal_id, id: task.id, version: task.version }
      : null;

    this.emit({
      snapshot: snap,
      drafts: nextDrafts,
      attemptFeedbackById,
      directionByTask: nextDirections,
      declaredHelpByTask: nextDeclared,
    });
  }

  private createSlotFromServer(
    goalId: string,
    task: CurrentTask,
    confirmedAttempt: LatestAttempt | null,
  ): DraftSlot {
    const unsaved = loadUnsavedDraft(goalId, task.id);
    const baselineText = draftBaselineText(task, confirmedAttempt);
    if (unsaved && unsaved.text !== baselineText) {
      const diverged = unsaved.baseDraftRevision !== task.draft_revision;
      if (diverged) {
        return {
          taskId: task.id,
          text: unsaved.text,
          baseDraftRevision: unsaved.baseDraftRevision,
          serverDraftText: task.draft,
          dirty: true,
          saving: false,
          queuedSave: false,
          conflict: {
            serverText: task.draft,
            serverDraftRevision: task.draft_revision,
            serverTaskVersion: task.version,
          },
          networkError: false,
          lastRequest: null,
        };
      }
      return {
        taskId: task.id,
        text: unsaved.text,
        baseDraftRevision: task.draft_revision,
        serverDraftText: baselineText,
        dirty: true,
        saving: false,
        queuedSave: false,
        conflict: null,
        networkError: false,
        lastRequest: null,
      };
    }
    if (unsaved && unsaved.text === baselineText) clearUnsavedDraft(goalId, task.id);
    return {
      taskId: task.id,
      text: baselineText,
      baseDraftRevision: task.draft_revision,
      serverDraftText: baselineText,
      dirty: false,
      saving: false,
      queuedSave: false,
      conflict: null,
      networkError: false,
      lastRequest: null,
    };
  }

  private setActiveRuns(ids: Iterable<string>): void {
    this.activeRunIdsSet = new Set(Array.from(ids).filter((id) => typeof id === 'string' && id));
    const list = Array.from(this.activeRunIdsSet);
    if (this.state.goalId) saveActiveRunIds(this.state.goalId, list);
    this.emit({ activeRunIds: list });
  }

  private mergePendingRuns(snap: GoalSnapshot): void {
    let changed = false;
    for (const pr of snap.pending_runs) {
      if (ACTIVE_RUN_STATUSES.has(pr.status) && !this.activeRunIdsSet.has(pr.run_id)) {
        this.activeRunIdsSet.add(pr.run_id);
        changed = true;
      }
    }
    if (changed) {
      const list = Array.from(this.activeRunIdsSet);
      saveActiveRunIds(snap.goal_id, list);
      this.emit({ activeRunIds: list });
    }
  }

  async createGoal(rawText: string): Promise<void> {
    const text = rawText.trim();
    if (!text) {
      this.emit({ statusNote: '请先输入你的学习目标。' });
      return;
    }
    if (text.length > 4000) {
      this.emit({ statusNote: '目标描述不能超过 4000 个字符。' });
      return;
    }
    if (this.state.busy['createGoal']) return;
    if (!this.state.token) {
      this.emit({ authError: '请先输入本机身份 token，再建立目标。' });
      return;
    }
    const body: GoalCreateBody = {
      event_id: defaultEventId('goal'),
      text,
      locale: 'zh-CN',
    };
    await this.executeCreateGoal(body, {
      event_id: body.event_id,
      scope: 'goal.create',
      label: '建立目标',
      taskId: null,
      startedAt: Date.now(),
      state: 'sending',
      body,
    });
  }

  async confirmUnconfirmedCreate(): Promise<void> {
    const current = loadUnconfirmedCreate();
    if (!current || this.state.busy['createGoal'] || this.state.identityBlocked) return;
    if (!this.state.token) {
      this.emit({ authError: '请先输入身份 token，再用原幂等键确认创建。' });
      return;
    }
    await this.executeCreateGoal(current.body as GoalCreateBody, { ...current, state: 'sending' });
  }

  dismissUnconfirmedCreate(): void {
    clearUnconfirmedCreate();
    this.emit({ unconfirmedCreate: null, statusNote: '已关闭未确认提示（未重发创建请求）。' });
  }

  private async executeCreateGoal(body: GoalCreateBody, op: StoredUnconfirmedOp): Promise<void> {
    if (this.state.busy['createGoal']) return;
    const epoch = this.beginEpoch();
    const busyToken = this.acquireBusy('createGoal');
    if (busyToken === null) return;
    this.emit({ goalError: null, statusNote: null });
    saveUnconfirmedCreate(op);
    this.emit({ unconfirmedCreate: this.toUnconfirmedItem(op, null) });
    try {
      const accepted = await this.api.createGoal(body, this.state.token, this.epochAbort.signal);
      if (epoch !== this.epoch || this.disposed) return;
      clearUnconfirmedCreate();
      const goalId = accepted.goal_id;
      this.updateUrl(goalId);
      this.activeRunIdsSet = new Set([accepted.run_id]);
      saveActiveRunIds(goalId, [accepted.run_id]);
      this.lastAppliedSnapshotSeq = 0;
      this.emit({
        goalId,
        snapshot: null,
        unconfirmedCreate: null,
        drafts: {},
        attemptFeedbackById: {},
        directionByTask: {},
        declaredHelpByTask: {},
        askDraft: '',
        runStatuses: {},
        activeRunIds: [accepted.run_id],
        conflict: null,
        unconfirmed: [],
        showGoalSwitcher: false,
      });
      await this.refreshSnapshot();
      if (this.isCurrent(epoch, goalId)) this.ensurePolling();
    } catch (err) {
      if (epoch !== this.epoch || this.disposed) return;
      if (err instanceof ApiError && err.kind === 'aborted') return;
      if (err instanceof ApiError && err.kind === 'network') {
        saveUnconfirmedCreate({ ...op, body, state: 'unknown' });
        this.emit({
          networkDown: true,
          unconfirmedCreate: this.toUnconfirmedItem({ ...op, body, state: 'unknown' }, null),
          statusNote: errorMessage(err.code, 0),
        });
        return;
      }
      clearUnconfirmedCreate();
      this.emit({ unconfirmedCreate: null });
      if (err instanceof ApiError && err.kind === 'http') {
        if (err.status === 401) {
          this.handleCommonApiError(err);
        } else if (err.status === 409) {
          this.emit({ statusNote: errorMessage(err.code, err.status) });
        } else {
          this.handleCommonApiError(err);
        }
      } else {
        this.emit({ statusNote: '建立目标失败，原文字已保留。' });
      }
    } finally {
      this.releaseBusy('createGoal', busyToken);
    }
  }

  editAskDraft(text: string): void {
    const goalId = this.state.goalId;
    if (goalId) saveAskDraft(goalId, text);
    this.emit({ askDraft: text });
  }

  editAnswerText(text: string): void {
    const snap = this.state.snapshot;
    const goalId = this.state.goalId;
    const task = snap?.current_task;
    if (!snap || !goalId || !task) return;
    const slot = this.state.drafts[task.id];
    const baseDraftRevision = slot ? slot.baseDraftRevision : task.draft_revision;
    const confirmedAttempt = confirmedAttemptForTask(snap, task);
    const baselineText = draftBaselineText(task, confirmedAttempt);
    const matchesConfirmedAttempt = confirmedAttempt?.text === text;
    const nextSlot: DraftSlot = slot
      ? {
          ...slot,
          text,
          dirty: (text !== slot.serverDraftText && !matchesConfirmedAttempt) || slot.conflict !== null,
          networkError: false,
        }
      : {
          taskId: task.id,
          text,
          baseDraftRevision,
          serverDraftText: baselineText,
          dirty: text !== baselineText && !matchesConfirmedAttempt,
          saving: false,
          queuedSave: false,
          conflict: null,
          networkError: false,
          lastRequest: null,
        };
    this.emit({ drafts: { ...this.state.drafts, [task.id]: nextSlot } });
    if (nextSlot.dirty || (text !== baselineText && !matchesConfirmedAttempt)) {
      saveUnsavedDraft(goalId, task.id, {
        text,
        baseDraftRevision,
        taskVersion: task.version,
        savedAt: Date.now(),
      });
      if (this.state.draftAutosave && !nextSlot.conflict) this.scheduleDraftAutosave(task.id);
    } else {
      clearUnsavedDraft(goalId, task.id);
    }
  }

  private scheduleDraftAutosave(taskId: string): void {
    const existing = this.draftTimers.get(taskId);
    if (existing) clearTimeout(existing);
    this.draftTimers.set(
      taskId,
      setTimeout(() => {
        this.draftTimers.delete(taskId);
        if (!this.state.draftAutosave) return;
        const slot = this.state.drafts[taskId];
        if (slot && slot.dirty && !slot.conflict && !slot.networkError) {
          void this.saveDraftNow(taskId);
        }
      }, this.draftDebounceMs),
    );
  }

  setDirection(direction: Direction): void {
    const snap = this.state.snapshot;
    if (!snap?.current_task || !this.state.goalId) return;
    const taskId = snap.current_task.id;
    const prefs = loadAnswerPrefs(this.state.goalId, taskId);
    saveAnswerPrefs(this.state.goalId, taskId, { ...prefs, direction });
    this.emit({ directionByTask: { ...this.state.directionByTask, [taskId]: direction } });
  }

  setDeclaredHelp(declaredHelp: 'none' | 'guessed' | 'external_help'): void {
    const snap = this.state.snapshot;
    if (!snap?.current_task || !this.state.goalId) return;
    const taskId = snap.current_task.id;
    const prefs = loadAnswerPrefs(this.state.goalId, taskId);
    saveAnswerPrefs(this.state.goalId, taskId, { ...prefs, declaredHelp });
    this.emit({
      declaredHelpByTask: { ...this.state.declaredHelpByTask, [taskId]: declaredHelp },
    });
  }

  async saveDraftNow(taskId?: string): Promise<void> {
    const snap = this.state.snapshot;
    const goalId = this.state.goalId;
    if (!snap || !goalId || !this.state.token || this.state.identityBlocked) return;
    const id = taskId ?? snap.current_task?.id;
    if (!id) return;
    const timer = this.draftTimers.get(id);
    if (timer) {
      clearTimeout(timer);
      this.draftTimers.delete(id);
    }
    const slot = this.state.drafts[id];
    if (!slot) return;
    if (slot.conflict) {
      this.emit({ statusNote: '草稿存在版本冲突，请先在下方对照区选择保留哪份文本。' });
      return;
    }
    if (slot.saving) {
      this.updateDraftSlot(id, (s) => ({ ...s, queuedSave: true }));
      return;
    }
    if (!this.state.browserOnline) {
      this.updateDraftSlot(id, (s) => ({ ...s, networkError: true }));
      this.emit({ statusNote: '当前网络不可用，草稿未发出，文本已保留在本机。' });
      return;
    }
    if (!slot.dirty && slot.text === slot.serverDraftText) {
      this.emit({ statusNote: '当前文本与服务端已保存草稿一致。' });
      return;
    }
    const useSameRequest =
      slot.networkError &&
      slot.lastRequest !== null &&
      slot.lastRequest.text === slot.text &&
      slot.baseDraftRevision === slot.lastRequest.draft_revision;
    const taskVersion =
      snap.current_task && snap.current_task.id === id
        ? snap.current_task.version
        : (slot.lastRequest?.task_version ?? 1);
    const body: DraftPutBody = useSameRequest
      ? slot.lastRequest!
      : {
          event_id: defaultEventId('draft'),
          task_version: taskVersion,
          draft_revision: slot.baseDraftRevision,
          text: slot.text,
        };
    await this.executeDraftPut(goalId, id, body);
  }

  private async executeDraftPut(goalId: string, taskId: string, body: DraftPutBody): Promise<void> {
    if (this.state.identityBlocked) return;
    const epoch = this.epoch;
    this.updateDraftSlot(taskId, (s) => ({
      ...s,
      saving: true,
      queuedSave: false,
      networkError: false,
      conflict: null,
    }));
    try {
      const res = await this.api.putDraft(goalId, taskId, body, this.state.token, this.epochAbort.signal);
      if (!this.isCurrent(epoch, goalId)) return;
      const latest = this.state.drafts[taskId];
      if (!latest) return;
      const matchesSent = latest.text === body.text;
      this.updateDraftSlot(taskId, (s) => ({
        ...s,
        saving: false,
        queuedSave: false,
        baseDraftRevision: res.draft_revision,
        serverDraftText: body.text,
        dirty: !matchesSent,
        networkError: false,
        lastRequest: null,
      }));
      if (matchesSent) {
        clearUnsavedDraft(goalId, taskId);
        this.emit({ statusNote: `草稿已保存（草稿版本 ${res.draft_revision}）。` });
      } else {
        saveUnsavedDraft(goalId, taskId, {
          text: this.state.drafts[taskId]?.text ?? body.text,
          baseDraftRevision: res.draft_revision,
          taskVersion: res.task_version,
          savedAt: Date.now(),
        });
      }
      const after = this.state.drafts[taskId];
      if (after && after.dirty && !after.conflict && this.state.draftAutosave) {
        void this.saveDraftNow(taskId);
      }
    } catch (err) {
      if (!this.isCurrent(epoch, goalId)) return;
      if (err instanceof ApiError && err.kind === 'aborted') return;
      if (err instanceof ApiError && err.kind === 'network') {
        this.updateDraftSlot(taskId, (s) => ({
          ...s,
          saving: false,
          queuedSave: false,
          networkError: true,
          lastRequest: body,
        }));
        this.emit({ networkDown: true, statusNote: '草稿保存遇到网络异常，未确认服务端结果，文本已保留。' });
        return;
      }
      this.updateDraftSlot(taskId, (s) => ({ ...s, saving: false, queuedSave: false }));
      if (err instanceof ApiError && err.status === 409) {
        await this.handleDraftConflict(err, goalId, taskId, body, epoch);
        return;
      }
      if (err instanceof ApiError) {
        this.handleCommonApiError(err);
      }
    }
  }

  private async handleDraftConflict(
    err: ApiError,
    goalId: string,
    taskId: string,
    body: DraftPutBody,
    epoch: number,
  ): Promise<void> {
    if (err.code === 'draft_revision_conflict') {
      const serverDraftRevisionRaw =
        err.extras.current_draft_revision ?? err.extras.draft_revision ?? body.draft_revision;
      const serverDraftRevision =
        typeof serverDraftRevisionRaw === 'number' && Number.isFinite(serverDraftRevisionRaw)
          ? serverDraftRevisionRaw
          : body.draft_revision;
      const serverText =
        typeof err.extras.current_text === 'string'
          ? err.extras.current_text
          : typeof err.extras.text === 'string'
            ? err.extras.text
            : '';
      const serverTaskVersionRaw = err.extras.task_version ?? body.task_version;
      const serverTaskVersion =
        typeof serverTaskVersionRaw === 'number' ? serverTaskVersionRaw : body.task_version;
      this.updateDraftSlot(taskId, (s) => ({
        ...s,
        conflict: {
          serverText,
          serverDraftRevision,
          serverTaskVersion,
        },
        dirty: true,
        networkError: false,
      }));
      saveUnsavedDraft(goalId, taskId, {
        text: this.state.drafts[taskId]?.text ?? body.text,
        baseDraftRevision: body.draft_revision,
        taskVersion: body.task_version,
        savedAt: Date.now(),
      });
      await this.refreshSnapshot();
      this.emit({ statusNote: errorMessage('draft_revision_conflict', 409) });
      return;
    }

    await this.refreshSnapshot();
    if (!this.isCurrent(epoch, goalId)) return;
    const snap = this.state.snapshot;
    const refreshedTask = snap?.current_task;
    if (refreshedTask && refreshedTask.id === taskId) {
      const slot = this.state.drafts[taskId];
      if (slot && refreshedTask.draft === slot.serverDraftText) {
        this.updateDraftSlot(taskId, (s) => ({
          ...s,
          baseDraftRevision: refreshedTask.draft_revision,
        }));
      }
    }
    this.emit({
      statusNote: errorMessage(err.code, 409),
      conflict: {
        code: err.code,
        message: `${errorMessage(err.code, 409)} 草稿文本未改动，可在确认题面后手动重试保存。`,
        taskId,
        preservedText: this.state.drafts[taskId]?.text ?? body.text,
        retry:
          refreshedTask && refreshedTask.id === taskId
            ? { kind: 'draft', label: '按最新任务与草稿版本重试保存当前草稿' }
            : null,
      },
    });
  }

  async resolveDraftConflict(choice: 'use-server' | 'keep-mine', taskId?: string): Promise<void> {
    const id = taskId ?? this.state.snapshot?.current_task?.id;
    const goalId = this.state.goalId;
    if (!id || !goalId) return;
    const slot = this.state.drafts[id];
    if (!slot || !slot.conflict) return;
    if (choice === 'use-server') {
      const timer = this.draftTimers.get(id);
      if (timer) clearTimeout(timer);
      this.draftTimers.delete(id);
      this.updateDraftSlot(id, (s) => ({
        ...s,
        text: s.conflict ? s.conflict.serverText : s.text,
        serverDraftText: s.conflict ? s.conflict.serverText : s.serverDraftText,
        baseDraftRevision: s.conflict ? s.conflict.serverDraftRevision : s.baseDraftRevision,
        dirty: false,
        conflict: null,
        networkError: false,
        queuedSave: false,
      }));
      clearUnsavedDraft(goalId, id);
      this.emit({ statusNote: '已采用服务端最新草稿。' });
      return;
    }
    const conflict = slot.conflict;
    this.updateDraftSlot(id, (s) => ({
      ...s,
      conflict: null,
      baseDraftRevision: conflict.serverDraftRevision,
      dirty: true,
    }));
    const refreshedSlot = this.state.drafts[id];
    if (refreshedSlot) {
      const snapTask = this.state.snapshot?.current_task;
      const body: DraftPutBody = {
        event_id: defaultEventId('draft'),
        task_version:
          snapTask && snapTask.id === id ? snapTask.version : conflict.serverTaskVersion,
        draft_revision: conflict.serverDraftRevision,
        text: refreshedSlot.text,
      };
      await this.executeDraftPut(goalId, id, body);
    }
  }

  async submitCurrentAnswer(): Promise<void> {
    const snap = this.state.snapshot;
    if (!snap || !snap.current_task) return;
    const task = snap.current_task;
    const slot = this.state.drafts[task.id];
    const text = slot ? slot.text : task.draft;
    const direction = this.state.directionByTask[task.id];
    const declaredHelp = this.state.declaredHelpByTask[task.id] ?? 'none';
    if (!text || !text.trim()) {
      this.emit({ statusNote: '请先写下理由，再提交作答。' });
      return;
    }
    if (text.length > 4000) {
      this.emit({ statusNote: '作答理由不能超过 4000 个字符，草稿可继续保留。' });
      return;
    }
    if (task.controls.includes('direction') && direction !== 'up' && direction !== 'down') {
      this.emit({ statusNote: '请先选择损失方向（增大或减小），再提交作答。' });
      return;
    }
    const finalDirection: Direction = direction === 'up' || direction === 'down' ? direction : 'up';
    await this.sendEventInternal({
      type: 'submit',
      payload: { direction: finalDirection, text, declared_help: declaredHelp },
      taskId: task.id,
      taskVersion: task.version,
      label: '提交答案',
      actionKey: 'event:submit',
      taskScoped: true,
      retryDescriptor: { kind: 'submit', label: '按最新版本重试提交本题', direction: finalDirection },
    });
  }

  async requestHelp(kind: HelpKind): Promise<void> {
    const snap = this.state.snapshot;
    const task = snap?.current_task;
    if (!task) {
      this.emit({ statusNote: '当前还没有可关联的活动题面，暂时无法请求本题帮助。' });
      return;
    }
    await this.sendEventInternal({
      type: 'help',
      payload: { kind },
      taskId: task.id,
      taskVersion: task.version,
      label: `请求${helpKindLabel(kind)}`,
      actionKey: `event:help:${kind}`,
      taskScoped: true,
      retryDescriptor: { kind: 'help', label: `重新请求${helpKindLabel(kind)}`, helpKind: kind },
    });
  }

  async askTutor(textOverride?: string, intent?: 'advance' | 'recheck'): Promise<void> {
    const snap = this.state.snapshot;
    const text = (textOverride ?? this.state.askDraft).trim();
    if (!text) {
      this.emit({ statusNote: '请先输入想向导师请教的问题。' });
      return;
    }
    if (text.length > 4000) {
      this.emit({ statusNote: '提问不能超过 4000 个字符。' });
      return;
    }
    const task = snap?.current_task ?? null;
    const label =
      intent === 'recheck' ? '请求复核新题' : intent === 'advance' ? '请求下一道新题' : '向导师提问';
    await this.sendEventInternal({
      type: 'ask',
      payload: intent ? { text, intent } : { text },
      taskId: task ? task.id : null,
      taskVersion: task ? task.version : null,
      label,
      actionKey: 'event:ask',
      taskScoped: Boolean(task),
      retryDescriptor: {
        kind: 'ask',
        label:
          intent === 'recheck'
            ? '重新请求这道复核题'
            : intent === 'advance'
              ? '重新请求下一道新题'
              : '按最新版本重新发送这条提问',
        text,
        ...(intent ? { intent } : {}),
      },
    });
  }

  async correctLatestAttempt(reason: string, attemptIdOverride?: string): Promise<void> {
    const snap = this.state.snapshot;
    const attempt = snap?.latest_attempt;
    const attemptId = attemptIdOverride ?? attempt?.attempt_id;
    if (!attemptId) {
      this.emit({ statusNote: '还没有可更正的原答记录。' });
      return;
    }
    const cleanReason = reason.trim() || 'guessed';
    await this.sendEventInternal({
      type: 'correct',
      payload: { attempt_id: attemptId, reason: cleanReason.slice(0, 200) },
      taskId: null,
      taskVersion: null,
      label: '更正原答判断',
      actionKey: 'event:correct',
      taskScoped: false,
      retryDescriptor: {
        kind: 'correct',
        label: '按最新版本重试更正这份原答',
        attemptId,
        reason: cleanReason.slice(0, 200),
      },
    });
  }

  async pauseGoal(): Promise<void> {
    await this.sendEventInternal({
      type: 'pause',
      payload: {},
      taskId: null,
      taskVersion: null,
      label: '暂停学习',
      actionKey: 'event:pause',
      taskScoped: false,
      retryDescriptor: { kind: 'pause', label: '重试暂停学习' },
    });
  }

  async resumeGoal(): Promise<void> {
    await this.sendEventInternal({
      type: 'resume',
      payload: {},
      taskId: null,
      taskVersion: null,
      label: '继续学习',
      actionKey: 'event:resume',
      taskScoped: false,
      retryDescriptor: { kind: 'resume', label: '重试继续学习' },
    });
  }

  async retryFailedRun(failedRunId?: string): Promise<void> {
    const runId = failedRunId ?? this.state.snapshot?.retryable_run?.run_id;
    if (!runId) {
      this.emit({ statusNote: '当前快照没有可重试的失败运行。' });
      return;
    }
    await this.sendEventInternal({
      type: 'retry',
      payload: { failed_run_id: runId },
      taskId: null,
      taskVersion: null,
      label: '重试失败运行',
      actionKey: 'event:retry',
      taskScoped: false,
      retryDescriptor: {
        kind: 'retry',
        label: '重试恢复该失败步骤',
        failedRunId: runId,
      },
    });
  }

  async changeGoalText(text: string): Promise<void> {
    const clean = text.trim();
    if (!clean) {
      this.emit({ statusNote: '请填写新的目标描述。' });
      return;
    }
    const trimmed = clean.slice(0, 4000);
    await this.sendEventInternal({
      type: 'change_goal',
      payload: { text: trimmed },
      taskId: null,
      taskVersion: null,
      label: '调整目标描述',
      actionKey: 'event:change_goal',
      taskScoped: false,
      retryDescriptor: {
        kind: 'change_goal',
        label: '按最新版本重试更新目标',
        text: trimmed,
      },
    });
  }

  private async sendEventInternal(opts: {
    type: EventType;
    payload: Record<string, unknown>;
    taskId: string | null;
    taskVersion: number | null;
    label: string;
    actionKey: string;
    taskScoped: boolean;
    retryDescriptor: RetryDescriptor;
  }): Promise<void> {
    const snap = this.state.snapshot;
    const goalId = this.state.goalId;
    if (this.state.busy[opts.actionKey] || this.state.identityBlocked) return;
    if (!this.state.browserOnline) {
      this.emit({ statusNote: `当前无网络连接，「${opts.label}」未发出；你的输入已保留在本机。` });
      return;
    }
    if (!goalId || !this.state.token) {
      this.emit({ authError: this.state.token ? null : '请先输入本机身份 token。' });
      return;
    }
    if (!snap) {
      this.emit({ statusNote: '快照尚未加载完成，请先等待快照或手动刷新。' });
      return;
    }
    if (opts.type === 'ask' && this.hasActiveAsk()) {
      this.emit({ statusNote: '提问或换题请求已受理，正在处理；当前运行完成后可继续。' });
      return;
    }

    const body: EventEnvelope = {
      event_id: defaultEventId('ev'),
      type: opts.type,
      expected_learning_revision: snap.revision,
      ...(opts.taskScoped && opts.taskId
        ? { task_id: opts.taskId, task_version: opts.taskVersion ?? undefined }
        : {}),
      payload: opts.payload,
    };

    await this.performPostEvent(goalId, body, {
      label: opts.label,
      actionKey: opts.actionKey,
      taskScoped: opts.taskScoped,
      retryDescriptor: opts.retryDescriptor,
      clearAskOnSuccess: opts.type === 'ask',
    });
  }

  private async performPostEvent(
    goalId: string,
    body: EventEnvelope,
    meta: {
      label: string;
      actionKey: string;
      taskScoped: boolean;
      retryDescriptor: RetryDescriptor;
      clearAskOnSuccess: boolean;
    },
  ): Promise<void> {
    const epoch = this.epoch;
    const busyToken = this.acquireBusy(meta.actionKey);
    if (busyToken === null) return;
    this.emit({ statusNote: null });
    const op: StoredUnconfirmedOp = {
      event_id: body.event_id,
      scope: 'goal.event',
      label: meta.label,
      taskId: body.task_id ?? null,
      startedAt: Date.now(),
      state: 'sending',
      body,
    };
    putUnconfirmedOp(goalId, op);
    this.upsertUnconfirmedInState(this.toUnconfirmedItem(op, this.state.snapshot));

    try {
      const accepted = await this.api.postEvent(goalId, body, this.state.token, this.epochAbort.signal);
      if (!this.isCurrent(epoch, goalId)) return;
      removeUnconfirmedOp(goalId, body.event_id);
      this.removeUnconfirmedFromState(body.event_id);
      const acceptedKind = body.type === 'retry' ? this.state.snapshot?.retryable_run?.kind : body.type;
      if (acceptedKind === 'ask') {
        const acceptedRun: RunStatus = {
          run_id: accepted.run_id,
          goal_id: goalId,
          kind: 'ask',
          status: 'received',
          retryable: false,
          committed_revision: null,
          committed_version: null,
          mode: this.state.snapshot?.mode ?? 'replay',
        };
        this.emit({ runStatuses: { ...this.state.runStatuses, [accepted.run_id]: acceptedRun } });
      }
      this.setActiveRuns([accepted.run_id]);
      this.pollFailureCount = 0;
      if (meta.clearAskOnSuccess) {
        saveAskDraft(goalId, '');
        this.emit({ askDraft: '' });
      }
      this.emit({
        networkDown: false,
        conflict: null,
        statusNote: `${meta.label}已受理（运行 ${accepted.run_id.slice(0, 12)}…，版本 ${accepted.revision}）。`,
      });
      await this.refreshSnapshot();
      if (this.isCurrent(epoch, goalId)) this.ensurePolling();
    } catch (err) {
      if (!this.isCurrent(epoch, goalId)) return;
      if (err instanceof ApiError && err.kind === 'aborted') {
        removeUnconfirmedOp(goalId, body.event_id);
        this.removeUnconfirmedFromState(body.event_id);
        return;
      }
      if (err instanceof ApiError && err.kind === 'network') {
        putUnconfirmedOp(goalId, { ...op, state: 'unknown' });
        this.upsertUnconfirmedInState(
          this.toUnconfirmedItem({ ...op, state: 'unknown' }, this.state.snapshot),
        );
        this.emit({
          networkDown: true,
          statusNote: `${meta.label}遇到网络异常，是否已被服务端接收未确认。不会自动重发，可核对快照或用原幂等键确认。`,
        });
        return;
      }
      removeUnconfirmedOp(goalId, body.event_id);
      this.removeUnconfirmedFromState(body.event_id);
      if (err instanceof ApiError && err.kind === 'http') {
        await this.handleEventHttpError(err, body, meta, goalId, epoch);
      } else {
        this.emit({ statusNote: `${meta.label}失败，输入内容已保留。` });
      }
    } finally {
      this.releaseBusy(meta.actionKey, busyToken);
    }
  }

  private async handleEventHttpError(
    err: ApiError,
    body: EventEnvelope,
    opts: {
      type?: EventType;
      label: string;
      taskScoped: boolean;
      retryDescriptor: RetryDescriptor;
    },
    goalId: string,
    epoch: number,
  ): Promise<void> {
    const eventType = body.type ?? opts.type;
    if (err.status !== 409) {
      this.handleCommonApiError(err);
      if (err.status === 422) {
        this.emit({ statusNote: `${errorMessage(err.code, err.status)} 输入文本已保留。` });
      }
      return;
    }

    this.emit({ conflictRefreshing: true });
    await this.refreshSnapshot();
    if (!this.isCurrent(epoch, goalId)) {
      this.emit({ conflictRefreshing: false });
      return;
    }
    this.emit({ conflictRefreshing: false });

    const snap = this.state.snapshot;
    const failedTaskId = body.task_id ?? null;
    const currentTask = snap?.current_task ?? null;
    let retry: RetryDescriptor | null = opts.retryDescriptor;
    let preservedText: string | null = null;
    let message = errorMessage(err.code, 409);

    if (eventType === 'submit' || eventType === 'help') {
      const sameTask = Boolean(currentTask && currentTask.id === failedTaskId);
      if (!sameTask) {
        retry = null;
        const slot = failedTaskId ? this.state.drafts[failedTaskId] : null;
        preservedText =
          slot?.text ?? (typeof body.payload.text === 'string' ? body.payload.text : null);
        message += ' 当前题面已更换，旧答案不会自动投到新题；你的原文如下保留，可手动复制。';
      } else if (eventType === 'submit' && typeof body.payload.text === 'string') {
        const slot = failedTaskId ? this.state.drafts[failedTaskId] : null;
        preservedText =
          slot && slot.text !== body.payload.text
            ? `${body.payload.text}\n\n（你当前框内最新文本）\n${slot.text}`
            : body.payload.text;
      }
    } else if (eventType === 'correct') {
      const attemptId = typeof body.payload.attempt_id === 'string' ? body.payload.attempt_id : null;
      if (
        !snap?.latest_attempt ||
        snap.latest_attempt.attempt_id !== attemptId ||
        snap.latest_attempt.corrected
      ) {
        retry = null;
        message += ' 原答记录已变化或已更正，未自动重试。';
      }
    } else if (eventType === 'retry' || err.code === 'run_not_retryable' || err.code === 'retry_already_scheduled') {
      retry = null;
    } else if (eventType === 'ask' && typeof body.payload.text === 'string') {
      preservedText = body.payload.text;
    }

    this.emit({
      statusNote: null,
      conflict: {
        code: err.code,
        message,
        taskId: failedTaskId,
        preservedText,
        retry,
      },
    });
  }

  dismissConflict(): void {
    this.emit({ conflict: null });
  }

  async retryAfterConflict(): Promise<void> {
    const conflict = this.state.conflict;
    const snap = this.state.snapshot;
    if (!conflict || !conflict.retry || this.state.conflictRefreshing || this.state.busy['conflict-retry']) {
      return;
    }
    const retry = conflict.retry;
    const currentTask = snap?.current_task ?? null;
    const busyToken = this.acquireBusy('conflict-retry');
    if (busyToken === null) return;
    try {
      switch (retry.kind) {
        case 'submit': {
          if (!currentTask || (conflict.taskId && currentTask.id !== conflict.taskId)) {
            this.emit({ statusNote: '当前题目已改变，取消重试提交，文本仍保留在本地。' });
            return;
          }
          const slot = this.state.drafts[currentTask.id];
          const text = slot ? slot.text : currentTask.draft;
          const direction = this.state.directionByTask[currentTask.id] ?? retry.direction;
          const declaredHelp = this.state.declaredHelpByTask[currentTask.id] ?? 'none';
          await this.sendEventInternal({
            type: 'submit',
            payload: { direction, text, declared_help: declaredHelp },
            taskId: currentTask.id,
            taskVersion: currentTask.version,
            label: '重试提交答案',
            actionKey: 'event:submit',
            taskScoped: true,
            retryDescriptor: { ...retry, direction },
          });
          break;
        }
        case 'help': {
          if (!currentTask || (conflict.taskId && currentTask.id !== conflict.taskId)) {
            this.emit({ statusNote: '当前题目已改变，未发送帮助请求。' });
            return;
          }
          await this.requestHelp(retry.helpKind);
          break;
        }
        case 'ask': {
          const text = this.state.askDraft.trim() || retry.text;
          await this.askTutor(text, retry.intent);
          break;
        }
        case 'correct':
          await this.correctLatestAttempt(retry.reason, retry.attemptId);
          break;
        case 'pause':
          await this.pauseGoal();
          break;
        case 'resume':
          await this.resumeGoal();
          break;
        case 'retry':
          await this.retryFailedRun(retry.failedRunId);
          break;
        case 'change_goal':
          await this.changeGoalText(retry.text);
          break;
        case 'draft':
          if (currentTask && (!conflict.taskId || currentTask.id === conflict.taskId)) {
            const timer = this.draftTimers.get(currentTask.id);
            if (timer) clearTimeout(timer);
            this.draftTimers.delete(currentTask.id);
            this.updateDraftSlot(currentTask.id, (s) => ({
              ...s,
              baseDraftRevision: currentTask.draft_revision,
            }));
            await this.saveDraftNow(currentTask.id);
          }
          break;
      }
    } finally {
      this.releaseBusy('conflict-retry', busyToken);
    }
  }

  async confirmUnconfirmedOp(eventId: string): Promise<void> {
    const item = this.state.unconfirmed.find((u) => u.event_id === eventId);
    const goalId = this.state.goalId;
    if (
      !item ||
      !goalId ||
      item.scope !== 'goal.event' ||
      !this.state.token ||
      this.state.identityBlocked
    ) {
      return;
    }
    const body = item.body as EventEnvelope;
    const actionKey = canonicalActionKey(body);
    if (this.busyTokens.has(actionKey)) return;
    await this.performPostEvent(goalId, body, {
      label: `${item.label}（原幂等键确认）`,
      actionKey,
      taskScoped: Boolean(body.task_id),
      retryDescriptor: retryDescriptorForBody(body),
      clearAskOnSuccess: body.type === 'ask',
    });
  }

  dismissUnconfirmedOp(eventId: string): void {
    const goalId = this.state.goalId;
    if (goalId) removeUnconfirmedOp(goalId, eventId);
    this.removeUnconfirmedFromState(eventId);
    this.emit({ statusNote: '已关闭该条未确认提示（未重发请求）。' });
  }

  private upsertUnconfirmedInState(item: UnconfirmedItem): void {
    const rest = this.state.unconfirmed.filter((u) => u.event_id !== item.event_id);
    this.emit({ unconfirmed: [...rest, item] });
  }

  private removeUnconfirmedFromState(eventId: string): void {
    this.emit({ unconfirmed: this.state.unconfirmed.filter((u) => u.event_id !== eventId) });
  }

  private handleCommonApiError(err: ApiError, opts: { isSnapshotRead?: boolean } = {}): void {
    if (err.status === 401) {
      this.emit({
        authError: errorMessage('unauthenticated', 401),
        identityBlocked: true,
        networkDown: false,
      });
      return;
    }
    if (err.status === 404) {
      if (opts.isSnapshotRead) {
        this.emit({
          goalError: { status: 404, code: err.code, message: errorMessage(err.code, 404) },
          snapshot: null,
          networkDown: false,
          loadingGoal: false,
          identityBlocked: true,
          unconfirmed: [],
        });
      } else {
        this.emit({ statusNote: errorMessage(err.code, 404) });
        void this.refreshSnapshot();
      }
      return;
    }
    if (err.kind === 'network') {
      this.emit({ networkDown: true, statusNote: errorMessage(err.code, 0) });
      return;
    }
    if (err.status === 422 || err.status === 503 || err.status >= 500) {
      this.emit({ statusNote: errorMessage(err.code, err.status) });
      return;
    }
    if (err.status !== 409) {
      this.emit({ statusNote: errorMessage(err.code, err.status) });
    }
  }

  private clearPollTimer(): void {
    if (this.pollTimer !== null) {
      clearTimeout(this.pollTimer);
      this.pollTimer = null;
    }
  }

  ensurePolling(): void {
    this.clearPollTimer();
    if (this.disposed || !this.state.goalId || !this.state.token) return;
    if (this.activeRunIdsSet.size === 0) return;
    if (!this.state.browserOnline) return;
    this.pollTimer = setTimeout(() => {
      this.pollTimer = null;
      void this.pollTick();
    }, this.pollIntervalMs);
  }

  async pollTick(): Promise<void> {
    const goalId = this.state.goalId;
    const token = this.state.token;
    if (this.pollInFlight || !goalId || !token || this.disposed) return;
    if (this.activeRunIdsSet.size === 0) return;
    this.pollInFlight = true;
    const epoch = this.epoch;
    const tickSeq = ++this.pollSeq;
    const ids = Array.from(this.activeRunIdsSet);
    let reachedTerminal = false;
    let hadError = false;

    try {
      const results = await Promise.allSettled(
        ids.map((id) => this.api.getRun(goalId, id, token, this.epochAbort.signal)),
      );
      if (!this.isCurrent(epoch, goalId) || tickSeq < this.pollSeq) return;

      const runStatuses = { ...this.state.runStatuses };
      const stillActive = new Set(this.activeRunIdsSet);
      results.forEach((result, index) => {
        const runId = ids[index]!;
        if (result.status === 'fulfilled') {
          const status = result.value;
          const prior = runStatuses[status.run_id];
          if (
            prior &&
            TERMINAL_RUN_STATUSES.has(prior.status) &&
            !TERMINAL_RUN_STATUSES.has(status.status)
          ) {
            return;
          }
          runStatuses[status.run_id] = status;
          if (TERMINAL_RUN_STATUSES.has(status.status)) {
            if (stillActive.has(status.run_id)) reachedTerminal = true;
            stillActive.delete(status.run_id);
          } else {
            stillActive.add(status.run_id);
          }
        } else if (result.reason instanceof ApiError) {
          const reason = result.reason as ApiError;
          if (reason.kind === 'aborted') return;
          hadError = true;
          if (reason.kind === 'http' && reason.status === 401) {
            this.handleCommonApiError(reason);
          }
          if (reason.kind === 'http' && (reason.status === 404 || reason.status === 401)) {
            stillActive.delete(runId);
            if (reason.status === 404) reachedTerminal = true;
          }
        }
      });

      this.activeRunIdsSet = stillActive;
      saveActiveRunIds(goalId, Array.from(stillActive));
      this.emit({ runStatuses, activeRunIds: Array.from(stillActive) });

      if (hadError) {
        this.pollFailureCount += 1;
        if (
          results.some(
            (r) => r.status === 'rejected' && (r.reason as ApiError)?.kind === 'network',
          )
        ) {
          this.emit({ networkDown: true });
        }
      } else {
        this.pollFailureCount = 0;
      }

      if (reachedTerminal || stillActive.size === 0) {
        await this.refreshSnapshot();
      }
    } finally {
      this.pollInFlight = false;
      if (this.isCurrent(epoch, goalId) && this.activeRunIdsSet.size > 0 && this.state.browserOnline) {
        const delay = this.pollFailureCount
          ? Math.min(this.pollIntervalMs * 2 ** this.pollFailureCount, 10_000)
          : this.pollIntervalMs;
        this.clearPollTimer();
        this.pollTimer = setTimeout(() => {
          this.pollTimer = null;
          void this.pollTick();
        }, delay);
      }
    }
  }

  clearStatusNote(): void {
    this.emit({ statusNote: null });
  }
}

function canonicalActionKey(body: EventEnvelope): string {
  if (body.type === 'help') {
    return `event:help:${typeof body.payload.kind === 'string' ? body.payload.kind : 'hint'}`;
  }
  return `event:${body.type}`;
}

function retryDescriptorForBody(body: EventEnvelope): RetryDescriptor {
  switch (body.type) {
    case 'submit':
      return {
        kind: 'submit',
        label: '按最新版本重试提交',
        direction: body.payload.direction === 'down' ? 'down' : 'up',
      };
    case 'help':
      return {
        kind: 'help',
        label: '重新请求帮助',
        helpKind:
          body.payload.kind === 'example' || body.payload.kind === 'review'
            ? body.payload.kind
            : 'hint',
      };
    case 'ask': {
      const intent =
        body.payload.intent === 'advance' || body.payload.intent === 'recheck'
          ? body.payload.intent
          : undefined;
      return {
        kind: 'ask',
        label: '重新发送提问',
        text: typeof body.payload.text === 'string' ? body.payload.text : '',
        ...(intent ? { intent } : {}),
      };
    }
    case 'correct':
      return {
        kind: 'correct',
        label: '重试更正原答',
        attemptId: typeof body.payload.attempt_id === 'string' ? body.payload.attempt_id : '',
        reason: typeof body.payload.reason === 'string' ? body.payload.reason : 'guessed',
      };
    case 'pause':
      return { kind: 'pause', label: '重试暂停' };
    case 'resume':
      return { kind: 'resume', label: '重试继续' };
    case 'retry':
      return {
        kind: 'retry',
        label: '重试恢复失败步骤',
        failedRunId: typeof body.payload.failed_run_id === 'string' ? body.payload.failed_run_id : '',
      };
    case 'change_goal':
      return {
        kind: 'change_goal',
        label: '重试更新目标',
        text: typeof body.payload.text === 'string' ? body.payload.text : '',
      };
  }
}
