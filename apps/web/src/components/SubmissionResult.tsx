import type { WorkbenchController, WorkbenchState } from '../controller';
import { directionLabel, helpStateLabel, progressStateLabel } from '../labels';
import type { CurrentTask, LatestAttempt } from '../types';

export function SubmissionResult({
  controller,
  state,
  task,
  attempt,
  submitRunning,
  showIndependentNextStep,
}: {
  controller: WorkbenchController;
  state: WorkbenchState;
  task: CurrentTask;
  attempt: LatestAttempt;
  submitRunning: boolean;
  showIndependentNextStep: boolean;
}) {
  const snap = state.snapshot!;
  const progress = snap.progress.find((item) => item.basis.includes(attempt.attempt_id));
  const busySubmit = Boolean(state.busy['event:submit']);
  const waiting = submitRunning || busySubmit;
  const askRunning = controller.hasActiveAsk();
  const paused = snap.status !== 'active';
  const resultLabel = waiting ? '正在核对' : progress ? progressStateLabel(progress.state) : '结果待确认';
  const helpLabel = helpStateLabel(attempt.help_state);
  const assisted = progress?.state === 'assisted' || (!['none', ''].includes(attempt.help_state) && progress?.state !== 'independent');
  const canReview = !waiting && !paused && !attempt.corrected && Boolean(progress);
  const progressState = progress?.state;
  const isRecheckable =
    canReview &&
    (progressState === 'assisted' || progressState === 'partial' || progressState === 'review' || progressState === 'pending');

  let resultExplanation = '原答已保存。服务端尚未给出本题结论，可稍等或只读刷新。';
  if (waiting) resultExplanation = '方向与理由已送交服务端核对，完成前不需要再次提交。';
  else if (progress?.state === 'independent') resultExplanation = '这次作答记为独立表现；它说明本题当次结果，不代表长期掌握。';
  else if (progress?.state === 'assisted') resultExplanation = '方向与理由已保存，但本题有帮助记录，因此记为辅导后表现，需要用新题检验独立说明。';
  else if (progress?.state === 'partial') resultExplanation = '本题结果为部分达到。下一步按导师安排用新题继续练习或复核。';
  else if (progress?.state === 'review') resultExplanation = '本题需要复核。原答保持不变，下一步用新题继续检验。';
  else if (progress?.state === 'pending') {
    resultExplanation =
      snap.mode === 'replay'
        ? '本题回放核对已完成：程序已核对方向，理由项按回放规则暂缓判定，结论记为待核（暂不授予掌握结论），并非尚未评估。原答已保存，反复刷新不会改变该结论。'
        : '本题评估已完成，理由依据暂未充分，结论记为待核（原答与评估结论均已保存），并非尚未给出结论。反复刷新不会改变该结论，可换一道复核题重新说明。';
  }
  else if (assisted) resultExplanation = '本题有帮助记录；原答与服务端结论均已保留。';

  const primary = (() => {
    if (waiting) {
      return <button type="button" className="primary big" disabled>正在核对方向与理由…</button>;
    }
    if (paused) {
      return (
        <button type="button" className="primary big" disabled={Boolean(state.busy['event:resume'])} onClick={() => void controller.resumeGoal()}>
          继续学习
        </button>
      );
    }
    if (snap.retryable_run) {
      return (
        <button type="button" className="primary big" disabled={Boolean(state.busy['event:retry']) || state.conflictRefreshing} onClick={() => void controller.retryFailedRun(snap.retryable_run!.run_id)}>
          重试失败步骤
        </button>
      );
    }
    if (showIndependentNextStep) {
      return (
        <button type="button" className="primary big" disabled={askRunning || Boolean(state.busy['event:ask']) || !state.browserOnline} onClick={() => void controller.askTutor('请出一道新的 K1 题检验我。', 'advance')}>
          {askRunning ? '换题请求处理中…' : '继续：换一道 K1 题'}
        </button>
      );
    }
    if (isRecheckable) {
      return (
        <button type="button" className="primary big" disabled={askRunning || Boolean(state.busy['event:ask']) || !state.browserOnline} onClick={() => void controller.askTutor('请出一道新的 K1 复核题检验我。', 'recheck')}>
          {askRunning ? '复核请求处理中…' : '继续：做一道复核题'}
        </button>
      );
    }
    return (
      <button type="button" className="primary big" disabled={state.loadingGoal} onClick={() => void controller.refreshSnapshot({ manual: true })}>
        {state.loadingGoal ? '正在读取…' : '刷新评估结果'}
      </button>
    );
  })();

  return (
    <section className="submission-result" data-testid="submission-result" aria-labelledby="submission-result-heading">
      <div className="result-status-line">
        <span className="tag">已交卷</span>
        <span className={`tag${progress?.state === 'assisted' || progress?.state === 'partial' || progress?.state === 'review' ? ' warn' : ' neutral'}`}>
          {resultLabel}
        </span>
      </div>
      <h2 id="submission-result-heading" className="panel-title">已交卷 · {resultLabel}</h2>
      <div role="status">
        <div className="result-quick-grid">
          <p><strong>方向：{directionLabel(attempt.direction)}</strong></p>
          <p><strong>理由已保存</strong>，原文可在下方查看。</p>
          <p><strong>帮助记录：</strong>{helpLabel}</p>
        </div>
        <p className="result-lead">{resultExplanation}</p>
        {snap.progress.some((item) => item.skill === 'K1') && (
          <p className="small">
            K1 进度状态：{progressStateLabel(snap.progress.find((item) => item.skill === 'K1')!.state)}
            （依据 {snap.progress.find((item) => item.skill === 'K1')!.basis.length} 条记录）
          </p>
        )}
      </div>

      {snap.message && <div className="band pre-wrap result-message" data-testid="server-message">{snap.message}</div>}

      <div className="next-box" data-testid={showIndependentNextStep ? 'independent-next-step' : undefined}>
        {primary}
        <p>
          {waiting
            ? '下一步：等待本题核对完成，页面不会自动重复交卷。'
            : showIndependentNextStep
              ? '下一步：准备好后由你点击换题，点击前不会请求新题。'
              : isRecheckable
                ? '下一步：点击后安排一道新的复核题，输入与帮助记录独立，不会把本次换题记为本题帮助，也不会重复提交原答。'
                : '下一步：以服务端最新快照和导师安排为准。'}
        </p>
      </div>

      <details className="record-fold">
        <summary>查看原答与更正记录</summary>
        <div className="fold-body">
          <h3>本题题面</h3>
          <p className="pre-wrap">{task.prompt}</p>
          <h3>理由原文（只读）</h3>
          <pre className="verbatim">{attempt.text}</pre>
          <p className="small">方向：{directionLabel(attempt.direction)} · 帮助：{helpLabel}</p>
          {attempt.corrected && <span className="tag warn">已更正撤回</span>}
          {!attempt.corrected && (
            <div className="actions">
              <button type="button" className="btn small-btn" disabled={Boolean(state.busy['event:correct'])} onClick={() => void controller.correctLatestAttempt('guessed')}>
                更正：刚才是猜的
              </button>
              <button type="button" className="btn small-btn" disabled={Boolean(state.busy['event:correct'])} onClick={() => void controller.correctLatestAttempt('external_help')}>
                更正：参考了外部帮助
              </button>
            </div>
          )}
        </div>
      </details>
    </section>
  );
}
