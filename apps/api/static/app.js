/* ASDA 售后工作台：vanilla JS 单页，调用 /api/v1/cases */
"use strict";

const $ = (sel) => document.querySelector(sel);

const STATUS_LABEL = {
  open: "处理中", evidence_collecting: "采证中", adjudicating: "判定中",
  auto_executing: "执行中", awaiting_human: "待人工", closed: "已关闭", escalated: "异常",
};
const CHANNEL_LABEL = {
  buyer_message: "站内信", email: "邮件", return_request: "退货申请", a2z_claim: "A2Z 索赔",
};
const ACTION_LABEL = { refund: "退款", replacement: "补发", reject: "拒绝", investigate: "调查", escalate: "转人工" };

let currentCaseId = null;
let currentCase = null;

/* ---------- 列表 ---------- */

async function fetchCases() {
  const params = new URLSearchParams();
  const status = $("#filter-status").value;
  const band = $("#filter-band").value;
  const channel = $("#filter-channel").value;
  if (status) params.set("status", status);
  if (band) params.set("risk_band", band);
  if (channel) params.set("channel", channel);

  const resp = await fetch(`/api/v1/cases?${params}`);
  if (!resp.ok) throw new Error(`加载失败 ${resp.status}`);
  return (await resp.json()).cases;
}

function badge(cls, text) {
  return `<span class="badge ${cls}">${text}</span>`;
}

function renderList(cases) {
  $("#list-count").textContent = String(cases.length);
  const el = $("#case-list");
  if (cases.length === 0) {
    el.innerHTML = `<div style="padding:16px">
      <div style="font-weight:600;margin-bottom:6px">暂无案件</div>
      <div class="muted" style="font-size:12px;line-height:1.7">
        1. 确认 API 在 :8000 运行（make api）<br>
        2. 生成演示数据：make demo<br>
        3. 或调整筛选条件
      </div>
    </div>`;
    return;
  }
  el.innerHTML = cases.map((c) => {
    const verdict = c.verdict || {};
    const verdictLine = c.issue_type
      ? `<div class="verdict-line">${c.issue_type} / ${c.liability || "—"} · ${ACTION_LABEL[verdict.suggested_action] || verdict.suggested_action || "—"}${verdict.confidence != null ? ` (${(verdict.confidence * 100).toFixed(0)}%)` : ""}</div>`
      : "";
    return `<div class="case-item ${c.id === currentCaseId ? "active" : ""}" data-id="${c.id}">
      <div class="row1">
        <span class="case-no">${c.case_no}</span>
        ${badge(c.status, STATUS_LABEL[c.status] || c.status)}
        ${c.risk_band ? badge(c.risk_band, { green: "绿", yellow: "黄", red: "红" }[c.risk_band]) : ""}
      </div>
      <div class="row2">
        <span class="order">${c.order_number || "无订单号"}</span>
        <span>${CHANNEL_LABEL[c.channel] || c.channel}</span>
        <span>${(c.created_at || "").slice(0, 10)}</span>
      </div>
      ${verdictLine}
    </div>`;
  }).join("");

  el.querySelectorAll(".case-item").forEach((item) => {
    item.addEventListener("click", () => selectCase(item.dataset.id));
  });
}

/* ---------- 详情 ---------- */

async function selectCase(id) {
  currentCaseId = id;
  const resp = await fetch(`/api/v1/cases/${id}`);
  if (!resp.ok) { toast(`加载详情失败 ${resp.status}`, true); return; }
  currentCase = await resp.json();
  renderDetail(currentCase);
  renderList(await fetchCases());
}

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));
}

