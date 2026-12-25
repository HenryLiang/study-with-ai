import { useEffect, useRef, useState, type ReactNode } from 'react';
import {
  confirmedAttemptForTask,
  previousAttemptFeedbackText,
  type WorkbenchController,
  type WorkbenchState,
} from '../controller';
import {
  directionLabel,
  helpDeliveryLabel,
  helpKindLabel,
  helpStateLabel,
  progressStateLabel,
  purposeLabel,
  runStatusLabel,
  taskKindLabel,
  TERMINAL_RUN_STATUSES,
} from '../labels';
import type { CurrentTask, Direction, HelpKind } from '../types';
import { SubmissionResult } from './SubmissionResult';
import '../feedback.css';

function focusAskInput(controller: WorkbenchController) {
  controller.expandTutorMobile();
  setTimeout(() => {
    document.getElementById('ask-input')?.focus();
  }, 0);
}

function AnswerEditor({
  confirmed,
  matches,
  children,
}: {
  confirmed: boolean;
  matches: boolean;
  children: ReactNode;
}) {
  const [open, setOpen] = useState(!confirmed || !matches);
  useEffect(() => {
    if (confirmed && !matches) setOpen(true);
  }, [confirmed, matches]);
  return (
    <details
      className={confirmed ? 'answer-editor-fold' : 'answer-editor-inline'}
      open={open}
      onToggle={(event) => setOpen(event.currentTarget.open)}
    >
      <summary hidden={!confirmed}>
        {matches ? '查看或继续编辑本题草稿' : '继续编辑本题未提交草稿'}
      </summary>
      <div className="answer-editor-content" aria-hidden={confirmed && !open}>
        {children}
      </div>
    </details>
  );
}

function HelpDisclosure({
  controller,
  state,
  task,
  canHelp,
  isPaused,
}: {
  controller: WorkbenchController;
  state: WorkbenchState;
  task: CurrentTask;
  canHelp: boolean;
  isPaused: boolean;
}) {
  const [open, setOpen] = useState(task.helps.length > 0);
  useEffect(() => {
    if (task.helps.length > 0) setOpen(true);
  }, [task.helps.length]);
  return (
    <details
      className="help-disclosure"
      data-testid="activity-help"
      open={open}
      onToggle={(event) => setOpen(event.currentTarget.open)}
    >
      <summary>{task.helps.length > 0 ? '本题已使用帮助 · 查看帮助记录' : '需要帮助？查看提示与示例'}</summary>
      <div className="fold-body">
        <p className="small">求助会先记录帮助暴露；提示后答对不会直接记为独立达标。</p>
        {canHelp && (
          <div className="actions">
            {(
              [
                { kind: 'hint', label: '看提示' },
                { kind: 'example', label: '看示例' },
                { kind: 'review', label: '概念回顾' },
              ] as const
            ).map((item) => (
              <button
                key={item.kind}
                type="button"
                className="btn small-btn"
                disabled={isPaused || Boolean(state.busy[`event:help:${item.kind}`])}
                onClick={() => void controller.requestHelp(item.kind as HelpKind)}
              >
                {item.label}
              </button>
            ))}
          </div>
        )}
        {task.helps.map((help, index) => (
          <div className="help-record" key={`${help.kind}-${index}`}>
            <strong>{helpKindLabel(help.kind)} · {helpDeliveryLabel(help.status)}</strong>
            <p className="pre-wrap">{help.text ?? '该帮助已记录，但展示文本不可用或展示状态待确认。'}</p>
          </div>
        ))}
      </div>
    </details>
  );
}

