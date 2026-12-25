import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { LearningApi } from '../src/api';
import { App } from '../src/App';
import { DEFAULT_K1_GOAL, K1_SCOPE_NOTE, K1_TOPIC } from '../src/topic';
import { ReplayBackend } from './replayBackend';

const TOKEN = 'test-only-token-alice';

interface CssRule {
  selectors: string[];
  declarations: Record<string, string>;
  media: string[];
  order: number;
}

interface Env {
  width: number;
  coarse: boolean;
}

interface Candidate {
  value: string;
  important: boolean;
  spec: [number, number, number];
  order: number;
}

function splitOutsideParens(text: string, sep: string): string[] {
  const out: string[] = [];
  let depth = 0;
  let cur = '';
  for (const ch of text) {
    if (ch === '(') depth += 1;
    if (ch === ')') depth -= 1;
    if (ch === sep && depth === 0) {
      out.push(cur.trim());
      cur = '';
    } else {
      cur += ch;
    }
  }
  if (cur.trim()) out.push(cur.trim());
  return out.filter(Boolean);
}

function parseDeclarations(body: string): Record<string, string> {
  const declarations: Record<string, string> = {};
  for (const part of splitOutsideParens(body, ';')) {
    const colon = part.indexOf(':');
    if (colon === -1) continue;
    const prop = part.slice(0, colon).trim();
    const value = part.slice(colon + 1).trim();
    if (prop) declarations[prop] = value;
  }
  return declarations;
}

function parseCssRules(source: string): CssRule[] {
  const clean = source.replace(/\/\*[\s\S]*?\*\//g, '');
  const rules: CssRule[] = [];

  function walk(text: string, baseOffset: number, media: string[]) {
    let i = 0;
    let segmentStart = 0;
    while (i < text.length) {
      if (text[i] !== '{') {
        i += 1;
        continue;
      }
      const prelude = text.slice(segmentStart, i).trim();
      let depth = 1;
      let j = i + 1;
      while (j < text.length && depth > 0) {
        if (text[j] === '{') depth += 1;
        else if (text[j] === '}') depth -= 1;
        j += 1;
      }
      const inner = text.slice(i + 1, j - 1);
      if (prelude.startsWith('@media')) {
        walk(inner, baseOffset + i + 1, [...media, prelude]);
      } else if (prelude && !prelude.startsWith('@')) {
        rules.push({
          selectors: splitOutsideParens(prelude, ','),
          declarations: parseDeclarations(inner),
          media,
          order: baseOffset + segmentStart,
        });
      }
      i = j;
      segmentStart = i;
    }
  }

  walk(clean, 0, []);
  return rules;
}

function mediaQueryPartMatches(clauseText: string, env: Env): boolean {
  const c = clauseText.trim();
  const maxW = /^\(max-width:\s*([\d.]+)px\)$/.exec(c);
  if (maxW) return env.width <= Number(maxW[1]);
  const minW = /^\(min-width:\s*([\d.]+)px\)$/.exec(c);
  if (minW) return env.width >= Number(minW[1]);
  if (c === '(pointer: coarse)') return env.coarse;
  if (c === '(pointer: fine)') return !env.coarse;
  return false;
}

function mediaMatches(mediaStack: string[], env: Env): boolean {
  return mediaStack.every((m) => {
    const query = m.replace(/^@media\s*/, '');
    return splitOutsideParens(query, ',').some((branch) =>
      branch
        .split(/\s+and\s+/)
        .every((clause) => mediaQueryPartMatches(clause, env)),
    );
  });
}

function specificity(selector: string): [number, number, number] {
  const b = (selector.match(/\.[\w-]+|\[[^\]]+\]/g) || []).length;
  const stripped = selector.replace(/\.[\w-]+|\[[^\]]+\]/g, ' ');
  const compounds = stripped.split(/[\s>+~]+/).filter(Boolean);
  let c = 0;
  for (const part of compounds) {
    if (/^[a-zA-Z][\w-]*/.test(part)) c += 1;
  }
  return [0, b, c];
}

