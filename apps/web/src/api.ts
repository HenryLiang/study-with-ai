import {
  parseDraftResult,
  parseErrorBody,
  parseEventAccepted,
  parseGoalAccepted,
  parseRunStatus,
  parseSnapshot,
  type DraftPutBody,
  type DraftResult,
  type EventAccepted,
  type EventEnvelope,
  type GoalAccepted,
  type GoalCreateBody,
  type GoalSnapshot,
  type RunStatus,
} from './types';

export class ApiError extends Error {
  readonly kind: 'http' | 'network' | 'aborted';
  readonly status: number;
  readonly code: string;
  readonly extras: Record<string, string | number | boolean | null>;

  constructor(opts: {
    kind: 'http' | 'network' | 'aborted';
    status?: number;
    code: string;
    message?: string;
    extras?: Record<string, string | number | boolean | null>;
  }) {
    super(opts.message ?? opts.code);
    this.name = 'ApiError';
    this.kind = opts.kind;
    this.status = opts.status ?? 0;
    this.code = opts.code;
    this.extras = opts.extras ?? {};
  }
}

export type FetchLike = (input: string, init?: RequestInit) => Promise<Response>;

function linkSignals(signal: AbortSignal | undefined, timeoutMs: number): {
  signal: AbortSignal;
  cleanup: () => void;
} {
  const controller = new AbortController();
  const timer = setTimeout(() => {
    controller.abort(new DOMException('request timeout', 'TimeoutError'));
  }, timeoutMs);
  const onAbort = () => {
    controller.abort(signal?.reason);
  };
  if (signal) {
    if (signal.aborted) controller.abort(signal.reason);
    else signal.addEventListener('abort', onAbort, { once: true });
  }
  return {
    signal: controller.signal,
    cleanup: () => {
      clearTimeout(timer);
      signal?.removeEventListener('abort', onAbort);
    },
  };
}

export class LearningApi {
  constructor(
    private readonly fetchImpl: FetchLike = (input, init) => fetch(input, init),
    private readonly baseUrl = '',
  ) {}

  private async request(
    path: string,
    opts: {
      method: 'GET' | 'POST' | 'PUT';
      token: string;
      body?: unknown;
      signal?: AbortSignal;
      timeoutMs?: number;
    },
  ): Promise<unknown> {
    const headers: Record<string, string> = {
      Accept: 'application/json',
      Authorization: `Bearer ${opts.token}`,
    };
    if (opts.body !== undefined) headers['Content-Type'] = 'application/json';

    const linked = linkSignals(opts.signal, opts.timeoutMs ?? 30_000);
    let response: Response;
    try {
      response = await this.fetchImpl(`${this.baseUrl}${path}`, {
        method: opts.method,
        headers,
        body: opts.body === undefined ? undefined : JSON.stringify(opts.body),
        cache: 'no-store',
        credentials: 'omit',
        redirect: 'error',
        signal: linked.signal,
      });
    } catch (err) {
      if (opts.signal?.aborted) {
        throw new ApiError({ kind: 'aborted', code: 'aborted' });
      }
      if (linked.signal.aborted) {
        throw new ApiError({ kind: 'network', code: 'request_timeout' });
      }
      throw new ApiError({ kind: 'network', code: 'network_unreachable' });
    } finally {
      linked.cleanup();
    }

    const raw: unknown = await response.json().catch(() => null);
    if (!response.ok) {
      const parsed = parseErrorBody(response.status, raw);
      throw new ApiError({
        kind: 'http',
        status: response.status,
        code: parsed.code,
        extras: parsed.extras,
      });
    }
    return raw;
  }

  async createGoal(body: GoalCreateBody, token: string, signal?: AbortSignal): Promise<GoalAccepted> {
    const raw = await this.request('/v1/goals', {
      method: 'POST',
      token,
      body,
      signal,
      timeoutMs: 20_000,
    });
    return parseGoalAccepted(raw);
  }

  async getSnapshot(goalId: string, token: string, signal?: AbortSignal): Promise<GoalSnapshot> {
    const raw = await this.request(`/v1/goals/${encodeURIComponent(goalId)}`, {
      method: 'GET',
      token,
      signal,
      timeoutMs: 15_000,
    });
    return parseSnapshot(raw);
  }

  async postEvent(
    goalId: string,
    body: EventEnvelope,
    token: string,
    signal?: AbortSignal,
  ): Promise<EventAccepted> {
    const raw = await this.request(`/v1/goals/${encodeURIComponent(goalId)}/events`, {
      method: 'POST',
      token,
      body,
      signal,
      timeoutMs: 20_000,
    });
    return parseEventAccepted(raw);
  }

  async getRun(
    goalId: string,
    runId: string,
    token: string,
    signal?: AbortSignal,
  ): Promise<RunStatus> {
    const raw = await this.request(
      `/v1/goals/${encodeURIComponent(goalId)}/runs/${encodeURIComponent(runId)}`,
      { method: 'GET', token, signal, timeoutMs: 15_000 },
    );
    return parseRunStatus(raw);
  }

  async putDraft(
    goalId: string,
    taskId: string,
    body: DraftPutBody,
    token: string,
    signal?: AbortSignal,
  ): Promise<DraftResult> {
    const raw = await this.request(
      `/v1/goals/${encodeURIComponent(goalId)}/tasks/${encodeURIComponent(taskId)}/draft`,
      { method: 'PUT', token, body, signal, timeoutMs: 15_000 },
    );
    return parseDraftResult(raw);
  }
}
