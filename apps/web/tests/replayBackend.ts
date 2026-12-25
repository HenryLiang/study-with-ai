import type { FetchLike } from '../src/api';

interface FakeHelp {
  kind: string;
  status: string;
  text: string | null;
}

interface FakeTask {
  id: string;
  version: number;
  kind: string;
  prompt: string;
  controls: string[];
  purpose: string;
  helps: FakeHelp[];
}

interface FakeRun {
  run_id: string;
  goal_id: string;
  kind: string;
  status: string;
  base_revision: number;
  retryable: boolean;
  committed_revision: number | null;
  task_id: string | null;
  task_version: number | null;
  attempt_id: string | null;
  ask_intent?: string | null;
}

interface FakeAttempt {
  attempt_id: string;
  task_id: string;
  task_version: number;
  text: string;
  direction: string;
  help_state: string;
  corrected: boolean;
  accepted_revision: number;
}

interface FakeAssertion {
  attempt_id: string;
  state: string;
  valid: boolean;
}

interface FakeGoal {
  goal_id: string;
  owner_id: string;
  text: string;
  status: string;
  revision: number;
  mode: string;
  message: string;
  current_task_id: string | null;
  current_task_version: number | null;
  tasks: FakeTask[];
  drafts: Map<string, { text: string; draft_revision: number; task_version: number }>;
  runs: Map<string, FakeRun>;
  attempts: FakeAttempt[];
  assertions: FakeAssertion[];
  hasCorrection: boolean;
  resume_task_id: string | null;
}

export interface RecordedCall {
  method: string;
  path: string;
  query: string;
  authorization: string | null;
  body: Record<string, unknown> | null;
}

const CATALOG = [
  '示意语料中，目标词为「待核实」。概率从 20% 变成 40%。损失怎样变化？写下方向和理由。',
  '退款记录中，目标词为「到账」。它的概率从 15% 升到 55%。损失怎样变化？写下你的理由。',
  '同一语境下，目标词「已取消」的概率从 70% 降到 30%。损失怎样变化？写下方向和理由。',
  '工单备注里，目标词「加急」的概率从 50% 降到 10%。损失怎样变化？写下方向和理由。',
  '工单分类语境中，目标词「已完成」的概率从 30% 升到 60%。损失怎样变化？写下你的理由。',
];

const HELP_TEXT: Record<string, string> = {
  hint: '提示：交叉熵损失写作 L = -ln(p)，其中 p 是模型分给目标词本身的概率。',
  example: '示例参照：p 等于 0.5 时 -ln(0.5) 约为 0.693。',
  review: '回顾：损失衡量模型给正确目标词分配的概率偏差。',
};

const CONTROLS = ['direction', 'text', 'help', 'submit'];

function computeHelpState(helps: FakeHelp[], declaredHelp = 'none'): string {
  if (declaredHelp === 'external' || declaredHelp === 'external_help') return 'external';
  if (declaredHelp === 'unknown' || helps.some((h) => h.status === 'unknown' || h.status === 'requested')) {
    return 'unknown';
  }
  const kinds = Array.from(new Set(helps.filter((h) => h.status === 'delivered').map((h) => h.kind)));
  if (kinds.length === 1) return kinds[0]!;
  if (kinds.length > 1) return 'mixed';
  if (declaredHelp === 'hint' || declaredHelp === 'example' || declaredHelp === 'review') return declaredHelp;
  return 'none';
}

