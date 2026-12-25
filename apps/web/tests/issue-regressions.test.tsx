import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { LearningApi } from '../src/api';
import { App } from '../src/App';
import { ReplayBackend } from './replayBackend';

const TOKEN = 'test-only-token-alice';

function renderApp(api: LearningApi) {
  return render(<App api={api} pollIntervalMs={25} draftDebounceMs={60_000} />);
}

function seedSession(goalId?: string) {
  window.sessionStorage.setItem('swa.sessionToken', TOKEN);
  if (goalId) window.history.replaceState(null, '', `/?goal_id=${encodeURIComponent(goalId)}`);
}

function eventPosts(backend: ReplayBackend, goalId: string) {
  return backend.calls.filter((c) => c.method === 'POST' && c.path === `/v1/goals/${goalId}/events`);
}

function activeRunsOf(backend: ReplayBackend, goalId: string) {
  return Array.from(backend.goals.get(goalId)!.runs.values()).filter(
    (r) => r.status === 'received' || r.status === 'running',
  );
}

function answerValue(): string {
  return (screen.getByLabelText('你的理由与解释') as HTMLTextAreaElement).value;
}

async function submitAnswer(user: ReturnType<typeof userEvent.setup>, directionName: RegExp, text: string) {
  await user.click(screen.getByRole('radio', { name: directionName }));
  await user.type(screen.getByLabelText('你的理由与解释'), text);
  await user.click(screen.getByRole('button', { name: '提交作答' }));
}

async function completeSubmitRun(
  backend: ReplayBackend,
  goalId: string,
  opts: Parameters<ReplayBackend['completeRun']>[2],
) {
  await waitFor(() =>
    expect(eventPosts(backend, goalId).filter((c) => c.body?.type === 'submit')).toHaveLength(
      (backend.goals.get(goalId)!.attempts?.length ?? 1),
    ),
  );
  const submitRun = activeRunsOf(backend, goalId).find((r) => r.kind === 'submit')!;
  await act(async () => {
    backend.completeRun(goalId, submitRun.run_id, opts);
  });
}

async function clickAndCompleteNext(backend: ReplayBackend, goalId: string, user: ReturnType<typeof userEvent.setup>, btnName: string) {
  await user.click(screen.getByRole('button', { name: btnName }));
  await waitFor(() =>
    expect(eventPosts(backend, goalId).filter((c) => c.body?.type === 'ask')).toHaveLength(1),
  );
  const askRun = activeRunsOf(backend, goalId).find((r) => r.kind === 'ask');
  expect(askRun).toBeTruthy();
  if (askRun && (askRun.status === 'received' || askRun.status === 'running')) {
    await act(async () => {
      backend.completeRun(goalId, askRun.run_id);
    });
  }
}


