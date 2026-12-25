import { useEffect, useState, type FormEvent } from 'react';
import type { WorkbenchController, WorkbenchState } from '../controller';
import {
  helpStateLabel,
  progressStateLabel,
  purposeLabel,
} from '../labels';
import { ArrowUpIcon, SparkIcon } from './Icons';

export function TutorPanel({
  controller,
  state,
}: {
  controller: WorkbenchController;
  state: WorkbenchState;
}) {
  const snap = state.snapshot!;
  const task = snap.current_task;
  const [changeText, setChangeText] = useState('');
  const goalText = snap.goal;

  useEffect(() => {
    setChangeText('');
  }, [goalText]);

  const submitAsk = (e: FormEvent) => {
    e.preventDefault();
    void controller.askTutor();
  };

  const submitChange = (e: FormEvent) => {
    e.preventDefault();
    void controller.changeGoalText(changeText);
  };

  const askDisabled = controller.hasActiveAsk() || Boolean(state.busy['event:ask']) || !state.browserOnline;
  return (
    <aside id="tutor-panel" className="mentor region-tutor" aria-label="AI 私人导师">
      <h2 className="mobile-disclosure">
        <button
          type="button"
          aria-expanded={state.tutorOpenMobile}
          aria-controls="tutor-region-body"
          onClick={() => controller.toggleTutorMobile()}
        >
          <span>导师答疑与学习依据</span>
          <span aria-hidden="true">{state.tutorOpenMobile ? '−' : '+'}</span>
        </button>
      </h2>

      <div
        id="tutor-region-body"
        className={`region-body tutor-region${state.tutorOpenMobile ? '' : ' mobile-collapsed'}`}
      >
        <section className="sidecard tutor" aria-label="导师对话">
          <div className="tutor-head">
            <span className="teacher-avatar">
              <SparkIcon />
            </span>
            <div>
              <h3>AI 私人导师</h3>
              <span className="small">
                <span className="status-dot" />
                {snap.mode === 'live' ? '在线带学 · 根据反馈调整' : '回放模式 · 固定规则带学'}
              </span>
            </div>
          </div>

          {snap.message ? (
            <p className="msg-text" data-testid="tutor-message">
              {snap.message}
            </p>
          ) : (
            <p className="small">服务端暂未返回导师消息。</p>
          )}

          <p className="small">本题提示与示例集中在当前练习的「帮助」区域；这里可继续追问。</p>

          <div className="promptList" aria-label="常用提问">
            <button
              type="button"
              className="chip"
              disabled={askDisabled}
              onClick={() => void controller.askTutor('为什么目标概率越高，损失反而越小？')}
            >
              为什么概率高损失小？
            </button>
            <span className="small">需要新题时，请使用当前结果中的唯一下一步。</span>
          </div>

          <div className="chatComposer">
            <form onSubmit={submitAsk} aria-label="导师答疑表单">
              <label
                htmlFor="ask-input"
                className="small"
                style={{ display: 'block', marginBlockEnd: 6, color: '#456b58' }}
              >
                随时打断，向导师提问
              </label>
              <textarea
                id="ask-input"
                rows={2}
                maxLength={4000}
                value={state.askDraft}
                onChange={(e) => controller.editAskDraft(e.target.value)}
                placeholder="问一个概念，或告诉我哪里没听懂…"
              />
              <div className="composer-foot">
                <span className="hint">检验中提问可能计入帮助；失败时文本保留</span>
                <button
                  type="submit"
                  className="send"
                  aria-label="发送问题"
                  disabled={askDisabled || !state.askDraft.trim()}
                >
                  <ArrowUpIcon />
                </button>
              </div>
            </form>
          </div>
        </section>

        <section className="sidecard" aria-label="为什么这样学">
          <h3>为什么这样学 · 进度依据</h3>
          <p style={{ marginBlock: '0 8px' }}>
            当前活动性质：<strong>{task ? purposeLabel(task.purpose) : '暂无活动'}</strong>
            {task ? `（${helpStateLabel(task.help_state)}）` : ''}
          </p>
          {snap.progress.length > 0 ? (
            snap.progress.map((p, idx) => (
              <div className="progress-item" key={`${p.skill}-${idx}`}>
                <div className="pair">
                  <strong>{p.skill || 'K1'} 能力状态</strong>
                  <span className="tag neutral">{progressStateLabel(p.state)}</span>
                </div>
                <div className="small" style={{ marginBlockStart: 4 }}>
                  有效依据记录：{p.basis.length} 条（结论由服务端核对保存）
                </div>
                {p.quote && (
                  <div className="quote-box">
                    <div className="small" style={{ color: '#567264' }}>
                      引用的你的原答片段
                    </div>
                    <div className="pre-wrap">{p.quote}</div>
                  </div>
                )}
              </div>
            ))
          ) : (
            <p className="small">尚无已保存的能力结论记录，先完成当前题面试试。</p>
          )}
          <p className="small" style={{ marginBlockEnd: 0 }}>
            {snap.mode === 'replay'
              ? '当前为服务端 replay 回放：程序核对方向，理由不做真实语义评分，也不授予掌握结论。'
              : '当前为服务端 live 模式：题面、独立评估与教学决定均由后端返回。'}
          </p>
        </section>

        <section className="sidecard" aria-label="停点与恢复">
          <h3>停点与恢复</h3>
          <p>
            当前状态：<strong>{snap.status === 'paused' ? '已暂停' : snap.status}</strong>
            {snap.resume_task_id ? ' · 存在返回点记录' : ''}
          </p>
          <div className="actions" style={{ marginBlock: '8px 10px' }}>
            {snap.status !== 'paused' ? (
              <button
                type="button"
                className="btn"
                disabled={Boolean(state.busy['event:pause'])}
                onClick={() => void controller.pauseGoal()}
              >
                暂停并保存停点
              </button>
            ) : (
              <button
                type="button"
                className="primary"
                disabled={Boolean(state.busy['event:resume'])}
                onClick={() => void controller.resumeGoal()}
              >
                继续学习（resume）
              </button>
            )}
            <span className="small">停点由服务端保存</span>
          </div>

          <details className="compact-details">
            <summary>调整目标描述（change_goal）</summary>
            <form onSubmit={submitChange} style={{ marginBlockStart: 10 }}>
              <label htmlFor="change-goal-input" className="small" style={{ display: 'block', marginBlockEnd: 5 }}>
                新的目标描述
              </label>
              <textarea
                id="change-goal-input"
                className="answer-area"
                style={{ minBlockSize: 72, fontSize: 13 }}
                rows={2}
                maxLength={4000}
                value={changeText}
                onChange={(e) => setChangeText(e.target.value)}
                placeholder="说明希望调整的学习重点或时间范围"
              />
              <div className="actions">
                <button
                  type="submit"
                  className="btn small-btn"
                  disabled={!changeText.trim() || Boolean(state.busy['event:change_goal'])}
                >
                  提交目标调整
                </button>
              </div>
            </form>
          </details>
        </section>
      </div>
    </aside>
  );
}