function compareSpec(a: [number, number, number], b: [number, number, number]): number {
  return a[0] - b[0] || a[1] - b[1] || a[2] - b[2];
}

function isBetter(cand: Candidate, best: Candidate | null): boolean {
  if (!best) return true;
  if (cand.important !== best.important) return cand.important;
  const diff = compareSpec(cand.spec, best.spec);
  if (diff !== 0) return diff > 0;
  return cand.order >= best.order;
}

function winningDeclaration(rules: CssRule[], el: Element, prop: string, env: Env): Candidate | null {
  let best: Candidate | null = null;
  for (const rule of rules) {
    if (rule.declarations[prop] === undefined || !mediaMatches(rule.media, env)) continue;
    let ruleSpec: [number, number, number] | null = null;
    for (const sel of rule.selectors) {
      if (sel.includes(':')) continue;
      let matched = false;
      try {
        matched = el.matches(sel);
      } catch {
        matched = false;
      }
      if (!matched) continue;
      const spec = specificity(sel);
      if (!ruleSpec || compareSpec(spec, ruleSpec) > 0) ruleSpec = spec;
    }
    if (!ruleSpec) continue;
    const raw = rule.declarations[prop];
    const cand: Candidate = {
      value: raw.replace(/!important\s*$/, '').trim(),
      important: /!important\s*$/.test(raw),
      spec: ruleSpec,
      order: rule.order,
    };
    if (isBetter(cand, best)) best = cand;
  }

  if (el instanceof HTMLElement) {
    const inlineVal = el.style.getPropertyValue(prop);
    if (inlineVal) {
      const inlineCand: Candidate = {
        value: inlineVal,
        important: el.style.getPropertyPriority(prop) === 'important',
        spec: [1, 0, 0],
        order: Number.MAX_SAFE_INTEGER,
      };
      if (isBetter(inlineCand, best)) best = inlineCand;
    }
  }
  return best;
}

const cssText = readFileSync(
  resolve(dirname(fileURLToPath(import.meta.url)), '../src/styles.css'),
  'utf8',
);
const rules = parseCssRules(cssText);

function minBlockPx(el: Element, env: Env): number {
  const cand = winningDeclaration(rules, el, 'min-block-size', env);
  const px = cand ? parseFloat(cand.value) : NaN;
  return Number.isFinite(px) ? px : 0;
}

function fontPx(el: Element, env: Env): number {
  const cand = winningDeclaration(rules, el, 'font-size', env);
  return cand ? parseFloat(cand.value) : NaN;
}

function buildFragment(html: string): HTMLElement {
  const host = document.createElement('div');
  host.innerHTML = html;
  document.body.appendChild(host);
  return host;
}

function touchTargetsIn(doc: ParentNode): Element[] {
  return Array.from(
    doc.querySelectorAll('button, summary, select, input[type="text"], input[type="password"]'),
  );
}

function textControlsIn(doc: ParentNode): Element[] {
  return Array.from(doc.querySelectorAll('textarea, select, input[type="text"], input[type="password"]'));
}

async function enterGoalEntry(user: ReturnType<typeof userEvent.setup>): Promise<HTMLTextAreaElement> {
  await user.type(screen.getByLabelText('本机身份 token'), TOKEN);
  await user.click(screen.getByRole('button', { name: '使用此身份进入工作台' }));
  await screen.findByLabelText(/你的目标原话/);
  return screen.getByLabelText(/你的目标原话/) as HTMLTextAreaElement;
}

