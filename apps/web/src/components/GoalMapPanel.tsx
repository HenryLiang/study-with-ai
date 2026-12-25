import type { WorkbenchController, WorkbenchState } from '../controller';
import { K1_TOPIC } from '../topic';
import {
  progressStateLabel,
  purposeLabel,
  taskKindLabel,
} from '../labels';

export function GoalMapPanel({
  controller,
  state,
}: {
  controller: WorkbenchController;
  state: WorkbenchState;
}) {
  const snap = state.snapshot!;
  const task = snap.current_task;
  const k1 = snap.progress.find((p) => p.skill === 'K1');

  return (
    <aside id="map-panel" className="rail region-map" aria-label="目标与 K1 地图">
      <h2 className="mobile-disclosure">
        <button
          type="button"
          aria-expanded={state.mapOpenMobile}
          aria-controls="map-region-body"
          onClick={() => controller.toggleMapMobile()}
        >
          <span>学习地图与目标原话</span>
          <span aria-hidden="true">{state.mapOpenMobile ? '−' : '+'}</span>
        </button>
      </h2>

      <div
        id="map-region-body"
        className={`region-body${state.mapOpenMobile ? '' : ' mobile-collapsed'}`}
      >
        <div className="rail-inner">
          <div className="pair rail-label">
            <span>学习路径 · K1 地图</span>
            <span className="small">单目标</span>
          </div>

          <div className={`course-btn${k1?.state === 'independent' ? ' done' : ''}`} data-testid="map-k1-node">
            <span className="circle">K1</span>
            <span>
              <b>{K1_TOPIC}</b>
              <small>
                {k1 ? progressStateLabel(k1.state) : '尚无能力结论'} · 有效依据 {k1 ? k1.basis.length : 0} 条
              </small>
            </span>
          </div>

          <div className={`course-btn${task ? ' active' : ''}`} data-testid="map-task-node">
            <span className="circle">{task ? task.version : '—'}</span>
            <span>
              <b>{task ? purposeLabel(task.purpose) : '待生成当前活动'}</b>
              <small>{task ? `${taskKindLabel(task.kind)} · 任务 v${task.version}` : '等待服务端题面'}</small>
            </span>
          </div>

          <div className={`course-btn${snap.status === 'paused' ? ' active' : ''}`}>
            <span className="circle">r</span>
            <span>
              <b>学习版本 r{snap.revision}</b>
              <small>
                {snap.status === 'paused' ? '已暂停 · 停点已保存' : '进行中'} ·{' '}
                {snap.mode === 'live' ? '在线模式' : '回放模式'}
              </small>
            </span>
          </div>

          <div className="ruler" />

          <div className="railnote">
            <strong style={{ display: 'block', color: '#315e4e', marginBlockEnd: 4 }}>本次目标原话</strong>
            <div className="pre-wrap">{snap.goal}</div>
          </div>

          <div className="railnote">
            {snap.mode === 'replay'
              ? '本工作台仅呈现 K1 范围的真实服务端状态；不展示原型预置章节或浏览器内掌握状态。'
              : '当前目标使用服务端在线教学配置；K2 / K3 不在本次工作台范围内。'}
          </div>

          <div className="railnote">
            <button
              type="button"
              className="plain"
              onClick={() => controller.setShowGoalSwitcher(true)}
            >
              ＋ 新建或打开其他目标
            </button>
          </div>
        </div>
      </div>
    </aside>
  );
}
