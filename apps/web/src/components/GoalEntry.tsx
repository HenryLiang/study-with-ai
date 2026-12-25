import { useState, type FormEvent } from 'react';
import type { WorkbenchController, WorkbenchState } from '../controller';
import { NEW_GOAL_TEXT_KEY, readSessionText, writeSessionText } from '../storage';
import { DEFAULT_K1_GOAL, K1_SCOPE_NOTE, K1_TOPIC } from '../topic';

function TokenForm({
  controller,
  idPrefix,
  submitLabel,
  hasGoalInUrl,
}: {
  controller: WorkbenchController;
  idPrefix: string;
  submitLabel: string;
  hasGoalInUrl: boolean;
}) {
  const [value, setValue] = useState('');
  const [show, setShow] = useState(false);
  const inputId = `${idPrefix}-token`;
  const toggleLabel = show ? '隐藏 token' : '显示 token';

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!value.trim()) return;
    controller.setToken(value);
    setValue('');
  };

  return (
    <form onSubmit={submit} aria-label="身份 token 表单">
      <label htmlFor={inputId} className="field-label">
        本机身份 token
      </label>
      <div className="token-row">
        <input
          id={inputId}
          type={show ? 'text' : 'password'}
          className="text-input"
          value={value}
          onChange={(e) => setValue(e.target.value)}
          autoComplete="off"
          autoCapitalize="none"
          autoCorrect="off"
          spellCheck={false}
          placeholder="粘贴 python -m learning.user 输出的 token"
        />
        <button
          type="button"
          className="btn"
          aria-pressed={show}
          onClick={() => setShow((s) => !s)}
        >
          {toggleLabel}
        </button>
      </div>
      <p className="small" style={{ marginBlock: '8px 12px' }}>
        token 仅放入请求头 <code>Authorization</code> 并保存在当前标签页{' '}
        <code>sessionStorage</code>，不会进入 URL、源码或 <code>localStorage</code>。
        {hasGoalInUrl ? ' 已识别 URL 中的 goal_id，验证后将只读恢复快照。' : ' 关闭标签页即清除，重新打开时可再次输入同一 token。'}
      </p>
      <button type="submit" className="primary" disabled={!value.trim()}>
        {submitLabel}
      </button>
    </form>
  );
}

export function InitialTokenGate({
  controller,
  hasGoalInUrl,
  authError,
}: {
  controller: WorkbenchController;
  hasGoalInUrl: boolean;
  authError?: string | null;
}) {
  return (
    <section className="gate-wrap" aria-labelledby="gate-title">
      <div className="gate-card">
        <span className="tag">固定主题 · 本机学习</span>
        <h1 id="gate-title" style={{ marginBlock: '12px 10px' }}>
          {K1_TOPIC}
        </h1>
        <p className="lede">
          通过几道判断与解释练习，判断目标词概率变化时训练损失会增大还是减小，并说清楚理由。
        </p>
        <p className="scope-note">{K1_SCOPE_NOTE}</p>
        <h2 className="entry-subtitle">使用本机身份开始</h2>
        <p className="muted pre-wrap" style={{ fontSize: 14, marginBlockEnd: 18 }}>
          输入既有本机身份 token 后开始这项学习；已有目标可通过 URL 中的 goal_id 只读恢复。
        </p>
        {authError && (
          <div className="band warn" role="alert" style={{ marginBlockEnd: 14 }}>
            {authError}
          </div>
        )}
        <TokenForm
          controller={controller}
          idPrefix="gate"
          submitLabel="使用此身份进入工作台"
          hasGoalInUrl={hasGoalInUrl}
        />
      </div>
    </section>
  );
}

export function ReauthBanner({
  controller,
  state,
}: {
  controller: WorkbenchController;
  state: WorkbenchState;
}) {
  const verifyingPending = Boolean(state.token && state.goalId && state.identityBlocked);
  if (!state.authError && !verifyingPending) return null;
  return (
    <div className="inline-auth" role={state.authError ? 'alert' : 'status'}>
      <strong style={{ fontSize: 14, color: '#805929' }}>
        {state.authError ?? '新身份尚未通过当前目标的读取验证，旧快照与待确认记录暂不展示。'}
      </strong>
      <p className="small" style={{ marginBlock: '6px 10px', color: '#6d552b' }}>
        只有新 token 成功读取同一目标后才会重新显示快照与该目标待确认项；同一用户的本地未保存输入会保留，未提交的新目标正文与未确认创建不会跨 token 保留。
      </p>
      <TokenForm
        controller={controller}
        idPrefix="reauth"
        submitLabel="更新身份并只读重读"
        hasGoalInUrl={Boolean(state.goalId)}
      />
    </div>
  );
}

