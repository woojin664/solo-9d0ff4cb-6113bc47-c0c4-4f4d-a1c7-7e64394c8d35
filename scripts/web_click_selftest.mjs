#!/usr/bin/env node
/**
 * 网页真实点击自测（jsdom + 运行中的 Flask 服务）。
 *
 * 用法：
 *   1) 启动服务：python app.py（或 docker compose up --build）
 *   2) 安装 jsdom（一次性）：npm install jsdom
 *      （本环境装在 /tmp/jsdomtest 时脚本会自动回退，也可用 JSDOM_PATH 指定）
 *   3) 运行：node scripts/web_click_selftest.mjs --base http://127.0.0.1:5000
 *
 * 脚本通过 jsdom 加载真实首页与 app.js：等待自动初排 → 点击时间线 J1 关联行 →
 * 校验失败横幅/逾期表/失败标记/续排结果 → 点击“重新生成初排” → 校验表单错误提示。
 */
import { createRequire } from 'node:module';

const args = process.argv.slice(2);
const baseIdx = args.indexOf('--base');
const BASE = (baseIdx >= 0 ? args[baseIdx + 1] : 'http://127.0.0.1:5000').replace(/\/$/, '');

let JSDOM;
let VirtualConsole;
try {
  const jsdom = await import('jsdom');
  JSDOM = jsdom.JSDOM;
  VirtualConsole = jsdom.VirtualConsole;
} catch {
  const require = createRequire(import.meta.url);
  const jsdomPath = process.env.JSDOM_PATH || '/tmp/jsdomtest/node_modules/jsdom';
  const jsdom = require(jsdomPath);
  JSDOM = jsdom.JSDOM;
  VirtualConsole = jsdom.VirtualConsole;
}

