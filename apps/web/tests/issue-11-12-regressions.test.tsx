import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { LearningApi } from '../src/api';
import { App } from '../src/App';
import { previousAttemptFeedbackText } from '../src/controller';
import { helpStateLabel } from '../src/labels';
import type { GoalSnapshot } from '../src/types';
import { ReplayBackend } from './replayBackend';

const TOKEN = 'test-only-token-alice';
const INDEP_MESSAGE = '上一题方向与理由核对通过，本次记为独立表现。请继续完成这道新题。';
const PARTIAL_AUTO_MESSAGE = '上一题的方向或理由还未完整达到要求。请核对目标概率与损失的关系，再试这道新题。';
const PARTIAL_FALLBACK =
  '上一题结果记为部分达到，方向或理由还未完整达到要求；原答与结论以服务端记录为准。';
const INDEP_FALLBACK = '上一题方向与理由核对通过，本次记为独立表现；原答与结论以服务端记录为准。';
const PRIOR_TUTOR_FEEDBACK =
  '上一题导师反馈原文：方向判断反了，概率升高时损失应增大还是减小需要重看。';
const MANUAL_RECHECK_NOTICE = '已为你换了一道复核题，输入与帮助记录独立；请判断方向并说明理由。';
const NEW_TASK_ASK_REPLY = '导师在新题上的答疑回复：这是关于新题概念的解释内容。';
const PREV_PREFIX_ASK_REPLY =
  '上一题讲的是目标词概率与负对数的关系，本题换了初始概率，区别在于基数不同。';

function renderApp(api: LearningApi) {
  return render(<App api={api} pollIntervalMs={25} draftDebounceMs={60_000} />);
}

function seedSession(goalId: string) {
  window.sessionStorage.setItem('swa.sessionToken', TOKEN);
  window.history.replaceState(null, '', `/?goal_id=${encodeURIComponent(goalId)}`);
}

function eventPostsOfType(backend: ReplayBackend, goalId: string, type: string) {
  return backend.calls.filter(
    (c) => c.method === 'POST' && c.path === `/v1/goals/${goalId}/events` && c.body?.type === type,
  );
}

function activeRunsOf(backend: ReplayBackend, goalId: string) {
  return Array.from(backend.goals.get(goalId)!.runs.values()).filter(
    (r) => r.status === 'received' || r.status === 'running',
  );
}

function answerInput(): HTMLTextAreaElement {
  return screen.getByLabelText('你的理由与解释') as HTMLTextAreaElement;
}

async function submitCurrent(
  backend: ReplayBackend,
  goalId: string,
  user: ReturnType<typeof userEvent.setup>,
  direction: RegExp,
  text: string,
) {
  await user.click(screen.getByRole('radio', { name: direction }));
  await user.type(answerInput(), text);
  await user.click(screen.getByRole('button', { name: '提交作答' }));
  await waitFor(() => expect(activeRunsOf(backend, goalId).some((r) => r.kind === 'submit')).toBe(true));
  const submitRun = activeRunsOf(backend, goalId).find((r) => r.kind === 'submit')!;
  return submitRun;
}

async function askOnCurrentTask(
  backend: ReplayBackend,
  goalId: string,
  user: ReturnType<typeof userEvent.setup>,
  question: string,
  expectedAck: string,
  replyMessage: string,
) {
  const askInput = screen.getByLabelText('随时打断，向导师提问');
  await user.type(askInput, question);
  await user.click(screen.getByRole('button', { name: '发送问题' }));
  await waitFor(() =>
    expect(screen.getByTestId('tutor-message')).toHaveTextContent(expectedAck),
  );
  const askRun = activeRunsOf(backend, goalId).find((r) => r.kind === 'ask')!;
  await act(async () => {
    backend.completeRun(goalId, askRun.run_id, { message: replyMessage });
  });
  await waitFor(() => expect(screen.getByTestId('tutor-message')).toHaveTextContent(replyMessage));
}

async function expandHelpDeclaration(user: ReturnType<typeof userEvent.setup>) {
  const summary = screen.getByText('帮助与把握声明');
  const details = summary.closest('details') as HTMLDetailsElement;
  if (!details.open) await user.click(summary);
  return details;
}

