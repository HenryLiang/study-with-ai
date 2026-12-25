import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { LearningApi, type FetchLike } from '../src/api';
import { App } from '../src/App';
import { ReplayBackend } from './replayBackend';
import { DEFAULT_K1_GOAL } from '../src/topic';

const TOKEN = 'test-only-token-alice';

function renderApp(api: LearningApi) {
  return render(<App api={api} pollIntervalMs={25} draftDebounceMs={60_000} />);
}

async function enterTokenThroughUi(user: ReturnType<typeof userEvent.setup>, token = TOKEN) {
  await user.type(screen.getByLabelText('本机身份 token'), token);
  await user.click(screen.getByRole('button', { name: '使用此身份进入工作台' }));
}

function seedSession(goalId?: string) {
  window.sessionStorage.setItem('swa.sessionToken', TOKEN);
  if (goalId) window.history.replaceState(null, '', `/?goal_id=${encodeURIComponent(goalId)}`);
}

function eventPosts(backend: ReplayBackend, goalId: string) {
  return backend.calls.filter(
    (c) => c.method === 'POST' && c.path === `/v1/goals/${goalId}/events`,
  );
}

function activeRunsOf(backend: ReplayBackend, goalId: string) {
  return Array.from(backend.goals.get(goalId)!.runs.values()).filter(
    (r) => r.status === 'received' || r.status === 'running',
  );
}

function answerValue(): string {
  return (screen.getByLabelText('你的理由与解释') as HTMLTextAreaElement).value;
}