function stable(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(stable).join(',')}]`;
  if (value !== null && typeof value === 'object') {
    const entries = Object.entries(value as Record<string, unknown>).sort(([a], [b]) =>
      a.localeCompare(b),
    );
    return `{${entries.map(([k, v]) => `${JSON.stringify(k)}:${stable(v)}`).join(',')}}`;
  }
  return JSON.stringify(value);
}

export class ReplayBackend {
  tokens: Record<string, string>;
  goals = new Map<string, FakeGoal>();
  events = new Map<string, { hash: string; status: number; body: Record<string, unknown> }>();
  calls: RecordedCall[] = [];
  catalogCursor = 0;
  private idCounter = 0;
  mode: 'replay' | 'live' = 'replay';

  constructor(tokens: Record<string, string> = { 'test-only-token-alice': 'u-alice' }) {
    this.tokens = { ...tokens };
  }

  get defaultToken(): string {
    return Object.keys(this.tokens)[0]!;
  }

  callsOf(method: string, predicate?: (path: string) => boolean): RecordedCall[] {
    return this.calls.filter(
      (c) => c.method === method && (!predicate || predicate(c.path)),
    );
  }

  postEventCalls(goalId?: string): RecordedCall[] {
    return this.callsOf('POST', (p) =>
      goalId ? p === `/v1/goals/${goalId}/events` : p.startsWith('/v1/goals'),
    );
  }

  putDraftCalls(): RecordedCall[] {
    return this.calls.filter((c) => c.method === 'PUT' && c.path.endsWith('/draft'));
  }

  private nextId(prefix: string): string {
    this.idCounter += 1;
    return `${prefix}-${this.idCounter}`;
  }

  private json(status: number, body: Record<string, unknown>): Response {
    return new Response(JSON.stringify(body), {
      status,
      headers: { 'Content-Type': 'application/json' },
    });
  }

  fetch: FetchLike = async (input, init = {}) => {
    const method = (init.method ?? 'GET').toUpperCase();
    const url = new URL(String(input), 'http://127.0.0.1:5173');
    const headers = (init.headers ?? {}) as Record<string, string>;
    const authorization = headers['Authorization'] ?? null;
    const body =
      typeof init.body === 'string'
        ? (JSON.parse(init.body) as Record<string, unknown>)
        : null;

    this.calls.push({
      method,
      path: url.pathname,
      query: url.search,
      authorization,
      body,
    });

    const expected = authorization?.startsWith('Bearer ')
      ? this.tokens[authorization.slice('Bearer '.length)]
      : undefined;
    if (!expected) {
      return this.json(401, { detail: 'unauthenticated' });
    }

    if (method === 'POST' && url.pathname === '/v1/goals') {
      return this.handleCreateGoal(expected, body);
    }

    const runMatch = url.pathname.match(/^\/v1\/goals\/([^/]+)\/runs\/([^/]+)$/);
    if (method === 'GET' && runMatch) {
      return this.handleGetRun(expected, decodeURIComponent(runMatch[1]!), decodeURIComponent(runMatch[2]!));
    }

    const draftMatch = url.pathname.match(/^\/v1\/goals\/([^/]+)\/tasks\/([^/]+)\/draft$/);
    if (method === 'PUT' && draftMatch) {
      return this.handlePutDraft(
        expected,
        decodeURIComponent(draftMatch[1]!),
        decodeURIComponent(draftMatch[2]!),
        body,
      );
    }

    const eventsMatch = url.pathname.match(/^\/v1\/goals\/([^/]+)\/events$/);
    if (method === 'POST' && eventsMatch) {
      return this.handlePostEvent(expected, decodeURIComponent(eventsMatch[1]!), body);
    }

    const goalMatch = url.pathname.match(/^\/v1\/goals\/([^/]+)$/);
    if (method === 'GET' && goalMatch) {
      const goal = this.goals.get(decodeURIComponent(goalMatch[1]!));
      if (!goal || goal.owner_id !== expected) return this.json(404, { detail: 'not_found' });
      return this.json(200, this.snapshotOf(goal));
    }

    return this.json(404, { detail: 'not_found' });
  };

  private createTask(goal: FakeGoal, purpose: string, kind = 'assessment', prompt?: string): FakeTask {
    const task: FakeTask = {
      id: this.nextId('q'),
      version: 1,
      kind,
      prompt: prompt ?? CATALOG[this.catalogCursor++ % CATALOG.length]!,
      controls: kind === 'assessment' ? [...CONTROLS] : [],
      purpose,
      helps: [],
    };
    goal.tasks.push(task);
    goal.current_task_id = task.id;
    goal.current_task_version = task.version;
    return task;
  }

  private findTask(goal: FakeGoal, taskId: string, version?: number): FakeTask | undefined {
    return goal.tasks.find((t) => t.id === taskId && (version === undefined || t.version === version));
  }

  private dedup(
    key: string,
    reqHash: string,
    revision?: number,
  ): { status: number; body: Record<string, unknown> } | null {
    const existing = this.events.get(key);
    if (!existing) return null;
    if (existing.hash !== reqHash) {
      return {
        status: 409,
        body: { detail: 'event_id_conflict', ...(revision !== undefined ? { revision } : {}) },
      };
    }
    return { status: existing.status, body: existing.body };
  }

  private handleCreateGoal(ownerId: string, body: Record<string, unknown> | null): Response {
    if (!body || typeof body.event_id !== 'string' || typeof body.text !== 'string') {
      return this.json(422, { detail: 'invalid_request' });
    }
    const text = body.text;
    if (!text.trim() || text.length > 4000) return this.json(422, { detail: 'invalid_request' });
    const locale = typeof body.locale === 'string' ? body.locale : 'zh-CN';
    const reqHash = stable({ route: 'goals.create', event_id: body.event_id, text, locale });
    const dupKey = `${ownerId}:${body.event_id}`;
    const dup = this.dedup(dupKey, reqHash);
    if (dup) return this.json(dup.status, dup.body);

    const goalId = this.nextId('g');
    const runId = this.nextId('r');
    const goal: FakeGoal = {
      goal_id: goalId,
      owner_id: ownerId,
      text,
      status: 'active',
      revision: 1,
      mode: this.mode,
      message: this.mode === 'live' ? '已接收目标，正在准备学习活动。' : '已接收目标，正在准备首题（P1 固定回放）。',
      current_task_id: null,
      current_task_version: null,
      tasks: [],
      drafts: new Map(),
      runs: new Map(),
      attempts: [],
      assertions: [],
      hasCorrection: false,
      resume_task_id: null,
    };
    goal.runs.set(runId, {
      run_id: runId,
      goal_id: goalId,
      kind: 'goal_create',
      status: 'received',
      base_revision: 1,
      retryable: false,
      committed_revision: null,
      task_id: null,
      task_version: null,
      attempt_id: null,
    });
    this.goals.set(goalId, goal);
    const resp = { goal_id: goalId, run_id: runId, revision: 1 };
    this.events.set(dupKey, { hash: reqHash, status: 202, body: resp });
    return this.json(202, resp);
  }

  seedReadyGoal(opts: { token?: string; goalText?: string; taskKind?: string; prompt?: string } = {}): string {
    const token = opts.token ?? this.defaultToken;
    const owner = this.tokens[token]!;
    const goalId = this.nextId('g');
    const task = {
      id: this.nextId('q'),
      version: 1,
      kind: opts.taskKind ?? 'assessment',
      prompt: opts.prompt ?? CATALOG[0]!,
      controls: (opts.taskKind ?? 'assessment') === 'assessment' ? [...CONTROLS] : [],
      purpose: opts.taskKind === 'teach' ? 'teach' : 'initial',
      helps: [] as FakeHelp[],
    };
    const runId = this.nextId('r');
    const goal: FakeGoal = {
      goal_id: goalId,
      owner_id: owner,
      text: opts.goalText ?? '我想弄明白目标概率和损失的关系',
      status: 'active',
      revision: 2,
      mode: this.mode,
      message: '请完成这道 K1 公开题，判断损失方向并说明理由。',
      current_task_id: task.id,
      current_task_version: task.version,
      tasks: [task],
      drafts: new Map(),
      runs: new Map([
        [
          runId,
          {
            run_id: runId,
            goal_id: goalId,
            kind: 'goal_create',
            status: 'committed',
            base_revision: 1,
            retryable: false,
            committed_revision: 2,
            task_id: task.id,
            task_version: 1,
            attempt_id: null,
          },
        ],
      ]),
      attempts: [],
      assertions: [],
      hasCorrection: false,
      resume_task_id: null,
    };
    this.catalogCursor = 1;
    this.goals.set(goalId, goal);
    return goalId;
  }

  private handleGetRun(ownerId: string, goalId: string, runId: string): Response {
    const goal = this.goals.get(goalId);
    if (!goal || goal.owner_id !== ownerId) return this.json(404, { detail: 'not_found' });
    const run = goal.runs.get(runId);
    if (!run) return this.json(404, { detail: 'not_found' });
    const retryable = this.isRunRetryable(goal, run);
    return this.json(200, {
      run_id: run.run_id,
      goal_id: run.goal_id,
      kind: run.kind,
      status: run.status,
      retryable,
      committed_revision: run.committed_revision,
      committed_version: run.committed_revision,
      mode: goal.mode,
    });
  }

  private isRunRetryable(goal: FakeGoal, run: FakeRun): boolean {
    if (run.status !== 'failed' || !run.retryable) return false;
    if (run.base_revision !== goal.revision) return false;
    if (run.kind === 'pause' ? goal.status !== 'paused' : run.kind === 'correct' ? !(goal.status === 'active' || goal.status === 'paused') : goal.status !== 'active') {
      return false;
    }
    if ((run.kind === 'submit' || run.kind === 'help' || run.kind === 'resume') && run.task_id) {
      if (goal.current_task_id !== run.task_id || goal.current_task_version !== run.task_version) {
        return false;
      }
    }
    return true;
  }

  private handlePostEvent(ownerId: string, goalId: string, body: Record<string, unknown> | null): Response {
    const goal = this.goals.get(goalId);
    if (!goal || goal.owner_id !== ownerId) return this.json(404, { detail: 'not_found' });
    if (!body || typeof body.event_id !== 'string' || typeof body.type !== 'string') {
      return this.json(422, { detail: 'invalid_request' });
    }
    const payload = (body.payload ?? {}) as Record<string, unknown>;
    const taskId = typeof body.task_id === 'string' ? body.task_id : null;
    const taskVersion = typeof body.task_version === 'number' ? body.task_version : null;
    const reqHash = stable({
      route: 'goals.events',
      goal_id: goalId,
      event_id: body.event_id,
      type: body.type,
      expected_learning_revision: body.expected_learning_revision,
      task_id: taskId,
      task_version: taskVersion,
      payload,
    });
    const dupKey = `${ownerId}:${body.event_id}`;
    const dup = this.dedup(dupKey, reqHash, goal.revision);
    if (dup) return this.json(dup.status, dup.body);

    if (body.expected_learning_revision !== goal.revision) {
      return this.json(409, {
        detail: 'revision_conflict',
        revision: goal.revision,
        current_revision: goal.revision,
      });
    }

    const type = body.type;
    let newCurrentTaskId = goal.current_task_id;
    let newCurrentTaskVersion = goal.current_task_version;
    let status = goal.status;
    let message = goal.message;
    let attemptId: string | null = null;
    let runKind = type;
    let taskRefId: string | null = taskId;
    let taskRefVer: number | null = taskVersion;
    let askIntent: string | null = null;

    if (type === 'submit' || type === 'help') {
      if (!taskId || taskVersion === null) return this.json(422, { detail: 'invalid_request' });
      if (goal.status !== 'active') {
        return this.json(409, { detail: 'goal_not_active', status: goal.status, revision: goal.revision });
      }
      if (goal.current_task_id !== taskId) {
        return this.json(409, {
          detail: 'task_not_current',
          task_id: goal.current_task_id,
          current_task_id: goal.current_task_id,
          revision: goal.revision,
        });
      }
      if (goal.current_task_version !== taskVersion) {
        return this.json(409, {
          detail: 'task_version_conflict',
          task_version: goal.current_task_version,
          current_task_version: goal.current_task_version,
          revision: goal.revision,
        });
      }
      const task = this.findTask(goal, taskId, taskVersion)!;
      if (type === 'submit') {
        const text = typeof payload.text === 'string' ? payload.text : '';
        const direction = payload.direction;
        if (!text.trim() || text.length > 4000 || (direction !== 'up' && direction !== 'down')) {
          return this.json(422, { detail: 'invalid_request' });
        }
        if (goal.mode === 'live' && task.kind !== 'assessment') {
          return this.json(409, { detail: 'task_not_assessable', revision: goal.revision });
        }
        const declared = typeof payload.declared_help === 'string' ? payload.declared_help : 'none';
        const helpState = computeHelpState(task.helps, declared);
        attemptId = this.nextId('a');
        goal.attempts.push({
          attempt_id: attemptId,
          task_id: task.id,
          task_version: task.version,
          text,
          direction,
          help_state: helpState,
          corrected: false,
          accepted_revision: goal.revision + 1,
        });
        message = '回答已保存，正在核对。';
      } else {
        const kind = typeof payload.kind === 'string' ? payload.kind : 'hint';
        task.helps.push({ kind, status: 'delivered', text: HELP_TEXT[kind] ?? '帮助内容' });
        message = HELP_TEXT[kind] ?? '帮助内容';
      }
    } else if (type === 'ask') {
      const text = typeof payload.text === 'string' ? payload.text : '';
      if (!text.trim() || text.length > 4000) return this.json(422, { detail: 'invalid_request' });
      const allowed = new Set(['text', 'intent']);
      if (Object.keys(payload).some((k) => !allowed.has(k))) {
        return this.json(422, { detail: 'invalid_request' });
      }
      if (
        payload.intent !== undefined &&
        payload.intent !== null &&
        payload.intent !== 'advance' &&
        payload.intent !== 'recheck'
      ) {
        return this.json(422, { detail: 'invalid_request' });
      }
      if (payload.intent === 'advance' || payload.intent === 'recheck') askIntent = payload.intent;
      message =
        askIntent === 'recheck'
          ? '复核换题请求已记录，正在安排复核题。'
          : askIntent === 'advance'
            ? '换题请求已记录，正在安排新题。'
            : '问题已记录，正在处理。';
    } else if (type === 'correct') {
      const attemptRef = typeof payload.attempt_id === 'string' ? payload.attempt_id : '';
      const attempt = goal.attempts.find((a) => a.attempt_id === attemptRef);
      if (!attempt) return this.json(404, { detail: 'not_found' });
      attempt.corrected = true;
      goal.hasCorrection = true;
      for (const a of goal.assertions) {
        if (a.attempt_id === attemptRef) a.valid = false;
      }
      message = '已记录更正：原答保持不变，相关推断已撤回，待复核。';
    } else if (type === 'pause') {
      status = 'paused';
      message = '已暂停。当前任务、草稿与停点已保存。';
    } else if (type === 'resume') {
      status = 'active';
      message = '已恢复学习，正在重新确认依赖（回放）。';
    } else if (type === 'change_goal') {
      const text = typeof payload.text === 'string' ? payload.text : '';
      if (!text.trim()) return this.json(422, { detail: 'invalid_request' });
      goal.text = text;
      message = '已更新目标，正在按最新目标安排。';
    } else if (type === 'retry') {
      const failedId = typeof payload.failed_run_id === 'string' ? payload.failed_run_id : '';
      const failed = goal.runs.get(failedId);
      if (!failed) return this.json(404, { detail: 'not_found' });
      if (!this.isRunRetryable(goal, failed)) {
        return this.json(409, {
          detail: 'run_not_retryable',
          status: failed.status,
          retryable: false,
          revision: goal.revision,
        });
      }
      runKind = failed.kind;
      taskRefId = failed.task_id;
      taskRefVer = failed.task_version;
      attemptId = failed.attempt_id;
      askIntent = failed.ask_intent ?? null;
      message = '已受理重试，沿用已保存的事实继续。';
    } else {
      return this.json(422, { detail: 'invalid_request' });
    }

    for (const r of goal.runs.values()) {
      if (r.status === 'received' || r.status === 'running') {
        r.status = 'superseded';
        r.retryable = false;
      }
    }

    const newRev = goal.revision + 1;
    goal.revision = newRev;
    goal.status = status;
    goal.message = message;
    goal.current_task_id = newCurrentTaskId;
    goal.current_task_version = newCurrentTaskVersion;
    const runId = this.nextId('r');
    goal.runs.set(runId, {
      run_id: runId,
      goal_id: goalId,
      kind: runKind,
      status: 'received',
      base_revision: newRev,
      retryable: false,
      committed_revision: null,
      task_id: taskRefId,
      task_version: taskRefVer,
      attempt_id: attemptId,
      ask_intent: askIntent,
    });
    const resp = { run_id: runId, revision: newRev };
    this.events.set(dupKey, { hash: reqHash, status: 202, body: resp });
    return this.json(202, resp);
  }

  private handlePutDraft(
    ownerId: string,
    goalId: string,
    taskId: string,
    body: Record<string, unknown> | null,
  ): Response {
    const goal = this.goals.get(goalId);
    if (!goal || goal.owner_id !== ownerId) return this.json(404, { detail: 'not_found' });
    if (!body || typeof body.event_id !== 'string' || typeof body.text !== 'string') {
      return this.json(422, { detail: 'invalid_request' });
    }
    const text = body.text;
    const draftRevision = typeof body.draft_revision === 'number' ? body.draft_revision : -1;
    const taskVersion = typeof body.task_version === 'number' ? body.task_version : -1;
    const reqHash = stable({
      route: 'goals.draft',
      goal_id: goalId,
      task_id: taskId,
      event_id: body.event_id,
      task_version: taskVersion,
      draft_revision: draftRevision,
      text,
    });
    const dupKey = `${ownerId}:${body.event_id}`;
    const dup = this.dedup(dupKey, reqHash);
    if (dup) return this.json(dup.status, dup.body);

    const rows = goal.tasks.filter((t) => t.id === taskId);
    if (rows.length === 0) return this.json(404, { detail: 'not_found' });
    const latestVer = Math.max(...rows.map((r) => r.version));
    if (taskVersion !== latestVer) {
      return this.json(409, {
        detail: 'task_version_conflict',
        task_version: latestVer,
        current_task_version: latestVer,
        revision: goal.revision,
      });
    }
    const draft = goal.drafts.get(taskId);
    const curRev = draft ? draft.draft_revision : 0;
    const curText = draft ? draft.text : '';
    if (draftRevision !== curRev) {
      return this.json(409, {
        detail: 'draft_revision_conflict',
        draft_revision: curRev,
        current_draft_revision: curRev,
        text: curText,
        current_text: curText,
        task_version: latestVer,
      });
    }
    const newRev = curRev + 1;
    goal.drafts.set(taskId, { text, draft_revision: newRev, task_version: latestVer });
    const resp = {
      draft_revision: newRev,
      task_version: latestVer,
      task_id: taskId,
      goal_id: goalId,
    };
    this.events.set(dupKey, { hash: reqHash, status: 200, body: resp });
    return this.json(200, resp);
  }

  simulateOtherClientDraft(goalId: string, text: string): void {
    const goal = this.goals.get(goalId)!;
    const taskId = goal.current_task_id!;
    const cur = goal.drafts.get(taskId);
    goal.drafts.set(taskId, {
      text,
      draft_revision: (cur?.draft_revision ?? 0) + 1,
      task_version: goal.current_task_version ?? 1,
    });
  }

  bumpRevisionExternally(goalId: string): void {
    const goal = this.goals.get(goalId)!;
    goal.revision += 1;
  }

  switchCurrentTaskExternally(goalId: string): void {
    const goal = this.goals.get(goalId)!;
    this.createTask(goal, 'followup');
    goal.revision += 1;
  }

  failRun(goalId: string, runId: string): void {
    const goal = this.goals.get(goalId)!;
    const run = goal.runs.get(runId)!;
    run.status = 'failed';
    run.retryable = true;
  }

  completeRun(
    goalId: string,
    runId: string,
    opts: {
      classification?: 'independent' | 'assisted' | 'partial' | 'pending' | 'review';
      switchToNewTask?: boolean;
      purpose?: string;
      message?: string;
      quote?: string | null;
    } = {},
  ): string {
    const goal = this.goals.get(goalId)!;
    const run = goal.runs.get(runId)!;
    if (run.status !== 'received' && run.status !== 'running') return run.status;

    const statusOk = run.kind === 'pause' ? goal.status === 'paused' : goal.status === 'active' || (run.kind === 'correct' && goal.status === 'paused');
    if (goal.revision !== run.base_revision || !statusOk) {
      run.status = 'superseded';
      run.retryable = false;
      return 'superseded';
    }

    if (run.kind === 'goal_create') {
      if (!goal.current_task_id) this.createTask(goal, 'initial');
      goal.message =
        goal.mode === 'replay'
          ? '（回放模式，非真实模型评分，不授予掌握）请完成这道 K1 公开题，判断损失方向并说明理由。'
          : '请完成这道 K1 公开题，判断损失方向并说明理由。';
    } else if (run.kind === 'submit') {
      const attempt = goal.attempts.find((a) => a.attempt_id === run.attempt_id)!;
      const classification =
        opts.classification ??
        (goal.mode === 'replay'
          ? attempt.help_state !== 'none'
            ? 'review'
            : 'pending'
          : 'independent');
      goal.assertions.push({ attempt_id: attempt.attempt_id, state: classification, valid: true });
      goal.message =
        opts.message ??
        (goal.mode === 'replay'
          ? '（回放评分替身，非真实模型评分，不授予掌握）程序核对完成。'
          : '上一题方向与理由核对通过，本次记为独立表现。请继续完成这道新题。');
      const needSwitch =
        opts.switchToNewTask ??
        (attempt.help_state !== 'none' || classification === 'review');
      if (needSwitch) {
        this.createTask(goal, opts.purpose ?? (classification === 'independent' ? 'followup' : 'recheck'));
      }
    } else if (run.kind === 'help') {
      // Help content already recorded at receive; refresh message from last help of task.
      const task = goal.tasks.find((t) => t.id === goal.current_task_id);
      const lastHelp = task?.helps[task.helps.length - 1];
      if (lastHelp?.text) goal.message = lastHelp.text;
    } else if (run.kind === 'ask') {
      if (run.ask_intent === 'advance' || run.ask_intent === 'recheck') {
        const intent = run.ask_intent;
        this.createTask(goal, intent === 'recheck' ? 'recheck' : 'followup', 'assessment');
        goal.message =
          opts.message ??
          (intent === 'recheck'
            ? '已为你换了一道复核题，输入与帮助记录独立；请判断方向并说明理由。'
            : '已为你换了一道新的练习（巩固练习），输入与帮助记录独立；请判断方向并说明理由。');
      } else {
        if (opts.switchToNewTask) {
          this.createTask(goal, opts.purpose ?? 'recheck', 'assessment');
        }
        goal.message = opts.message ?? '这是服务端导师对提问的公开讲解回复。';
        if (!opts.switchToNewTask) {
          const task = goal.tasks.find((t) => t.id === goal.current_task_id);
          task?.helps.push({ kind: 'ask', status: 'delivered', text: goal.message });
        }
      }
    } else if (run.kind === 'pause') {
      goal.status = 'paused';
      goal.message = '已暂停。当前任务、草稿与停点已保存。';
    } else if (run.kind === 'resume') {
      goal.status = 'active';
      goal.message = '已恢复学习，当前任务、草稿与停点依赖已确认。';
    } else if (run.kind === 'correct') {
      goal.message = opts.message ?? '（回放）更正已生效：原答保留，相关推断已撤回，请完成当前复核题。';
    } else if (run.kind === 'change_goal') {
      this.createTask(goal, 'followup');
      goal.message = '（回放）已按最新目标继续；原目标与返回入口已保留。';
    } else {
      goal.message = opts.message ?? goal.message;
    }

    goal.revision += 1;
    run.status = 'committed';
    run.committed_revision = goal.revision;
    run.retryable = false;
    return 'committed';
  }

  completeAllActive(goalId: string): void {
    const goal = this.goals.get(goalId)!;
    for (const run of goal.runs.values()) {
      if (run.status === 'received' || run.status === 'running') {
        this.completeRun(goalId, run.run_id);
      }
    }
  }

  private snapshotOf(goal: FakeGoal) {
    const task = goal.current_task_id
      ? goal.tasks.find(
          (t) => t.id === goal.current_task_id && t.version === goal.current_task_version,
        ) ?? null
      : null;
    const draft = task ? goal.drafts.get(task.id) : undefined;

    const validAssertions = goal.assertions.filter(
      (a) => a.valid && !goal.attempts.find((at) => at.attempt_id === a.attempt_id)?.corrected,
    );
    let progress: Array<{ skill: string; state: string; basis: string[]; quote: string | null }> = [];
    if (validAssertions.length > 0) {
      const basis: string[] = [];
      for (const a of validAssertions) if (!basis.includes(a.attempt_id)) basis.push(a.attempt_id);
      progress = [
        {
          skill: 'K1',
          state: validAssertions[validAssertions.length - 1]!.state,
          basis,
          quote: null,
        },
      ];
    } else if (goal.assertions.length > 0 || goal.hasCorrection) {
      progress = [{ skill: 'K1', state: 'review', basis: [], quote: null }];
    }

    const pendingRuns = Array.from(goal.runs.values())
      .filter((r) => r.status === 'received' || r.status === 'running')
      .map((r) => ({ run_id: r.run_id, status: r.status, kind: r.kind }));

    const sortedAttempts = [...goal.attempts].sort(
      (a, b) => b.accepted_revision - a.accepted_revision || b.attempt_id.localeCompare(a.attempt_id),
    );
    const latest = sortedAttempts[0] ?? null;

    let retryableRun: { run_id: string; kind: string; status: string; retryable: boolean } | null = null;
    const failed = Array.from(goal.runs.values())
      .filter((r) => r.status === 'failed')
      .sort((a, b) => b.base_revision - a.base_revision);
    for (const r of failed) {
      if (this.isRunRetryable(goal, r)) {
        retryableRun = { run_id: r.run_id, kind: r.kind, status: 'failed', retryable: true };
        break;
      }
    }

    const message = retryableRun ? '本轮处理失败，进度已保存，可以重试。' : goal.message;

    return {
      goal_id: goal.goal_id,
      revision: goal.revision,
      goal: goal.text,
      status: goal.status,
      mode: goal.mode,
      current_task: task
        ? {
            id: task.id,
            version: task.version,
            kind: task.kind,
            prompt: task.prompt,
            controls: [...task.controls],
            skill: 'K1',
            task_id: task.id,
            task_version: task.version,
            purpose: task.purpose,
            mode: goal.mode,
            help_state: computeHelpState(task.helps, 'none'),
            helps: task.helps.map((h) => ({ ...h })),
            draft_revision: draft?.draft_revision ?? 0,
            draft: draft?.text ?? '',
          }
        : null,
      latest_attempt: latest
        ? {
            attempt_id: latest.attempt_id,
            task_id: latest.task_id,
            task_version: latest.task_version,
            text: latest.text,
            direction: latest.direction,
            help_state: latest.help_state,
            corrected: latest.corrected,
          }
        : null,
      progress,
      message,
      pending_runs: pendingRuns,
      resume_task_id: goal.resume_task_id,
      retryable_run: retryableRun,
    };
  }
}