const results = [];
function check(name, ok, detail = '') {
  results.push({ name, ok: !!ok, detail });
  console.log(`[${ok ? 'PASS' : 'FAIL'}] ${name}${detail ? ` —— ${detail}` : ''}`);
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function waitFor(predicate, timeoutMs = 20000, label = 'condition') {
  const start = Date.now();
  let lastErr = null;
  while (Date.now() - start < timeoutMs) {
    try {
      const v = predicate();
      if (v) return v;
    } catch (err) { lastErr = err; }
    await sleep(100);
  }
  throw new Error(`等待超时：${label}${lastErr ? `（${lastErr.message}）` : ''}`);
}

const fetchCalls = [];
const virtualErrors = [];
const virtualConsole = new VirtualConsole();
virtualConsole.on('jsdomError', (err) => {
  const msg = String(err?.message || err);
  if (!/favicon/i.test(msg)) virtualErrors.push(msg);
});

const dom = await JSDOM.fromURL(`${BASE}/`, {
  runScripts: 'dangerously',
  resources: 'usable',
  pretendToBeVisual: true,
  virtualConsole,
  beforeParse(window) {
    // jsdom 未实现 scrollIntoView，页面成功续排后会调用
    window.HTMLElement.prototype.scrollIntoView = function () {};
    // 用 Node 自带 fetch 访问真实 Flask 服务，并记录请求
    window.fetch = (input, init) => {
      const url = typeof input === 'string' ? new URL(input, window.location.href).href : input.href;
      fetchCalls.push({ url, method: init?.method || 'GET', body: init?.body || null });
      return globalThis.fetch(url, init);
    };
  },
});

const { window } = dom;
const doc = window.document;

try {
  // 首页脚本会自动 populateForm + runPlan
  await waitFor(() => doc.getElementById('statOnTime')?.textContent === '9', 25000, '自动初排完成（按时 9）');
  check('页面加载后自动完成初排，按时卡片=9', doc.getElementById('statOnTime').textContent === '9');
  check('逾期卡片=1', doc.getElementById('statOverdue').textContent === '1');
  check('模式徽标为“初排 · DP 全局最优（最多 9 笔按时）”',
    doc.getElementById('modeBadge').textContent.includes('全局最优') &&
    doc.getElementById('modeBadge').textContent.includes('9'),
    doc.getElementById('modeBadge').textContent);

  const assocButtons = doc.querySelectorAll('#timelineList button.tl-assoc[data-assoc-id="J1"]');
  check('时间线渲染出 3 行可点击的 J1 关联按钮', assocButtons.length === 3, `count=${assocButtons.length}`);
  const ganttAssoc = doc.querySelector('#gantt button.g-assoc[data-assoc-id="J1"]');
  check('甘特总览存在可点击的 J1 橙色关联块', !!ganttAssoc);
  check('逾期表列出 R8', doc.getElementById('overdueBody').textContent.includes('R8'));
  check('送达明细表有 9 行', doc.querySelectorAll('#deliveredBody tr').length === 9);
  check('表单已用示例数据填充（10 行记录）', doc.querySelectorAll('#recordRows .record-row').length === 10);

  const planCall = fetchCalls.some((c) => c.url.endsWith('/api/plan') && c.method === 'POST');
  check('前端自动发起了 POST /api/plan', planCall, JSON.stringify(fetchCalls.map((c) => c.url)));

  // —— 核心交互：在时间线上点选一次关联 ——
  const target = doc.querySelector('#timelineList button.tl-assoc[data-assoc-id="J1"]');
  target.click();

  await waitFor(() => doc.getElementById('modeBadge').textContent.includes('失败续排'), 20000, '续排渲染');
  check('点击关联后模式徽标切换为“失败续排”',
    doc.getElementById('modeBadge').textContent.includes('失败续排') &&
    doc.getElementById('modeBadge').textContent.includes('14'),
    doc.getElementById('modeBadge').textContent);

  await waitFor(() => doc.getElementById('statOverdue').textContent === '2', 10000, '逾期数变为 2');
  check('续排后按时卡片=8', doc.getElementById('statOnTime').textContent === '8');
  check('续排后逾期卡片=2', doc.getElementById('statOverdue').textContent === '2');
  check('保留卡片=7', doc.getElementById('statPreserved').textContent === '7');

  const banner = doc.getElementById('failureBanner');
  check('失败横幅显示且包含第 14s 与 J1',
    !banner.hidden && banner.textContent.includes('第 14s') && banner.textContent.includes('J1'),
    banner.textContent.slice(0, 120));
  check('逾期表为 R8、R9 两行',
    doc.getElementById('overdueBody').textContent.includes('R8') &&
    doc.getElementById('overdueBody').textContent.includes('R9') &&
    doc.querySelectorAll('#overdueBody tr').length === 2);
  check('时间线 t=14 行带红色失败芯片',
    !!doc.querySelector('#timelineList .tl-row.tl-fail-row .chip-fail') &&
    doc.querySelector('#timelineList .tl-fail-row')?.textContent.includes('J1'));
  check('续排后时间线不再有可点击关联（单次失败流程）',
    doc.querySelectorAll('#timelineList button.tl-assoc').length === 0);
  const failMark = doc.querySelector('#gantt .g-fail-mark');
  check('甘特失败标记出现在 14s 位置',
    !!failMark && failMark.style.left === `${(14 / 60) * 100}%`,
    failMark?.style.left);

  const rsCall = fetchCalls.filter((c) => c.url.endsWith('/api/reschedule')).at(-1);
  check('点击后发起 POST /api/reschedule 且 assoc_id=J1',
    !!rsCall && rsCall.method === 'POST' && JSON.parse(rsCall.body).assoc_id === 'J1',
    rsCall ? rsCall.body.slice(0, 160) : 'no call');
  check('续排请求携带了当前 joins（首项 J1）',
    !!rsCall && JSON.parse(rsCall.body).joins?.[0]?.id === 'J1');

  // —— 重新生成初排 ——
  doc.getElementById('resetBtn').click();
  await waitFor(() => doc.getElementById('modeBadge').textContent.includes('全局最优'), 20000, '重置回初排');
  check('点击“重新生成初排”后回到初排模式且 J1 关联可再次点击',
    doc.getElementById('statOnTime').textContent === '9' &&
    doc.querySelectorAll('#timelineList button.tl-assoc[data-assoc-id="J1"]').length === 3);
  check('重置后失败横幅隐藏', doc.getElementById('failureBanner').hidden === true);

  // —— 表单校验：清空扫描耗时后提交应显示错误 ——
  const scanInput = doc.getElementById('scanSec');
  scanInput.value = '';
  doc.getElementById('configForm').dispatchEvent(new window.Event('submit', { cancelable: true, bubbles: true }));
  await sleep(200);
  check('非法表单提交显示错误框且提示扫描耗时',
    !doc.getElementById('errorBox').hidden &&
    doc.getElementById('errorBox').textContent.includes('扫描耗时'),
    doc.getElementById('errorBox').textContent);

  const serious = virtualErrors.filter((m) => /TypeError|ReferenceError|SyntaxError|is not defined|cannot read/i.test(m));
  check('页面脚本无未捕获异常', serious.length === 0, serious.join(' | ').slice(0, 300));
} catch (err) {
  check('DOM 自测执行异常', false, err?.stack || String(err));
} finally {
  try { window.close(); } catch (_) { /* noop */ }
}

const passed = results.filter((r) => r.ok).length;
console.log('='.repeat(72));
console.log(`DOM 点击自测结果：${passed}/${results.length} 项通过`);
if (passed !== results.length) {
  console.log('失败项：', results.filter((r) => !r.ok).map((r) => r.name));
  process.exit(1);
}
console.log('全部通过 ✅');