describe('Issue #11 上一题反馈卡正文归属回归（保持换题时上一题反馈）', () => {
  it('路径 A（recheck）：手动复核换题后卡片正文保持上一题导师反馈，不变成换题通知，并保留原答与分类', async () => {
    const backend = new ReplayBackend();
    backend.mode = 'live';
    const api = new LearningApi(backend.fetch);
    const user = userEvent.setup();
    const goalId = backend.seedReadyGoal();
    const original = '我觉得概率升高时损失会增大，所以选了增大方向。';
    seedSession(goalId);
    renderApp(api);
    await screen.findByTestId('task-prompt');

    const submitRun = await submitCurrent(backend, goalId, user, /增大/, original);
    await act(async () => {
      backend.completeRun(goalId, submitRun.run_id, {
        classification: 'partial',
        switchToNewTask: false,
        message: PRIOR_TUTOR_FEEDBACK,
      });
    });
    await screen.findByTestId('submission-result');
    await screen.findByRole('button', { name: '继续：做一道复核题' });
    await waitFor(() => expect(screen.getByTestId('server-message')).toHaveTextContent(PRIOR_TUTOR_FEEDBACK));

    await user.click(screen.getByRole('button', { name: '继续：做一道复核题' }));
    await waitFor(() =>
      expect(screen.getByTestId('tutor-message')).toHaveTextContent('复核换题请求已记录，正在安排复核题。'),
    );
    const askRun = activeRunsOf(backend, goalId).find((r) => r.kind === 'ask')!;
    await act(async () => {
      backend.completeRun(goalId, askRun.run_id);
    });

    const card = await screen.findByTestId('previous-attempt-feedback');
    await waitFor(() => expect(screen.getByTestId('tutor-message')).toHaveTextContent(MANUAL_RECHECK_NOTICE));
    expect(card).toBeVisible();
    expect(screen.getByTestId('previous-attempt-message')).toHaveTextContent(PRIOR_TUTOR_FEEDBACK);
    expect(screen.getByTestId('previous-attempt-message')).not.toHaveTextContent('已为你换了');
    expect(screen.getByTestId('previous-attempt-message')).not.toHaveTextContent('正在安排');
    expect(screen.getByTestId('previous-attempt-state')).toHaveTextContent('部分达到');
    expect(screen.getByTestId('previous-attempt-answer')).toHaveTextContent(original);

    const g = backend.goals.get(goalId)!;
    const newTask = g.tasks.find((t) => t.id === g.current_task_id)!;
    expect(newTask.purpose).toBe('recheck');
    expect(newTask.helps).toHaveLength(0);
    expect(answerInput().value).toBe('');
  });

  it('路径 A（advance）：独立表现手动换一道 K1 题后卡片正文保持上一题讲解反馈，新题为巩固练习', async () => {
    const backend = new ReplayBackend();
    backend.mode = 'live';
    const api = new LearningApi(backend.fetch);
    const user = userEvent.setup();
    const goalId = backend.seedReadyGoal();
    const priorFeedback = '上一题导师反馈原文：方向与理由都核对无误，请继续保持对概率与负对数的对应理解。';
    const original = '目标词概率从 20% 升到 40%，负对数损失随之减小，方向选减小。';
    seedSession(goalId);
    renderApp(api);
    await screen.findByTestId('task-prompt');

    const submitRun = await submitCurrent(backend, goalId, user, /减小/, original);
    await act(async () => {
      backend.completeRun(goalId, submitRun.run_id, {
        classification: 'independent',
        switchToNewTask: false,
        message: priorFeedback,
      });
    });
    await screen.findByTestId('submission-result');
    await screen.findByRole('button', { name: '继续：换一道 K1 题' });
    await user.click(screen.getByRole('button', { name: '继续：换一道 K1 题' }));
    await waitFor(() =>
      expect(screen.getByTestId('tutor-message')).toHaveTextContent('换题请求已记录，正在安排新题。'),
    );
    const askRun = activeRunsOf(backend, goalId).find((r) => r.kind === 'ask')!;
    await act(async () => {
      backend.completeRun(goalId, askRun.run_id);
    });

    await screen.findByTestId('previous-attempt-feedback');
    await waitFor(() =>
      expect(screen.getByTestId('tutor-message')).toHaveTextContent('已为你换了一道新的练习'),
    );
    expect(screen.getByTestId('previous-attempt-message')).toHaveTextContent(priorFeedback);
    expect(screen.getByTestId('previous-attempt-state')).toHaveTextContent('独立表现');
    expect(screen.getByTestId('previous-attempt-answer')).toHaveTextContent(original);
    const g = backend.goals.get(goalId)!;
    expect(g.tasks.find((t) => t.id === g.current_task_id)!.purpose).toBe('followup');
  });

  it('路径 B（自动换题后普通 ask）：首屏显示自动换题反馈，后续新题普通 ask 与 help 更新消息均不改写卡片正文', async () => {
    const backend = new ReplayBackend();
    backend.mode = 'live';
    const api = new LearningApi(backend.fetch);
    const user = userEvent.setup();
    const goalId = backend.seedReadyGoal();
    const original = '第一题独立作答理由：目标词概率增大使交叉熵损失减小。';
    seedSession(goalId);
    renderApp(api);
    await screen.findByTestId('task-prompt');

    const submitRun = await submitCurrent(backend, goalId, user, /减小/, original);
    await act(async () => {
      backend.completeRun(goalId, submitRun.run_id, {
        classification: 'independent',
        switchToNewTask: true,
        message: INDEP_MESSAGE,
      });
    });
    const card = await screen.findByTestId('previous-attempt-feedback');
    expect(screen.getByTestId('previous-attempt-message')).toHaveTextContent(INDEP_MESSAGE);

    await askOnCurrentTask(
      backend,
      goalId,
      user,
      '为什么概率越高损失越小？',
      '问题已记录，正在处理。',
      NEW_TASK_ASK_REPLY,
    );

    const asks = eventPostsOfType(backend, goalId, 'ask');
    expect(asks).toHaveLength(1);
    expect(Object.keys(asks[0]!.body!.payload as Record<string, unknown>)).toEqual(['text']);

    expect(card).toBeVisible();
    expect(card).toHaveTextContent('独立表现');
    expect(card).toHaveTextContent(original);
    expect(screen.getByTestId('previous-attempt-message')).toHaveTextContent(INDEP_MESSAGE);
    expect(screen.getByTestId('previous-attempt-message')).not.toHaveTextContent(NEW_TASK_ASK_REPLY);
    expect(screen.getByTestId('tutor-message')).toHaveTextContent(NEW_TASK_ASK_REPLY);
    expect(screen.getByTestId('task-prompt').compareDocumentPosition(card) & Node.DOCUMENT_POSITION_PRECEDING).toBeTruthy();

    await user.click(screen.getByRole('button', { name: '看提示' }));
    await waitFor(() => expect(activeRunsOf(backend, goalId).some((r) => r.kind === 'help')).toBe(true));
    const helpRun = activeRunsOf(backend, goalId).find((r) => r.kind === 'help')!;
    await act(async () => {
      backend.completeRun(goalId, helpRun.run_id);
    });
    await waitFor(() => expect(screen.getByTestId('tutor-message')).toHaveTextContent('交叉熵损失写作'));
    expect(screen.getByTestId('previous-attempt-message')).toHaveTextContent(INDEP_MESSAGE);
  });

  it('路径 A+B 串联及刷新兜底：手动换题后连续普通 ask 与无内存快照刷新均不把换题通知或新答疑冒充上一题反馈', async () => {
    const backend = new ReplayBackend();
    backend.mode = 'live';
    const api = new LearningApi(backend.fetch);
    const user = userEvent.setup();
    const goalId = backend.seedReadyGoal();
    const original = '上一题答错的原答文本，保留在上一题反馈卡里。';
    seedSession(goalId);
    const first = renderApp(api);
    await screen.findByTestId('task-prompt');

    const submitRun = await submitCurrent(backend, goalId, user, /增大/, original);
    await act(async () => {
      backend.completeRun(goalId, submitRun.run_id, {
        classification: 'partial',
        switchToNewTask: false,
        message: PRIOR_TUTOR_FEEDBACK,
      });
    });
    await screen.findByTestId('submission-result');
    await screen.findByRole('button', { name: '继续：做一道复核题' });
    await user.click(screen.getByRole('button', { name: '继续：做一道复核题' }));
    await waitFor(() =>
      expect(screen.getByTestId('tutor-message')).toHaveTextContent('复核换题请求已记录，正在安排复核题。'),
    );
    const switchRun = activeRunsOf(backend, goalId).find((r) => r.kind === 'ask')!;
    await act(async () => {
      backend.completeRun(goalId, switchRun.run_id);
    });
    await screen.findByTestId('previous-attempt-feedback');

    first.unmount();
    seedSession(goalId);
    const second = renderApp(api);
    await screen.findByTestId('previous-attempt-feedback');
    expect(screen.getByTestId('previous-attempt-message')).not.toHaveTextContent('已为你换了');
    expect(screen.getByTestId('previous-attempt-message')).not.toHaveTextContent('正在安排');
    expect(screen.getByTestId('previous-attempt-message').textContent?.trim()).not.toBe('');
    expect(screen.getByTestId('previous-attempt-answer')).toHaveTextContent(original);
    expect(screen.getByTestId('previous-attempt-state')).toHaveTextContent('部分达到');

    await askOnCurrentTask(
      backend,
      goalId,
      user,
      '新题这里我没看懂，请解释一下。',
      '问题已记录，正在处理。',
      NEW_TASK_ASK_REPLY,
    );
    second.unmount();
    seedSession(goalId);
    renderApp(api);
    await screen.findByTestId('previous-attempt-feedback');
    expect(screen.getByTestId('previous-attempt-message')).not.toHaveTextContent(NEW_TASK_ASK_REPLY);
    expect(screen.getByTestId('previous-attempt-message')).not.toHaveTextContent('已为你换了');
    expect(screen.getByTestId('previous-attempt-message').textContent?.trim()).not.toBe('');
    expect(screen.getByTestId('tutor-message')).toHaveTextContent(NEW_TASK_ASK_REPLY);
    expect(screen.getByTestId('previous-attempt-answer')).toHaveTextContent(original);
  });
});