describe('Issues #2/#3/#4/#8 核心换题与复核语义回归（契约测试替身）', () => {
  it('#2 Replay 首题答对后待核结果说明边界并提供可推进主操作，点击后进入新复核题', async () => {
    const backend = new ReplayBackend();
    backend.mode = 'replay';
    const api = new LearningApi(backend.fetch);
    const user = userEvent.setup();
    const goalId = backend.seedReadyGoal();
    seedSession(goalId);

    renderApp(api);
    await screen.findByTestId('task-prompt');
    const t1 = backend.goals.get(goalId)!.current_task_id!;
    await submitAnswer(user, /减小/, '目标词概率上升，负对数损失减小。');
    await completeSubmitRun(backend, goalId, {
      classification: 'pending',
      switchToNewTask: false,
      message:
        '（回放评分替身，非真实模型评分，不授予掌握）程序核对：损失方向判断一致。理由项在 P1 回放中暂缓判定，暂不授予掌握结论。',
    });

    await screen.findByText('已交卷 · 待核');
    const result = screen.getByTestId('submission-result');
    expect(result).not.toHaveTextContent('服务端尚未给出本题结论');
    expect(result).toHaveTextContent('待核');
    expect(screen.queryByRole('button', { name: '刷新评估结果' })).toBeNull();
    const nextBtn = screen.getByRole('button', { name: '继续：做一道复核题' });
    expect(nextBtn).toBeEnabled();

    const asksBefore = eventPosts(backend, goalId).filter((c) => c.body?.type === 'ask');
    expect(asksBefore).toHaveLength(0);
    await user.click(nextBtn);
    await waitFor(() =>
      expect(eventPosts(backend, goalId).filter((c) => c.body?.type === 'ask')).toHaveLength(1),
    );
    const lastAsk = eventPosts(backend, goalId).filter((c) => c.body?.type === 'ask')[0]!;
    const askRun2 = activeRunsOf(backend, goalId).find((r) => r.kind === 'ask')!;
    await act(async () => {
      backend.completeRun(goalId, askRun2.run_id);
    });
    expect(lastAsk.body!.type).toBe('ask');
    expect((lastAsk.body!.payload as Record<string, unknown>).intent).toBe('recheck');

    await screen.findByRole('form', { name: '作答表单' });
    const goal = backend.goals.get(goalId)!;
    expect(goal.current_task_id).not.toBe(t1);
    expect(goal.tasks.find((t) => t.id === goal.current_task_id)!.purpose).toBe('recheck');
    expect(answerValue()).toBe('');
    expect(eventPosts(backend, goalId).filter((c) => c.body?.type === 'submit')).toHaveLength(1);
  });

  it('#3 Replay 复核按钮发送显式复核意图、进入独立新复核题且不新增帮助记录', async () => {
    const backend = new ReplayBackend();
    backend.mode = 'replay';
    const api = new LearningApi(backend.fetch);
    const user = userEvent.setup();
    const goalId = backend.seedReadyGoal();
    seedSession(goalId);

    renderApp(api);
    await screen.findByTestId('task-prompt');
    const t1 = backend.goals.get(goalId)!.current_task_id!;
    await submitAnswer(user, /增大/, '第一次方向判断错误的部分达到作答。');
    await completeSubmitRun(backend, goalId, {
      classification: 'partial',
      switchToNewTask: false,
      message: '（回放评分替身）方向判断不一致，可用新题复核。',
    });

    await screen.findByText('已交卷 · 部分达到');
    await clickAndCompleteNext(backend, goalId, user, '继续：做一道复核题');

    await screen.findByRole('form', { name: '作答表单' });
    const g = backend.goals.get(goalId)!;
    expect(g.current_task_id).not.toBe(t1);
    const newTask = g.tasks.find((t) => t.id === g.current_task_id)!;
    expect(newTask.purpose).toBe('recheck');
    expect(newTask.helps).toHaveLength(0);
    expect(answerValue()).toBe('');
    expect(screen.getByRole('radio', { name: /减小/ })).not.toBeChecked();

    const askCalls = eventPosts(backend, goalId).filter((c) => c.body?.type === 'ask');
    expect(askCalls).toHaveLength(1);
    expect((askCalls[0]!.body!.payload as Record<string, unknown>).intent).toBe('recheck');
    expect(eventPosts(backend, goalId).filter((c) => c.body?.type === 'help')).toHaveLength(0);

    await submitAnswer(user, /减小/, '新题独立理由：概率上升，交叉熵损失下降。');
    await waitFor(() =>
      expect(eventPosts(backend, goalId).filter((c) => c.body?.type === 'submit')).toHaveLength(2),
    );
    expect(g.attempts).toHaveLength(2);
    expect(g.attempts[1]!.help_state).toBe('none');
  });

  it('#4 Live 待核结果准确说明已有结论而非尚未给出结论，主操作可推进到干净复核题', async () => {
    const backend = new ReplayBackend();
    backend.mode = 'live';
    const api = new LearningApi(backend.fetch);
    const user = userEvent.setup();
    const goalId = backend.seedReadyGoal();
    seedSession(goalId);

    renderApp(api);
    await screen.findByTestId('task-prompt');
    const t1 = backend.goals.get(goalId)!.current_task_id!;
    await submitAnswer(user, /减小/, '概率变大损失变小。');
    await completeSubmitRun(backend, goalId, {
      classification: 'pending',
      switchToNewTask: false,
      message: '请补充说明目标概率与负对数损失的关系，再检验一次。',
    });

    await screen.findByText('已交卷 · 待核');
    const result = screen.getByTestId('submission-result');
    expect(result).not.toHaveTextContent('服务端尚未给出本题结论');
    expect(result).toHaveTextContent('待核');
    expect(screen.queryByRole('button', { name: '刷新评估结果' })).toBeNull();
    const btn = screen.getByRole('button', { name: '继续：做一道复核题' });
    expect(btn).toBeEnabled();
    expect(eventPosts(backend, goalId).filter((c) => c.body?.type === 'ask')).toHaveLength(0);

    await user.click(btn);
    await waitFor(() =>
      expect(eventPosts(backend, goalId).filter((c) => c.body?.type === 'ask')).toHaveLength(1),
    );
    const askRun4 = activeRunsOf(backend, goalId).find((r) => r.kind === 'ask')!;
    await act(async () => {
      backend.completeRun(goalId, askRun4.run_id);
    });
    const askBody = eventPosts(backend, goalId).find((c) => c.body?.type === 'ask')!.body!;
    expect((askBody.payload as Record<string, unknown>).intent).toBe('recheck');

    await screen.findByRole('form', { name: '作答表单' });
    const g = backend.goals.get(goalId)!;
    expect(g.current_task_id).not.toBe(t1);
    expect(g.tasks.find((t) => t.id === g.current_task_id)!.purpose).toBe('recheck');
    expect(answerValue()).toBe('');
    expect(g.tasks.find((t) => t.id === g.current_task_id)!.helps).toHaveLength(0);
    expect(eventPosts(backend, goalId).filter((c) => c.body?.type === 'submit')).toHaveLength(1);
  });

  it('#8 复核意图在辅导后、部分达到与待复核下一律得到复核题标签/标题；独立换题得到巩固练习', async () => {
    const cases = [
      { classification: 'assisted' as const, btnName: '继续：做一道复核题', expectedPurpose: 'recheck', expectedLabel: '复核题', expectedHeading: '复核检验题', intent: 'recheck' },
      { classification: 'partial' as const, btnName: '继续：做一道复核题', expectedPurpose: 'recheck', expectedLabel: '复核题', expectedHeading: '复核检验题', intent: 'recheck' },
      { classification: 'review' as const, btnName: '继续：做一道复核题', expectedPurpose: 'recheck', expectedLabel: '复核题', expectedHeading: '复核检验题', intent: 'recheck' },
      { classification: 'independent' as const, btnName: '继续：换一道 K1 题', expectedPurpose: 'followup', expectedLabel: '巩固练习', expectedHeading: '本轮 K1 题面', intent: 'advance' },
    ];

    for (const c of cases) {
      const backend = new ReplayBackend();
      backend.mode = 'live';
      const api = new LearningApi(backend.fetch);
      const user = userEvent.setup();
      const goalId = backend.seedReadyGoal();
      seedSession(goalId);

      const view = renderApp(api);
      await screen.findByTestId('task-prompt');
      await submitAnswer(user, /减小/, `分类 ${c.classification} 的原答理由文本。`);
      await completeSubmitRun(backend, goalId, {
        classification: c.classification,
        switchToNewTask: false,
        message: '结果说明，点击按钮后再安排新题。',
      });

      await screen.findByRole('button', { name: c.btnName });
      expect(eventPosts(backend, goalId).filter((p) => p.body?.type === 'ask')).toHaveLength(0);
      await clickAndCompleteNext(backend, goalId, user, c.btnName);

      await screen.findByRole('form', { name: '作答表单' });
      const g = backend.goals.get(goalId)!;
      const newTask = g.tasks.find((t) => t.id === g.current_task_id)!;
      expect(newTask.purpose).toBe(c.expectedPurpose);
      expect(newTask.helps).toHaveLength(0);
      const asks = eventPosts(backend, goalId).filter((p) => p.body?.type === 'ask');
      expect(asks).toHaveLength(1);
      expect((asks[0]!.body!.payload as Record<string, unknown>).intent).toBe(c.intent);
      const activity = document.getElementById('activity-panel')!;
      expect(activity).toHaveTextContent(c.expectedLabel);
      if (c.expectedPurpose === 'recheck') {
        expect(activity).toHaveTextContent('复核任务');
      }
      expect(screen.getByRole('heading', { name: c.expectedHeading })).toBeInTheDocument();
      view.unmount();
    }
  });

});