describe('P3 K1 工作台回归（本地契约回放替身）', () => {
  it('token 只存 sessionStorage、不进 URL/localStorage；goal_id 写 URL；白名单与纯文本防注入', async () => {
    const backend = new ReplayBackend();
    const api = new LearningApi(backend.fetch);
    const user = userEvent.setup();

    const firstRender = renderApp(api);
    await enterTokenThroughUi(user);
    expect(window.sessionStorage.getItem('swa.sessionToken')).toBe(TOKEN);

    const goalId = backend.seedReadyGoal({
      prompt: '正常题面文本 <script data-evil="1">window.__xss=1</script>',
    });
    backend.goals.get(goalId)!.message = '导师消息 <img src=x onerror="window.__xss=2">';

    await user.type(screen.getByLabelText('目标编号 goal_id'), goalId);
    await user.click(screen.getByRole('button', { name: '打开并恢复' }));

    await screen.findAllByText(/正常题面文本/);
    expect(window.location.search).toBe(`?goal_id=${encodeURIComponent(goalId)}`);
    expect(window.location.href).not.toContain(TOKEN);
    expect(window.localStorage.length).toBe(0);
    expect(document.querySelector('script[data-evil]')).toBeNull();
    expect(document.querySelector('.panelbody img')).toBeNull();
    expect(screen.getByTestId('server-message').textContent).toContain('<img src=x');

    for (const call of backend.calls) {
      expect(call.path).not.toContain(TOKEN);
      expect(call.query).not.toContain(TOKEN);
      if (call.authorization) expect(call.authorization).toBe(`Bearer ${TOKEN}`);
    }

    // 新会话标签页（sessionStorage 为空）带 ?goal_id= 打开：必须重新输入 token，且恢复只用 GET。
    firstRender.unmount();
    window.sessionStorage.clear();
    const postsBefore = eventPosts(backend, goalId).length;
    render(<App api={api} pollIntervalMs={25} />);
    expect(await screen.findAllByLabelText('本机身份 token')).not.toHaveLength(0);
    await enterTokenThroughUi(user, TOKEN);
    expect((await screen.findAllByTestId('task-prompt')).length).toBeGreaterThan(0);
    expect(eventPosts(backend, goalId).length).toBe(postsBefore);
  });

  it('建立目标后 202 不编造题面，轮询运行状态并在终态重读快照', async () => {
    const backend = new ReplayBackend();
    const api = new LearningApi(backend.fetch);
    const user = userEvent.setup();

    renderApp(api);
    await enterTokenThroughUi(user);

    await user.type(
      screen.getByLabelText(/你的目标原话/),
      '我想弄明白大模型训练里，预测错了为什么还能进步',
    );
    await user.click(screen.getByRole('button', { name: '开始这项学习' }));

    await waitFor(() => expect(backend.goals.size).toBe(1));
    const goalId = Array.from(backend.goals.keys())[0]!;
    const goal = backend.goals.get(goalId)!;
    const createRunId = Array.from(goal.runs.keys())[0]!;

    await waitFor(() =>
      expect(backend.calls.some((c) => c.method === 'GET' && c.path === `/v1/goals/${goalId}`)).toBe(true),
    );
    expect(goal.current_task_id).toBeNull();
    expect(screen.queryByTestId('task-prompt')).toBeNull();
    expect(window.location.search).toBe(`?goal_id=${encodeURIComponent(goalId)}`);

    backend.completeRun(goalId, createRunId);
    await screen.findByTestId('task-prompt', undefined, { timeout: 3000 });
    expect(screen.getByTestId('task-prompt').textContent).toContain('损失怎样变化');
    const runGets = backend.calls.filter(
      (c) => c.path === `/v1/goals/${goalId}/runs/${createRunId}`,
    );
    expect(runGets.length).toBeGreaterThanOrEqual(1);
    expect(goal.revision).toBe(2);
  });

  it('交卷 202 后轮询期间刷新页面：不重交卷、不重评分，恢复轮询并在终态后重读快照', async () => {
    const backend = new ReplayBackend();
    const api = new LearningApi(backend.fetch);
    const user = userEvent.setup();
    const goalId = backend.seedReadyGoal();
    seedSession(goalId);

    const first = renderApp(api);
    await screen.findByTestId('task-prompt');
    await user.click(screen.getByRole('radio', { name: /减小/ }));
    await user.type(screen.getByLabelText('你的理由与解释'), '目标词概率降低时，交叉熵损失的推理理由。');
    await user.click(screen.getByRole('button', { name: '提交作答' }));

    await waitFor(() => expect(eventPosts(backend, goalId).length).toBe(1));
    expect(screen.getAllByText(/回答已保存，正在核对/).length).toBeGreaterThan(0);

    // worker 尚未处理完成即刷新（卸载并重新挂载整个应用）。
    first.unmount();
    const callsBeforeRefresh = backend.calls.length;
    renderApp(api);
    await screen.findByTestId('submission-result');
    await new Promise((r) => setTimeout(r, 90));

    const callsAfterRefresh = backend.calls.slice(callsBeforeRefresh);
    expect(callsAfterRefresh.length).toBeGreaterThan(0);
    expect(callsAfterRefresh.every((c) => c.method === 'GET')).toBe(true);
    expect(eventPosts(backend, goalId).length).toBe(1);
    expect(backend.goals.get(goalId)!.attempts.length).toBe(1);

    const submitRun = Array.from(backend.goals.get(goalId)!.runs.values()).find(
      (r) => r.kind === 'submit',
    )!;
    expect(
      backend.calls.some((c) => c.path === `/v1/goals/${goalId}/runs/${submitRun.run_id}`),
    ).toBe(true);
    backend.completeRun(goalId, submitRun.run_id, { classification: 'pending' });
    await screen.findAllByText(/程序核对完成/, undefined, { timeout: 3000 });
    expect(eventPosts(backend, goalId).length).toBe(1);
    expect(backend.goals.get(goalId)!.attempts.length).toBe(1);
  });

  it('刷新发生在 202 返回前（sending 记录遗留）也不自动重发，用户确认原幂等键只记一条', async () => {
    const backend = new ReplayBackend();
    let holdResponse: (() => void) | null = null;
    let firstSubmit = true;
    const slowFetch: FetchLike = async (input, init) => {
      const body = typeof init?.body === 'string' ? JSON.parse(init.body) : null;
      if (init?.method === 'POST' && body?.type === 'submit' && firstSubmit) {
        firstSubmit = false;
        await new Promise<void>((resolve) => {
          holdResponse = resolve;
        });
      }
      return backend.fetch(input, init);
    };
    const api = new LearningApi(slowFetch);
    const user = userEvent.setup();
    const goalId = backend.seedReadyGoal();
    seedSession(goalId);

    const first = renderApp(api);
    await screen.findByTestId('task-prompt');
    await user.click(screen.getByRole('radio', { name: /增大/ }));
    await user.type(screen.getByLabelText('你的理由与解释'), '刷新前已经写好但还没收到 202 的理由。');
    await user.click(screen.getByRole('button', { name: '提交作答' }));

    // 请求仍在途（sessionStorage 记录 state=sending），直接卸载模拟刷新。
    await waitFor(() => expect(holdResponse).not.toBeNull());
    first.unmount();
    holdResponse!();

    renderApp(api);
    await screen.findAllByText(/结果尚未确认/);
    // 放行旧的在途请求后，它到达服务端记为第 1 次；刷新后的新页面不会自动发起第 2 次 POST。
    await waitFor(() => expect(eventPosts(backend, goalId).length).toBe(1));
    await new Promise((r) => setTimeout(r, 90));
    expect(eventPosts(backend, goalId).length).toBe(1);
    expect(backend.goals.get(goalId)!.attempts.length).toBe(1);

    await user.click(screen.getByRole('button', { name: '用原幂等键确认发送' }));
    await waitFor(() =>
      expect(screen.queryByRole('button', { name: '用原幂等键确认发送' })).toBeNull(),
    );
    const allPosts = eventPosts(backend, goalId);
    expect(allPosts.length).toBe(2);
    expect(allPosts[0]!.body).toEqual(allPosts[1]!.body);
    expect(backend.goals.get(goalId)!.attempts.length).toBe(1);
    expect(backend.goals.get(goalId)!.attempts[0]!.text).toBe(
      '刷新前已经写好但还没收到 202 的理由。',
    );
  });

  it('网络异常但服务端已入库时不自动重发；用户确认沿用原 event_id 且服务端只记一条', async () => {
    const backend = new ReplayBackend();
    let dropResponseOnce = true;
    const flakyFetch: FetchLike = async (input, init) => {
      const body = typeof init?.body === 'string' ? JSON.parse(init.body) : null;
      if (init?.method === 'POST' && body?.type === 'submit' && dropResponseOnce) {
        dropResponseOnce = false;
        await backend.fetch(input, init);
        throw new TypeError('Failed to fetch');
      }
      return backend.fetch(input, init);
    };
    const api = new LearningApi(flakyFetch);
    const user = userEvent.setup();
    const goalId = backend.seedReadyGoal();
    const taskId = backend.goals.get(goalId)!.current_task_id!;
    seedSession(goalId);

    renderApp(api);
    await screen.findByTestId('task-prompt');
    await user.click(screen.getByRole('radio', { name: /增大/ }));
    await user.type(screen.getByLabelText('你的理由与解释'), '提交后断网但服务端已收到的理由。');
    await user.click(screen.getByRole('button', { name: '提交作答' }));

    await screen.findByText(/结果尚未确认/);
    await new Promise((r) => setTimeout(r, 80));
    expect(eventPosts(backend, goalId).length).toBe(1);
    expect(backend.goals.get(goalId)!.attempts.length).toBe(1);
    expect(sessionStorage.getItem(`swa.unsavedDraft:${goalId}:${taskId}`)).toBeTruthy();

    await user.click(screen.getByRole('button', { name: '用原幂等键确认发送' }));
    await waitFor(() =>
      expect(screen.queryByRole('button', { name: '用原幂等键确认发送' })).toBeNull(),
    );

    const posts = eventPosts(backend, goalId);
    expect(posts.length).toBe(2);
    expect(posts[0]!.body).toEqual(posts[1]!.body);
    expect(backend.goals.get(goalId)!.attempts.length).toBe(1);
    await waitFor(() =>
      expect(screen.getByTestId('draft-status-text')).toHaveTextContent('原答已提交并保存'),
    );
    expect(sessionStorage.getItem(`swa.unsavedDraft:${goalId}:${taskId}`)).toBeNull();
  });

  it('换题后不把旧答案带入新题；当前题未确认本地草稿刷新后恢复', async () => {
    const backend = new ReplayBackend();
    const api = new LearningApi(backend.fetch);
    const user = userEvent.setup();
    const goalId = backend.seedReadyGoal();
    seedSession(goalId);

    const first = renderApp(api);
    const answer = (await screen.findByLabelText('你的理由与解释')) as HTMLTextAreaElement;
    await user.click(screen.getByRole('radio', { name: /减小/ }));
    await user.type(answer, '这是第一题的完整作答理由');
    await user.click(screen.getByRole('button', { name: '提交作答' }));

    await waitFor(() => expect(activeRunsOf(backend, goalId).length).toBe(1));
    const submitRun = activeRunsOf(backend, goalId)[0]!;
    backend.completeRun(goalId, submitRun.run_id, {
      classification: 'assisted',
      switchToNewTask: true,
    });

    await waitFor(() => expect(answerValue()).toBe(''), { timeout: 3000 });
    expect(screen.getByText('这是第一题的完整作答理由')).toBeInTheDocument();
    expect(screen.getByText(/属于先前题面/)).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText('你的理由与解释'), {
      target: { value: '新题尚未确认发送的本地草稿文字' },
    });
    const newTaskId = backend.goals.get(goalId)!.current_task_id!;
    expect(sessionStorage.getItem(`swa.unsavedDraft:${goalId}:${newTaskId}`)).toBeTruthy();

    first.unmount();
    renderApp(api);
    await waitFor(() =>
      expect(answerValue()).toBe('新题尚未确认发送的本地草稿文字'),
    );
    expect(answerValue()).not.toContain('这是第一题');
  });

  it('同题 independent + teach 已确认原答不显示未保存，刷新保持且仅用户点击才换题', async () => {
    const backend = new ReplayBackend();
    backend.mode = 'live';
    const api = new LearningApi(backend.fetch);
    const user = userEvent.setup();
    const goalId = backend.seedReadyGoal();
    const original = '目标概率增大，所以负对数损失减小，这是本次提交原答。';
    seedSession(goalId);

    const first = renderApp(api);
    await screen.findByTestId('task-prompt');
    const taskId = backend.goals.get(goalId)!.current_task_id!;
    await user.click(screen.getByRole('radio', { name: /减小/ }));
    await user.type(screen.getByLabelText('你的理由与解释'), original);
    await user.click(screen.getByRole('button', { name: '提交作答' }));

    await waitFor(() => expect(eventPosts(backend, goalId).length).toBe(1));
    await waitFor(() =>
      expect(screen.getByTestId('draft-status-text')).toHaveTextContent('原答已提交并保存'),
    );
    expect(answerValue()).toBe(original);
    expect(sessionStorage.getItem(`swa.unsavedDraft:${goalId}:${taskId}`)).toBeNull();
    expect(eventPosts(backend, goalId).filter((c) => c.body?.type === 'ask')).toHaveLength(0);

    const submitRun = activeRunsOf(backend, goalId).find((r) => r.kind === 'submit')!;
    await act(async () => {
      backend.completeRun(goalId, submitRun.run_id, {
        classification: 'independent',
        switchToNewTask: false,
        message: '导师先讲解：目标概率越高，负对数损失越小。',
      });
    });
    await screen.findByTestId('independent-next-step');
    expect(backend.goals.get(goalId)!.current_task_id).toBe(taskId);
    expect(screen.getByTestId('draft-status-text')).toHaveTextContent('原答已提交并保存');
    expect(eventPosts(backend, goalId).filter((c) => c.body?.type === 'ask')).toHaveLength(0);

    first.unmount();
    renderApp(api);
    await screen.findByTestId('independent-next-step');
    expect(answerValue()).toBe(original);
    expect(screen.getByTestId('draft-status-text')).toHaveTextContent('原答已提交并保存');
    expect(sessionStorage.getItem(`swa.unsavedDraft:${goalId}:${taskId}`)).toBeNull();
    expect(backend.goals.get(goalId)!.attempts).toHaveLength(1);
    expect(eventPosts(backend, goalId).filter((c) => c.body?.type === 'submit')).toHaveLength(1);
    expect(screen.queryByRole('button', { name: '换一道 K1 题' })).toBeNull();

    const nextButton = screen.getByRole('button', { name: '继续：换一道 K1 题' });
    for (let i = 0; i < 3; i += 1) {
      fireEvent.click(nextButton);
      fireEvent.click(nextButton);
    }
    await waitFor(() =>
      expect(eventPosts(backend, goalId).filter((c) => c.body?.type === 'ask')).toHaveLength(1),
    );

    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 90));
    });
    fireEvent.click(nextButton);
    fireEvent.click(nextButton);
    fireEvent.change(screen.getByLabelText('随时打断，向导师提问'), {
      target: { value: '排队期间试图发送的另一个问题' },
    });
    fireEvent.submit(screen.getByRole('form', { name: '导师答疑表单' }));
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 90));
    });
    expect(eventPosts(backend, goalId).filter((c) => c.body?.type === 'ask')).toHaveLength(1);
    expect(nextButton).toBeDisabled();
    expect(nextButton).toBeDisabled();

    const askRun = activeRunsOf(backend, goalId).find((r) => r.kind === 'ask')!;
    await act(async () => {
      backend.completeRun(goalId, askRun.run_id, { switchToNewTask: true });
    });
    await waitFor(() => expect(backend.goals.get(goalId)!.current_task_id).not.toBe(taskId));
    await waitFor(() => expect(screen.queryByTestId('independent-next-step')).toBeNull());
    expect(eventPosts(backend, goalId).filter((c) => c.body?.type === 'ask')).toHaveLength(1);
  });

  it('换题请求明确失败且没有活跃运行时允许用户重试', async () => {
    const backend = new ReplayBackend();
    backend.mode = 'live';
    let failNextAsk = true;
    let offlineAfterAcceptedAsk = false;
    let askAttempts = 0;
    const controlledFetch: FetchLike = async (input, init = {}) => {
      const body = typeof init.body === 'string' ? JSON.parse(init.body) : null;
      if (init.method === 'POST' && body?.type === 'ask') {
        askAttempts += 1;
        if (failNextAsk) {
          failNextAsk = false;
          return new Response(JSON.stringify({ detail: 'service_unavailable' }), {
            status: 503,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        const response = await backend.fetch(input, init);
        offlineAfterAcceptedAsk = true;
        return response;
      }
      if (offlineAfterAcceptedAsk && (init.method ?? 'GET') === 'GET') {
        throw new TypeError('snapshot and run polling temporarily unavailable after accepted ask');
      }
      return backend.fetch(input, init);
    };
    const api = new LearningApi(controlledFetch);
    const user = userEvent.setup();
    const goalId = backend.seedReadyGoal();
    seedSession(goalId);
    renderApp(api);
    await screen.findByTestId('task-prompt');
    await user.click(screen.getByRole('radio', { name: /减小/ }));
    await user.type(screen.getByLabelText('你的理由与解释'), '首次提问失败后需要保留的独立作答原答。');
    await user.click(screen.getByRole('button', { name: '提交作答' }));
    await waitFor(() => expect(eventPosts(backend, goalId)).toHaveLength(1));
    const submitRun = activeRunsOf(backend, goalId).find((r) => r.kind === 'submit')!;
    await act(async () => {
      backend.completeRun(goalId, submitRun.run_id, {
        classification: 'independent',
        switchToNewTask: false,
        message: '导师先讲解，之后可由用户换题。',
      });
    });
    await screen.findByTestId('independent-next-step');

    const nextButton = screen.getByRole('button', { name: '继续：换一道 K1 题' });
    await user.click(nextButton);
    await waitFor(() => expect(askAttempts).toBe(1));
    await waitFor(() => expect(nextButton).toBeEnabled());
    expect(activeRunsOf(backend, goalId).filter((r) => r.kind === 'ask')).toHaveLength(0);

    await user.click(nextButton);
    await waitFor(() => expect(askAttempts).toBe(2));
    await screen.findByText(/检测到网络请求异常/);
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 90));
    });
    expect(offlineAfterAcceptedAsk).toBe(true);
    expect(activeRunsOf(backend, goalId).filter((r) => r.kind === 'ask')).toHaveLength(1);
    expect(nextButton).toBeDisabled();
    await user.type(screen.getByLabelText('随时打断，向导师提问'), '快照失败窗口内绕过按钮的另一条提问');
    fireEvent.submit(screen.getByRole('form', { name: '导师答疑表单' }));
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 90));
    });
    expect(askAttempts).toBe(2);
  });

  it('交卷在途期间改写成的新输入不被已确认原答清理，刷新后仍恢复且不自动重交', async () => {
    const backend = new ReplayBackend();
    backend.mode = 'live';
    const api = new LearningApi(backend.fetch);
    const user = userEvent.setup();
    const goalId = backend.seedReadyGoal();
    const original = '这是已经提交并由服务端保存的原答。';
    const edited = '这是在交卷核对期间新写的未提交输入，刷新后必须保留。';
    seedSession(goalId);

    const first = renderApp(api);
    await screen.findByTestId('task-prompt');
    const taskId = backend.goals.get(goalId)!.current_task_id!;
    await user.click(screen.getByRole('radio', { name: /减小/ }));
    await user.type(screen.getByLabelText('你的理由与解释'), original);
    await user.click(screen.getByRole('button', { name: '提交作答' }));
    await waitFor(() =>
      expect(screen.getByTestId('draft-status-text')).toHaveTextContent('原答已提交并保存'),
    );

    fireEvent.change(screen.getByLabelText('你的理由与解释'), { target: { value: edited } });
    expect(sessionStorage.getItem(`swa.unsavedDraft:${goalId}:${taskId}`)).toContain(edited);
    const submitRun = activeRunsOf(backend, goalId).find((r) => r.kind === 'submit')!;
    backend.completeRun(goalId, submitRun.run_id, {
      classification: 'independent',
      switchToNewTask: false,
      message: '导师先讲解，当前题保持不变。',
    });

    await screen.findByTestId('independent-next-step');
    expect(answerValue()).toBe(edited);
    expect(screen.getByTestId('draft-status-text')).toHaveTextContent('有未保存更改');
    expect(sessionStorage.getItem(`swa.unsavedDraft:${goalId}:${taskId}`)).toContain(edited);

    first.unmount();
    renderApp(api);
    await waitFor(() => expect(answerValue()).toBe(edited));
    expect(screen.getByTestId('draft-status-text')).toHaveTextContent('有未保存更改');
    expect(sessionStorage.getItem(`swa.unsavedDraft:${goalId}:${taskId}`)).toContain(edited);
    expect(backend.goals.get(goalId)!.attempts).toHaveLength(1);
    expect(eventPosts(backend, goalId).filter((c) => c.body?.type === 'submit')).toHaveLength(1);
  });

  it('已确认原答后的干净槽在外部推进草稿版本后采纳服务端草稿并使用新版本保存', async () => {
    const backend = new ReplayBackend();
    backend.mode = 'live';
    const api = new LearningApi(backend.fetch);
    const user = userEvent.setup();
    const goalId = backend.seedReadyGoal();
    const original = '已确认原答，随后另一设备保存不同草稿。';
    const serverDraft = '设备 2 显式保存的新草稿，服务端版本为 1。';
    seedSession(goalId);

    renderApp(api);
    await screen.findByTestId('task-prompt');
    const taskId = backend.goals.get(goalId)!.current_task_id!;
    await user.click(screen.getByRole('radio', { name: /减小/ }));
    await user.type(screen.getByLabelText('你的理由与解释'), original);
    await user.click(screen.getByRole('button', { name: '提交作答' }));
    await waitFor(() =>
      expect(screen.getByTestId('draft-status-text')).toHaveTextContent('原答已提交并保存'),
    );

    backend.simulateOtherClientDraft(goalId, serverDraft);
    await user.click(screen.getByRole('button', { name: '刷新快照' }));
    await waitFor(() => expect(answerValue()).toBe(serverDraft));
    expect(screen.getByTestId('draft-status-text')).toHaveTextContent('草稿已同步（版本 1）');
    expect(screen.queryByTestId('draft-conflict')).toBeNull();
    expect(sessionStorage.getItem(`swa.unsavedDraft:${goalId}:${taskId}`)).toBeNull();

    fireEvent.change(screen.getByLabelText('你的理由与解释'), {
      target: { value: '设备 1 基于服务端版本 1 再编辑的草稿。' },
    });
    await user.click(screen.getByRole('button', { name: '保存草稿' }));
    await screen.findByText(/草稿已保存（草稿版本 2）/);
    expect(backend.putDraftCalls()).toHaveLength(1);
    expect(backend.putDraftCalls()[0]!.body!.draft_revision).toBe(1);
    expect(screen.queryByTestId('draft-conflict')).toBeNull();
  });

  it('已确认原答后的本地脏槽在外部推进草稿版本时保留新输入并显示冲突', async () => {
    const backend = new ReplayBackend();
    backend.mode = 'live';
    const api = new LearningApi(backend.fetch);
    const user = userEvent.setup();
    const goalId = backend.seedReadyGoal();
    const original = '已确认原答，本地随后继续改写。';
    const edited = '本地尚未保存的新输入，不能被原答确认分支覆盖。';
    const serverDraft = '另一设备同期显式保存的服务端草稿。';
    seedSession(goalId);

    renderApp(api);
    await screen.findByTestId('task-prompt');
    const taskId = backend.goals.get(goalId)!.current_task_id!;
    await user.click(screen.getByRole('radio', { name: /减小/ }));
    await user.type(screen.getByLabelText('你的理由与解释'), original);
    await user.click(screen.getByRole('button', { name: '提交作答' }));
    await waitFor(() =>
      expect(screen.getByTestId('draft-status-text')).toHaveTextContent('原答已提交并保存'),
    );

    fireEvent.change(screen.getByLabelText('你的理由与解释'), { target: { value: edited } });
    backend.simulateOtherClientDraft(goalId, serverDraft);
    await user.click(screen.getByRole('button', { name: '刷新快照' }));

    await screen.findByTestId('draft-conflict');
    expect(answerValue()).toBe(edited);
    expect(screen.getByTestId('draft-local-compare').textContent).toBe(edited);
    expect(screen.getByTestId('draft-server-compare').textContent).toBe(serverDraft);
    expect(screen.getByTestId('draft-status-text')).toHaveTextContent('草稿版本冲突');
    expect(sessionStorage.getItem(`swa.unsavedDraft:${goalId}:${taskId}`)).toContain(edited);
    expect(backend.putDraftCalls()).toHaveLength(0);
  });

  it('草稿版本不变时保持原答确认态且不发保存请求', async () => {
    const backend = new ReplayBackend();
    backend.mode = 'live';
    const api = new LearningApi(backend.fetch);
    const user = userEvent.setup();
    const goalId = backend.seedReadyGoal();
    const original = '版本不变的已确认原答。';
    seedSession(goalId);

    renderApp(api);
    await screen.findByTestId('task-prompt');
    const taskId = backend.goals.get(goalId)!.current_task_id!;
    await user.click(screen.getByRole('radio', { name: /减小/ }));
    await user.type(screen.getByLabelText('你的理由与解释'), original);
    await user.click(screen.getByRole('button', { name: '提交作答' }));
    await waitFor(() =>
      expect(screen.getByTestId('draft-status-text')).toHaveTextContent('原答已提交并保存'),
    );

    await user.click(screen.getByRole('button', { name: '刷新快照' }));
    await waitFor(() =>
      expect(screen.getByTestId('draft-status-text')).toHaveTextContent('原答已提交并保存'),
    );
    expect(answerValue()).toBe(original);
    expect(screen.queryByTestId('draft-conflict')).toBeNull();
    expect(sessionStorage.getItem(`swa.unsavedDraft:${goalId}:${taskId}`)).toBeNull();
    expect(backend.putDraftCalls()).toHaveLength(0);
  });

  it('409 草稿版本冲突保留两份文本、不自动重试，用户明确选择后按新版本保存或采用服务端', async () => {
    const backend = new ReplayBackend();
    const api = new LearningApi(backend.fetch);
    const user = userEvent.setup();
    const goalId = backend.seedReadyGoal();
    seedSession(goalId);

    renderApp(api);
    await screen.findByLabelText('你的理由与解释');
    await user.click(screen.getByRole('checkbox', { name: '自动保存草稿' }));
    await user.type(screen.getByLabelText('你的理由与解释'), '我的本地理由 A');

    backend.simulateOtherClientDraft(goalId, '另一设备草稿 B');
    await user.click(screen.getByRole('button', { name: '保存草稿' }));

    await screen.findByTestId('draft-conflict');
    expect(answerValue()).toBe('我的本地理由 A');
    expect(screen.getByTestId('draft-local-compare').textContent).toBe('我的本地理由 A');
    expect(screen.getByTestId('draft-server-compare').textContent).toBe('另一设备草稿 B');

    await new Promise((r) => setTimeout(r, 90));
    const putsAfter409 = backend.putDraftCalls();
    expect(putsAfter409.length).toBe(1);

    await user.click(
      screen.getByRole('button', { name: /保留我的文本并基于 v1 保存/ }),
    );
    await waitFor(() => expect(screen.queryByTestId('draft-conflict')).toBeNull());
    const putsNow = backend.putDraftCalls();
    expect(putsNow.length).toBe(2);
    expect(putsNow[1]!.body!.draft_revision).toBe(1);
    expect(putsNow[1]!.body!.event_id).not.toBe(putsNow[0]!.body!.event_id);
    expect(putsNow[1]!.body!.text).toBe('我的本地理由 A');
    expect(answerValue()).toBe('我的本地理由 A');

    // 第二轮冲突验证“采用服务端草稿”分支，不发出多余 PUT。
    backend.simulateOtherClientDraft(goalId, '服务端第三轮草稿 C');
    fireEvent.change(screen.getByLabelText('你的理由与解释'), {
      target: { value: '我的第二轮修改 D' },
    });
    await user.click(screen.getByRole('button', { name: '保存草稿' }));
    await screen.findByTestId('draft-conflict');
    expect(answerValue()).toBe('我的第二轮修改 D');
    expect(screen.getByTestId('draft-server-compare').textContent).toBe('服务端第三轮草稿 C');

    await user.click(screen.getByRole('button', { name: '采用服务端草稿' }));
    await waitFor(() => expect(answerValue()).toBe('服务端第三轮草稿 C'));
    expect(screen.queryByTestId('draft-conflict')).toBeNull();
    expect(backend.putDraftCalls().length).toBe(3);
  });

  it('提交 409 revision_conflict：自动只读重读快照、保留文本、不自动重交，用户明确重试用新事件号', async () => {
    const backend = new ReplayBackend();
    const api = new LearningApi(backend.fetch);
    const user = userEvent.setup();
    const goalId = backend.seedReadyGoal();
    const taskId = backend.goals.get(goalId)!.current_task_id!;
    seedSession(goalId);

    renderApp(api);
    await screen.findByTestId('task-prompt');
    await user.click(screen.getByRole('radio', { name: /减小/ }));
    await user.type(screen.getByLabelText('你的理由与解释'), '待提交的理由文本，遇到版本冲突后应保留');

    backend.bumpRevisionExternally(goalId);
    await user.click(screen.getByRole('button', { name: '提交作答' }));

    await screen.findByTestId('conflict-banner');
    expect(answerValue()).toBe('待提交的理由文本，遇到版本冲突后应保留');
    expect(backend.calls.filter((c) => c.method === 'GET' && c.path === `/v1/goals/${goalId}`).length).toBeGreaterThanOrEqual(2);
    await new Promise((r) => setTimeout(r, 90));
    expect(eventPosts(backend, goalId).length).toBe(1);
    expect(backend.goals.get(goalId)!.attempts.length).toBe(0);
    expect(sessionStorage.getItem(`swa.unsavedDraft:${goalId}:${taskId}`)).toBeTruthy();

    await user.click(screen.getByRole('button', { name: '按最新版本重试提交本题' }));
    await waitFor(() => expect(eventPosts(backend, goalId).length).toBe(2));
    const posts = eventPosts(backend, goalId);
    expect(posts[1]!.body!.event_id).not.toBe(posts[0]!.body!.event_id);
    expect(posts[1]!.body!.expected_learning_revision).toBeGreaterThan(
      posts[0]!.body!.expected_learning_revision as number,
    );
    expect((posts[1]!.body!.payload as { text: string }).text).toBe(
      '待提交的理由文本，遇到版本冲突后应保留',
    );
    await waitFor(() => expect(backend.goals.get(goalId)!.attempts.length).toBe(1));
    await waitFor(() =>
      expect(screen.getByTestId('draft-status-text')).toHaveTextContent('原答已提交并保存'),
    );
    expect(sessionStorage.getItem(`swa.unsavedDraft:${goalId}:${taskId}`)).toBeNull();
  });

  it('手机可达：活动 DOM 优先，导师与地图可展开且全程可作答不丢输入', async () => {
    const backend = new ReplayBackend();
    const api = new LearningApi(backend.fetch);
    const user = userEvent.setup();
    const goalId = backend.seedReadyGoal();
    seedSession(goalId);

    renderApp(api);
    const answer = (await screen.findByLabelText('你的理由与解释')) as HTMLTextAreaElement;
    const activity = document.getElementById('activity-panel')!;
    const tutor = document.getElementById('tutor-panel')!;
    const map = document.getElementById('map-panel')!;

    expect(activity.compareDocumentPosition(tutor) & Node.DOCUMENT_POSITION_FOLLOWING).not.toBe(0);
    expect(activity.compareDocumentPosition(map) & Node.DOCUMENT_POSITION_FOLLOWING).not.toBe(0);

    const tutorToggle = within(tutor).getByRole('button', { expanded: false });
    const mapToggle = within(map).getByRole('button', { expanded: false });
    expect(document.getElementById('tutor-region-body')!.classList.contains('mobile-collapsed')).toBe(true);
    expect(document.getElementById('map-region-body')!.classList.contains('mobile-collapsed')).toBe(true);
    expect(activity.classList.contains('mobile-collapsed')).toBe(false);

    await user.click(screen.getByRole('radio', { name: /增大/ }));
    await user.type(answer, '手机端正在作答的推理过程');
    await user.click(tutorToggle);
    expect(tutorToggle.getAttribute('aria-expanded')).toBe('true');
    expect(document.getElementById('tutor-region-body')!.classList.contains('mobile-collapsed')).toBe(false);

    await user.type(answer, '，继续补充');
    await user.click(mapToggle);
    expect(mapToggle.getAttribute('aria-expanded')).toBe('true');

    await user.click(tutorToggle);
    expect(document.getElementById('tutor-region-body')!.classList.contains('mobile-collapsed')).toBe(true);
    expect(answerValue()).toBe('手机端正在作答的推理过程，继续补充');

    await user.click(screen.getByRole('button', { name: '提交作答' }));
    await waitFor(() => expect(eventPosts(backend, goalId).length).toBe(1));
  });

  it('401 后保留文本并可重新输入 token 只读恢复', async () => {
    const backend = new ReplayBackend();
    const api = new LearningApi(backend.fetch);
    const user = userEvent.setup();
    const goalId = backend.seedReadyGoal();
    seedSession(goalId);

    renderApp(api);
    await screen.findByLabelText('你的理由与解释');
    await user.type(screen.getByLabelText('你的理由与解释'), '401 发生时未保存的草稿文字');

    backend.tokens = { 'test-only-token-alice-v2': 'u-alice' };
    await user.click(screen.getByRole('button', { name: '刷新快照' }));

    await screen.findByRole('alert');
    expect(answerValue()).toBe('401 发生时未保存的草稿文字');

    const tokenInput = screen.getByLabelText('本机身份 token');
    await user.type(tokenInput, 'test-only-token-alice-v2');
    await user.click(screen.getByRole('button', { name: '更新身份并只读重读' }));

    await waitFor(() => expect(screen.queryByRole('alert')).toBeNull());
    expect(answerValue()).toBe('401 发生时未保存的草稿文字');
    expect(eventPosts(backend, goalId).length).toBe(0);
  });

  it('404 打开不存在目标时给出提示，可继续打开真实目标', async () => {
    const backend = new ReplayBackend();
    const api = new LearningApi(backend.fetch);
    const user = userEvent.setup();
    seedSession();

    renderApp(api);
    await user.type(screen.getByLabelText('目标编号 goal_id'), 'g-does-not-exist');
    await user.click(screen.getByRole('button', { name: '打开并恢复' }));

    await screen.findByText('目标或记录不存在，或不属于当前身份（404）。');
    const realGoalId = backend.seedReadyGoal();
    await user.clear(screen.getByLabelText('目标编号 goal_id'));
    await user.type(screen.getByLabelText('目标编号 goal_id'), realGoalId);
    await user.click(screen.getByRole('button', { name: '打开并恢复' }));
    await screen.findByTestId('task-prompt');
  });

  it('无网时可继续输入与保留草稿，提交不发出；恢复网络只读拉快照不自动重交', async () => {
    const onlineSpy = vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(true);
    const backend = new ReplayBackend();
    const api = new LearningApi(backend.fetch);
    const user = userEvent.setup();
    const goalId = backend.seedReadyGoal();
    seedSession(goalId);

    renderApp(api);
    await screen.findByLabelText('你的理由与解释');

    onlineSpy.mockReturnValue(false);
    fireEvent(window, new Event('offline'));
    await screen.findByText('当前浏览器处于无网状态。');

    await user.click(screen.getByRole('radio', { name: /增大/ }));
    await user.type(screen.getByLabelText('你的理由与解释'), '断网期间继续写下的理由文本');
    expect(answerValue()).toBe('断网期间继续写下的理由文本');

    await user.click(screen.getByRole('button', { name: '提交作答' }));
    expect(eventPosts(backend, goalId).length).toBe(0);

    onlineSpy.mockReturnValue(true);
    fireEvent(window, new Event('online'));
    await waitFor(() =>
      expect(screen.queryByText('当前浏览器处于无网状态。')).toBeNull(),
    );
    expect(answerValue()).toBe('断网期间继续写下的理由文本');
    expect(eventPosts(backend, goalId).length).toBe(0);
    expect(backend.goals.get(goalId)!.attempts.length).toBe(0);
  });

  it('切换目标后旧目标的迟到快照响应被丢弃', async () => {
    const backend = new ReplayBackend();
    const g1 = backend.seedReadyGoal({ goalText: '第一个目标 G1', prompt: '第一题题面 G1' });
    const g2 = backend.seedReadyGoal({ goalText: '第二个目标 G2', prompt: '第二题题面 G2' });
    let releaseG1: (() => void) | null = null;

    const wrappedFetch: FetchLike = async (input, init) => {
      const url = new URL(String(input), 'http://127.0.0.1:5173');
      if (url.pathname === `/v1/goals/${g1}`) {
        await new Promise<void>((resolve) => {
          releaseG1 = resolve;
        });
      }
      return backend.fetch(input, init);
    };
    const api = new LearningApi(wrappedFetch);
    const user = userEvent.setup();
    seedSession();

    renderApp(api);
    await user.type(screen.getByLabelText('目标编号 goal_id'), g1);
    await user.click(screen.getByRole('button', { name: '打开并恢复' }));
    await waitFor(() => expect(releaseG1).not.toBeNull());

    await user.clear(screen.getByLabelText('目标编号 goal_id'));
    await user.type(screen.getByLabelText('目标编号 goal_id'), g2);
    await user.click(screen.getByRole('button', { name: '打开并恢复' }));
    await screen.findByRole('heading', { level: 1, name: '目标词概率与训练损失' });
    expect(screen.getByTestId('task-prompt').textContent).toBe('第二题题面 G2');

    releaseG1!();
    await new Promise((r) => setTimeout(r, 80));
    expect(screen.getByTestId('task-prompt').textContent).toBe('第二题题面 G2');
    expect(screen.queryByText('第一题题面 G1')).toBeNull();
    expect(window.location.search).toBe(`?goal_id=${g2}`);
  });

  it('公开讲解 teach、帮助 help 与答疑 ask 接真实接口并只渲染服务端文本', async () => {
    const backend = new ReplayBackend();
    const api = new LearningApi(backend.fetch);
    const user = userEvent.setup();
    const goalId = backend.seedReadyGoal({
      taskKind: 'teach',
      prompt: '这是服务端返回的公开讲解正文：L = -ln(p)。',
    });
    seedSession(goalId);

    renderApp(api);
    await screen.findByText('这是服务端返回的公开讲解正文：L = -ln(p)。');
    expect(screen.queryByLabelText('你的理由与解释')).toBeNull();

    await user.click(screen.getByRole('button', { name: '请出一道 K1 题检验我' }));
    await waitFor(() => expect(activeRunsOf(backend, goalId).length).toBe(1));
    const askRun = activeRunsOf(backend, goalId)[0]!;
    expect(backend.calls.filter((c) => c.path === `/v1/goals/${goalId}/events`).slice(-1)[0]!.body!.type).toBe('ask');
    backend.completeRun(goalId, askRun.run_id, {
      switchToNewTask: true,
      message: '请完成这道新的 K1 检验题。',
    });
    await screen.findByLabelText('你的理由与解释', undefined, { timeout: 3000 });

    await user.click(screen.getByRole('button', { name: '看提示' }));
    await waitFor(() => expect(activeRunsOf(backend, goalId).length).toBe(1));
    const helpRun = activeRunsOf(backend, goalId)[0]!;
    backend.completeRun(goalId, helpRun.run_id);
    await within(screen.getByTestId('activity-help')).findByText(/交叉熵损失写作/);
    expect(screen.getByTestId('activity-help')).toHaveTextContent('本题已使用帮助');

    await user.type(screen.getByLabelText('随时打断，向导师提问'), '为什么不比较最高概率那个词？');
    await user.click(screen.getByRole('button', { name: '发送问题' }));
    await waitFor(() => expect(activeRunsOf(backend, goalId).length).toBe(1));
    const lastPost = eventPosts(backend, goalId).slice(-1)[0]!.body as Record<string, unknown>;
    expect(lastPost.type).toBe('ask');
    expect(lastPost.task_id).toBeTruthy();
    await waitFor(() =>
      expect((screen.getByLabelText('随时打断，向导师提问') as HTMLTextAreaElement).value).toBe(''),
    );
    backend.completeRun(goalId, activeRunsOf(backend, goalId)[0]!.run_id, {
      message: '服务端答疑：先看目标词本身的概率，再看交叉熵公式。',
    });
    await screen.findAllByText('服务端答疑：先看目标词本身的概率，再看交叉熵公式。', undefined, {
      timeout: 3000,
    });
  });

  it('暂停/继续、更正原答与失败重试接真实事件并刷新服务端状态', async () => {
    const backend = new ReplayBackend();
    const api = new LearningApi(backend.fetch);
    const user = userEvent.setup();
    const goalId = backend.seedReadyGoal();
    seedSession(goalId);

    renderApp(api);
    await screen.findByTestId('task-prompt');

    // 暂停 → 状态 paused 且提交禁用 → 继续恢复 active。
    await user.click(screen.getAllByRole('button', { name: '暂停学习' })[0]!);
    await waitFor(() => expect(activeRunsOf(backend, goalId).length).toBe(1));
    backend.completeRun(goalId, activeRunsOf(backend, goalId)[0]!.run_id);
    await screen.findAllByText(/学习已暂停。/);
    await within(screen.getByTestId('activity-diagnostics')).findByText('学习版本 r4', undefined, { timeout: 3000 });
    expect(backend.goals.get(goalId)!.status).toBe('paused');

    await user.click(screen.getByRole('button', { name: '继续学习（resume）' }));
    await waitFor(() => expect(activeRunsOf(backend, goalId).length).toBe(1));
    backend.completeRun(goalId, activeRunsOf(backend, goalId)[0]!.run_id);
    await within(screen.getByTestId('activity-diagnostics')).findByText('学习版本 r6', undefined, { timeout: 3000 });
    await waitFor(() => expect(screen.queryByText(/学习已暂停。/)).toBeNull());

    // 先做一次提交得到 latest_attempt，再更正。
    await user.click(screen.getByRole('radio', { name: /增大/ }));
    await user.type(screen.getByLabelText('你的理由与解释'), '我先给一个原答理由，随后声明刚才是猜的');
    await user.click(screen.getByRole('button', { name: '提交作答' }));
    await waitFor(() => expect(activeRunsOf(backend, goalId).length).toBe(1));
    backend.completeRun(goalId, activeRunsOf(backend, goalId)[0]!.run_id, {
      switchToNewTask: false,
      classification: 'pending',
    });
    await screen.findAllByText(/程序核对完成/, undefined, { timeout: 3000 });
    await within(screen.getByTestId('activity-diagnostics')).findByText('学习版本 r8', undefined, { timeout: 3000 });
    await screen.findByRole('button', { name: '更正：刚才是猜的' }, { timeout: 3000 });
    await user.click(screen.getByRole('button', { name: '更正：刚才是猜的' }));
    await waitFor(() => expect(activeRunsOf(backend, goalId).length).toBe(1));
    const correctPost = eventPosts(backend, goalId).slice(-1)[0]!.body as Record<string, unknown>;
    expect(correctPost.type).toBe('correct');
    expect(correctPost.task_id).toBeUndefined();
    backend.completeRun(goalId, activeRunsOf(backend, goalId)[0]!.run_id);
    await screen.findByText('已更正撤回', undefined, { timeout: 3000 });
    expect(screen.getByText(/K1 进度状态：待复核/)).toBeInTheDocument();
  });

  it('失败运行产生 retryable_run 时可重试，旧运行不再自动重试', async () => {
    const backend = new ReplayBackend();
    const api = new LearningApi(backend.fetch);
    const user = userEvent.setup();
    const goalId = backend.seedReadyGoal();
    seedSession(goalId);

    renderApp(api);
    await screen.findByTestId('task-prompt');
    await user.type(screen.getByLabelText('随时打断，向导师提问'), '请解释为什么目标概率重要');
    await user.click(screen.getByRole('button', { name: '发送问题' }));
    await waitFor(() => expect(activeRunsOf(backend, goalId).length).toBe(1));
    const failedRun = activeRunsOf(backend, goalId)[0]!;
    backend.failRun(goalId, failedRun.run_id);

    await screen.findAllByText('本轮处理失败，进度已保存，可以重试。', undefined, { timeout: 3000 });
    await user.click(screen.getByRole('button', { name: '重试失败步骤' }));

    await waitFor(() => expect(eventPosts(backend, goalId).length).toBe(2));
    const retryBody = eventPosts(backend, goalId).slice(-1)[0]!.body as Record<string, unknown>;
    expect(retryBody.type).toBe('retry');
    expect((retryBody.payload as { failed_run_id: string }).failed_run_id).toBe(failedRun.run_id);

    await waitFor(() => expect(activeRunsOf(backend, goalId).length).toBe(1));
    const retryRun = activeRunsOf(backend, goalId)[0]!;
    expect(retryRun.run_id).not.toBe(failedRun.run_id);
    backend.completeRun(goalId, retryRun.run_id, { message: '重试后服务端已完成答疑。' });
    await screen.findAllByText('重试后服务端已完成答疑。', undefined, { timeout: 3000 });
    expect(screen.queryByRole('button', { name: '重试失败步骤' })).toBeNull();
  });

  it('显式清除 token 清空本应用 swa 会话缓存与控制器状态、取消迟到响应、清 URL goal_id，保留无关 sessionStorage 与可凭原身份恢复的服务端草稿', async () => {
    const backend = new ReplayBackend({
      [TOKEN]: 'u-alice',
      'test-only-token-bob': 'u-bob',
    });
    const goalId = backend.seedReadyGoal();

    let dropCreateOnce = true;
    let holdNextSnapshotGet = false;
    let getStarted = false;
    let releaseGet: (() => void) | null = null;
    const wrappedFetch: FetchLike = async (input, init) => {
      const url = new URL(String(input), 'http://127.0.0.1:5173');
      if (init?.method === 'POST' && url.pathname === '/v1/goals' && dropCreateOnce) {
        dropCreateOnce = false;
        throw new TypeError('Failed to fetch');
      }
      if (init?.method !== 'POST' && url.pathname === `/v1/goals/${goalId}` && holdNextSnapshotGet) {
        getStarted = true;
        await new Promise<void>((resolve) => {
          releaseGet = resolve;
        });
      }
      return backend.fetch(input, init);
    };
    const api = new LearningApi(wrappedFetch);
    const user = userEvent.setup();
    seedSession(goalId);

    renderApp(api);
    await screen.findByTestId('task-prompt');
    window.sessionStorage.setItem('other-app.keep', 'unrelated-session-value');

    // 服务端已确认草稿：清除身份后凭原 token 与 goal_id 恢复仍可读回。
    fireEvent.change(screen.getByLabelText('你的理由与解释'), {
      target: { value: '服务端已保存草稿的内容-可恢复' },
    });
    await user.click(screen.getByRole('button', { name: '保存草稿' }));
    await screen.findByText(/草稿已保存（草稿版本 1）/);

    // 打开目标切换面板，输入未归属新目标的正文并制造一次未确认创建。
    await user.click(screen.getByRole('button', { name: /新建或打开其他目标/ }));
    await user.type(screen.getByLabelText(/你的目标原话/), '旧身份未提交的新目标正文 ABC');
    await user.click(screen.getByRole('button', { name: '开始这项学习' }));
    await screen.findByRole('button', { name: '用原幂等键确认创建' });
    expect(window.sessionStorage.getItem('swa.newGoalText')).toContain('旧身份未提交的新目标正文 ABC');
    expect(window.sessionStorage.getItem('swa.unconfirmedCreate')).toBeTruthy();

    // 制造一个在途慢 GET，点击清除 token 后再放行响应，验证迟到响应被丢弃。
    holdNextSnapshotGet = true;
    await user.click(screen.getByRole('button', { name: '刷新快照' }));
    await waitFor(() => expect(getStarted).toBe(true));

    await user.click(screen.getByRole('button', { name: '清除 / 更换 token' }));
    holdNextSnapshotGet = false;
    await act(async () => {
      releaseGet?.();
      await new Promise((r) => setTimeout(r, 60));
    });

    const remainingSwaKeys = Object.keys(window.sessionStorage).filter((k) => k.startsWith('swa.'));
    expect(remainingSwaKeys).toEqual([]);
    expect(window.sessionStorage.getItem('other-app.keep')).toBe('unrelated-session-value');
    expect(window.location.search).toBe('');
    expect(screen.getByLabelText('本机身份 token')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '用原幂等键确认创建' })).toBeNull();
    expect(document.body.textContent).not.toContain('旧身份未提交的新目标正文 ABC');
    expect(document.body.textContent).not.toContain('服务端已保存草稿的内容-可恢复');

    // 第二身份进入：新目标正文框为空，无未确认创建重发入口；直接打开他人目标返回 404。
    await user.type(screen.getByLabelText('本机身份 token'), 'test-only-token-bob');
    await user.click(screen.getByRole('button', { name: '使用此身份进入工作台' }));
    const newGoalForBob = (await screen.findByLabelText(/你的目标原话/)) as HTMLTextAreaElement;
    expect(newGoalForBob.value).toBe(DEFAULT_K1_GOAL);
    expect(screen.queryByRole('button', { name: '用原幂等键确认创建' })).toBeNull();
    await user.type(screen.getByLabelText('目标编号 goal_id'), goalId);
    await user.click(screen.getByRole('button', { name: '打开并恢复' }));
    await screen.findByText('目标或记录不存在，或不属于当前身份（404）。');
    expect(backend.goals.size).toBe(1); // 未产生跨身份新建目标

    // 清掉第二身份，再用原 token 打开同一 goal_id：服务端已确认草稿从快照恢复。
    await user.click(screen.getByRole('button', { name: '清除 / 更换 token' }));
    await user.type(screen.getByLabelText('本机身份 token'), TOKEN);
    await user.click(screen.getByRole('button', { name: '使用此身份进入工作台' }));
    await user.type(await screen.findByLabelText('目标编号 goal_id'), goalId);
    await user.click(screen.getByRole('button', { name: '打开并恢复' }));
    await waitFor(() => expect(answerValue()).toBe('服务端已保存草稿的内容-可恢复'), {
      timeout: 3000,
    });
  });

  it('401 内联换 token 在归属验证前隐藏旧快照与待确认项；他人 token 404 不泄露不重发；同一人新 token GET 同目标成功保留未保存输入', async () => {
    const backend = new ReplayBackend({ [TOKEN]: 'u-alice' });
    const user = userEvent.setup();
    const goalId = backend.seedReadyGoal();

    let failAskResponse = true;
    const flakyFetch: FetchLike = async (input, init) => {
      const body = typeof init?.body === 'string' ? JSON.parse(init.body) : null;
      if (init?.method === 'POST' && body?.type === 'ask' && failAskResponse) {
        failAskResponse = false;
        await backend.fetch(input, init);
        throw new TypeError('Failed to fetch');
      }
      return backend.fetch(input, init);
    };
    const apiFlaky = new LearningApi(flakyFetch);
    seedSession(goalId);

    renderApp(apiFlaky);
    await screen.findByTestId('task-prompt');
    await user.type(screen.getByLabelText('你的理由与解释'), '本题未保存理由保留样本');
    await user.type(screen.getByLabelText('随时打断，向导师提问'), '未确认的旧提问正文');
    await user.click(screen.getByRole('button', { name: '发送问题' }));
    await screen.findByRole('button', { name: '用原幂等键确认发送' });
    expect(eventPosts(backend, goalId).length).toBe(1);

    await user.click(screen.getByRole('button', { name: /新建或打开其他目标/ }));
    await user.type(screen.getByLabelText(/你的目标原话/), '401 切换前未提交的新目标正文');
    expect(window.sessionStorage.getItem('swa.newGoalText')).toBeTruthy();

    backend.tokens = {
      'test-only-token-alice-2': 'u-alice',
      'test-only-token-bob': 'u-bob',
    };
    await user.click(screen.getByRole('button', { name: '刷新快照' }));
    await screen.findByText(/身份 token 无效或已失效/);

    // 归属验证前：旧快照、原答文本、待确认事件确认按钮、切换器正文均不显示。
    expect(screen.getByTestId('workbench-layout')).not.toBeVisible();
    expect(screen.getByTestId('workbench-body')).not.toBeVisible();
    expect(screen.getByLabelText('你的理由与解释')).not.toBeVisible();
    expect(screen.queryByLabelText(/你的目标原话/)).toBeNull();
    expect(screen.queryByRole('button', { name: '用原幂等键确认发送' })).toBeNull();
    expect(answerValue()).toBe('本题未保存理由保留样本');

    // 换他人 token：token 变更即清未归属正文与未确认创建；GET 同目标 404 后仍不显示/不重发旧记录。
    await user.type(screen.getByLabelText('本机身份 token'), 'test-only-token-bob');
    await user.click(screen.getByRole('button', { name: '更新身份并只读重读' }));
    await screen.findByText('目标或记录不存在，或不属于当前身份（404）。');

    expect(window.sessionStorage.getItem('swa.newGoalText')).toBeNull();
    expect(window.sessionStorage.getItem('swa.unconfirmedCreate')).toBeNull();
    expect(screen.queryByTestId('workbench-layout')).toBeNull();
    const bobNewGoal = screen.queryByLabelText(/你的目标原话/) as HTMLTextAreaElement | null;
    if (bobNewGoal) expect(bobNewGoal.value).toBe(DEFAULT_K1_GOAL);
    expect(screen.queryByRole('button', { name: '用原幂等键确认发送' })).toBeNull();
    expect(screen.queryByRole('button', { name: '用原幂等键确认创建' })).toBeNull();
    await new Promise((r) => setTimeout(r, 80));
    expect(eventPosts(backend, goalId).length).toBe(1); // 旧 ask 未被新身份重发

    // 换回同一人的有效新 token：GET 同目标成功后恢复快照并保留本题本地未保存输入。
    await user.type(screen.getByLabelText('本机身份 token'), 'test-only-token-alice-2');
    await user.click(screen.getByRole('button', { name: '更新身份并只读重读' }));
    await waitFor(() => expect(answerValue()).toBe('本题未保存理由保留样本'), { timeout: 3000 });
    expect(screen.getByLabelText('你的理由与解释')).toBeVisible();
    expect(screen.getByTestId('workbench-layout')).toBeVisible();
    expect(eventPosts(backend, goalId).length).toBe(1);
  });

  it('首次进入明确固定练习范围，自由目标原话只作记录且无关输入有提示', async () => {
    const backend = new ReplayBackend();
    const api = new LearningApi(backend.fetch);
    const user = userEvent.setup();

    renderApp(api);
    expect(screen.getByRole('heading', { name: '目标词概率与训练损失' })).toBeInTheDocument();
    expect(screen.getByText(/当前试用仅开放/)).toBeInTheDocument();

    await enterTokenThroughUi(user);
    const goalInput = screen.getByLabelText(/你的目标原话/) as HTMLTextAreaElement;
    expect(goalInput.value).toContain('目标词概率');
    expect(screen.getByRole('button', { name: '开始这项学习' })).toBeInTheDocument();

    await user.clear(goalInput);
    await user.type(goalInput, '我想学做咖啡拉花');
    expect(screen.getByText(/仍会进入固定主题/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '开始这项学习' })).toBeInTheDocument();
    expect(backend.calls.filter((call) => call.method === 'POST' && call.path === '/v1/goals')).toHaveLength(0);
  });

  it('提交受理后结果替代答题表单并在刷新后保持', async () => {
    const backend = new ReplayBackend();
    backend.mode = 'live';
    const api = new LearningApi(backend.fetch);
    const user = userEvent.setup();
    const goalId = backend.seedReadyGoal();
    const original = '目标词概率升高，交叉熵损失随之减小。';
    seedSession(goalId);

    const first = renderApp(api);
    await screen.findByTestId('task-prompt');
    await user.click(screen.getByRole('radio', { name: /减小/ }));
    await user.type(screen.getByLabelText('你的理由与解释'), original);
    await user.click(screen.getByRole('button', { name: '提交作答' }));
    await waitFor(() => expect(eventPosts(backend, goalId)).toHaveLength(1));

    expect(screen.getByTestId('submission-result')).toHaveTextContent('已交卷');
    expect(screen.getByTestId('submission-result')).toHaveTextContent('方向：减小');
    expect(screen.getByTestId('submission-result')).toHaveTextContent('理由已保存');
    expect(screen.queryByRole('form', { name: '作答表单' })).toBeNull();
    const originalRecord = within(screen.getByTestId('submission-result')).getByText(original);
    expect(originalRecord.closest('details')).not.toBeNull();
    expect(originalRecord.closest('details')!.open).toBe(false);

    first.unmount();
    const callsBeforeRefresh = backend.calls.length;
    renderApp(api);
    await screen.findByTestId('submission-result');
    expect(screen.queryByRole('form', { name: '作答表单' })).toBeNull();
    expect(backend.calls.slice(callsBeforeRefresh).every((call) => call.method === 'GET')).toBe(true);
    expect(backend.goals.get(goalId)!.attempts).toHaveLength(1);
  });

  it('按需展开帮助并清楚标记，求助后提交显示辅导结果且仅点击后请求复核', async () => {
    const backend = new ReplayBackend();
    backend.mode = 'live';
    const api = new LearningApi(backend.fetch);
    const user = userEvent.setup();
    const goalId = backend.seedReadyGoal();
    seedSession(goalId);

    renderApp(api);
    await screen.findByTestId('task-prompt');
    const help = screen.getByTestId('activity-help') as HTMLDetailsElement;
    expect(help.open).toBe(false);
    await user.click(within(help).getByText('需要帮助？查看提示与示例'));
    await user.click(within(help).getByRole('button', { name: '看提示' }));
    await waitFor(() => expect(activeRunsOf(backend, goalId)).toHaveLength(1));
    backend.completeRun(goalId, activeRunsOf(backend, goalId)[0]!.run_id);
    await within(help).findByText(/交叉熵损失写作/);
    expect(help).toHaveTextContent('本题已使用帮助');

    await user.click(screen.getByRole('radio', { name: /减小/ }));
    await user.type(screen.getByLabelText('你的理由与解释'), '目标词概率升高，交叉熵损失随之减小。');
    await user.click(screen.getByRole('button', { name: '提交作答' }));
    await waitFor(() => expect(eventPosts(backend, goalId).filter((call) => call.body?.type === 'submit')).toHaveLength(1));
    const submitRun = activeRunsOf(backend, goalId).find((run) => run.kind === 'submit')!;
    backend.completeRun(goalId, submitRun.run_id, {
      classification: 'assisted',
      switchToNewTask: false,
      message: '已保留有帮助的练习结果，下一步用新题复核。',
    });

    await screen.findByText('已交卷 · 辅导后表现');
    expect(screen.getByTestId('submission-result')).toHaveTextContent('本题有帮助记录');
    expect(eventPosts(backend, goalId).filter((call) => call.body?.type === 'ask')).toHaveLength(0);
    await user.click(screen.getByRole('button', { name: '继续：做一道复核题' }));
    await waitFor(() => expect(eventPosts(backend, goalId).filter((call) => call.body?.type === 'ask')).toHaveLength(1));
    const askRun = activeRunsOf(backend, goalId).find((run) => run.kind === 'ask')!;
    backend.completeRun(goalId, askRun.run_id, { switchToNewTask: true });
    await screen.findByRole('form', { name: '作答表单' });
    expect(screen.queryByTestId('submission-result')).toBeNull();
    expect(answerValue()).toBe('');
  });

  it('部分达到后结果与复核入口在刷新后保持，点击复核才发出请求', async () => {
    const backend = new ReplayBackend();
    backend.mode = 'live';
    const api = new LearningApi(backend.fetch);
    const user = userEvent.setup();
    const goalId = backend.seedReadyGoal();
    seedSession(goalId);

    const first = renderApp(api);
    await screen.findByTestId('task-prompt');
    await user.click(screen.getByRole('radio', { name: /减小/ }));
    await user.type(screen.getByLabelText('你的理由与解释'), '因为目标词概率变了。');
    await user.click(screen.getByRole('button', { name: '提交作答' }));
    await waitFor(() => expect(eventPosts(backend, goalId).filter((call) => call.body?.type === 'submit')).toHaveLength(1));
    const submitRun = activeRunsOf(backend, goalId).find((run) => run.kind === 'submit')!;
    backend.completeRun(goalId, submitRun.run_id, {
      classification: 'partial',
      switchToNewTask: false,
      message: '方向已记录，理由还需要说清概率与损失的关系。',
    });
    await screen.findByText('已交卷 · 部分达到');
    expect(screen.getByTestId('submission-result')).toHaveTextContent('方向：减小');
    expect(screen.getByTestId('submission-result')).toHaveTextContent('理由已保存');
    expect(screen.getByRole('button', { name: '继续：做一道复核题' })).toBeInTheDocument();

    first.unmount();
    renderApp(api);
    await screen.findByText('已交卷 · 部分达到');
    expect(eventPosts(backend, goalId).filter((call) => call.body?.type === 'ask')).toHaveLength(0);
    await user.click(screen.getByRole('button', { name: '继续：做一道复核题' }));
    await waitFor(() => expect(eventPosts(backend, goalId).filter((call) => call.body?.type === 'ask')).toHaveLength(1));
  });

  it('导师、地图和运行诊断按需展开，展开后不丢失作答输入', async () => {
    const backend = new ReplayBackend();
    const api = new LearningApi(backend.fetch);
    const user = userEvent.setup();
    const goalId = backend.seedReadyGoal();
    seedSession(goalId);

    renderApp(api);
    await screen.findByTestId('task-prompt');
    await user.type(screen.getByLabelText('你的理由与解释'), '折叠面板前后的未提交理由');
    const diagnostics = screen.getByTestId('activity-diagnostics') as HTMLDetailsElement;
    const records = screen.getByTestId('learning-records') as HTMLDetailsElement;
    expect(diagnostics.open).toBe(false);
    expect(records.open).toBe(false);
    expect(within(document.getElementById('tutor-panel')!).getByRole('button', { expanded: false })).toBeInTheDocument();
    expect(within(document.getElementById('map-panel')!).getByRole('button', { expanded: false })).toBeInTheDocument();

    await user.click(within(diagnostics).getByText('运行详情与学习设置'));
    await user.click(screen.getByRole('button', { name: '刷新快照' }));
    await waitFor(() => expect(answerValue()).toBe('折叠面板前后的未提交理由'));
    await user.click(within(document.getElementById('tutor-panel')!).getByRole('button', { expanded: false }));
    expect(screen.getByLabelText('随时打断，向导师提问')).toBeVisible();
    expect(answerValue()).toBe('折叠面板前后的未提交理由');
  });
});
