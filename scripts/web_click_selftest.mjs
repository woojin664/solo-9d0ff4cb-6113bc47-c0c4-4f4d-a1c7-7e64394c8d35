#!/usr/bin/env node
/**
 * 网页真实点击自测（jsdom + 运行中的 Flask 服务）。
 *
 * 用法：
 *   1) 启动服务：python app.py（或 gunicorn -w 2 app:app / docker compose up --build）
 *   2) 安装 jsdom（一次性）：npm install jsdom
 *      （本环境装在 /tmp/jsdomtest 时脚本会自动回退，也可用 JSDOM_PATH 指定）
 *   3) 运行：node scripts/web_click_selftest.mjs --base http://127.0.0.1:5000
 *      可选 --expiry-base http://127.0.0.1:5003 ：指向一个
 *      COLDSTORE_PLAN_TTL_SECONDS=2 启动的短 TTL 服务，额外验证过期提示与
 *      “保留时间线 + 重新初排”闭环，以及双页（两个 JSDOM 页面）各自编号续算。
 *
 * 脚本通过 jsdom 加载真实首页与 app.js：等待自动初排 → 校验计划编号徽标与
 * 薄请求载荷（仅 plan_id + assoc_id）→ 点击时间线 J1 关联按钮 → 校验
 * 续排渲染/横幅/逾期表/请求体 → 重置 → 表单校验 → 双页隔离 →（可选）过期闭环。
 * 退出码 0 表示全部断言通过。
 */
import { createRequire } from 'node:module';

const args = process.argv.slice(2);
function argValue(name, fallback) {
  const i = args.indexOf(name);
  return i >= 0 ? args[i + 1] : fallback;
}
const BASE = argValue('--base', 'http://127.0.0.1:5000').replace(/\/$/, '');
const EXPIRY_BASE = argValue('--expiry-base', null)?.replace(/\/$/, '') || null;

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

const virtualErrors = [];
const virtualConsole = new VirtualConsole();
virtualConsole.on('jsdomError', (err) => {
  const msg = String(err?.message || err);
  if (!/favicon/i.test(msg)) virtualErrors.push(msg);
});

/** 打开一个真实页面；记录所有 /api 请求体与响应 JSON。 */
async function openPage(base, tag) {
  const calls = [];
  const dom = await JSDOM.fromURL(`${base}/`, {
    runScripts: 'dangerously',
    resources: 'usable',
    pretendToBeVisual: true,
    virtualConsole,
    beforeParse(window) {
      // jsdom 未实现 scrollIntoView，页面成功续排/报错滚动时会调用
      window.HTMLElement.prototype.scrollIntoView = function () {};
      window.fetch = async (input, init) => {
        const url = typeof input === 'string' ? new URL(input, window.location.href).href : input.href;
        const rec = { tag, url, method: init?.method || 'GET', body: init?.body || null, status: null, json: null };
        calls.push(rec);
        const res = await globalThis.fetch(url, init);
        rec.status = res.status;
        try { rec.json = await res.clone().json(); } catch { /* 非 JSON */ }
        return res;
      };
    },
  });
  return { dom, window: dom.window, doc: dom.window.document, calls, tag };
}

function lastCall(calls, suffix, method = 'POST') {
  return calls.filter((c) => c.url.endsWith(suffix) && c.method === method).at(-1);
}

function parsedBody(call) {
  try { return JSON.parse(call.body); } catch { return null; }
}