export function GoalEntryPanel({
  controller,
  state,
  dismissible,
}: {
  controller: WorkbenchController;
  state: WorkbenchState;
  dismissible: boolean;
}) {
  const [newGoalText, setNewGoalText] = useState(
    () => readSessionText(NEW_GOAL_TEXT_KEY) || DEFAULT_K1_GOAL,
  );
  const [openId, setOpenId] = useState('');
  const busyCreate = Boolean(state.busy['createGoal']);
  const offTopic = Boolean(newGoalText.trim()) && !/(目标词|概率|损失|大模型|训练)/.test(newGoalText);

  const submitCreate = (e: FormEvent) => {
    e.preventDefault();
    void controller.createGoal(newGoalText);
  };

  const submitOpen = (e: FormEvent) => {
    e.preventDefault();
    if (!openId.trim()) return;
    void controller.openGoal(openId);
  };

  return (
    <section className="gate-wrap" aria-label="建立或打开目标">
      <div className="gate-card" style={{ padding: '22px 24px' }}>
        <div className="pair" style={{ marginBlockEnd: 8 }}>
          <div>
            <h2 style={{ font: '650 23px/1.45 var(--serif)' }}>{K1_TOPIC}</h2>
            <p className="lede">
              先判断训练损失的方向，再用自己的话解释目标词概率与损失的关系。
            </p>
            <p className="scope-note">{K1_SCOPE_NOTE}</p>
          </div>
          {dismissible && (
            <button type="button" className="btn small-btn" onClick={() => controller.setShowGoalSwitcher(false)}>
              返回当前活动
            </button>
          )}
        </div>

        <div className="gate-grid">
          <div className="sidecard" style={{ marginBlockEnd: 0 }}>
            <h3>建立新目标</h3>
            <form onSubmit={submitCreate}>
              <div className="field-group" style={{ marginBlockStart: 4 }}>
                <label htmlFor="new-goal-text" className="field-label">
                  你的目标原话（只作记录，不改变固定题域）
                </label>
                <textarea
                  id="new-goal-text"
                  className="answer-area"
                  style={{ minBlockSize: 96, fontSize: 14 }}
                  rows={3}
                  maxLength={4000}
                  value={newGoalText}
                  onChange={(e) => {
                    setNewGoalText(e.target.value);
                    writeSessionText(NEW_GOAL_TEXT_KEY, e.target.value);
                  }}
                  placeholder="例如：我想弄明白大模型训练里，预测错了为什么还能进步"
                />
              </div>
              <p className="small">
                开始后会调用学习接口；题面与评估仍只属于上述固定主题，前端不会在浏览器内模拟评分。
              </p>
              {offTopic && (
                <p className="scope-warning" role="note">
                  这段原话不会切换课程。开始后仍会进入固定主题「{K1_TOPIC}」，你可以保留原话作为学习动机记录。
                </p>
              )}
              <div className="actions">
                <button type="submit" className="primary big" disabled={busyCreate || !newGoalText.trim()}>
                  {busyCreate ? '正在开始…' : '开始这项学习'}
                </button>
              </div>
            </form>
          </div>

          <div className="sidecard" style={{ marginBlockEnd: 0 }}>
            <h3>打开已有目标</h3>
            <form onSubmit={submitOpen}>
              <div className="field-group" style={{ marginBlockStart: 4 }}>
                <label htmlFor="open-goal-id" className="field-label">
                  目标编号 goal_id
                </label>
                <input
                  id="open-goal-id"
                  type="text"
                  className="text-input"
                  maxLength={200}
                  value={openId}
                  onChange={(e) => setOpenId(e.target.value)}
                  placeholder="粘贴已有的 goal_id"
                  autoComplete="off"
                />
              </div>
              <p className="small">
                打开操作只发送只读 GET 请求恢复进度，不会重复交卷或重新评分。也可直接把 <code>?goal_id=…</code> 放在地址栏。
              </p>
              <div className="actions">
                <button type="submit" className="btn" disabled={!openId.trim()}>
                  打开并恢复
                </button>
              </div>
            </form>
          </div>
        </div>
      </div>
    </section>
  );
}