function renderDetail(c) {
  $("#detail-empty").classList.add("hidden");
  const body = $("#detail-body");
  body.classList.remove("hidden");
  const v = c.verdict || {};
  const h = c.handoff || {};

  const evidenceHtml = (c.evidence || []).map((e) =>
    `<div class="evidence-item"><span class="e-type">${esc(e.evidence_type)}</span>
     <div class="e-payload">${esc(JSON.stringify(e.payload).slice(0, 300))}</div></div>`
  ).join("") || `<div class="muted">无证据记录</div>`;

  const reviewable = c.status === "awaiting_human" || c.status === "escalated";
  const reviewHtml = reviewable ? `
    <div class="section">
      <h2>人工复核</h2>
      <div class="review-bar">
        <button class="btn btn-primary" id="btn-confirm">确认执行</button>
        <button class="btn" id="btn-modified">修改后执行</button>
        <button class="btn btn-danger" id="btn-reject">拒绝</button>
      </div>
      <div class="review-extra hidden" id="review-extra">
        <select id="rev-action">
          <option value="">动作（修改后执行必选）</option>
          <option value="refund">退款</option>
          <option value="replacement">补发</option>
          <option value="reject">拒绝</option>
          <option value="investigate">调查</option>
        </select>
        <input id="rev-amount" type="number" step="0.01" placeholder="退款金额（可选）">
        <textarea id="rev-note" placeholder="备注（可选）"></textarea>
      </div>
    </div>` : "";

  body.innerHTML = `
    <div class="detail-head">
      <h1>${esc(c.case_no)}</h1>
      ${badge(c.status, STATUS_LABEL[c.status] || c.status)}
      ${c.risk_band ? badge(c.risk_band, { green: "绿", yellow: "黄", red: "红" }[c.risk_band]) : ""}
      <span class="case-no-sub">${CHANNEL_LABEL[c.channel] || c.channel} · ${esc(c.channel_ref)}</span>
    </div>

    <div class="grid">
      <div class="kv"><div class="k">订单号</div><div class="v">${esc(c.order_number || "—")}</div></div>
      <div class="kv"><div class="k">问题类型</div><div class="v">${esc(c.issue_type || "—")}</div></div>
      <div class="kv"><div class="k">责任归属</div><div class="v">${esc(c.liability || "—")}</div></div>
      <div class="kv"><div class="k">风险评分</div><div class="v">${c.risk_score != null ? c.risk_score : "—"}</div></div>
      <div class="kv"><div class="k">创建时间</div><div class="v">${esc(c.created_at || "—")}</div></div>
      <div class="kv"><div class="k">关闭时间</div><div class="v">${esc(c.closed_at || "—")}</div></div>
    </div>

    <div class="section">
      <h2>Agent 判定</h2>
      <div class="kv-row"><div class="k">判定来源</div><div class="v">${esc(v.source || "—")}${v.source === "rule" ? "（规则引擎）" : "（LLM 裁决）"}</div></div>
      <div class="kv-row"><div class="k">建议动作</div><div class="v">${esc(ACTION_LABEL[v.suggested_action] || v.suggested_action || "—")}</div></div>
      <div class="kv-row"><div class="k">置信度</div><div class="v">${v.confidence != null ? v.confidence : "—"}</div></div>
      <div class="kv-row"><div class="k">政策引用</div><div class="v">${(v.policy_citations || []).map((p) => esc(p.policy_id)).join(", ") || "无"}</div></div>
      <div class="kv-row"><div class="k">理由(EN)</div><div class="v">${esc(v.reason_en || "—")}</div></div>
    </div>

    <div class="section">
      <h2>交接包（转人工上下文）</h2>
      <div class="kv-row"><div class="k">摘要</div><div class="v">${esc(h.summary_zh || "—")}</div></div>
      <div class="kv-row"><div class="k">建议动作</div><div class="v">${esc(h.suggested_action || "—")}</div></div>
      <div class="kv-row"><div class="k">建议金额</div><div class="v">${h.suggested_amount != null ? h.suggested_amount : "—"}</div></div>
      <div class="kv-row"><div class="k">补发 SKU</div><div class="v">${esc(h.suggested_sku || "—")}</div></div>
      <div class="kv-row"><div class="k">风险标记</div>
        <div class="v"><div class="handoff-flags">${(h.risk_flags || []).map((f) => badge("red", f)).join("") || "—"}</div></div>
      </div>
      ${h.error ? `<div class="kv-row"><div class="k">错误</div><div class="v">${esc(h.error)}</div></div>` : ""}
    </div>

    <div class="section">
      <h2>证据链</h2>
      ${evidenceHtml}
    </div>
    ${reviewHtml}
  `;

  if (reviewable) wireReview();
}

/* ---------- 人工复核 ---------- */

function wireReview() {
  $("#btn-confirm").addEventListener("click", () => {
    const extraVisible = !$("#review-extra").classList.contains("hidden");
    if (extraVisible) submitReview("modified");
    else submitReview("confirmed");
  });
  $("#btn-modified").addEventListener("click", () => {
    $("#review-extra").classList.toggle("hidden");
  });
  $("#btn-reject").addEventListener("click", () => submitReview("rejected"));
}

async function submitReview(decision) {
  const payload = { decision, reviewer: "workbench" };
  const action = $("#rev-action") ? $("#rev-action").value : "";
  const amount = $("#rev-amount") ? $("#rev-amount").value : "";
  const note = $("#rev-note") ? $("#rev-note").value : "";
  if (decision === "modified" && !action) { toast("修改后执行需要选择动作", true); return; }
  if (action) payload.action = action;
  if (amount) payload.amount = parseFloat(amount);
  if (note) payload.note = note;

  const resp = await fetch(`/api/v1/cases/${currentCaseId}/review`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!resp.ok) {
    const detail = await resp.json().catch(() => ({}));
    toast(`复核失败: ${detail.detail || resp.status}`, true);
    return;
  }
  const data = await resp.json();
  const executed = data.executed;
  toast(
    executed
      ? `已${decision === "confirmed" ? "确认执行" : "修改执行"}：${ACTION_LABEL[executed.action] || executed.action}（${executed.status}）`
      : "已拒绝，案件关闭"
  );
  await selectCase(currentCaseId);
}

/* ---------- 工具 ---------- */

let toastTimer = null;
function toast(msg, isError = false) {
  const el = $("#toast");
  el.textContent = msg;
  el.classList.toggle("error", isError);
  el.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.add("hidden"), 3200);
}

/* ---------- 初始化 ---------- */

async function refresh() {
  try {
    const cases = await fetchCases();
    renderList(cases);
    // 首次加载自动选中第一个 case
    if (!currentCaseId && cases.length > 0) selectCase(cases[0].id);
  } catch (e) {
    toast(`加载失败: ${e.message}（API 在 :8000 跑着吗？）`, true);
  }
}

$("#btn-refresh").addEventListener("click", refresh);
["filter-status", "filter-band", "filter-channel"].forEach((id) => {
  document.getElementById(id).addEventListener("change", refresh);
});

refresh();