try {
  // ======================================================================
  // 场景 1：主流程（默认 TTL 服务）——自动初排 → 点 J1 → 薄请求续排 → 重置 → 校验
  // ======================================================================
  const page = await openPage(BASE, 'main');
  const { doc, calls } = page;

  await waitFor(() => doc.getElementById('statOnTime')?.textContent === '9', 25000, '自动初排完成（按时 9）');
  check('页面加载后自动完成初排，按时卡片=9', doc.getElementById('statOnTime').textContent === '9');
  check('逾期卡片=1', doc.getElementById('statOverdue').textContent === '1');
  check('模式徽标为“初排 · DP 全局最优（最多 9 笔按时）”',
    doc.getElementById('modeBadge').textContent.includes('全局最优') &&
    doc.getElementById('modeBadge').textContent.includes('9'),
    doc.getElementById('modeBadge').textContent);

  const planCall = lastCall(calls, '/api/plan');
  const planId = planCall?.json?.plan_id;
  check('自动初排请求 /api/plan 返回固定长度 plan_id（16 位十六进制）',
    !!planId && /^[0-9a-f]{16}$/.test(planId), `plan_id=${planId}`);
  const planMeta = doc.getElementById('planMeta');
  check('结果区显示计划编号徽标且包含该编号与 15 分钟有效说明',
    !planMeta.hidden && planMeta.textContent.includes(planId) && planMeta.textContent.includes('15 分钟'),
    planMeta.textContent.slice(0, 120));

  const assocButtons = doc.querySelectorAll('#timelineList button.tl-assoc[data-assoc-id="J1"]');
  check('时间线渲染出 3 行可点击的 J1 关联按钮', assocButtons.length === 3, `count=${assocButtons.length}`);
  const ganttAssoc = doc.querySelector('#gantt button.g-assoc[data-assoc-id="J1"]');
  check('甘特总览存在可点击的 J1 橙色关联块', !!ganttAssoc);
  check('逾期表列出 R8', doc.getElementById('overdueBody').textContent.includes('R8'));
  check('送达明细表有 9 行', doc.querySelectorAll('#deliveredBody tr').length === 9);
  check('表单已用示例数据填充（10 行记录）', doc.querySelectorAll('#recordRows .record-row').length === 10);
  check('前端自动发起了 POST /api/plan', !!planCall, JSON.stringify(calls.map((c) => c.url)));

  // —— 核心交互：在时间线上点选一次关联 ——
  doc.querySelector('#timelineList button.tl-assoc[data-assoc-id="J1"]').click();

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

  // —— 关键慢网契约：续排请求体只有固定长度计划编号 + 关联号 ——
  const rsCall = lastCall(calls, '/api/reschedule');
  const rsBody = parsedBody(rsCall);
  check('点击后发起 POST /api/reschedule', !!rsCall && rsCall.method === 'POST', rsCall?.body?.slice(0, 160));
  check('续排请求体仅含 plan_id 与 assoc_id 两个字段（薄请求）',
    !!rsBody && Object.keys(rsBody).sort().join(',') === 'assoc_id,plan_id',
    rsCall ? rsCall.body : 'no call');
  check('续排请求 assoc_id=J1 且 plan_id 与初排编号一致（固定长度）',
    rsBody?.assoc_id === 'J1' && rsBody?.plan_id === planId && /^[0-9a-f]{16}$/.test(rsBody.plan_id || ''),
    rsCall ? rsCall.body : 'no call');
  check('续排响应回显同一 plan_id', rsCall?.json?.plan_id === planId);

  // —— 重新生成初排 ——
  doc.getElementById('resetBtn').click();
  await waitFor(() => doc.getElementById('modeBadge').textContent.includes('全局最优'), 20000, '重置回初排');
  check('点击“重新生成初排”后回到初排模式且 J1 关联可再次点击',
    doc.getElementById('statOnTime').textContent === '9' &&
    doc.querySelectorAll('#timelineList button.tl-assoc[data-assoc-id="J1"]').length === 3);
  check('重置后失败横幅隐藏', doc.getElementById('failureBanner').hidden === true);
  const resetPlanCall = lastCall(calls, '/api/plan');
  check('重新初排发放了新的计划编号', resetPlanCall?.json?.plan_id && resetPlanCall.json.plan_id !== planId);

  // —— 表单校验 ——
  const scanInput = doc.getElementById('scanSec');
  scanInput.value = '';
  doc.getElementById('configForm').dispatchEvent(new page.window.Event('submit', { cancelable: true, bubbles: true }));
  await sleep(200);
  check('非法表单提交显示错误框且提示扫描耗时',
    !doc.getElementById('errorBox').hidden &&
    doc.getElementById('errorBox').textContent.includes('扫描耗时'),
    doc.getElementById('errorBox').textContent);

  page.window.close();

  // ======================================================================
  // 场景 2：双页（两个独立 JSDOM 页面）都点 J1 —— 各按各的初排编号续算
  // ======================================================================
  const pages = await Promise.all([openPage(BASE, 'page-A'), openPage(BASE, 'page-B')]);
  try {
    await Promise.all(pages.map((p) => waitFor(() => p.doc.getElementById('statOnTime')?.textContent === '9', 25000, `${p.tag} 自动初排`)));
    const idA = lastCall(pages[0].calls, '/api/plan').json.plan_id;
    const idB = lastCall(pages[1].calls, '/api/plan').json.plan_id;
    check('两个页面各自取得不同的计划编号', !!idA && !!idB && idA !== idB, `${idA} vs ${idB}`);

    pages.forEach((p) => p.doc.querySelector('#timelineList button.tl-assoc[data-assoc-id="J1"]').click());
    await Promise.all(pages.map((p) => waitFor(() => p.doc.getElementById('statOverdue')?.textContent === '2', 20000, `${p.tag} 续排完成`)));

    for (const p of pages) {
      const call = lastCall(p.calls, '/api/reschedule');
      const body = parsedBody(call);
      const ownId = lastCall(p.calls, '/api/plan').json.plan_id;
      check(`双页隔离：${p.tag} 的续排只带自己的编号 ${ownId.slice(0, 6)}… 且结果为 8/2`,
        body?.plan_id === ownId && body?.assoc_id === 'J1' &&
        call.json?.stats?.on_time === 8 && call.json?.stats?.overdue_count === 2,
        JSON.stringify(body));
      check(`双页渲染：${p.tag} 徽标为失败续排且保留 7 笔`,
        p.doc.getElementById('modeBadge').textContent.includes('失败续排') &&
        p.doc.getElementById('statPreserved').textContent === '7');
    }
  } finally {
    pages.forEach((p) => p.window.close());
  }

  // ======================================================================
  // 场景 3（可选）：短 TTL 服务上编号过期 → 提示重新初排 + 时间线保留 + 闭环
  // ======================================================================
  if (EXPIRY_BASE) {
    const ex = await openPage(EXPIRY_BASE, 'expiry');
    try {
      await waitFor(() => ex.doc.getElementById('statOnTime')?.textContent === '9', 25000, '短TTL服务自动初排');
      const exPlan = lastCall(ex.calls, '/api/plan');
      const exId = exPlan.json.plan_id;
      check('过期场景：短 TTL 服务初排成功并取得编号', /^[0-9a-f]{16}$/.test(exId || ''), exId);

      // 等待超过服务端 TTL（启动时设 COLDSTORE_PLAN_TTL_SECONDS=2）
      await sleep(3200);
      ex.doc.querySelector('#timelineList button.tl-assoc[data-assoc-id="J1"]').click();

      await waitFor(() => {
        const box = ex.doc.getElementById('errorBox');
        return !box.hidden && /失效|过期|重新/.test(box.textContent);
      }, 15000, '过期提示出现');
      const box = ex.doc.getElementById('errorBox');
      check('编号过期后错误框提示“失效/重新生成初排”',
        /已失效|已过期/.test(box.textContent) && box.textContent.includes('初排'),
        box.textContent.slice(0, 200));
      check('过期提示中提供“重新生成初排”按钮', !!ex.doc.getElementById('errorReplanBtn'));

      // 关键：页上已有时间线完整保留（61 行，3 个 J1 关联按钮仍在）
      const rowCount = ex.doc.querySelectorAll('#timelineList .tl-row').length;
      const j1Buttons = ex.doc.querySelectorAll('#timelineList button.tl-assoc[data-assoc-id="J1"]').length;
      check('编号失效后页上时间线保留（61 行、3 个 J1 关联行）', rowCount === 61 && j1Buttons === 3,
        `rows=${rowCount} j1btns=${j1Buttons}`);
      const exRs = lastCall(ex.calls, '/api/reschedule');
      check('过期续排请求确实被服务端拒绝（code=plan_expired）',
        exRs?.status === 400 && exRs.json?.code === 'plan_expired',
        `status=${exRs?.status} code=${exRs?.json?.code}`);

      // 点击错误框里的重新初排 → 新编号、新时间线
      ex.doc.getElementById('errorReplanBtn').click();
      // 注意：失败后页上保留的初排统计本来就是 9，不能用卡片数字判断重排完成；
      // 要等新的 /api/plan 响应（编号不同于过期编号）且徽标渲染出新编号。
      await waitFor(() => {
        const c = lastCall(ex.calls, '/api/plan');
        return c?.json?.plan_id && c.json.plan_id !== exId &&
          ex.doc.getElementById('planMeta')?.textContent.includes(c.json.plan_id);
      }, 20000, '过期后重新初排返回新编号并渲染');
      const newPlan = lastCall(ex.calls, '/api/plan');
      check('通过过期提示按钮重新初排成功且发放新编号',
        newPlan.json?.ok && newPlan.json.plan_id !== exId,
        `${exId} -> ${newPlan.json?.plan_id}`);
      check('重新初排后 J1 关联可再次点选',
        ex.doc.querySelectorAll('#timelineList button.tl-assoc[data-assoc-id="J1"]').length === 3);
    } finally {
      ex.window.close();
    }
  }

  const serious = virtualErrors.filter((m) => /TypeError|ReferenceError|SyntaxError|is not defined|cannot read/i.test(m));
  check('页面脚本无未捕获异常', serious.length === 0, serious.join(' | ').slice(0, 300));
} catch (err) {
  check('DOM 自测执行异常', false, err?.stack || String(err));
}

const passed = results.filter((r) => r.ok).length;
console.log('='.repeat(72));
console.log(`DOM 点击自测结果：${passed}/${results.length} 项通过`);
if (passed !== results.length) {
  console.log('失败项：', results.filter((r) => !r.ok).map((r) => `${r.name}${r.detail ? `（${r.detail}）` : ''}`));
  process.exit(1);
}
console.log('全部通过 ✅');