describe('Issue #11 QA-R1 反馈锁定收窄回归（手动换题刷新后新题消息不冒充上一题反馈）', () => {
  async function submitPartialWithoutSwitch(
    backend: ReplayBackend,
    goalId: string,
    user: ReturnType<typeof userEvent.setup>,
    original: string,
  ) {
    await screen.findByTestId('task-prompt');
    const submitRun = await submitCurrent(backend, goalId, user, /增大/, original);
    await act(async () => {
      backend.completeRun(goalId, submitRun.run_id, {
        classification: 'partial',
        switchToNewTask: false,
        message: PRIOR_TUTOR_FEEDBACK,
      });
    });
    await screen.findByTestId('submission-result');
    await screen.findByRole('button', { name: '继续：做一道复核题' });
    await waitFor(() => expect(screen.getByTestId('server-message')).toHaveTextContent(PRIOR_TUTOR_FEEDBACK));
  }

  async function manualRecheckSwitch(
    backend: ReplayBackend,
    goalId: string,
    user: ReturnType<typeof userEvent.setup>,
  ) {
    await user.click(screen.getByRole('button', { name: '继续：做一道复核题' }));
    await waitFor(() =>
      expect(screen.getByTestId('tutor-message')).toHaveTextContent('复核换题请求已记录，正在安排复核题。'),
    );
    const switchRun = activeRunsOf(backend, goalId).find((r) => r.kind === 'ask')!;
    await act(async () => {
      backend.completeRun(goalId, switchRun.run_id);
    });
    await screen.findByTestId('previous-attempt-feedback');
    await waitFor(() => expect(screen.getByTestId('tutor-message')).toHaveTextContent(MANUAL_RECHECK_NOTICE));
    const asks = eventPostsOfType(backend, goalId, 'ask');
    expect((asks[0]!.body!.payload as Record<string, unknown>).intent).toBe('recheck');
  }

  it('QA-R1 复现：手动换题 + 整页刷新（内存快照清空）+ 新题普通 ask 回复以“上一题”开头，卡片正文保持安全说明不变成新答疑', async () => {
    const backend = new ReplayBackend();
    backend.mode = 'live';
    const api = new LearningApi(backend.fetch);
    const user = userEvent.setup();
    const goalId = backend.seedReadyGoal();
    const original = '我觉得概率升高时损失会增大，所以选了增大方向。';
    seedSession(goalId);
    const first = renderApp(api);
    await submitPartialWithoutSwitch(backend, goalId, user, original);
    await manualRecheckSwitch(backend, goalId, user);
    expect(screen.getByTestId('previous-attempt-message').textContent).toBe(PRIOR_TUTOR_FEEDBACK);

    first.unmount();
    seedSession(goalId);
    renderApp(api);
    await screen.findByTestId('previous-attempt-feedback');
    await waitFor(() => expect(screen.getByTestId('tutor-message')).toHaveTextContent(MANUAL_RECHECK_NOTICE));
    const cardBeforeAsk = screen.getByTestId('previous-attempt-message');
    expect(cardBeforeAsk.textContent).toBe(PARTIAL_FALLBACK);
    expect(cardBeforeAsk).not.toHaveTextContent('已为你换了');

    const asksBefore = eventPostsOfType(backend, goalId, 'ask').length;
    await askOnCurrentTask(
      backend,
      goalId,
      user,
      '这题跟上一题有什么区别？',
      '问题已记录，正在处理。',
      PREV_PREFIX_ASK_REPLY,
    );
    const newAsks = eventPostsOfType(backend, goalId, 'ask').slice(asksBefore);
    expect(newAsks).toHaveLength(1);
    expect(Object.keys(newAsks[0]!.body!.payload as Record<string, unknown>)).toEqual(['text']);

    const cardAfterAsk = screen.getByTestId('previous-attempt-message');
    expect(screen.getByTestId('tutor-message').textContent).toBe(PREV_PREFIX_ASK_REPLY);
    expect(cardAfterAsk.textContent).toBe(PARTIAL_FALLBACK);
    expect(cardAfterAsk.textContent).not.toBe(PREV_PREFIX_ASK_REPLY);
    expect(cardAfterAsk).not.toHaveTextContent('本题换了初始概率');
    expect(cardAfterAsk).not.toHaveTextContent('已为你换了');
    expect(screen.getByTestId('previous-attempt-state')).toHaveTextContent('部分达到');
    expect(screen.getByTestId('previous-attempt-answer')).toHaveTextContent(original);
    expect(backend.goals.get(goalId)!.current_task_id).not.toBe(backend.goals.get(goalId)!.attempts[0]!.task_id);
  });

  it('不刷新对照：手动换题后已锁定的上一题反馈不被新题“上一题”前缀答疑或帮助改写', async () => {
    const backend = new ReplayBackend();
    backend.mode = 'live';
    const api = new LearningApi(backend.fetch);
    const user = userEvent.setup();
    const goalId = backend.seedReadyGoal();
    const original = '不刷新对照组原答：概率增大时损失增大。';
    seedSession(goalId);
    renderApp(api);
    await submitPartialWithoutSwitch(backend, goalId, user, original);
    await manualRecheckSwitch(backend, goalId, user);
    expect(screen.getByTestId('previous-attempt-message').textContent).toBe(PRIOR_TUTOR_FEEDBACK);

    await askOnCurrentTask(
      backend,
      goalId,
      user,
      '这题跟上一题有什么区别？',
      '问题已记录，正在处理。',
      PREV_PREFIX_ASK_REPLY,
    );
    expect(screen.getByTestId('tutor-message').textContent).toBe(PREV_PREFIX_ASK_REPLY);
    expect(screen.getByTestId('previous-attempt-message').textContent).toBe(PRIOR_TUTOR_FEEDBACK);

    await user.click(screen.getByRole('button', { name: '看提示' }));
    await waitFor(() => expect(activeRunsOf(backend, goalId).some((r) => r.kind === 'help')).toBe(true));
    const helpRun = activeRunsOf(backend, goalId).find((r) => r.kind === 'help')!;
    await act(async () => {
      backend.completeRun(goalId, helpRun.run_id);
    });
    await waitFor(() => expect(screen.getByTestId('tutor-message')).toHaveTextContent('交叉熵损失写作'));
    expect(screen.getByTestId('previous-attempt-message').textContent).toBe(PRIOR_TUTOR_FEEDBACK);
    expect(screen.getByTestId('previous-attempt-state')).toHaveTextContent('部分达到');
    expect(screen.getByTestId('previous-attempt-answer')).toHaveTextContent(original);
  });

  it('新题帮助与过渡消息边界：手动换题刷新后，快照 message 即使被新题帮助或过渡文案改成“上一题”开头也不写入或回显', async () => {
    const backend = new ReplayBackend();
    backend.mode = 'live';
    const baseApi = new LearningApi(backend.fetch);
    const user = userEvent.setup();
    const goalId = backend.seedReadyGoal();
    const original = '帮助与过渡边界原答：概率升高损失增大。';
    seedSession(goalId);
    const first = renderApp(baseApi);
    await submitPartialWithoutSwitch(backend, goalId, user, original);
    await manualRecheckSwitch(backend, goalId, user);

    first.unmount();
    seedSession(goalId);
    let overrideMessage: string | null = null;
    const wrappedFetch: typeof backend.fetch = async (input, init) => {
      const res = await backend.fetch(input, init);
      const isSnapshotGet =
        (!init?.method || init.method.toUpperCase() === 'GET') &&
        String(input).endsWith(`/v1/goals/${encodeURIComponent(goalId)}`);
      if (overrideMessage !== null && isSnapshotGet) {
        const body = (await res.clone().json()) as Record<string, unknown>;
        return new Response(JSON.stringify({ ...body, message: overrideMessage }), {
          status: res.status,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      return res;
    };
    renderApp(new LearningApi(wrappedFetch));
    await screen.findByTestId('previous-attempt-feedback');
    expect(screen.getByTestId('previous-attempt-message').textContent).toBe(PARTIAL_FALLBACK);

    for (const msg of [
      '上一题相关的提示：先写出损失公式再比较方向。',
      '上一题之前学过负对数，这里先回顾单调性。',
      '已为你换了一道新的练习（巩固练习），输入与帮助记录独立；请判断方向并说明理由。',
      '回答已保存，正在核对。',
      '（回放）已安排一道复核新题，输入与帮助记录独立；回放仍只核对方向、理由暂缓判定，不授予掌握结论。',
    ]) {
      overrideMessage = msg;
      await act(async () => {
        window.dispatchEvent(new Event('online'));
        await new Promise((resolve) => setTimeout(resolve, 90));
      });
      await waitFor(() => expect(screen.getByTestId('previous-attempt-message').textContent).toBe(PARTIAL_FALLBACK));
      expect(screen.getByTestId('previous-attempt-answer')).toHaveTextContent(original);
      expect(screen.getByTestId('previous-attempt-state')).toHaveTextContent('部分达到');
    }
  });

  it('自动换题首屏与刷新边界：首屏锁定自动换题反馈，新题“上一题”前缀答疑不改写；未穿插消息刷新沿用原文，穿插后刷新用安全说明', async () => {
    const backend = new ReplayBackend();
    backend.mode = 'live';
    const api = new LearningApi(backend.fetch);
    const user = userEvent.setup();
    const goalId = backend.seedReadyGoal();
    const original = '自动换题独立作答原答：目标词概率升高使交叉熵损失减小。';
    seedSession(goalId);
    const first = renderApp(api);
    await screen.findByTestId('task-prompt');
    const submitRun = await submitCurrent(backend, goalId, user, /减小/, original);
    await act(async () => {
      backend.completeRun(goalId, submitRun.run_id, {
        classification: 'independent',
        switchToNewTask: true,
        message: INDEP_MESSAGE,
      });
    });
    await screen.findByTestId('previous-attempt-feedback');
    expect(screen.getByTestId('previous-attempt-message').textContent).toBe(INDEP_MESSAGE);
    expect(screen.getByTestId('previous-attempt-state')).toHaveTextContent('独立表现');
    expect(screen.getByTestId('previous-attempt-answer')).toHaveTextContent(original);

    await askOnCurrentTask(
      backend,
      goalId,
      user,
      '这题跟上一题有什么区别？',
      '问题已记录，正在处理。',
      PREV_PREFIX_ASK_REPLY,
    );
    expect(screen.getByTestId('previous-attempt-message').textContent).toBe(INDEP_MESSAGE);
    expect(screen.getByTestId('tutor-message').textContent).toBe(PREV_PREFIX_ASK_REPLY);

    first.unmount();
    seedSession(goalId);
    const second = renderApp(api);
    await screen.findByTestId('previous-attempt-feedback');
    expect(screen.getByTestId('previous-attempt-message').textContent).toBe(INDEP_FALLBACK);
    expect(screen.getByTestId('previous-attempt-message')).not.toHaveTextContent('本题换了初始概率');
    expect(screen.getByTestId('previous-attempt-answer')).toHaveTextContent(original);

    second.unmount();
    const cleanBackend = new ReplayBackend();
    cleanBackend.mode = 'live';
    const cleanGoalId = cleanBackend.seedReadyGoal();
    seedSession(cleanGoalId);
    const third = renderApp(new LearningApi(cleanBackend.fetch));
    await screen.findByTestId('task-prompt');
    const cleanSubmit = await submitCurrent(cleanBackend, cleanGoalId, user, /减小/, original);
    await act(async () => {
      cleanBackend.completeRun(cleanGoalId, cleanSubmit.run_id, {
        classification: 'independent',
        switchToNewTask: true,
        message: INDEP_MESSAGE,
      });
    });
    await screen.findByTestId('previous-attempt-feedback');
    third.unmount();
    seedSession(cleanGoalId);
    renderApp(new LearningApi(cleanBackend.fetch));
    await screen.findByTestId('previous-attempt-feedback');
    await waitFor(() => expect(screen.getByTestId('previous-attempt-message').textContent).toBe(INDEP_MESSAGE));
  });

  it('previousAttemptFeedbackText 纯函数边界：无锁定时只接受精确自动换题反馈，不回显普通“上一题”前缀答疑/帮助或换题通知', () => {
    const snapWith = (message: string) => ({ message }) as GoalSnapshot;
    expect(
      previousAttemptFeedbackText(snapWith(PREV_PREFIX_ASK_REPLY), 'att-1', 'partial', {}),
    ).toBe(PARTIAL_FALLBACK);
    expect(
      previousAttemptFeedbackText(snapWith('上一题相关的帮助提示：先看公式。'), 'att-1', 'partial', {}),
    ).toBe(PARTIAL_FALLBACK);
    expect(
      previousAttemptFeedbackText(snapWith(PARTIAL_AUTO_MESSAGE), 'att-1', 'partial', {}),
    ).toBe(PARTIAL_AUTO_MESSAGE);
    expect(
      previousAttemptFeedbackText(snapWith(MANUAL_RECHECK_NOTICE), 'att-1', 'partial', {}),
    ).toBe(PARTIAL_FALLBACK);
    expect(
      previousAttemptFeedbackText(snapWith(PREV_PREFIX_ASK_REPLY), 'att-1', 'partial', {
        'att-1': PRIOR_TUTOR_FEEDBACK,
      }),
    ).toBe(PRIOR_TUTOR_FEEDBACK);
  });
});

describe('Issue #12 普通答疑帮助状态中文标签回归（不改变分类与显式换题语义）', () => {
  it('helpStateLabel 对 ask 返回“已记录答疑帮助”，其他帮助状态标签与未知回退保持不变', () => {
    expect(helpStateLabel('ask')).toBe('已记录答疑帮助');
    expect(helpStateLabel('none')).toBe('本题暂无已记录帮助');
    expect(helpStateLabel('hint')).toBe('已使用提示');
    expect(helpStateLabel('example')).toBe('已查看示例');
    expect(helpStateLabel('review')).toBe('已查看回顾');
    expect(helpStateLabel('mixed')).toBe('已使用多种帮助');
    expect(helpStateLabel('external')).toBe('已声明外部帮助');
    expect(helpStateLabel('unknown')).toBe('帮助展示状态待确认');
    expect(helpStateLabel('custom_state')).toBe('custom_state');
  });

  it('普通答疑后声明区与导师面板显示“已记录答疑帮助”而非英文 ask，提交后结果页中文显示且分类不变', async () => {
    const backend = new ReplayBackend();
    backend.mode = 'live';
    const api = new LearningApi(backend.fetch);
    const user = userEvent.setup();
    const goalId = backend.seedReadyGoal();
    seedSession(goalId);
    renderApp(api);
    await screen.findByTestId('task-prompt');

    await askOnCurrentTask(
      backend,
      goalId,
      user,
      '请解释一下目标词概率和损失的关系。',
      '问题已记录，正在处理。',
      NEW_TASK_ASK_REPLY,
    );
    const asks = eventPostsOfType(backend, goalId, 'ask');
    expect(asks).toHaveLength(1);
    expect(Object.keys(asks[0]!.body!.payload as Record<string, unknown>)).toEqual(['text']);

    const declaration = await expandHelpDeclaration(user);
    await waitFor(() =>
      expect(declaration).toHaveTextContent('服务端记录的本题帮助状态：已记录答疑帮助'),
    );
    expect(declaration).not.toHaveTextContent('服务端记录的本题帮助状态：ask');
    expect(document.getElementById('tutor-panel')).toHaveTextContent('（已记录答疑帮助）');
    expect(screen.getByTestId('activity-help')).toHaveTextContent('答疑');

    const submitRun = await submitCurrent(backend, goalId, user, /减小/, '问完导师后按讲解写出的作答理由。');
    await act(async () => {
      backend.completeRun(goalId, submitRun.run_id, {
        classification: 'assisted',
        switchToNewTask: false,
        message: '本题有答疑帮助记录，记为辅导后表现。',
      });
    });
    const result = await screen.findByTestId('submission-result');
    await waitFor(() => expect(result).toHaveTextContent('已交卷 · 辅导后表现'));
    expect(result).toHaveTextContent('帮助记录：已记录答疑帮助');
    expect(result).not.toHaveTextContent('帮助记录：ask');
    expect(backend.goals.get(goalId)!.attempts[0]!.help_state).toBe('ask');
  });

  it('普通答疑后显式复核：新题帮助状态保持“本题暂无已记录帮助”，上一题卡帮助记录显示中文标签且分类不变', async () => {
    const backend = new ReplayBackend();
    backend.mode = 'live';
    const api = new LearningApi(backend.fetch);
    const user = userEvent.setup();
    const goalId = backend.seedReadyGoal();
    seedSession(goalId);
    renderApp(api);
    await screen.findByTestId('task-prompt');

    await askOnCurrentTask(
      backend,
      goalId,
      user,
      '先向导师问一个普通问题再交卷。',
      '问题已记录，正在处理。',
      NEW_TASK_ASK_REPLY,
    );
    const submitRun = await submitCurrent(backend, goalId, user, /增大/, '参考答疑后提交的作答理由文本。');
    await act(async () => {
      backend.completeRun(goalId, submitRun.run_id, {
        classification: 'assisted',
        switchToNewTask: false,
        message: '上一题有答疑帮助，记为辅导后表现。',
      });
    });
    await screen.findByTestId('submission-result');
    await screen.findByRole('button', { name: '继续：做一道复核题' });
    await user.click(screen.getByRole('button', { name: '继续：做一道复核题' }));
    await waitFor(() =>
      expect(screen.getByTestId('tutor-message')).toHaveTextContent('复核换题请求已记录，正在安排复核题。'),
    );
    const askRun = activeRunsOf(backend, goalId).find((r) => r.kind === 'ask')!;
    await act(async () => {
      backend.completeRun(goalId, askRun.run_id);
    });

    const card = await screen.findByTestId('previous-attempt-feedback');
    await waitFor(() => expect(screen.getByTestId('tutor-message')).toHaveTextContent(MANUAL_RECHECK_NOTICE));
    expect(card).toHaveTextContent('帮助记录：已记录答疑帮助');
    expect(card).toHaveTextContent('辅导后表现');
    expect(screen.getByTestId('previous-attempt-message')).toHaveTextContent('上一题有答疑帮助，记为辅导后表现。');
    expect(screen.getByTestId('previous-attempt-message')).not.toHaveTextContent('已为你换了');

    const g = backend.goals.get(goalId)!;
    const newTask = g.tasks.find((t) => t.id === g.current_task_id)!;
    expect(newTask.purpose).toBe('recheck');
    expect(newTask.helps).toHaveLength(0);
    expect(g.attempts).toHaveLength(1);

    const declaration = await expandHelpDeclaration(user);
    expect(declaration).toHaveTextContent('服务端记录的本题帮助状态：本题暂无已记录帮助');
    expect(document.getElementById('tutor-panel')).toHaveTextContent('（本题暂无已记录帮助）');
    expect(within(document.getElementById('tutor-panel')!).queryByText(/已记录答疑帮助/)).toBeNull();
  });
});
