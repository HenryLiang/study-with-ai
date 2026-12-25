import { useEffect, useState, useSyncExternalStore } from 'react';
import { LearningApi } from './api';
import { WorkbenchController } from './controller';
import { ActivityPanel } from './components/ActivityPanel';
import { GoalMapPanel } from './components/GoalMapPanel';
import { GoalEntryPanel, InitialTokenGate, ReauthBanner } from './components/GoalEntry';
import { StatusBanners } from './components/StatusBanners';
import { TutorPanel } from './components/TutorPanel';
import { BookLogo } from './components/Icons';
import { K1_TOPIC } from './topic';

export interface AppProps {
  api?: LearningApi;
  pollIntervalMs?: number;
  draftDebounceMs?: number;
}

export function App({ api, pollIntervalMs, draftDebounceMs }: AppProps) {
  const [controller] = useState(
    () =>
      new WorkbenchController({
        api: api ?? new LearningApi(),
        pollIntervalMs,
        draftDebounceMs,
      }),
  );
  const state = useSyncExternalStore(controller.subscribe, controller.getState);

  useEffect(() => {
    const unbind = controller.bindWindowEvents();
    return () => {
      unbind();
      controller.dispose();
    };
  }, [controller]);

  const offline = !state.browserOnline;
  const showEntryPanel =
    Boolean(state.token) &&
    !state.authError &&
    (!state.goalId || Boolean(state.goalError) || state.showGoalSwitcher);
  const showWorkbenchGrid = Boolean(state.snapshot && state.goalId);

  return (
    <div className="app-shell">
      <a className="skip-link" href="#activity-panel">
        跳到当前活动
      </a>
      <header className="top pair">
        <div className="row">
          <span className="brand">
            <BookLogo />
            <span>Study with AI</span>
          </span>
          <span className="sep">学习工作台</span>
        </div>
        <div className="row">
          {state.snapshot && (
            <span className="tag">{state.snapshot.mode === 'live' ? '自适应带学' : '本地回放'}</span>
          )}
          {(offline || state.networkDown) && (
            <span className="conn-pill warn">
              <span className="conn-dot" />
              {offline ? '无网络连接' : '网络请求待恢复'}
            </span>
          )}
          {state.hasSessionToken ? (
            <div className="row" style={{ gap: 8 }}>
              <span className="small">身份已载入</span>
              <button
                type="button"
                className="btn small-btn"
                onClick={() => controller.clearToken()}
              >
                清除 / 更换 token
              </button>
            </div>
          ) : (
            <span className="small">未输入 token</span>
          )}
        </div>
      </header>

      {!state.token ? (
        <main className="page" id="main-content">
          <InitialTokenGate
            controller={controller}
            hasGoalInUrl={Boolean(state.goalId)}
            authError={state.authError}
          />
          {state.goalId && (
            <div style={{ maxWidth: 1080, margin: '0 auto' }}>
              <StatusBanners controller={controller} state={state} />
            </div>
          )}
        </main>
      ) : (
        <main className="page" id="main-content" tabIndex={-1}>
          <ReauthBanner
            key={`reauth-${state.identityGeneration}`}
            controller={controller}
            state={state}
          />

          {showWorkbenchGrid && (
            <div
              className="workbench-body"
              data-testid="workbench-body"
              hidden={state.identityBlocked}
            >
              <div className="crumbs pair">
                <span>固定练习范围　/　{K1_TOPIC}</span>
                <span className="small">题面、帮助与结论来自服务端</span>
              </div>
              <div className="title pair">
                <div>
                  <h1>{K1_TOPIC}</h1>
                  <p>先完成当前活动，再按结果继续。地图、原答、诊断和导师追问都可按需展开。</p>
                </div>
                <div className="row">
                  <span className="tag">K1 当前范围</span>
                  <span className="tag neutral">
                    {state.snapshot!.status === 'paused' ? '已暂停' : '学习中'}
                  </span>
                </div>
              </div>

              <nav className="stage-nav" aria-label="学习阶段">
                <span>① 做题</span>
                <span>② 按需帮助</span>
                <span>③ 提交后看结果</span>
                <span>④ 继续或复核</span>
              </nav>
            </div>
          )}

          <StatusBanners controller={controller} state={state} />

          {showEntryPanel && (
            <GoalEntryPanel
              key={`goal-entry-${state.identityGeneration}`}
              controller={controller}
              state={state}
              dismissible={Boolean(state.goalId && state.snapshot && !state.identityBlocked)}
            />
          )}

          {!showWorkbenchGrid && state.goalId && state.loadingGoal && !state.goalError && (
            <div className="panel" style={{ marginBlockStart: 18 }}>
              <div className="panelbody">
                <p className="muted">正在只读读取目标快照…</p>
              </div>
            </div>
          )}

          {showWorkbenchGrid && (
            <div
              className="layout"
              data-testid="workbench-layout"
              hidden={state.identityBlocked}
            >
              <ActivityPanel controller={controller} state={state} />
              <TutorPanel controller={controller} state={state} />
              <GoalMapPanel controller={controller} state={state} />
            </div>
          )}

          <footer className="fine">
            <p>
              Study with AI · K1 单目标工作台 · 教学内容与结论以服务端快照为准，浏览器内不做评分
            </p>
          </footer>
        </main>
      )}
    </div>
  );
}