describe('触屏入口控件尺寸/字号与 K1 离题范围提示回归', () => {
  it('#9 含“训练”的无关目标显示范围提示，固定题域说明与建目标请求行为不变', async () => {
    const backend = new ReplayBackend();
    const api = new LearningApi(backend.fetch);
    const user = userEvent.setup();
    render(<App api={api} pollIntervalMs={25} draftDebounceMs={60_000} />);

    const goalInput = await enterGoalEntry(user);
    expect(goalInput.value).toBe(DEFAULT_K1_GOAL);
    expect(document.querySelector('.scope-warning')).toBeNull();
    expect(screen.getByText(K1_SCOPE_NOTE)).toBeInTheDocument();

    await user.clear(goalInput);
    await user.type(goalInput, '我想训练马拉松跑步');

    const warning = screen.getByRole('note');
    expect(warning).toHaveClass('scope-warning');
    expect(warning).toHaveTextContent(`仍会进入固定主题「${K1_TOPIC}」`);
    expect(screen.getByText(K1_SCOPE_NOTE)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '开始这项学习' })).toBeEnabled();
    expect(backend.calls.filter((c) => c.method === 'POST' && c.path === '/v1/goals')).toHaveLength(0);

    await user.click(screen.getByRole('button', { name: '开始这项学习' }));
    await waitFor(() => {
      expect(backend.calls.filter((c) => c.method === 'POST' && c.path === '/v1/goals')).toHaveLength(1);
    });
    const createCalls = backend.calls.filter((c) => c.method === 'POST' && c.path === '/v1/goals');
    expect(createCalls[0]!.body?.text).toBe('我想训练马拉松跑步');
    expect(createCalls[0]!.body?.locale).toBe('zh-CN');
    expect(Object.keys(createCalls[0]!.body ?? {}).sort()).toEqual(['event_id', 'locale', 'text']);
  });

  it('#9 K1 相关含“训练”原话与默认原话不误报，其他无关与空白输入按原规则处理', async () => {
    const backend = new ReplayBackend();
    const api = new LearningApi(backend.fetch);
    const user = userEvent.setup();
    render(<App api={api} pollIntervalMs={25} draftDebounceMs={60_000} />);
    const goalInput = await enterGoalEntry(user);

    const fill = async (text: string) => {
      await user.clear(goalInput);
      if (text) await user.type(goalInput, text);
    };

    expect(document.querySelector('.scope-warning')).toBeNull();

    await fill('我想弄明白目标词概率和训练损失的关系');
    expect(document.querySelector('.scope-warning')).toBeNull();

    await fill('我想弄明白大模型训练里，预测错了为什么还能进步');
    expect(document.querySelector('.scope-warning')).toBeNull();

    await fill('我想训练马拉松跑步');
    expect(document.querySelector('.scope-warning')).not.toBeNull();

    await fill('我想弄明白目标词概率和训练损失的关系');
    expect(document.querySelector('.scope-warning')).toBeNull();

    await fill('我想学做咖啡拉花');
    expect(document.querySelector('.scope-warning')).not.toBeNull();

    await fill('');
    expect(document.querySelector('.scope-warning')).toBeNull();

    await fill('   ');
    expect(document.querySelector('.scope-warning')).toBeNull();
    expect(screen.getByText(K1_SCOPE_NOTE)).toBeInTheDocument();
  });

  it('#6 入口目标原话输入框不由内联样式压低字号', async () => {
    const backend = new ReplayBackend();
    const api = new LearningApi(backend.fetch);
    const user = userEvent.setup();
    render(<App api={api} pollIntervalMs={25} draftDebounceMs={60_000} />);
    const goalInput = await enterGoalEntry(user);
    expect(goalInput.style.fontSize).toBe('');
  });

  it('#6 390×844 触屏层叠下入口、帮助下拉、各展开摘要与可见控件高度均 ≥48px 且表单文字 ≥16px', () => {
    const env: Env = { width: 390, coarse: true };
    const entryHost = buildFragment(`
      <main class="page">
        <section class="gate-wrap">
          <div class="gate-card">
            <form>
              <div class="token-row">
                <input type="password" class="text-input">
                <button type="button" class="btn">显示 token</button>
              </div>
              <button type="submit" class="primary">使用此身份进入工作台</button>
            </form>
            <div class="gate-grid">
              <div class="sidecard">
                <textarea id="new-goal-text" class="answer-area" style="min-block-size: 96px"></textarea>
                <button type="submit" class="primary big">开始这项学习</button>
              </div>
              <div class="sidecard">
                <input id="open-goal-id" type="text" class="text-input">
                <button type="submit" class="btn">打开并恢复</button>
              </div>
            </div>
          </div>
        </section>
      </main>
    `);
    const workbenchHost = buildFragment(`
      <main class="page">
        <details class="routine-status"><summary>操作已受理 · 查看工程状态</summary></details>
        <div class="layout">
          <div class="panelbody">
            <details class="help-disclosure"><summary>需要帮助？查看提示与示例</summary></details>
            <textarea id="answer-input" class="answer-area"></textarea>
            <details class="help-declaration">
              <summary>帮助与把握声明</summary>
              <select id="declared-help" class="select-input"></select>
            </details>
            <details class="record-fold"><summary>查看学习记录与上一题原答</summary></details>
            <details class="diagnostic-fold"><summary>运行详情与学习设置</summary></details>
            <details class="compact-details">
              <summary>调整目标描述（change_goal）</summary>
              <textarea id="change-goal-input" class="answer-area" style="min-block-size: 72px; font-size: 13px"></textarea>
              <button type="submit" class="btn small-btn">提交目标调整</button>
            </details>
            <div class="chatComposer">
              <textarea id="ask-input"></textarea>
              <button type="submit" class="send" aria-label="发送问题"></button>
            </div>
          </div>
        </div>
      </main>
    `);

    try {
      for (const el of [...touchTargetsIn(entryHost), ...touchTargetsIn(workbenchHost)]) {
        expect(minBlockPx(el, env), `min-block-size for ${el.outerHTML.slice(0, 80)}`).toBeGreaterThanOrEqual(48);
      }
      for (const el of [...textControlsIn(entryHost), ...textControlsIn(workbenchHost)]) {
        expect(fontPx(el, env), `font-size for ${el.outerHTML.slice(0, 80)}`).toBeGreaterThanOrEqual(16);
      }

      const changeGoal = workbenchHost.querySelector('#change-goal-input')!;
      expect(winningDeclaration(rules, changeGoal, 'font-size', env)?.important).toBe(true);
    } finally {
      entryHost.remove();
      workbenchHost.remove();
    }
  });

  it('#6 粗指针平板（768px）保持 48/16 底线，桌面非触屏（1280px）保持原尺寸且无横向挤压', () => {
    const coarseTablet: Env = { width: 768, coarse: true };
    const desktop: Env = { width: 1280, coarse: false };
    const host = buildFragment(`
      <main class="page">
        <section class="gate-wrap">
          <div class="sidecard">
            <button type="submit" class="btn">打开并恢复</button>
            <textarea id="new-goal-text" class="answer-area" style="min-block-size: 96px"></textarea>
          </div>
        </section>
        <details class="help-declaration"><summary>帮助与把握声明</summary></details>
      </main>
    `);
    try {
      const openBtn = host.querySelector('button')!;
      const goalArea = host.querySelector('#new-goal-text')!;
      const helpSummary = host.querySelector('.help-declaration > summary')!;

      expect(minBlockPx(openBtn, coarseTablet)).toBeGreaterThanOrEqual(48);
      expect(minBlockPx(helpSummary, coarseTablet)).toBeGreaterThanOrEqual(48);
      expect(fontPx(goalArea, coarseTablet)).toBeGreaterThanOrEqual(16);

      expect(minBlockPx(openBtn, desktop)).toBeLessThan(48);
      expect(minBlockPx(helpSummary, desktop)).toBeLessThan(48);
    } finally {
      host.remove();
    }
  });
});
