import type { WorkbenchController, WorkbenchState } from '../controller';
import { errorMessage } from '../labels';

function isConfirmBusy(item: { body: unknown }, busy: Record<string, boolean>): boolean {
  const b = item.body as { type?: unknown; payload?: { kind?: unknown } };
  if (b && typeof b.type === 'string') {
    if (b.type === 'help') {
      return Boolean(busy[`event:help:${typeof b.payload?.kind === 'string' ? b.payload.kind : 'hint'}`]);
    }
    return Boolean(busy[`event:${b.type}`]);
  }
  return false;
}

export function StatusBanners({
  controller,
  state,
}: {
  controller: WorkbenchController;
  state: WorkbenchState;
}) {
  const offline = !state.browserOnline;
  const conflict = state.conflict;

  return (
    <div className="banner-stack" aria-label="工作台状态提示">
      {(offline || state.networkDown) && (
        <div className="band warn" role="status">
          <div className="banner-inner">
            <div>
              <strong>{offline ? '当前浏览器处于无网状态。' : '检测到网络请求异常。'}</strong>{' '}
              所有未提交输入与草稿仍保留在本机；网络恢复后不会自动重发交卷或评分。
            </div>
            <button
              type="button"
              className="btn small-btn"
              disabled={!state.goalId || state.loadingGoal}
              onClick={() => void controller.refreshSnapshot({ manual: true })}
            >
              只读重读快照
            </button>
          </div>
        </div>
      )}

      {!state.identityBlocked && state.unconfirmedCreate && (
        <div className="band warn" role="status">
          <div>
            <strong>建立目标的请求结果尚未确认。</strong>{' '}
            为避免重复创建，刷新后不会自动重发。原目标文字保留在下方建立框中。
          </div>
          <div className="actions">
            <button
              type="button"
              className="primary"
              disabled={Boolean(state.busy['createGoal']) || !state.token}
              onClick={() => void controller.confirmUnconfirmedCreate()}
            >
              用原幂等键确认创建
            </button>
            <button
              type="button"
              className="btn"
              disabled={Boolean(state.busy['createGoal']) || !state.goalId || state.loadingGoal}
              onClick={() => void controller.refreshSnapshot({ manual: true })}
            >
              重读当前目标快照
            </button>
            <button type="button" className="plain" onClick={() => controller.dismissUnconfirmedCreate()}>
              关闭提示（不重发）
            </button>
          </div>
        </div>
      )}

      {!state.identityBlocked && state.unconfirmed.map((item) => (
        <div className="band warn" key={item.event_id} role="status">
          <div>
            <strong>「{item.label}」的结果尚未确认</strong>
            <div className="small" style={{ color: '#6d552b', marginBlockStart: 4 }}>
              {item.likelyRecorded
                ? '服务端快照中已看到对应的原答或待处理运行记录，未自动重发。'
                : '请求发出后连接中断或页面曾刷新。可只读核对快照，或用原幂等键确认（同请求去重）。'}
            </div>
          </div>
          <div className="actions">
            <button
              type="button"
              className="primary"
              disabled={!state.token || offline || isConfirmBusy(item, state.busy)}
              onClick={() => void controller.confirmUnconfirmedOp(item.event_id)}
            >
              用原幂等键确认发送
            </button>
            <button
              type="button"
              className="btn"
              disabled={!state.goalId || state.loadingGoal}
              onClick={() => void controller.refreshSnapshot({ manual: true })}
            >
              只读重读快照
            </button>
            <button
              type="button"
              className="plain"
              onClick={() => controller.dismissUnconfirmedOp(item.event_id)}
            >
              关闭提示（不重发）
            </button>
          </div>
        </div>
      ))}

      {conflict && !state.identityBlocked && (
        <div className="band warn" role="alert" data-testid="conflict-banner">
          <div className="pair" style={{ marginBlockEnd: 6 }}>
            <strong>操作未按原版本执行（已重新读取快照）</strong>
            <span className="tag warn num">{conflict.code}</span>
          </div>
          <div>{conflict.message}</div>
          {state.snapshot && (
            <div className="small" style={{ color: '#6d552b', marginBlockStart: 4 }}>
              当前快照学习版本：{state.snapshot.revision}；当前状态：
              {state.snapshot.status === 'paused' ? '已暂停' : state.snapshot.status}。
            </div>
          )}
          {conflict.preservedText !== null && conflict.preservedText !== '' && (
            <div className="preserved-box">
              <div className="small" style={{ marginBlockEnd: 4 }}>
                保留的本地文本（未改动，未自动发到新题）：
              </div>
              <pre>{conflict.preservedText}</pre>
            </div>
          )}
          <div className="actions">
            {conflict.retry && (
              <button
                type="button"
                className="primary"
                disabled={
                  state.conflictRefreshing ||
                  Boolean(state.busy['conflict-retry']) ||
                  offline ||
                  !state.snapshot
                }
                onClick={() => void controller.retryAfterConflict()}
              >
                {state.conflictRefreshing ? '正在重读快照…' : conflict.retry.label}
              </button>
            )}
            <button type="button" className="btn" onClick={() => controller.dismissConflict()}>
              暂不处理（保留文本）
            </button>
          </div>
        </div>
      )}

      {state.goalError && state.snapshot === null && (
        <div className="band warn" role="alert">
          <strong>{state.goalError.message}</strong>
          {state.goalId && (
            <span className="small num" style={{ marginInlineStart: 8, color: '#6d552b' }}>
              goal_id: {state.goalId}
            </span>
          )}
        </div>
      )}

      {state.statusNote?.includes('受理（运行') && (
        <details className="routine-status">
          <summary>操作已受理 · 查看工程状态</summary>
          <div className="band" role="status">
            <div className="banner-inner">
              <span>{state.statusNote}</span>
              <button type="button" className="plain small-btn" aria-label="关闭工作台提示" onClick={() => controller.clearStatusNote()}>
                知道了
              </button>
            </div>
          </div>
        </details>
      )}

      {state.statusNote && !state.statusNote.includes('受理（运行') && (
        <div className="band" role="status">
          <div className="banner-inner">
            <span>
              <span className="small" style={{ marginInlineEnd: 8 }}>
                工作台状态
              </span>
              {state.statusNote}
            </span>
            <button
              type="button"
              className="plain small-btn"
              aria-label="关闭工作台提示"
              onClick={() => controller.clearStatusNote()}
            >
              知道了
            </button>
          </div>
        </div>
      )}

      {state.goalError && state.goalError.code !== 'empty_goal_id' && state.goalError.status !== 404 && (
        <div className="band warn" role="status">
          {errorMessage(state.goalError.code, state.goalError.status)}
        </div>
      )}
    </div>
  );
}