export function ActivityPanel({
  controller,
  state,
}: {
  controller: WorkbenchController;
  state: WorkbenchState;
}) {
  const snap = state.snapshot!;
  const task = snap.current_task;
  const slot = task ? state.drafts[task.id] : null;
  const text = slot ? slot.text : task ? task.draft : '';
  const confirmedAttempt = task ? confirmedAttemptForTask(snap, task) : null;
  const matchesConfirmedAttempt = confirmedAttempt?.text === text;
  const direction = task ? state.directionByTask[task.id] : undefined;
  const declaredHelp = task ? (state.declaredHelpByTask[task.id] ?? 'none') : 'none';
  const isPaused = snap.status !== 'active';
  const canSubmitControl = task ? task.controls.includes('submit') || task.controls.length === 0 : false;
  const hasDirectionControl = task ? task.controls.includes('direction') || task.controls.length === 0 : false;
  const canHelp = task ? task.controls.includes('help') : false;

  const activeRunMap = new Map<string, { status: string; kind: string }>();
  for (const pr of snap.pending_runs) {
    if (!TERMINAL_RUN_STATUSES.has(pr.status)) {
      activeRunMap.set(pr.run_id, { status: pr.status, kind: pr.kind });
    }
  }
  for (const runId of state.activeRunIds) {
    const known = state.runStatuses[runId];
    if (known && TERMINAL_RUN_STATUSES.has(known.status)) continue;
    if (!activeRunMap.has(runId)) {
      activeRunMap.set(runId, {
        status: known?.status ?? 'received',
        kind: known?.kind ?? '',
      });
    }
  }
  const activeRuns = Array.from(activeRunMap.entries());
  const hasActiveRuns = activeRuns.length > 0;
  const submitRunning = activeRuns.some(([, r]) => r.kind === 'submit');
  const hasConfirmedResult = Boolean(confirmedAttempt);
  const latestAttempt = snap.latest_attempt;
  const previousAttempt =
    task &&
    latestAttempt &&
    !latestAttempt.corrected &&
    (latestAttempt.task_id !== task.id || latestAttempt.task_version !== task.version)
      ? latestAttempt
      : null;
  const previousProgress = previousAttempt
    ? snap.progress.find((p) => p.skill === 'K1' && p.basis.includes(previousAttempt.attempt_id))
    : undefined;
  const previousFeedbackText = previousAttempt
    ? previousAttemptFeedbackText(
        snap,
        previousAttempt.attempt_id,
        previousProgress?.state,
        state.attemptFeedbackById,
      )
    : '';
  const previousFeedbackRef = useRef<HTMLElement | null>(null);
  const seenPreviousAttemptRef = useRef<string | null>(null);
  const previousAttemptId = previousAttempt?.attempt_id ?? null;
  useEffect(() => {
    if (!previousAttemptId) {
      seenPreviousAttemptRef.current = null;
      return;
    }
    if (seenPreviousAttemptRef.current === previousAttemptId) return;
    seenPreviousAttemptRef.current = previousAttemptId;
    const el = previousFeedbackRef.current;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    const viewportHeight = window.innerHeight || document.documentElement.clientHeight;
    if (rect.top < 0 || rect.bottom > viewportHeight) {
      el.scrollIntoView?.({ block: 'start' });
    }
  }, [previousAttemptId]);

  const busySubmit = Boolean(state.busy['event:submit']);
  const submitDisabled =
    busySubmit ||
    isPaused ||
    !canSubmitControl ||
    !text.trim() ||
    text.length > 4000 ||
    (hasDirectionControl && direction !== 'up' && direction !== 'down');

  const directionMissing = hasDirectionControl && direction !== 'up' && direction !== 'down';
  const textTooLong = text.length > 4000;
  const showIndependentNextStep = Boolean(
    confirmedAttempt &&
      !confirmedAttempt.corrected &&
      !submitRunning &&
      !busySubmit &&
      snap.progress.some(
        (p) => p.skill === 'K1' && p.state === 'independent' && p.basis.includes(confirmedAttempt.attempt_id),
      ),
  );

  return (
    <article
      id="activity-panel"
      className="panel region-activity"
      aria-labelledby={confirmedAttempt ? 'submission-result-heading' : 'activity-heading'}
      tabIndex={-1}
    >
      <div className="panelhead">
        <div className="row">
          <b>
            {task
              ? task.kind === 'teach'
                ? '导师公开讲解'
                : `${purposeLabel(task.purpose)} · ${taskKindLabel(task.kind)}`
              : '当前活动'}
          </b>
          {task && <span className="tag">{task.skill || 'K1'}</span>}
        </div>
        <span className="small">{isPaused ? '已暂停' : confirmedAttempt ? '结果与下一步' : '当前练习'}</span>
      </div>

      <div className="panelbody">
        {hasActiveRuns && (
          <div className="band band-stack" role="status" style={{ marginBlockEnd: 14 }}>
            <div>
              <strong>{submitRunning ? '回答已保存，正在核对。' : '任务已受理，正在处理。'}</strong>{' '}
              <span className="small">
                轮询运行状态直至终态后重读快照，不会重复交卷或重复评分。
              </span>
            </div>
            <div className="small">运行编号和版本可在下方「运行详情与学习设置」中查看。</div>
          </div>
        )}

        {snap.retryable_run && (
          <div className="band warn" style={{ marginBlockEnd: 14 }}>
            <div className="banner-inner">
              <div>
                <strong>上一轮处理失败，已保存的进度可以恢复。</strong>
                <div className="small" style={{ color: '#6d552b' }}>
                  可恢复步骤类型：{snap.retryable_run.kind}（重试沿用已保存的原答与结果）
                </div>
              </div>
              {!confirmedAttempt && (
                <button
                  type="button"
                  className="primary"
                  disabled={Boolean(state.busy['event:retry']) || state.conflictRefreshing}
                  onClick={() => void controller.retryFailedRun(snap.retryable_run!.run_id)}
                >
                  重试失败步骤
                </button>
              )}
            </div>
          </div>
        )}

        {isPaused && (
          <div className="band warn" style={{ marginBlockEnd: 14 }}>
            <div className="banner-inner">
              <div>
                <strong>学习已暂停。</strong> 题面、草稿与停点均已保留；本地仍可修改草稿文字，提交与求助将在继续后开放。
              </div>
              {!confirmedAttempt && (
                <button
                  type="button"
                  className="primary"
                  disabled={Boolean(state.busy['event:resume'])}
                  onClick={() => void controller.resumeGoal()}
                >
                  继续学习
                </button>
              )}
            </div>
          </div>
        )}

        {!task && (
          <div className="empty" style={{ padding: '22px', background: '#f4f7f3', borderRadius: 12 }}>
            <h2 id="activity-heading" className="panel-title">
              当前暂无活动题面
            </h2>
            <p className="muted" style={{ fontSize: 14, marginBlock: '8px 12px' }}>
              {snap.message
                ? '上方与导师区显示的是服务端当前公开消息。'
                : '服务端尚未返回当前活动，可刷新快照或请导师出题。'}
            </p>
            {!isPaused && (
              <div className="actions">
                <button
                  type="button"
                  className="btn"
                  disabled={Boolean(state.busy['event:ask'])}
                  onClick={() => void controller.askTutor('请出一道 K1 公开题检验我。')}
                >
                  请导师出一道 K1 题
                </button>
                <button type="button" className="plain" onClick={() => focusAskInput(controller)}>
                  向导师说明情况
                </button>
              </div>
            )}
          </div>
        )}

        {task && (
          <>
            {previousAttempt && (
              <section
                ref={previousFeedbackRef}
                className="band previous-feedback"
                data-testid="previous-attempt-feedback"
                aria-labelledby="previous-attempt-feedback-heading"
              >
                <div className="previous-feedback-head">
                  <h2 id="previous-attempt-feedback-heading" className="previous-feedback-title">
                    上一题结果与反馈
                  </h2>
                  <div className="previous-feedback-tags">
                    <span className="tag neutral">已交卷</span>
                    {previousProgress && (
                      <span
                        className={`tag${previousProgress.state === 'independent' ? ' neutral' : ' warn'}`}
                        data-testid="previous-attempt-state"
                      >
                        {progressStateLabel(previousProgress.state)}
                      </span>
                    )}
                  </div>
                </div>
                <div role="status" className="previous-feedback-body">
                  <p className="result-lead pre-wrap previous-feedback-message" data-testid="previous-attempt-message">
                    {previousFeedbackText}
                  </p>
                  <div className="meta-grid previous-feedback-meta">
                    <span>方向：{directionLabel(previousAttempt.direction)}</span>
                    <span>帮助记录：{helpStateLabel(previousAttempt.help_state)}</span>
                  </div>
                  {previousProgress?.quote && (
                    <p className="small pre-wrap previous-feedback-quote">
                      理由依据引用：{previousProgress.quote}
                    </p>
                  )}
                  <p className="small pre-wrap previous-feedback-answer" data-testid="previous-attempt-answer">
                    上一题原答：{previousAttempt.text}
                  </p>
                </div>
              </section>
            )}

            <div className="row" style={{ gap: 6 }}>
              <span className="tag neutral">{purposeLabel(task.purpose)}</span>
              <span className="tag neutral">{taskKindLabel(task.kind)}</span>
              {task.purpose === 'recheck' && (
                <span className="tag warn">复核任务</span>
              )}
            </div>

            {confirmedAttempt && (
              <SubmissionResult
                controller={controller}
                state={state}
                task={task}
                attempt={confirmedAttempt}
                submitRunning={submitRunning}
                showIndependentNextStep={showIndependentNextStep}
              />
            )}

            {!confirmedAttempt && (task.kind === 'teach' ? (
              <div className="teach-card">
                <div className="small" style={{ color: '#5f7b6c', marginBlockEnd: 6 }}>
                  公开讲解 · 由服务端返回
                </div>
                <h2 id="activity-heading" className="visually-hidden">
                  导师公开讲解
                </h2>
                <div className="prompt-box pre-wrap" data-testid="task-prompt">
                  {task.prompt}
                </div>
              </div>
            ) : (
              <>
                <h2 id="activity-heading" className="panel-title">
                  {task.purpose === 'recheck' ? '复核检验题' : '本轮 K1 题面'}
                </h2>
                <div className="prompt-box pre-wrap" data-testid="task-prompt">
                  {task.prompt}
                </div>
              </>
            ))}

            {task.kind === 'teach' ? (
              <div className="actions" style={{ marginBlock: '14px 20px' }}>
                <button
                  type="button"
                  className="primary"
                  disabled={isPaused || Boolean(state.busy['event:ask'])}
                  onClick={() => void controller.askTutor('我看过讲解了，请出一道 K1 题检验我。')}
                >
                  请出一道 K1 题检验我
                </button>
                <button
                  type="button"
                  className="plain"
                  onClick={() => focusAskInput(controller)}
                >
                  向导师追问讲解
                </button>
              </div>
            ) : (
              <AnswerEditor
                key={confirmedAttempt?.attempt_id ?? task.id}
                confirmed={hasConfirmedResult}
                matches={matchesConfirmedAttempt}
              >
              <form
                aria-label="作答表单"
                onSubmit={(e) => {
                  e.preventDefault();
                  void controller.submitCurrentAnswer();
                }}
                noValidate
              >
                {hasDirectionControl && (
                  <fieldset className="direction-field field-group">
                    <legend>损失怎样变化？（请选择方向）</legend>
                    <div className="choice-row">
                      {(
                        [
                          { value: 'up', title: '增大', desc: '损失上升' },
                          { value: 'down', title: '减小', desc: '损失下降' },
                        ] as const
                      ).map((opt) => (
                        <label
                          key={opt.value}
                          className={`choice${direction === opt.value ? ' chosen' : ''}`}
                        >
                          <input
                            type="radio"
                            name={`direction-${task.id}`}
                            value={opt.value}
                            checked={direction === opt.value}
                            onChange={() => controller.setDirection(opt.value as Direction)}
                          />
                          <span>
                            <strong>{opt.title}</strong>{' '}
                            <small>{opt.desc}</small>
                          </span>
                        </label>
                      ))}
                    </div>
                  </fieldset>
                )}

                <div className="field-group">
                  <label htmlFor="answer-input" className="field-label">
                    你的理由与解释
                  </label>
                  <textarea
                    id="answer-input"
                    className="answer-area"
                    rows={5}
                    maxLength={20000}
                    value={text}
                    onChange={(e) => controller.editAnswerText(e.target.value)}
                    placeholder="用自己的话说明理由：目标词概率怎样变，为什么会影响损失…"
                    aria-describedby="draft-status answer-hint"
                  />
                  <div id="answer-hint" className="small" style={{ marginBlockStart: 6 }}>
                    提交需非空且不超过 4000 字；当前 {text.length} 字。草稿版本独立于学习版本，不会触发评分。
                    {textTooLong && (
                      <span style={{ color: '#805929' }}> 当前文本超过提交长度上限，仍可保存草稿，精简后再交卷。</span>
                    )}
                  </div>
                </div>

                <details className="help-declaration">
                  <summary>帮助与把握声明</summary>
                  <div className="field-group">
                    <label htmlFor="declared-help" className="field-label">
                      如实声明本次作答情况
                    </label>
                    <select
                      id="declared-help"
                      className="select-input"
                      value={declaredHelp}
                      onChange={(e) =>
                        controller.setDeclaredHelp(
                          e.target.value as 'none' | 'guessed' | 'external_help',
                        )
                      }
                    >
                      <option value="none">无额外外部帮助，非猜测作答</option>
                      <option value="guessed">这次是猜的（不作为独立依据）</option>
                      <option value="external_help">参考了外部帮助（不计独立表现）</option>
                    </select>
                    <div className="small" style={{ marginBlockStart: 5 }}>
                      服务端记录的本题帮助状态：{helpStateLabel(task.help_state)}
                    </div>
                  </div>
                </details>

                <div id="draft-status" className="draft-bar" aria-live="off">
                  <div className="row">
                    <span data-testid="draft-status-text">
                      {slot?.saving
                        ? '草稿保存中…'
                        : slot?.conflict
                          ? '草稿版本冲突，待你选择保留方式'
                          : slot?.networkError
                            ? '草稿保存未确认（网络异常），文本已保留'
                            : matchesConfirmedAttempt
                              ? '原答已提交并保存（见上方原答）'
                              : slot?.dirty
                                ? `有未保存更改（基于草稿版本 ${slot.baseDraftRevision}）`
                                : `草稿已同步（版本 ${slot?.baseDraftRevision ?? task.draft_revision}）`}
                    </span>
                    <label className="check-label">
                      <input
                        type="checkbox"
                        checked={state.draftAutosave}
                        onChange={(e) => controller.toggleDraftAutosave(e.target.checked)}
                      />
                      自动保存草稿
                    </label>
                  </div>
                  <button
                    type="button"
                    className="btn small-btn"
                    disabled={Boolean(slot?.saving) || Boolean(slot?.conflict)}
                    onClick={() => void controller.saveDraftNow()}
                  >
                    保存草稿
                  </button>
                </div>

                {slot?.conflict && (
                  <div className="band warn" style={{ marginBlockStart: 12 }} data-testid="draft-conflict" role="alert">
                    <strong>服务端草稿已被更新，你的本地文本未覆盖。</strong>
                    <div className="draft-compare">
                      <div>
                        <h4>我的未确认文本</h4>
                        <pre className="compare-pre" data-testid="draft-local-compare">
                          {slot.text}
                        </pre>
                      </div>
                      <div>
                        <h4>服务端草稿（草稿版本 {slot.conflict.serverDraftRevision}）</h4>
                        <pre className="compare-pre server" data-testid="draft-server-compare">
                          {slot.conflict.serverText}
                        </pre>
                      </div>
                    </div>
                    <div className="actions">
                      <button
                        type="button"
                        className="btn"
                        disabled={slot.saving}
                        onClick={() => void controller.resolveDraftConflict('use-server', task.id)}
                      >
                        采用服务端草稿
                      </button>
                      <button
                        type="button"
                        className="primary"
                        disabled={slot.saving || !slot.text.trim()}
                        onClick={() => void controller.resolveDraftConflict('keep-mine', task.id)}
                      >
                        保留我的文本并基于 v{slot.conflict.serverDraftRevision} 保存
                      </button>
                    </div>
                  </div>
                )}

                {(canHelp || task.helps.length > 0) && (
                  <HelpDisclosure
                    key={task.id}
                    controller={controller}
                    state={state}
                    task={task}
                    canHelp={canHelp}
                    isPaused={isPaused}
                  />
                )}

                <div className="actions endrow">
                  <span className="small" style={{ maxWidth: '60%' }}>
                    {directionMissing
                      ? '请选择损失方向后提交。'
                      : hasActiveRuns
                        ? '已有运行在处理；新事件会按版本受理，旧运行可能转为“已被取代”。'
                        : '方向与理由交由服务端核对，本页不做客户端评分。'}
                  </span>
                  <div className="row">
                    <button
                      type="button"
                      className="plain small-btn"
                      onClick={() => focusAskInput(controller)}
                    >
                      问导师
                    </button>
                    <button type="submit" className="primary" disabled={submitDisabled}>
                      {busySubmit ? '正在交卷…' : '提交作答'}
                    </button>
                  </div>
                </div>
              </form>
              </AnswerEditor>
            )}
          </>
        )}

        {!confirmedAttempt && (
        <details className="record-fold" data-testid="learning-records">
          <summary>查看学习记录与上一题原答</summary>
          <div className="result-box fold-body" aria-labelledby="result-heading">
          <div className="pair">
            <h3 id="result-heading">当前结果与复核</h3>
            <span className="small num">只读快照 · r{snap.revision}</span>
          </div>

          {snap.message ? (
            <div className="band pre-wrap" data-testid="server-message">
              {snap.message}
            </div>
          ) : (
            <div className="small">服务端暂未返回结果消息。</div>
          )}

          {snap.latest_attempt ? (
            <div className="corrected-box" style={{ marginBlockStart: 12 }}>
              <div className="pair">
                <strong style={{ fontSize: 13, color: '#315e4e' }}>最近一次原答（只读保留）</strong>
                <div className="row" style={{ gap: 6 }}>
                  {snap.latest_attempt.corrected && <span className="tag warn">已更正撤回</span>}
                  <span className="tag neutral">
                    方向：{directionLabel(snap.latest_attempt.direction)}
                  </span>
                </div>
              </div>
              <p className="pre-wrap" style={{ color: '#243f33', marginBlock: '8px 8px', fontSize: 14 }}>
                {snap.latest_attempt.text}
              </p>
              <div className="meta-grid">
                <span>帮助状态：{helpStateLabel(snap.latest_attempt.help_state)}</span>
                <span>
                  {snap.latest_attempt.task_id === task?.id ? '属于当前题面' : '属于先前题面（不会自动投到当前题）'}
                </span>
              </div>
              {!snap.latest_attempt.corrected && (
                <div className="actions" style={{ marginBlockStart: 6 }}>
                  <button
                    type="button"
                    className="btn small-btn"
                    disabled={Boolean(state.busy['event:correct'])}
                    onClick={() => void controller.correctLatestAttempt('guessed')}
                  >
                    更正：刚才是猜的
                  </button>
                  <button
                    type="button"
                    className="btn small-btn"
                    disabled={Boolean(state.busy['event:correct'])}
                    onClick={() => void controller.correctLatestAttempt('external_help')}
                  >
                    更正：参考了外部帮助
                  </button>
                </div>
              )}
            </div>
          ) : (
            <p className="small" style={{ marginBlockStart: 10 }}>
              尚未提交过原答。提交并核对后，这里会显示本人最近原答与服务端结论。
            </p>
          )}

          {snap.progress.some((p) => p.skill === 'K1') && (
            <p className="small" style={{ marginBlockStart: 10 }}>
              K1 进度状态：
              {progressStateLabel(snap.progress.find((p) => p.skill === 'K1')!.state)}
              （依据 {snap.progress.find((p) => p.skill === 'K1')!.basis.length} 条记录）
            </p>
          )}
          </div>
        </details>
        )}

        <details className="diagnostic-fold" data-testid="activity-diagnostics">
          <summary>运行详情与学习设置</summary>
          <div className="fold-body">
            <div className="meta-grid">
              <span className="num">goal_id: {snap.goal_id}</span>
              <span className="num">学习版本 r{snap.revision}</span>
              {task && <span className="num">任务 v{task.version}</span>}
              {activeRuns.map(([runId, run]) => (
                <span className="num" key={runId}>{runId.slice(0, 14)}… · {runStatusLabel(run.status)}</span>
              ))}
            </div>
            <div className="actions">
              <button
                type="button"
                className="btn small-btn"
                disabled={state.loadingGoal}
                onClick={() => void controller.refreshSnapshot({ manual: true })}
              >
                {state.loadingGoal ? '读取中…' : '刷新快照'}
              </button>
              {!isPaused ? (
                <button
                  type="button"
                  className="btn small-btn"
                  disabled={Boolean(state.busy['event:pause'])}
                  onClick={() => void controller.pauseGoal()}
                >
                  暂停学习
                </button>
              ) : (
                <button
                  type="button"
                  className="btn small-btn"
                  disabled={Boolean(state.busy['event:resume'])}
                  onClick={() => void controller.resumeGoal()}
                >
                  继续学习
                </button>
              )}
            </div>
          </div>
        </details>
      </div>
    </article>
  );
}
