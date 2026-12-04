/* 冷库门 Wi-Fi 换点演练台 —— 前端逻辑（原生 JS，无构建步骤） */
'use strict';

const HORIZON = 60;

/** 页面内置示例（由 Flask 注入，与 simengine.DEFAULT_CONFIG 同源） */
const DEFAULT_CONFIG = JSON.parse(document.getElementById('default-config').textContent);

const $ = (id) => document.getElementById(id);

let lastConfig = null;   // 最近一次提交给 /api/plan 的配置（旧版兼容/本地重渲染用）
let lastResp = null;      // 最近一次 /api/plan 或 /api/reschedule 响应（用于失败时保留时间线）
let viewMode = 'initial'; // 'initial' | 'rescheduled'
let busy = false;
let currentPlanId = null;  // 初排成功后服务端发放的固定长度计划编号（慢网续排只传它）
let planExpired = false;   // 当前编号已被服务端判定失效（过期/不存在）

/* ------------------------------------------------------------------ */
/* 工具                                                                */
/* ------------------------------------------------------------------ */

function escapeHtml(value) {
  return String(value ?? '').replace(/[&<>"']/g, (ch) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[ch]);
}

function pct(t) {
  return `${(Number(t) / HORIZON) * 100}%`;
}

function apNameMap(resp) {
  const map = {};
  (resp?.config?.aps || DEFAULT_CONFIG.aps).forEach((ap) => { map[ap.id] = ap.name; });
  return map;
}

function showError(message) {
  const box = $('errorBox');
  box.innerHTML = `<span class="error-text">${escapeHtml(message)}</span>`;
  box.hidden = false;
  box.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
}

/** 编号失效（过期/不存在）专用提示：说明原因并给出“重新初排”按钮；不清空时间线。 */
function showPlanInvalid(message) {
  const box = $('errorBox');
  box.innerHTML = `
    <div class="error-title">计划编号已失效</div>
    <div class="error-text">${escapeHtml(message)}</div>
    <button type="button" id="errorReplanBtn" class="btn btn-primary btn-sm error-replan-btn">↺ 重新生成初排</button>`;
  box.hidden = false;
  $('errorReplanBtn')?.addEventListener('click', () => { runPlan(); });
  box.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
}

function hideError() {
  const box = $('errorBox');
  box.hidden = true;
  box.textContent = '';
}

function setBusy(on, label) {
  busy = on;
  const btn = $('planBtn');
  btn.disabled = on;
  btn.textContent = on ? (label || '计算中…') : '生成最优初排';
  document.body.style.cursor = on ? 'progress' : '';
}

async function postJSON(url, payload) {
  const res = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  let data = null;
  try { data = await res.json(); } catch (_) { /* 非 JSON 响应 */ }
  if (!res.ok || !data || data.ok === false) {
    const err = new Error(data?.error || `请求失败（HTTP ${res.status}），请确认 Flask 服务已启动`);
    err.status = res.status;
    err.code = data?.code || null;
    err.data = data || null;
    throw err;
  }
  return data;
}

/* ------------------------------------------------------------------ */
/* 表单：记录行                                                        */
/* ------------------------------------------------------------------ */

function recordRowHTML(rec, index) {
  const scan = rec.scan_time ?? '';
  const deadline = rec.deadline ?? '';
  return `
    <tr class="record-row" data-index="${index}">
      <td><span class="record-id">R${index + 1}</span></td>
      <td><input class="r-scan" type="number" min="0" max="60" step="1" value="${escapeHtml(scan)}" inputmode="numeric" aria-label="R${index + 1} 扫码时刻"></td>
      <td><input class="r-deadline" type="number" min="0" max="60" step="1" value="${escapeHtml(deadline)}" inputmode="numeric" aria-label="R${index + 1} 送达期限"></td>
      <td class="col-del"><button type="button" class="row-del" title="删除该笔记录" aria-label="删除 R${index + 1}">✕</button></td>
    </tr>`;
}

function renderRecordRows(records) {
  $('recordRows').innerHTML = records.map((r, i) => recordRowHTML(r, i)).join('');
}

function readRecordRows() {
  return Array.from(document.querySelectorAll('#recordRows .record-row')).map((tr) => ({
    scan_time: tr.querySelector('.r-scan').value,
    deadline: tr.querySelector('.r-deadline').value,
  }));
}

function populateForm(cfg) {
  $('scanSec').value = cfg.scan_sec ?? 2;
  $('assocSec').value = cfg.assoc_sec ?? 3;
  document.querySelectorAll('.ap-card').forEach((card) => {
    const ap = cfg.aps.find((a) => a.id === card.dataset.ap);
    if (!ap) return;
    card.querySelector('.ap-name').value = ap.name || ap.id;
    const win = (ap.windows && ap.windows[0]) || [ap.start ?? 0, ap.end ?? 60];
    card.querySelector('.ap-start').value = win[0];
    card.querySelector('.ap-end').value = win[1];
  });
  const initial = cfg.initial_ap || cfg.aps[0].id;
  const radio = document.querySelector(`input[name="initialAp"][value="${initial}"]`);
  if (radio) radio.checked = true;
  renderRecordRows((cfg.records || []).map((r) => ({ scan_time: r.scan_time, deadline: r.deadline })));
  document.querySelectorAll('.invalid').forEach((el) => el.classList.remove('invalid'));
}

function parseSecond(raw, label, errors, inputEl, { min = 0, max = HORIZON, required = true } = {}) {
  const text = String(raw ?? '').trim();
  if (text === '') {
    if (required) { errors.push(`${label}不能为空`); inputEl?.classList.add('invalid'); }
    return null;
  }
  const n = Number(text);
  if (!Number.isInteger(n) || n < min || n > max) {
    errors.push(`${label}必须是 ${min}..${max} 之间的整数秒（当前：${text}）`);
    inputEl?.classList.add('invalid');
    return null;
  }
  return n;
}

function collectConfig() {
  const errors = [];
  document.querySelectorAll('.invalid').forEach((el) => el.classList.remove('invalid'));

  const scanSec = parseSecond($('scanSec').value, '扫描耗时', errors, $('scanSec'), { min: 1, max: 30 });
  const assocSec = parseSecond($('assocSec').value, '关联耗时', errors, $('assocSec'), { min: 1, max: 30 });
  if (scanSec !== null && assocSec !== null && scanSec + assocSec > HORIZON) {
    errors.push(`扫描 ${scanSec}s + 关联 ${assocSec}s 超过演练上限 ${HORIZON}s`);
    $('scanSec').classList.add('invalid');
    $('assocSec').classList.add('invalid');
  }

  const aps = [];
  document.querySelectorAll('.ap-card').forEach((card) => {
    const id = card.dataset.ap;
    const name = card.querySelector('.ap-name').value.trim() || id;
    const startEl = card.querySelector('.ap-start');
    const endEl = card.querySelector('.ap-end');
    const start = parseSecond(startEl.value, `接入点 ${id} 可用开始`, errors, startEl);
    const end = parseSecond(endEl.value, `接入点 ${id} 可用结束`, errors, endEl);
    if (start !== null && end !== null && start > end) {
      errors.push(`接入点 ${name} 的可用开始 ${start}s 晚于结束 ${end}s`);
      startEl.classList.add('invalid');
      endEl.classList.add('invalid');
    }
    aps.push({ id, name, start: start ?? 0, end: end ?? 60 });
  });

  const initialRadio = document.querySelector('input[name="initialAp"]:checked');
  const initialAp = initialRadio ? initialRadio.value : 'ap1';

  const rows = readRecordRows();
  if (rows.length === 0) errors.push('至少需要填写一笔扫码记录');
  if (rows.length > 100) errors.push('扫码记录最多 100 笔');

  const records = [];
  rows.forEach((row, i) => {
    const rid = `R${i + 1}`;
    const tr = document.querySelectorAll('#recordRows .record-row')[i];
    const scan = parseSecond(row.scan_time, `记录 ${rid} 扫码时刻`, errors, tr?.querySelector('.r-scan'));
    const deadline = parseSecond(row.deadline, `记录 ${rid} 送达期限`, errors, tr?.querySelector('.r-deadline'));
    if (scan !== null && deadline !== null) {
      records.push({ id: rid, scan_time: scan, deadline });
    }
  });

  if (errors.length) return { ok: false, errors };
  return {
    ok: true,
    config: { scan_sec: scanSec, assoc_sec: assocSec, initial_ap: initialAp, aps, records },
  };
}

/* ------------------------------------------------------------------ */
/* 渲染：统计 / 横幅 / 表格                                            */
/* ------------------------------------------------------------------ */

function renderStats(resp) {
  const s = resp.stats || {};
  $('statOnTime').textContent = s.on_time ?? '–';
  $('statOverdue').textContent = s.overdue_count ?? '–';
  $('statTotal').textContent = s.total_records ?? '–';
  $('statPreserved').textContent = s.preserved_count ?? '–';
  $('statSwitches').textContent = s.switches ?? '–';
  $('statBusy').textContent = s.connect_seconds ?? '–';

  document.querySelectorAll('.stat-card').forEach((card) => {
    card.classList.remove('pulse');
    void card.offsetWidth; // 重启动画
    card.classList.add('pulse');
  });
}

function renderBanner(resp) {
  const banner = $('failureBanner');
  if (resp.mode === 'rescheduled' && resp.failure) {
    const f = resp.failure;
    const p = resp.stats.preserved_count ?? 0;
    banner.hidden = false;
    banner.innerHTML = `
      <div class="fb-title">⚠ ${escapeHtml(f.message)}</div>
      <div class="fb-body">系统从第 <b>${f.t}s</b> 重排余下记录：已保留 <b>${p}</b> 笔失败前送达记录及其送达时刻；
      续排后按时 <b>${resp.stats.on_time}</b> 笔、逾期 <b>${resp.stats.overdue_count}</b> 笔
      （其中续排阶段新送达 ${resp.stats.rescheduled_on_time ?? 0} 笔）。</div>`;
  } else {
    banner.hidden = true;
    banner.innerHTML = '';
  }
}

const OVERDUE_REASON = {
  deadline_passed: '期限到达时仍在待发队列，按规则不再补发',
  not_delivered_by_horizon: '60 秒演练结束时仍未送达',
};

function renderTables(resp) {
  const overdueBody = $('overdueBody');
  $('overdueCountBadge').textContent = resp.overdue.length;
  if (!resp.overdue.length) {
    overdueBody.innerHTML = `<tr><td colspan="5" class="empty-cell">无逾期记录：当前安排下所有扫码均在期限内送达 ✅</td></tr>`;
  } else {
    overdueBody.innerHTML = resp.overdue.map((o) => `
      <tr>
        <td><span class="record-id pill-overdue">${escapeHtml(o.id)}</span></td>
        <td class="num">${o.scan_time}s</td>
        <td class="num">${o.deadline}s</td>
        <td class="num pill-overdue">${o.overdue_at}s${o.overdue_at > HORIZON ? '（演练边界后）' : ''}</td>
        <td>${escapeHtml(OVERDUE_REASON[o.reason] || o.reason || '逾期未送达')}</td>
      </tr>`).join('');
  }

  const deliveredBody = $('deliveredBody');
  $('deliveredCountBadge').textContent = resp.delivered.length;
  if (!resp.delivered.length) {
    deliveredBody.innerHTML = `<tr><td colspan="5" class="empty-cell">暂无送达记录</td></tr>`;
  } else {
    deliveredBody.innerHTML = resp.delivered.map((d) => {
      const margin = d.deadline - d.delivered_at;
      const marginClass = margin === 0 ? 'margin-zero' : 'margin-ok';
      const marginText = margin === 0 ? '压线 0s' : `余 ${margin}s`;
      return `
      <tr>
        <td><span class="record-id">${escapeHtml(d.id)}</span></td>
        <td class="num">${d.scan_time}s</td>
        <td class="num">${d.deadline}s</td>
        <td class="num"><b>${d.delivered_at}s</b></td>
        <td class="num ${marginClass}">${marginText}</td>
      </tr>`;
    }).join('');
  }
}

/* ------------------------------------------------------------------ */
/* 渲染：60 秒甘特总览                                                 */
/* ------------------------------------------------------------------ */

function renderGantt(resp) {
  const gantt = $('gantt');
  const axis = $('ganttAxis');
  const names = apNameMap(resp);
  gantt.innerHTML = '';
  axis.innerHTML = '';

  // 坐标刻度
  for (let t = 0; t <= HORIZON; t += 5) {
    const tick = document.createElement('span');
    tick.className = 'g-tick';
    tick.style.left = pct(t);
    tick.textContent = t;
    axis.appendChild(tick);
  }

  // AP 可用时段带（上泳道）
  const winLane = document.createElement('div');
  winLane.className = 'gantt-lane gantt-windows';
  (resp.config?.aps || []).forEach((ap, i) => {
    (ap.windows || []).forEach(([ws, we]) => {
      const band = document.createElement('div');
      band.className = `win-band win-ap${i + 1}`;
      band.style.left = pct(ws);
      band.style.width = `max(6px, ${((we - ws) / HORIZON) * 100}%)`;
      band.title = `${ap.name} 可用时段 ${ws}–${we}s`;
      band.textContent = `${ap.name} ${ws}–${we}s`;
      winLane.appendChild(band);
    });
  });
  gantt.appendChild(winLane);

  // 动作泳道
  const actLane = document.createElement('div');
  actLane.className = 'gantt-lane gantt-actions';

  (resp.joins || []).forEach((j) => {
    const apName = names[j.target] || j.target;
    // 扫描段
    const scan = document.createElement('div');
    scan.className = 'g-block g-scan';
    scan.style.left = pct(j.start);
    scan.style.width = `max(10px, ${((j.assoc_start - j.start) / HORIZON) * 100}%)`;
    scan.textContent = '扫描';
    scan.title = `${j.id}：扫描目标 ${apName}，${j.start}–${j.assoc_start}s`;
    actLane.appendChild(scan);

    // 关联段（初排可点选失败）
    const assoc = document.createElement('button');
    assoc.type = 'button';
    assoc.className = `g-block g-assoc${viewMode === 'initial' ? '' : ' static'}`;
    assoc.style.left = pct(j.assoc_start);
    assoc.style.width = `max(10px, ${((j.end - j.assoc_start) / HORIZON) * 100}%)`;
    assoc.textContent = `关联 ${j.id}`;
    assoc.title = viewMode === 'initial'
      ? `点击模拟 ${j.id} 关联在第 ${j.assoc_start}s 失败`
      : `${j.id} 关联段 ${j.assoc_start}–${j.end}s（续排结果）`;
    if (viewMode === 'initial') assoc.dataset.assocId = j.id;
    actLane.appendChild(assoc);
  });

  // 发单圆点
  (resp.rows || []).forEach((r) => {
    if (r.kind !== 'send' || !r.delivery) return;
    const dot = document.createElement('span');
    dot.className = 'g-send-dot';
    dot.style.left = pct(r.t);
    dot.title = `${r.record_id} 于第 ${r.delivery.delivered_at}s 送达（期限 ${r.delivery.deadline}s）`;
    actLane.appendChild(dot);
  });

  // 失败标记
  const failT = resp.failure?.t ?? (resp.rows || []).find((r) => r.failure)?.t;
  if (failT !== undefined && failT !== null) {
    const mark = document.createElement('span');
    mark.className = 'g-fail-mark';
    mark.style.left = pct(failT);
    mark.title = `第 ${failT}s 关联失败，扫码枪断开`;
    actLane.appendChild(mark);
  }

  gantt.appendChild(actLane);
}

/* ------------------------------------------------------------------ */
/* 渲染：逐秒时间线                                                    */
/* ------------------------------------------------------------------ */

const IDLE_TEXT = {
  disconnected: '扫码枪未连接，接入完成前暂停发单',
  ap_unavailable: '当前连接的 AP 不在可用时段，等待其恢复或切换',
  no_pending: '队列中暂无已到扫码时刻、且未逾期的待发记录',
  waiting: '本秒无动作',
};

function timelineRowHTML(r, names) {
  const tagMap = {
    send: ['发单', 'tag-send'],
    scan: ['扫描', 'tag-scan'],
    assoc: ['关联', 'tag-assoc'],
    idle: ['等待', 'tag-idle'],
  };
  const [tagText, tagClass] = tagMap[r.kind] || tagMap.idle;
  const apName = r.ap_name || (r.ap_id ? names[r.ap_id] : '') || '';

  let meta = '';
  const right = [];

  if (r.kind === 'send' && r.delivery) {
    const d = r.delivery;
    meta = `扫码 ${d.scan_time}s · 期限 ${d.deadline}s · ${apName}`;
    right.push(`<span class="chip chip-rec">${escapeHtml(r.record_id)}</span>`);
    right.push(`<span class="chip chip-ontime">送达 ${d.delivered_at}s</span>`);
  } else if (r.kind === 'scan') {
    meta = `接入序列 ${escapeHtml(r.join_id)} → ${escapeHtml(apName)}；扫描段，${r.t}s 起，将于 ${r.assoc_start}s 紧接着关联`;
  } else if (r.kind === 'assoc') {
    meta = `接入序列 ${escapeHtml(r.join_id)} → ${escapeHtml(apName)}；关联段 ${r.assoc_start}–${r.assoc_end}s，两步结束时判定目标可用`;
    if (viewMode === 'initial') right.push(`<span class="chip chip-click">点击模拟失败</span>`);
    else right.push(`<span class="chip">续排关联</span>`);
  } else {
    meta = IDLE_TEXT[r.reason] || '本秒无安排';
    if (r.conn_ap_id) meta += `（当前连接：${escapeHtml(names[r.conn_ap_id] || r.conn_ap_id)}）`;
  }

  if (r.completion) {
    const c = r.completion;
    right.push(c.ok
      ? `<span class="chip chip-comp-ok">✓ ${escapeHtml(c.ap_name || c.target)} ${c.t}s 接通</span>`
      : `<span class="chip chip-comp-bad">✕ 目标 ${c.t}s 不可用，接通失败</span>`);
  }
  if (r.failure) {
    right.push(`<span class="chip chip-fail">✕ ${escapeHtml(r.failure.assoc_id)} 关联失败 · 断开</span>`);
  }

  const classes = ['tl-row', `kind-${r.kind}`];
  if (r.kind === 'assoc' && viewMode === 'initial') classes.push('tl-assoc');
  if (r.failure) classes.push('tl-fail-row', 'tl-suffix-start');
  if (r.kind === 'assoc' && viewMode === 'rescheduled') classes.push('tl-assoc-static');

  const inner = `
    <span class="tl-t">${r.t}s</span>
    <span class="tl-tag ${tagClass}">${tagText}</span>
    <span class="tl-body">
      <span class="tl-action">${escapeHtml(r.action || '')}</span>
      <span class="tl-meta">${meta}</span>
    </span>
    <span class="tl-right">${right.join('')}</span>`;

  if (r.kind === 'assoc' && viewMode === 'initial') {
    return `<button type="button" class="${classes.join(' ')}" data-assoc-id="${escapeHtml(r.assoc_id)}" data-t="${r.t}"
      title="点击模拟 ${escapeHtml(r.assoc_id)} 关联失败：从该关联开始的第 ${r.assoc_start}s 断开并重排">${inner}</button>`;
  }
  return `<div class="${classes.join(' ')}">${inner}</div>`;
}

function renderTimeline(resp) {
  const names = apNameMap(resp);
  $('timelineList').innerHTML = (resp.rows || []).map((r) => timelineRowHTML(r, names)).join('');
  $('timelineHint').textContent = viewMode === 'initial'
    ? '点击任意橙色「关联」行（或总览橙色块），模拟该次关联失败并从该时刻续排'
    : '已注入一次关联失败并完成续排；如需再次演练请点击右上角「重新生成初排」';
}

/* ------------------------------------------------------------------ */
/* 总渲染                                                              */
/* ------------------------------------------------------------------ */

function renderAll(resp) {
  const badge = $('modeBadge');
  if (resp.mode === 'rescheduled') {
    viewMode = 'rescheduled';
    badge.textContent = `失败续排 · 自第 ${resp.failure?.t ?? '?'}s 重排`;
    badge.className = 'mode-badge mode-rescheduled';
    $('resetBtn').hidden = false;
  } else {
    viewMode = 'initial';
    const opt = resp.search?.optimal_on_time ?? resp.stats?.on_time ?? '?';
    badge.textContent = `初排 · DP 全局最优（最多 ${opt} 笔按时）`;
    badge.className = 'mode-badge mode-initial';
    $('resetBtn').hidden = true;
  }
  renderStats(resp);
  renderBanner(resp);
  renderGantt(resp);
  renderTimeline(resp);
  renderTables(resp);
}

/* ------------------------------------------------------------------ */
/* 计划编号徽标（慢网薄请求的凭据，15 分钟有效）                        */
/* ------------------------------------------------------------------ */

function formatClock(epochSeconds) {
  try {
    return new Date(Number(epochSeconds) * 1000).toLocaleTimeString('zh-CN', {
      hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
    });
  } catch (_) {
    return '';
  }
}

function renderPlanMeta(resp) {
  const meta = $('planMeta');
  if (!meta) return;
  const pid = resp.plan_id || currentPlanId;
  if (!pid) {
    meta.hidden = true;
    meta.innerHTML = '';
    return;
  }
  const ttlMin = Math.round((resp.ttl_seconds || 900) / 60);
  const until = resp.expires_at ? `，至 ${formatClock(resp.expires_at)}` : '';
  meta.hidden = false;
  meta.title = `计划编号 ${pid}：初排输入与接入序列已保存在服务端；自生成起 ${ttlMin} 分钟内两个服务进程均可取用，重启后仍有效`;
  meta.innerHTML = `计划编号 <code class="plan-id-code">${escapeHtml(pid)}</code>` +
    `<span class="plan-ttl">${ttlMin} 分钟内有效${escapeHtml(until)}</span>`;
}

/* ------------------------------------------------------------------ */
/* 动作：初排 / 失败续排                                               */
/* ------------------------------------------------------------------ */

async function runPlan() {
  if (busy) return;
  const collected = collectConfig();
  if (!collected.ok) {
    showError(collected.errors.join('\n'));
    return;
  }
  hideError();
  setBusy(true, '正在求解并保存初排…');
  try {
    // 初排：服务端先保存输入与接入序列，再返回固定长度计划编号与完整结果。
    const data = await postJSON('/api/plan', collected.config);
    lastConfig = collected.config;
    lastResp = data;
    currentPlanId = data.plan_id || null;
    planExpired = false;
    renderAll(data);
    renderPlanMeta(data);
  } catch (err) {
    // 保存初排失败 / 计算失败：说明原因；不清空、不覆盖页上已有的时间线。
    showError(err.message);
    if (lastResp) {
      renderAll(lastResp);
      renderPlanMeta(lastResp);
    } else {
      const hint = $('timelineHint');
      if (hint) hint.textContent = '初排未成功，时间线未生成；请按左侧错误原因修正后重新生成初排';
    }
  } finally {
    setBusy(false);
  }
}

function isPlanInvalidError(err) {
  return err?.code === 'plan_expired' || err?.code === 'plan_not_found' ||
    err?.status === 404 || err?.status === 410 ||
    /已失效|已过期|不存在或已失效|重新(生成)?初排/.test(err?.message || '');
}

async function simulateFailure(assocId) {
  if (busy || viewMode !== 'initial' || !lastResp) return;
  if (!assocId) return;
  if (planExpired || !currentPlanId) {
    showPlanInvalid('当前初排的计划编号已失效或尚未取得，请重新生成初排后再点选关联。');
    return;
  }
  hideError();
  setBusy(true, '正在上传计划编号并续排…');
  $('timelineHint').textContent = `已点选 ${assocId}：仅上传计划编号 ${currentPlanId.slice(0, 6)}… 与关联号，服务端按本页初排续算中…`;
  try {
    // 慢网薄请求：请求体只有固定长度计划编号 + 所点关联号（不再上传 config/joins）。
    const data = await postJSON('/api/reschedule', {
      plan_id: currentPlanId,
      assoc_id: assocId,
    });
    lastResp = data;
    renderAll(data);
    renderPlanMeta(data);
    $('failureBanner').scrollIntoView({ behavior: 'smooth', block: 'center' });
  } catch (err) {
    if (isPlanInvalidError(err)) {
      // 编号失效：提示重新初排；保留页上已有的初排时间线（含可点关联行）。
      planExpired = true;
      showPlanInvalid(err.message);
      renderTimeline(lastResp);
    } else {
      // 其余错误（网络/关联号问题等）：说明原因并恢复原时间线提示，时间线不动。
      showError(err.message);
      renderTimeline(lastResp);
    }
  } finally {
    setBusy(false);
  }
}

/* ------------------------------------------------------------------ */
/* 事件绑定与初始化                                                    */
/* ------------------------------------------------------------------ */

$('configForm').addEventListener('submit', (e) => {
  e.preventDefault();
  runPlan();
});

$('exampleBtn').addEventListener('click', () => {
  populateForm(DEFAULT_CONFIG);
  hideError();
  runPlan();
});

$('resetBtn').addEventListener('click', () => {
  hideError();
  runPlan();
  window.scrollTo({ top: $('resultTitle')?.offsetTop ?? 0, behavior: 'smooth' });
});

$('addRecordBtn').addEventListener('click', () => {
  const rows = readRecordRows();
  rows.push({ scan_time: '', deadline: '' });
  renderRecordRows(rows);
  const inputs = document.querySelectorAll('#recordRows .record-row:last-child input');
  inputs[0]?.focus();
});

$('recordRows').addEventListener('click', (e) => {
  const del = e.target.closest('.row-del');
  if (!del) return;
  const tr = del.closest('.record-row');
  const rows = readRecordRows();
  const idx = Number(tr.dataset.index);
  rows.splice(idx, 1);
  renderRecordRows(rows);
});

// 时间线与甘特中的关联块均使用事件委托（动态渲染）
$('timelineList').addEventListener('click', (e) => {
  const target = e.target.closest('[data-assoc-id]');
  if (target) simulateFailure(target.dataset.assocId);
});
$('gantt').addEventListener('click', (e) => {
  const target = e.target.closest('[data-assoc-id]');
  if (target) simulateFailure(target.dataset.assocId);
});

// 初始化：填充示例并自动求解初排（打开页面即可看到完整演练结果）
populateForm(DEFAULT_CONFIG);
runPlan();
