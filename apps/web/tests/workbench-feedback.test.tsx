import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { LearningApi } from '../src/api';
import { App } from '../src/App';
import { ReplayBackend } from './replayBackend';

const TOKEN = 'test-only-token-alice';
const INDEP_MESSAGE = '上一题方向与理由核对通过，本次记为独立表现。请继续完成这道新题。';
const REVIEW_MESSAGE = '上一题按规则记为待复核，不作为独立依据。请完成这道新题重新核对。';

function renderApp(api: LearningApi) {
  return render(<App api={api} pollIntervalMs={25} draftDebounceMs={60_000} />);
}

function seedSession(goalId?: string) {
  window.sessionStorage.setItem('swa.sessionToken', TOKEN);
  if (goalId) window.history.replaceState(null, '', `/?goal_id=${encodeURIComponent(goalId)}`);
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

async function submitOnFirstTask(
  backend: ReplayBackend,
  api: LearningApi,
  user: ReturnType<typeof userEvent.setup>,
  goalId: string,
  text: string,
) {
  seedSession(goalId);
  const view = renderApp(api);
  await screen.findByTestId('task-prompt');
  await user.click(screen.getByRole('radio', { name: /减小/ }));
  await user.type(answerInput(), text);
  await user.click(screen.getByRole('button', { name: '提交作答' }));
  await waitFor(() =>
    expect(activeRunsOf(backend, goalId).filter((r) => r.kind === 'submit')).toHaveLength(1),
  );
  return { submitRun: activeRunsOf(backend, goalId).find((r) => r.kind === 'submit')!, view };
}

describe('工作台反馈与无障碍回归（#5 / #7 / #10）', () => {
  describe('#5 自动换题后默认可见上一题结果摘要与反馈', () => {
    it('independent 自动换题后首屏默认展示独立表现、反馈原文与只读摘要，新题输入为空且不自动发请求', async () => {
      const backend = new ReplayBackend();
      backend.mode = 'live';
      const api = new LearningApi(backend.fetch);
      const user = userEvent.setup();
      const goalId = backend.seedReadyGoal();
      const original = '目标词概率升高，所以交叉熵损失随之减小，这是独立作答理由。';

      seedSession(goalId);
      renderApp(api);
      await screen.findByTestId('task-prompt');
      await user.click(screen.getByRole('radio', { name: /减小/ }));
      await user.type(answerInput(), original);
      await user.click(screen.getByRole('button', { name: '提交作答' }));
      await waitFor(() => expect(activeRunsOf(backend, goalId)).toHaveLength(1));
      const submitRun = activeRunsOf(backend, goalId).find((r) => r.kind === 'submit')!;

      await act(async () => {
        backend.completeRun(goalId, submitRun.run_id, {
          classification: 'independent',
          switchToNewTask: true,
          message: INDEP_MESSAGE,
        });
      });

      const card = await screen.findByTestId('previous-attempt-feedback');
      expect(card).toBeVisible();
      expect(card.closest('details')).toBeNull();
      expect(card).toHaveTextContent('上一题结果与反馈');
      expect(card).toHaveTextContent('独立表现');
      expect(screen.getByTestId('previous-attempt-message')).toHaveTextContent(INDEP_MESSAGE);
      expect(card).toHaveTextContent(original);
      expect(screen.getByText(original)).toBeInTheDocument();

      const prompt = screen.getByTestId('task-prompt');
      expect(card.compareDocumentPosition(prompt) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      expect(screen.getByRole('form', { name: '作答表单' })).toBeVisible();
      expect(answerInput()).toBeVisible();
      expect(answerInput().value).toBe('');
      expect(screen.queryByTestId('submission-result')).toBeNull();
      expect(eventPostsOfType(backend, goalId, 'submit')).toHaveLength(1);
      expect(eventPostsOfType(backend, goalId, 'ask')).toHaveLength(0);
    });

    it('review 待复核自动换出复核题后，默认可见待复核结论与必要反馈', async () => {
      const backend = new ReplayBackend();
      backend.mode = 'live';
      const api = new LearningApi(backend.fetch);
      const user = userEvent.setup();
      const goalId = backend.seedReadyGoal();

      const { submitRun } = await submitOnFirstTask(
        backend,
        api,
        user,
        goalId,
        '猜测：概率变了损失也会变。',
      );
      await act(async () => {
        backend.completeRun(goalId, submitRun.run_id, {
          classification: 'review',
          switchToNewTask: true,
          message: REVIEW_MESSAGE,
        });
      });

      const card = await screen.findByTestId('previous-attempt-feedback');
      expect(card).toBeVisible();
      expect(card).toHaveTextContent('待复核');
      expect(screen.getByTestId('previous-attempt-message')).toBeVisible();
      expect(screen.getByTestId('previous-attempt-message')).toHaveTextContent(REVIEW_MESSAGE);
      expect(card).toHaveTextContent('猜测：概率变了损失也会变。');
      expect(answerInput().value).toBe('');
      expect(screen.getByRole('form', { name: '作答表单' })).toBeVisible();
      expect(eventPostsOfType(backend, goalId, 'ask')).toHaveLength(0);
      expect(eventPostsOfType(backend, goalId, 'submit')).toHaveLength(1);
    });

    it('自动换题后的上一题摘要刷新后仍默认可见，并在新题交卷确认后让位给新结果页', async () => {
      const backend = new ReplayBackend();
      backend.mode = 'live';
      const api = new LearningApi(backend.fetch);
      const user = userEvent.setup();
      const goalId = backend.seedReadyGoal();

      const { submitRun, view: first } = await submitOnFirstTask(
        backend,
        api,
        user,
        goalId,
        '第一题独立作答的完整理由文本。',
      );
      await act(async () => {
        backend.completeRun(goalId, submitRun.run_id, {
          classification: 'independent',
          switchToNewTask: true,
          message: INDEP_MESSAGE,
        });
      });
      await screen.findByTestId('previous-attempt-feedback');
      first.unmount();
      seedSession(goalId);
      renderApp(api);

      const card = await screen.findByTestId('previous-attempt-feedback');
      expect(card).toBeVisible();
      expect(card).toHaveTextContent(INDEP_MESSAGE);
      expect(answerInput().value).toBe('');

      const callsBefore = backend.calls.length;
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 120));
      });
      expect(backend.calls.slice(callsBefore).every((c) => c.method === 'GET')).toBe(true);

      await user.click(screen.getByRole('radio', { name: /增大/ }));
      await user.type(answerInput(), '新题的作答理由，目标概率下降损失增大。');
      await user.click(screen.getByRole('button', { name: '提交作答' }));
      await waitFor(() => expect(eventPostsOfType(backend, goalId, 'submit')).toHaveLength(2));
      const secondSubmit = activeRunsOf(backend, goalId).find((r) => r.kind === 'submit')!;
      await act(async () => {
        backend.completeRun(goalId, secondSubmit.run_id, {
          classification: 'independent',
          switchToNewTask: false,
          message: '新题核对通过，记为独立表现。',
        });
      });

      await screen.findByTestId('submission-result');
      expect(screen.queryByTestId('previous-attempt-feedback')).toBeNull();
      expect(eventPostsOfType(backend, goalId, 'ask')).toHaveLength(0);
    });

    it('同题保留的结果页不显示上一题摘要卡', async () => {
      const backend = new ReplayBackend();
      backend.mode = 'live';
      const api = new LearningApi(backend.fetch);
      const user = userEvent.setup();
      const goalId = backend.seedReadyGoal();

      const { submitRun } = await submitOnFirstTask(
        backend,
        api,
        user,
        goalId,
        '先提交一份理由，再验证同题保留结果页。',
      );
      await act(async () => {
        backend.completeRun(goalId, submitRun.run_id, {
          classification: 'independent',
          switchToNewTask: false,
          message: '导师讲解：目标概率越高，负对数损失越小。',
        });
      });
      await screen.findByTestId('submission-result');
      expect(screen.queryByTestId('previous-attempt-feedback')).toBeNull();
    });

    it('已更正原答不显示上一题摘要卡，更正入口保持唯一', async () => {
      const backend = new ReplayBackend();
      backend.mode = 'live';
      const api = new LearningApi(backend.fetch);
      const user = userEvent.setup();
      const goalId = backend.seedReadyGoal();
      const { submitRun } = await submitOnFirstTask(
        backend,
        api,
        user,
        goalId,
        '先给一个会被更正的原答理由。',
      );
      await act(async () => {
        backend.completeRun(goalId, submitRun.run_id, {
          classification: 'pending',
          switchToNewTask: false,
        });
      });
      const committedRevision = backend.goals.get(goalId)!.revision;
      await within(screen.getByTestId('activity-diagnostics')).findByText(
        `学习版本 r${committedRevision}`,
      );
      const correctBtn = await screen.findByRole('button', { name: '更正：刚才是猜的' });
      await user.click(correctBtn);
      await waitFor(() => expect(activeRunsOf(backend, goalId)).toHaveLength(1));
      const correctRun = activeRunsOf(backend, goalId)[0]!;
      await act(async () => {
        backend.completeRun(goalId, correctRun.run_id);
      });
      await screen.findByText('已更正撤回');
      expect(screen.queryByTestId('previous-attempt-feedback')).toBeNull();
    });

    it('上一题反馈卡片位于视口外时自动滚入首屏', async () => {
      const scrollSpy = vi.fn();
      Object.defineProperty(Element.prototype, 'scrollIntoView', {
        value: scrollSpy,
        configurable: true,
        writable: true,
      });
      vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
        if (this.getAttribute('data-testid') === 'previous-attempt-feedback') {
          return new DOMRect(0, -320, 640, 200);
        }
        return new DOMRect(0, 100, 640, 60);
      });

      const backend = new ReplayBackend();
      backend.mode = 'live';
      const api = new LearningApi(backend.fetch);
      const user = userEvent.setup();
      const goalId = backend.seedReadyGoal();
      const { submitRun } = await submitOnFirstTask(
        backend,
        api,
        user,
        goalId,
        '验证视口外自动滚动的上一题理由。',
      );
      await act(async () => {
        backend.completeRun(goalId, submitRun.run_id, {
          classification: 'independent',
          switchToNewTask: true,
          message: INDEP_MESSAGE,
        });
      });
      await screen.findByTestId('previous-attempt-feedback');
      await waitFor(() => expect(scrollSpy).toHaveBeenCalledWith({ block: 'start' }));
    });

    it('上一题反馈卡片已在视口内时不主动滚动页面', async () => {
      const scrollSpy = vi.fn();
      Object.defineProperty(Element.prototype, 'scrollIntoView', {
        value: scrollSpy,
        configurable: true,
        writable: true,
      });
      vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
        if (this.getAttribute('data-testid') === 'previous-attempt-feedback') {
          return new DOMRect(0, 60, 640, 200);
        }
        return new DOMRect(0, 400, 640, 60);
      });

      const backend = new ReplayBackend();
      backend.mode = 'live';
      const api = new LearningApi(backend.fetch);
      const user = userEvent.setup();
      const goalId = backend.seedReadyGoal();
      const { submitRun } = await submitOnFirstTask(
        backend,
        api,
        user,
        goalId,
        '验证视口内不打扰滚动的上一题理由。',
      );
      await act(async () => {
        backend.completeRun(goalId, submitRun.run_id, {
          classification: 'independent',
          switchToNewTask: true,
          message: INDEP_MESSAGE,
        });
      });
      await screen.findByTestId('previous-attempt-feedback');
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 60));
      });
      expect(scrollSpy).not.toHaveBeenCalled();
    });
  });

  describe('#7 原答保存提示指向正确方向', () => {
    it('已提交原答位于上方结果记录时，草稿状态提示为“见上方原答”且不含“下方”指引', async () => {
      const backend = new ReplayBackend();
      backend.mode = 'live';
      const api = new LearningApi(backend.fetch);
      const user = userEvent.setup();
      const goalId = backend.seedReadyGoal();
      const answer = '目标概率升高时负对数损失减小，这条理由用于核对原答方位。';
      const { submitRun } = await submitOnFirstTask(backend, api, user, goalId, answer);
      await act(async () => {
        backend.completeRun(goalId, submitRun.run_id, {
          classification: 'independent',
          switchToNewTask: false,
          message: '导师讲解：目标概率与负对数损失反向变化，本题保留讲解。',
        });
      });
      const result = await screen.findByTestId('submission-result');
      const committedRevision = backend.goals.get(goalId)!.revision;
      await within(screen.getByTestId('activity-diagnostics')).findByText(`学习版本 r${committedRevision}`);

      const resultFold = result.querySelector('details.record-fold') as HTMLDetailsElement;
      if (!resultFold.open) {
        await user.click(resultFold.querySelector('summary')!);
      }
      const editorFold = document.querySelector('.answer-editor-fold') as HTMLDetailsElement;
      expect(editorFold).not.toBeNull();
      if (!editorFold.open) {
        await user.click(editorFold.querySelector('summary')!);
      }

      const orig = result.querySelector('pre.verbatim') as HTMLElement;
      const statusEl = screen.getByTestId('draft-status-text');
      expect(editorFold.open).toBe(true);
      expect(resultFold.open).toBe(true);
      expect(orig.textContent).toBe(answer);
      expect(orig).toBeVisible();
      expect(statusEl).toBeVisible();
      expect(orig.compareDocumentPosition(statusEl) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      expect(statusEl.textContent).toBe('原答已提交并保存（见上方原答）');
      expect(statusEl.textContent).not.toContain('见下方原答');
    });
  });

  describe('#10 草稿冲突提示具备警报语义', () => {
    it('本地旧版本保存触发 409 后冲突区暴露 role="alert"，完整保留双栏文本与原有编辑内容，解决后撤销警报', async () => {
      const backend = new ReplayBackend();
      const api = new LearningApi(backend.fetch);
      const user = userEvent.setup();
      const goalId = backend.seedReadyGoal();
      seedSession(goalId);
      renderApp(api);
      await screen.findByLabelText('你的理由与解释');

      const localText = '我的本地理由 A（设备二基于旧版本保存的文本）';
      const serverText = '另一设备草稿 B（设备一已保存到服务端的新文本）';
      await user.type(answerInput(), localText);
      backend.simulateOtherClientDraft(goalId, serverText);
      await user.click(screen.getByRole('button', { name: '保存草稿' }));

      const conflictCard = await screen.findByTestId('draft-conflict');
      expect(conflictCard).toBeVisible();
      expect(conflictCard).toHaveAttribute('role', 'alert');
      expect(screen.getByRole('alert')).toBe(conflictCard);
      expect(screen.getByTestId('draft-local-compare').textContent).toBe(localText);
      expect(screen.getByTestId('draft-server-compare').textContent).toBe(serverText);
      expect(screen.getByTestId('draft-local-compare')).toBeVisible();
      expect(screen.getByTestId('draft-server-compare')).toBeVisible();
      expect(answerInput().value).toBe(localText);
      expect(backend.putDraftCalls().length).toBe(1);

      await user.click(screen.getByRole('button', { name: /保留我的文本并基于 v1 保存/ }));
      await waitFor(() => expect(screen.queryByTestId('draft-conflict')).toBeNull());
      expect(screen.queryByRole('alert')).toBeNull();
      expect(backend.putDraftCalls().length).toBe(2);
      expect(backend.putDraftCalls()[1]!.body!.draft_revision).toBe(1);
      expect(answerInput().value).toBe(localText);
      expect(eventPostsOfType(backend, goalId, 'submit')).toHaveLength(0);
    });

    it('草稿冲突警报下选择“采用服务端草稿”后冲突消失并采用服务端文本', async () => {
      const backend = new ReplayBackend();
      const api = new LearningApi(backend.fetch);
      const user = userEvent.setup();
      const goalId = backend.seedReadyGoal();
      seedSession(goalId);
      renderApp(api);
      await screen.findByLabelText('你的理由与解释');

      const localText = '本地未确认草稿文本 X';
      const serverText = '服务端最新草稿文本 Y';
      await user.type(answerInput(), localText);
      backend.simulateOtherClientDraft(goalId, serverText);
      await user.click(screen.getByRole('button', { name: '保存草稿' }));

      await screen.findByTestId('draft-conflict');
      expect(screen.getByTestId('draft-conflict')).toHaveAttribute('role', 'alert');
      await user.click(screen.getByRole('button', { name: '采用服务端草稿' }));
      await waitFor(() => expect(screen.queryByTestId('draft-conflict')).toBeNull());
      expect(answerInput().value).toBe(serverText);
      expect(eventPostsOfType(backend, goalId, 'submit')).toHaveLength(0);
    });
  });
});
