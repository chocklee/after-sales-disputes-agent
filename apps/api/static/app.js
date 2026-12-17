/* ASDA 售后工作台：清晰决策卡 + 分栏证据 Tabs + 运营周报抽屉 */
"use strict";

const $ = (sel) => document.querySelector(sel);

const STATUS_LABEL = {
  open: "处理中",
  evidence_collecting: "采证中",
  adjudicating: "判定中",
  auto_executing: "执行中",
  awaiting_human: "待人工",
  closed: "已关闭",
  escalated: "异常",
};
const PLATFORM_LABEL = {
  amazon: "Amazon",
  ebay: "eBay",
  shopee: "Shopee",
  aliexpress: "AliExpress",
  temu: "Temu",
  wish: "Wish",
  tiktok: "TikTok Shop",
  other: "独立站/其他",
};
const CHANNEL_LABEL = {
  buyer_message: "站内信",
  email: "邮件",
  return_request: "退货申请",
  a2z_claim: "A2Z 索赔",
};
const ACTION_LABEL = {
  refund: "全额退款",
  partial_refund: "部分退款",
  replacement: "补发",
  reject: "拒绝",
  investigate: "调查核实",
  escalate: "转人工",
  a2z_defense: "提交 A2Z 申诉",
};
const ISSUE_LABEL = {
  lost: "丢件",
  damaged: "破损",
  quality: "质量",
  not_as_described: "与描述不符",
  wrong_item: "发错货",
  other: "其他",
};
const LIABILITY_LABEL = {
  buyer: "买家责任",
  seller: "卖家责任",
  carrier: "物流责任",
  undetermined: "无法判定",
};
const GATE_LABEL = {
  G1: "单笔金额超限",
  G1_DAILY: "日累计退款超限",
  G2: "高风险买家画像",
  G3: "证据不足",
  G4: "政策依据/置信不足",
  G5: "高价/禁放行 SKU",
};
const IO_KEY_LABEL = {
  marketplace: "站点",
  buyer_message_en: "买家消息",
  order_summary: "订单摘要",
  logistics_summary: "物流摘要",
  image_analyses: "图片分析",
  policy_chunks: "政策条款",
  auto_refund_limit: "自动退款上限",
  query: "检索词",
  category: "类目",
  hits: "命中数",
  amount_total: "订单金额",
  currency: "币种",
  purchased_at: "购买时间",
  items: "商品",
  delivered: "已签收",
  anomalies: "物流异常",
  time_in_transit_days: "运输天数",
  issue_type: "问题类型",
  liability: "责任归属",
  suggested_action: "建议动作",
  confidence: "置信度",
  needs_human: "需人工",
  reason_en: "理由(EN)",
  reason_zh: "理由(中)",
  policy_id: "政策ID",
  relevance: "相关性",
  content: "原文",
  score: "相似度",
  sku: "SKU",
  title: "商品",
  quantity: "数量",
  unit_price: "单价",
  category_label: "类目",
  has_damage: "破损",
  damage_type: "破损类型",
  damage_severity: "严重度",
  summary_en: "摘要",
  policy_citations: "政策引用",
  source: "来源",
  cached: "缓存命中",
  reports_lost: "声称未收到",
  reports_damage: "报告破损",
  wants_return: "退货意愿",
  address_error: "地址错误",
  refused: "拒收",
  threatens_review: "威胁差评/投诉",
  issue_hint: "问题概括",
};

const EVIDENCE_LABEL = {
  message_text: "买家原始消息",
  order_snapshot: "订单快照",
  logistics_event: "物流风控分析",
  tracking_events: "物流轨迹时间线",
  image_analysis: "图片损伤识别",
  buyer_profile: "买家历史画像",
  policy_citation: "政策引用条款",
  signal_analysis: "意图信号抽取",
  llm_call: "LLM / RAG 调用记录",
};
const TRACK_EVENT_LABEL = {
  picked_up: "已揽收",
  in_transit: "运输中",
  out_for_delivery: "派送中",
  delivered: "已签收",
  failed: "派送失败",
  returned: "退回寄件人",
  exception: "异常",
  unknown: "未知",
};
const ANOMALY_LABEL = {
  no_pickup_48h: "揽收超 48h",
  stalled_7d: "转运停滞超 7 天",
  delivery_failed: "派送失败",
  returned_to_sender: "退回寄件人",
  delivered_but_claimed_lost: "签收争议（已签收仍称未收到）",
  late_damage_report: "超宽限期延迟报破损",
};
const SIGNAL_LABEL = {
  reports_lost: "声称未收到",
  reports_damage: "报告破损",
  wants_return: "退货意愿",
  address_error: "地址错误",
  refused: "拒收",
  threatens_review: "威胁差评/A2Z",
};
const LLM_TOOL_LABEL = {
  translate: "多语言翻译",
  analyze_signals: "意图信号抽取",
  adjudicate: "LLM 语义裁决",
  "rag.retrieve": "政策知识库检索 (RAG)",
  analyze_image: "视觉破损分析",
  extract_policy_query: "政策检索词提炼",
  tracking_normalize: "物流事件归一化",
  draft_email_reply: "邮件回复草拟",
};

const TOKEN_STORAGE_KEY = "asda_workbench_token";
const ROLE_LABEL = {
  admin: "管理员",
  supervisor: "主管",
  agent: "客服专员",
  viewer: "只读审计",
};

let allCasesCache = [];
let filteredCasesCache = [];
let currentCaseId = null;
let currentCase = null;
let currentTab = "overview";
let activeKpi = "all";
let activeImageUrls = [];
let authConfig = { auth_enabled: false, dual_approval_enabled: false, dual_approval_threshold: 100, demo_accounts: [] };
let currentUser = null;
let authToken = localStorage.getItem(TOKEN_STORAGE_KEY) || "";

function setAuthToken(token) {
  authToken = token || "";
  if (authToken) localStorage.setItem(TOKEN_STORAGE_KEY, authToken);
  else localStorage.removeItem(TOKEN_STORAGE_KEY);
}

function renderUserBar() {
  const chip = $("#user-chip");
  const openBtn = $("#btn-login-open");
  if (!chip || !openBtn) return;
  if (currentUser) {
    const roleText = ROLE_LABEL[currentUser.role] || currentUser.role;
    const storeText = currentUser.store_id === "*" ? "全店铺" : currentUser.store_id;
    const nameText = currentUser.display_name || currentUser.user_id;
    const actionsHtml = authConfig.auth_enabled
      ? '<button type="button" class="chip-link" id="btn-switch-user">切换</button><button type="button" class="chip-link danger" id="btn-logout">退出</button>'
      : "";
    chip.innerHTML = `<span class="user-name">${esc(nameText)}</span>`
      + `<span class="role-badge role-${esc(currentUser.role)}">${esc(roleText)}</span>`
      + `<span class="store-pill">${esc(storeText)}</span>${actionsHtml}`;
    chip.classList.remove("hidden");
    openBtn.classList.add("hidden");
    const switchBtn = $("#btn-switch-user");
    const logoutBtn = $("#btn-logout");
    if (switchBtn) switchBtn.addEventListener("click", () => openLoginModal());
    if (logoutBtn) logoutBtn.addEventListener("click", handleLogout);
  } else {
    chip.innerHTML = "";
    chip.classList.add("hidden");
    openBtn.classList.toggle("hidden", !authConfig.auth_enabled);
  }
}

function renderDemoAccounts() {
  const wrap = $("#demo-accounts-wrap");
  const box = $("#demo-accounts");
  if (!wrap || !box) return;
  const list = authConfig.demo_accounts || [];
  if (list.length === 0) {
    wrap.classList.add("hidden");
    box.innerHTML = "";
    return;
  }
  wrap.classList.remove("hidden");
  box.innerHTML = list.map((acc) => {
    const storeText = acc.store_id === "*" ? "全店铺 (*)" : acc.store_id;
    const roleText = ROLE_LABEL[acc.role] || acc.role;
    return `<button type="button" class="demo-account-btn" data-user="${esc(acc.username)}">
      <div class="demo-account-head">
        <span>${esc(acc.display_name || acc.username)}</span>
        <span class="role-badge role-${esc(acc.role)}">${esc(roleText)}</span>
      </div>
      <div class="demo-account-meta">${esc(acc.username)} · 店铺: ${esc(storeText)}</div>
      <div class="demo-account-desc">${esc(acc.description || "")}</div>
    </button>`;
  }).join("");
  box.querySelectorAll(".demo-account-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const acc = list.find((item) => item.username === btn.dataset.user);
      if (!acc) return;
      $("#login-username").value = acc.username;
      $("#login-password").value = acc.password;
      await performLogin(acc.username, acc.password);
    });
  });
}

function openLoginModal(errorMsg = "") {
  const modal = $("#login-modal");
  const errEl = $("#login-error");
  if (!modal) return;
  renderDemoAccounts();
  if (errorMsg && errEl) {
    errEl.textContent = errorMsg;
    errEl.classList.remove("hidden");
  } else if (errEl) {
    errEl.classList.add("hidden");
  }
  modal.classList.remove("hidden");
}

function closeLoginModal() {
  const modal = $("#login-modal");
  if (modal) modal.classList.add("hidden");
}

async function performLogin(username, password) {
  const errEl = $("#login-error");
  if (errEl) errEl.classList.add("hidden");
  const resp = await apiFetch("/api/v1/auth/login", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username, password }),
  }, { skipAuthModal: true });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    if (errEl) {
      errEl.textContent = data.detail || `登录失败 (${resp.status})`;
      errEl.classList.remove("hidden");
    }
    return;
  }
  setAuthToken(data.access_token || "");
  currentUser = data.user || null;
  currentCaseId = null;
  currentCase = null;
  closeLoginModal();
  renderUserBar();
  const roleText = ROLE_LABEL[currentUser?.role] || currentUser?.role || "";
  const storeText = currentUser?.store_id === "*" ? "全店铺" : (currentUser?.store_id || "");
  toast(`已登录：${currentUser?.display_name || username}（${roleText} · ${storeText}）`);
  await refresh();
}

function handleLogout() {
  setAuthToken("");
  currentUser = null;
  currentCaseId = null;
  currentCase = null;
  allCasesCache = [];
  filteredCasesCache = [];
  renderUserBar();
  renderList([]);
  $("#detail-body").classList.add("hidden");
  $("#detail-empty").classList.remove("hidden");
  $("#kpi-all").textContent = "0";
  $("#kpi-pending").textContent = "0";
  $("#kpi-red").textContent = "0";
  $("#kpi-closed").textContent = "0";
  $("#conn-pill").textContent = "待登录";
  openLoginModal();
}

async function apiFetch(url, options = {}, { skipAuthModal = false } = {}) {
  const headers = new Headers(options.headers || {});
  if (authToken) headers.set("Authorization", `Bearer ${authToken}`);
  const resp = await fetch(url, { ...options, headers });
  if (resp.status === 401 && !skipAuthModal) {
    setAuthToken("");
    currentUser = null;
    renderUserBar();
    const pill = $("#conn-pill");
    if (pill) {
      pill.textContent = "待登录";
      pill.classList.remove("err");
    }
    openLoginModal("登录状态已过期或未授权，请重新登录");
  }
  return resp;
}

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  }[ch]));
}

function badge(cls, text) {
  return `<span class="badge ${esc(cls)}">${esc(text)}</span>`;
}

function fmtTime(s) {
  if (!s) return "—";
  return String(s).replace("T", " ").replace("Z", "").slice(0, 16);
}

function ioValue(key, v) {
  if (key === "issue_type") return ISSUE_LABEL[v] || v;
  if (key === "liability") return LIABILITY_LABEL[v] || v;
  if (key === "suggested_action") return ACTION_LABEL[v] || v;
  if (key === "source") return v === "rule" ? "规则引擎" : v === "llm" ? "LLM 裁决" : v;
  if (key === "has_damage" || key === "delivered" || key === "needs_human") return v ? "是" : "否";
  return v;
}

function renderAdjudicateInput(inp) {
  if (!inp || typeof inp !== "object") return fmtKV(inp);
  const os = inp.order_summary || {};
  const ls = inp.logistics_summary || {};
  const items = (os.items || []).map((i) =>
    `<tr><td>${esc(i.sku || "")}</td><td>${esc(i.title || "")}</td><td>${esc(i.category || "")}</td><td>${esc(i.quantity ?? "")}</td><td>${esc(os.currency || "")} ${esc(i.unit_price ?? "")}</td></tr>`
  ).join("");
  const chunks = (inp.policy_chunks || []).map((c) =>
    `<tr><td>${esc(c.policy_id || "")}</td><td class="io-text">${esc(c.content || "")}</td><td>${esc(c.score ?? "")}</td></tr>`
  ).join("");
  const anomalies = (ls.anomalies || []).map((a) => esc(ANOMALY_LABEL[a] || a)).join("、") || "无";
  const imgs = (inp.image_analyses || []).map((ia) => esc(ia.summary_en || ia.damage_type || "")).join("; ") || "无";
  const rows = [
    ["站点", esc(inp.marketplace || "—")],
    ["买家消息", `<div class="io-text">${esc(inp.buyer_message_en || "")}</div>`],
    [
      "订单摘要",
      `金额 ${esc(String(os.amount_total ?? "—"))} ${esc(os.currency || "")} · 购买时间 ${esc(fmtTime(os.purchased_at))}`
        + (items ? `<table class="io-tbl"><thead><tr><th>SKU</th><th>商品</th><th>类目</th><th>数量</th><th>单价</th></tr></thead><tbody>${items}</tbody></table>` : ""),
    ],
    ["物流摘要", `已签收 ${ls.delivered ? "是" : "否"} · 运输天数 ${esc(ls.time_in_transit_days ?? "—")} · 异常 ${anomalies}`],
    ["图片分析", imgs],
    [
      "政策条款",
      chunks
        ? `<table class="io-tbl"><thead><tr><th>政策ID</th><th>原文</th><th>相似度</th></tr></thead><tbody>${chunks}</tbody></table>`
        : "无（未检索到政策）",
    ],
    ["自动退款上限", esc(String(inp.auto_refund_limit ?? "—"))],
  ];
  return `<table class="io-tbl"><tbody>${rows.map(([k, v]) => `<tr><th>${esc(k)}</th><td>${v}</td></tr>`).join("")}</tbody></table>`;
}

function renderRagOutput(chunks) {
  if (!Array.isArray(chunks) || chunks.length === 0) {
    return '<span class="muted">无（未检索到政策）</span>';
  }
  const rows = chunks.map((c) =>
    `<tr><td>${esc(c.policy_id || "")}</td><td class="io-text">${esc(c.content || "")}</td><td>${esc(c.score ?? "")}</td></tr>`
  ).join("");
  return `<table class="io-tbl"><thead><tr><th>政策ID</th><th>原文</th><th>相似度</th></tr></thead><tbody>${rows}</tbody></table>`;
}

function renderAdjudicateOutput(v) {
  if (!v || typeof v !== "object") return fmtKV(v);
  const rows = [
    ["问题类型", esc(ISSUE_LABEL[v.issue_type] || v.issue_type || "—")],
    ["责任归属", esc(LIABILITY_LABEL[v.liability] || v.liability || "—")],
    ["建议动作", esc(ACTION_LABEL[v.suggested_action] || v.suggested_action || "—")],
    ["置信度", esc(String(v.confidence ?? "—"))],
    ["需人工", v.needs_human ? "是" : "否"],
    ["判定来源", v.source === "rule" ? "规则引擎" : v.source === "llm" ? "LLM 裁决" : esc(v.source || "—")],
    ["理由(中)", v.reason_zh ? `<div class="io-text">${esc(v.reason_zh)}</div>` : "—"],
    ["理由(EN)", v.reason_en ? `<div class="io-text">${esc(v.reason_en)}</div>` : "—"],
  ];
  const citations = (v.policy_citations || []).map((c) =>
    `<tr><td>${esc(c.policy_id || "")}</td><td>${esc(c.relevance || "")}</td></tr>`
  ).join("");
  return `<table class="io-tbl"><tbody>${rows.map(([k, val]) => `<tr><th>${esc(k)}</th><td>${val}</td></tr>`).join("")}</tbody></table>`
    + (citations ? `<table class="io-tbl" style="margin-top:6px"><thead><tr><th>政策引用</th><th>相关性</th></tr></thead><tbody>${citations}</tbody></table>` : "");
}

function fmtKV(obj, depth = 0) {
  if (obj == null) return '<span class="muted">—</span>';
  if (typeof obj === "string") return `<span class="io-text">${esc(obj)}</span>`;
  if (typeof obj !== "object") return esc(String(obj));
  const pad = `padding-left:${Math.min(depth * 14, 56)}px`;
  if (Array.isArray(obj)) {
    return obj.map((x, i) =>
      `<div style="${pad}"><span class="muted">#${i + 1}</span> ${typeof x === "object" ? fmtKV(x, depth + 1) : esc(String(ioValue("", x)))}</div>`
    ).join("");
  }
  return Object.entries(obj).map(([k, v]) => {
    const label = IO_KEY_LABEL[k] || k;
    if (typeof v === "object" && v !== null) {
      return `<div style="${pad};font-weight:600;margin-top:4px">${esc(label)}</div>${fmtKV(v, depth + 1)}`;
    }
    return `<div class="ev-line" style="${pad}"><span class="k">${esc(label)}</span><span>${esc(String(ioValue(k, v ?? "")))}</span></div>`;
  }).join("");
}

function evCard(inner, raw, span2 = false) {
  return `<div class="ev-card${span2 ? " span-2" : ""}">${inner}
    <details class="ev-raw"><summary>查看原始字段</summary><pre>${esc(raw)}</pre></details>
  </div>`;
}

function renderOverviewEvidence(evidence) {
  const list = (evidence || []).filter((e) => e.evidence_type !== "policy_citation" && e.evidence_type !== "llm_call");
  const sigCalls = (evidence || []).filter((e) => e.evidence_type === "llm_call" && e.payload.tool === "analyze_signals");

  const cards = list.map((e) => {
    const p = e.payload || {};
    const raw = JSON.stringify(p, null, 2);
    const head = `<div class="ev-head"><span class="e-type">${esc(EVIDENCE_LABEL[e.evidence_type] || e.evidence_type)}</span>
      <span class="muted">${fmtTime(e.created_at)}</span></div>`;

    switch (e.evidence_type) {
      case "message_text":
        return evCard(`${head}<div class="ev-msg">${esc(p.text || "")}</div>`
          + (p.kind ? `<div class="muted" style="margin-top:6px;font-size:12px">类型：${esc(p.kind)}${p.to ? ` · 收件人：${esc(p.to)}` : ""}</div>` : ""), raw, true);

      case "signal_analysis": {
        const signals = Object.entries(SIGNAL_LABEL).map(([k, label]) =>
          `<span class="sig ${p[k] ? "on" : "off"}">${p[k] ? "●" : "○"} ${esc(label)}</span>`
        ).join(" ");
        const hint = p.issue_hint ? `<div class="muted" style="font-size:12px;margin-bottom:4px">问题概括：${esc(p.issue_hint)}</div>` : "";
        const call = sigCalls[0];
        const src = call
          ? `<div class="muted" style="font-size:12px">识别来源：LLM 语义分析${call.payload.cached ? "（缓存命中）" : ""} · ${esc(call.payload.ms)}ms</div>`
          : `<div class="muted" style="font-size:12px">识别来源：确定性正则快路径（0 Token 消耗）</div>`;
        return evCard(`${head}<div class="ev-signals">${signals}</div>${hint}${src}`, raw);
      }

      case "buyer_profile": {
        const rate = p.refund_rate_90d != null ? `${(Number(p.refund_rate_90d) * 100).toFixed(0)}%` : "—";
        return evCard(`${head}
          <div class="ev-grid">
            <div class="ev-kv"><div class="k">买家 ID</div><div class="v">${esc(p.customer_id || "—")}</div></div>
            <div class="ev-kv"><div class="k">近 7 天售后次数</div><div class="v">${esc(p.cases_7d ?? "0")} 次</div></div>
            <div class="ev-kv"><div class="k">近 90 天 A2Z / 退款率</div><div class="v">${esc(p.a2z_count_90d ?? 0)} 次 · ${esc(rate)}</div></div>
            <div class="ev-kv"><div class="k">差评风险标记</div><div class="v">${p.bad_review_flag ? badge("red", "有差评/投诉风险") : badge("green", "正常")}</div></div>
          </div>`, raw);
      }

      case "order_snapshot": {
        const items = (p.items || []).map((i) =>
          `<div class="ev-line"><span class="ev-title">${esc(i.title || i.sku || "—")}</span>`
          + `<span class="muted">SKU ${esc(i.sku || "—")} × ${esc(i.quantity ?? 1)}${i.category ? ` · ${esc(i.category)}` : ""}</span>`
          + `<span style="margin-left:auto;font-weight:600">${esc(p.currency || "")} ${esc(i.unit_price ?? "")}</span></div>`
        ).join("");
        return evCard(`${head}
          <div class="ev-grid">
            <div class="ev-kv"><div class="k">订单号</div><div class="v">${esc(p.order_number || "—")}</div></div>
            <div class="ev-kv"><div class="k">订单总额</div><div class="v">${esc(p.currency || "")} ${esc(p.amount_total ?? "—")}</div></div>
            <div class="ev-kv"><div class="k">下单时间</div><div class="v">${fmtTime(p.purchased_at)}</div></div>
            <div class="ev-kv"><div class="k">履约方式</div><div class="v">${esc(p.fulfillment_channel || "—")}</div></div>
          </div>
          ${items ? `<div class="ev-sub">商品明细</div>${items}` : ""}`, raw);
      }

      case "logistics_event": {
        const anomalies = (p.anomalies || []).map((a) =>
          `<div class="ev-line">${badge("red", ANOMALY_LABEL[a.type] || a.type)}`
          + `${a.reason ? `<span class="muted">${esc(a.reason)}</span>` : ""}</div>`
        ).join("");
        const proof = p.delivery_proof || {};
        const proofParts = [
          proof.signature && `签名 ${esc(proof.signature)}`,
          proof.address && `地址 ${esc(proof.address)}`,
          proof.photo && "附签收照片",
        ].filter(Boolean);
        return evCard(`${head}
          <div class="ev-grid">
            <div class="ev-kv"><div class="k">签收状态</div><div class="v">${p.delivered ? "已签收" : "未签收"}</div></div>
            <div class="ev-kv"><div class="k">签收时间</div><div class="v">${fmtTime(p.delivered_at)}</div></div>
            <div class="ev-kv"><div class="k">在途天数</div><div class="v">${esc(p.time_in_transit_days ?? "—")} 天</div></div>
            <div class="ev-kv"><div class="k">外部追踪</div><div class="v">${p.has_external_tracking ? "有轨迹" : "无轨迹"}</div></div>
          </div>
          ${proofParts.length ? `<div class="ev-sub">签收证明</div><div class="muted">${proofParts.join(" · ")}</div>` : ""}
          ${anomalies ? `<div class="ev-sub">检测到的异常</div>${anomalies}` : ""}`, raw);
      }

      case "tracking_events": {
        const events = (p.events || []).map((ev) => {
          const proofHtml = ev.proof
            ? `<div class="muted">证明：${esc(ev.proof.signature || ev.proof.reason || "")}${ev.proof.address ? ` · ${esc(ev.proof.address)}` : ""}${ev.proof.photo ? " · 照片" : ""}</div>`
            : "";
          return `<div class="tl-item">
            <div class="tl-dot ${ev.event_type === "delivered" ? "ok" : ""}"></div>
            <div class="tl-body">
              <div class="tl-head"><span class="tl-type">${esc(TRACK_EVENT_LABEL[ev.event_type] || ev.event_type)}</span>
                <span class="muted">${fmtTime(ev.occurred_at)}</span></div>
              ${ev.location ? `<div class="muted">${esc(ev.location)}</div>` : ""}
              ${proofHtml}
            </div>
          </div>`;
        }).join("");
        const carrier = [p.carrier, p.tracking_number].filter(Boolean).join(" · ");
        return evCard(`${head}${carrier ? `<div class="ev-sub">${esc(carrier)}</div>` : ""}
          <div class="timeline">${events || `<div class="muted">无轨迹事件</div>`}</div>`, raw);
      }

      case "image_analysis": {
        const damage = p.has_damage
          ? badge("red", `存在破损：${p.damage_type || "未知"}${p.damage_severity ? `（${p.damage_severity}）` : ""}`)
          : badge("green", "未识别明显破损");
        const conf = p.confidence != null ? `识别置信度 ${(Number(p.confidence) * 100).toFixed(0)}%` : "";
        const imgBox = p.image_ref
          ? `<div class="ev-img-wrap" data-image-ref="${esc(p.image_ref)}"><div class="ev-img-placeholder muted">加载举证图片中...</div></div>`
          : "";
        return evCard(`${head}<div class="ev-line">${damage} <span class="muted">${esc(p.image_ref || "")} · ${esc(conf)}</span></div>`
          + imgBox
          + (p.summary_en ? `<div class="muted" style="margin-top:6px">${esc(p.summary_en)}</div>` : ""), raw);
      }

      default: {
        const rows = Object.entries(p).map(([k, v]) => {
          const val = typeof v === "object" && v !== null ? JSON.stringify(v) : String(v ?? "");
          return `<div class="ev-line"><span class="k">${esc(k)}</span><span class="muted">${esc(val).slice(0, 120)}</span></div>`;
        }).join("");
        return evCard(`${head}${rows || '<div class="muted">无内容</div>'}`, raw);
      }
    }
  }).join("");

  return `<div class="evidence-grid">${cards || '<div class="muted">暂无核心业务证据</div>'}</div>`;
}

function renderPolicyTab(evidence) {
  const citations = (evidence || []).filter((e) => e.evidence_type === "policy_citation");
  if (!citations.length) {
    return '<div class="muted">本案件当前未检索到绑定政策引用条款（若规则未命中且无引用，系统将强制拦截转人工）。</div>';
  }
  const items = citations.map((e) => {
    const p = e.payload || {};
    return `<div class="ev-card">
      <div class="ev-head">
        <span class="e-type">${esc(p.policy_id || "—")}</span>
        ${badge("blue", p.relevance || "政策匹配")}
      </div>
      ${p.content ? `<div class="cit-full">${esc(p.content)}</div>` : '<div class="muted">暂无条款正文</div>'}
    </div>`;
  }).join("");
  return `<div class="evidence-grid">${items}</div>`;
}

function renderTraceTab(evidence) {
  const calls = (evidence || []).filter((e) => e.evidence_type === "llm_call");
  if (!calls.length) {
    return '<div class="muted">本案件完全由确定性规则引擎完成判定，零 LLM 调用开销。</div>';
  }
  const items = calls.map((e) => {
    const p = e.payload || {};
    const raw = JSON.stringify(p, null, 2);
    const tool = LLM_TOOL_LABEL[p.tool] || p.tool || "—";
    const kind = p.tool === "adjudicate" ? badge("blue", "主裁决") : badge("closed", "辅助");
    const okBadge = p.ok === false ? badge("red", "失败") : badge("green", "成功");
    const ms = p.ms != null ? `${p.ms}ms` : "";
    let basis = "";
    if (p.tool === "rag.retrieve") {
      basis = `检索命中 ${p.hits ?? 0} 条政策：${esc((p.policy_ids || []).join(", ") || "无")}`;
    } else if (p.tool === "adjudicate") {
      basis = `输出：${esc(ISSUE_LABEL[p.issue] || p.issue || "—")} / ${esc(LIABILITY_LABEL[p.liability] || p.liability || "—")} · ${esc(ACTION_LABEL[p.action] || p.action || "—")} · 置信度 ${esc(p.confidence ?? "—")}`;
    } else if (p.tool === "translate") {
      basis = `译文长度：${esc(p.chars_in ?? "—")} 字符 → ${esc(p.chars_out ?? "—")} 字符`;
    } else if (p.tool === "analyze_signals") {
      basis = p.cached ? "SHA256 缓存命中（零开销）" : "语义信号分析";
    }
    if (p.error) basis += ` · 错误：${esc(p.error)}`;

    const ioBlock = (p.input !== undefined || p.output !== undefined)
      ? `<div style="margin-top:6px">
          ${p.input !== undefined ? `<details class="ev-raw"><summary>模型输入参数</summary><div class="io-box">${p.tool === "adjudicate" ? renderAdjudicateInput(p.input) : fmtKV(p.input)}</div></details>` : ""}
          ${p.output !== undefined ? `<details class="ev-raw"><summary>模型输出结果</summary><div class="io-box">${
            p.tool === "rag.retrieve" ? renderRagOutput(p.output)
            : p.tool === "adjudicate" ? renderAdjudicateOutput(p.output)
            : fmtKV(p.output)
          }</div></details>` : ""}
        </div>` : "";
    return evCard(
      `<div class="ev-line">${kind} ${okBadge} <span class="ev-title">${esc(tool)}</span><span class="muted" style="margin-left:auto">${esc(ms)}</span></div>`
      + (basis ? `<div class="muted" style="margin-top:4px">${basis}</div>` : "")
      + ioBlock,
      raw,
      true,
    );
  }).join("");
  return `<div class="evidence-grid">${items}</div>`;
}

function renderRawTab(c) {
  return `<div class="ev-raw" style="margin-top:0">
    <pre style="max-height:520px">${esc(JSON.stringify(c, null, 2))}</pre>
  </div>`;
}

/* ---------- 列表与筛选 ---------- */

async function fetchCases() {
  const params = new URLSearchParams();
  const status = $("#filter-status").value;
  const band = $("#filter-band").value;
  const channel = $("#filter-channel").value;
  const platform = $("#filter-platform").value;
  if (status) params.set("status", status);
  if (band) params.set("risk_band", band);
  if (channel) params.set("channel", channel);
  if (platform) params.set("platform", platform);

  const resp = await apiFetch(`/api/v1/cases?${params}`);
  if (!resp.ok) throw new Error(`加载失败 ${resp.status}`);
  return (await resp.json()).cases || [];
}

async function refreshKpiTotals() {
  const resp = await apiFetch("/api/v1/cases?limit=200");
  if (!resp.ok) return;
  allCasesCache = (await resp.json()).cases || [];
  $("#kpi-all").textContent = String(allCasesCache.length);
  $("#kpi-pending").textContent = String(allCasesCache.filter((c) => c.status === "awaiting_human" || c.status === "escalated").length);
  $("#kpi-red").textContent = String(allCasesCache.filter((c) => c.risk_band === "red").length);
  $("#kpi-closed").textContent = String(allCasesCache.filter((c) => c.status === "closed").length);
}

function applySearchAndRenderList(cases) {
  const kw = ($("#filter-search").value || "").trim().toLowerCase();
  const visible = kw
    ? cases.filter((c) => {
        const hay = [
          c.case_no,
          c.order_number,
          c.channel_ref,
          c.issue_type,
          c.verdict && c.verdict.reason_zh,
          c.handoff && c.handoff.summary_zh,
        ].filter(Boolean).join(" ").toLowerCase();
        return hay.includes(kw);
      })
    : cases;

  filteredCasesCache = visible;
  renderList(visible);
  return visible;
}

function renderList(cases) {
  $("#list-count").textContent = String(cases.length);
  const el = $("#case-list");
  if (cases.length === 0) {
    el.innerHTML = `<div style="padding:20px;text-align:center">
      <div style="font-weight:700;margin-bottom:6px">没有匹配的案件</div>
      <div class="muted" style="font-size:12px;line-height:1.7">尝试清空搜索关键词或切换筛选条件</div>
    </div>`;
    return;
  }

  el.innerHTML = cases.map((c) => {
    const verdict = c.verdict || {};
    const h = c.handoff || {};
    const gates = (h.risk_flags || []).slice(0, 2).map((f) => badge("red", f)).join("");
    const verdictText = c.issue_type
      ? `${esc(ISSUE_LABEL[c.issue_type] || c.issue_type)} / ${esc(ACTION_LABEL[verdict.suggested_action] || verdict.suggested_action || "—")}`
      : "待初步研判";

    return `<div class="case-item band-${esc(c.risk_band || "none")} ${c.id === currentCaseId ? "active" : ""}" data-id="${esc(c.id)}">
      <div class="row1">
        <span class="case-no">${esc(c.case_no)}</span>
        ${badge(c.status, STATUS_LABEL[c.status] || c.status)}
        ${c.risk_band ? badge(c.risk_band, { green: "绿档", yellow: "黄档", red: "红档" }[c.risk_band] || c.risk_band) : ""}
      </div>
      <div class="row2">
        <span class="order">${esc(c.order_number || "无订单号")}</span>
        <span>${esc(CHANNEL_LABEL[c.channel] || c.channel)}</span>
        ${c.platform ? badge("blue", PLATFORM_LABEL[c.platform] || c.platform) : ""}
      </div>
      <div class="verdict-line">
        <span>${verdictText}</span>
        <span>${gates || `<span class="muted">${esc((c.created_at || "").slice(5, 10))}</span>`}</span>
      </div>
    </div>`;
  }).join("");

  el.querySelectorAll(".case-item").forEach((item) => {
    item.addEventListener("click", () => selectCase(item.dataset.id));
  });
}

/* ---------- 详情 ---------- */

async function selectCase(id) {
  currentCaseId = id;
  const resp = await apiFetch(`/api/v1/cases/${encodeURIComponent(id)}`);
  if (!resp.ok) {
    toast(`加载详情失败 ${resp.status}`, true);
    return;
  }
  currentCase = await resp.json();
  currentTab = "overview";
  renderDetail(currentCase);
  renderList(filteredCasesCache.length ? filteredCasesCache : await fetchCases());
}

function revokeActiveImageUrls() {
  for (const url of activeImageUrls) {
    URL.revokeObjectURL(url);
  }
  activeImageUrls = [];
}

async function hydrateEvidenceImages(caseId) {
  revokeActiveImageUrls();
  const pane = $("#evidence-tab-pane");
  if (!pane) return;
  const boxes = Array.from(pane.querySelectorAll(".ev-img-wrap[data-image-ref]"));
  await Promise.all(
    boxes.map(async (box) => {
      const ref = box.dataset.imageRef || "";
      if (!ref) return;
      try {
        const resp = await apiFetch(
          `/api/v1/cases/${encodeURIComponent(caseId)}/attachment?uri=${encodeURIComponent(ref)}`,
          {},
          { skipAuthModal: true },
        );
        if (!resp.ok || currentCaseId !== caseId || currentTab !== "overview") {
          if (!resp.ok) {
            box.innerHTML = '<div class="ev-img-placeholder muted">暂无法加载图片预览</div>';
          }
          return;
        }
        const blob = await resp.blob();
        if (currentCaseId !== caseId || currentTab !== "overview") return;
        const url = URL.createObjectURL(blob);
        activeImageUrls.push(url);

        const link = document.createElement("a");
        link.className = "ev-img-link";
        link.href = url;
        link.target = "_blank";
        link.rel = "noopener";
        link.title = "点击新窗口查看大图";

        const img = document.createElement("img");
        img.className = "ev-img";
        img.src = url;
        img.alt = "买家举证图片";

        link.appendChild(img);
        box.innerHTML = "";
        box.appendChild(link);
      } catch (_e) {
        if (currentCaseId === caseId && currentTab === "overview") {
          box.innerHTML = '<div class="ev-img-placeholder muted">暂无法加载图片预览</div>';
        }
      }
    }),
  );
}

function renderEvidenceTabContent(c) {
  const pane = $("#evidence-tab-pane");
  if (!pane) return;
  if (currentTab === "overview") {
    pane.innerHTML = renderOverviewEvidence(c.evidence);
    hydrateEvidenceImages(c.id);
  } else {
    revokeActiveImageUrls();
    if (currentTab === "policy") pane.innerHTML = renderPolicyTab(c.evidence);
    else if (currentTab === "trace") pane.innerHTML = renderTraceTab(c.evidence);
    else pane.innerHTML = renderRawTab(c);
  }
}

function renderDetail(c) {
  $("#detail-empty").classList.add("hidden");
  const body = $("#detail-body");
  body.classList.remove("hidden");
  const v = c.verdict || {};
  const h = c.handoff || {};
  const ev = c.evidence || [];
  const policyCount = ev.filter((e) => e.evidence_type === "policy_citation").length;
  const callCount = ev.filter((e) => e.evidence_type === "llm_call").length;
  const adjCount = ev.filter((e) => e.evidence_type === "llm_call" && e.payload.tool === "adjudicate").length;

  const riskPct = c.risk_score != null ? Math.min(100, Math.max(0, Math.round(Number(c.risk_score) * 100))) : null;
  const gatesHtml = (h.risk_flags || []).length
    ? `<div class="gate-alert">
        <div class="gate-alert-title">已触发风控硬闸门（优先于模型结论，强制转人工确认）</div>
        <div class="handoff-flags">${(h.risk_flags || []).map((f) => badge("red", `${f} · ${GATE_LABEL[f] || f}`)).join("")}</div>
      </div>`
    : "";

  let sourceLabel = "—";
  if (v.source === "rule") {
    sourceLabel = callCount > 0 && adjCount === 0 ? `规则引擎（LLM 仅辅助 ${callCount} 次）` : "规则引擎（零 LLM）";
  } else if (v.source === "llm") {
    sourceLabel = `LLM 裁决 (${adjCount || 1} 次)`;
  }

  const reviewable = c.status === "awaiting_human" || c.status === "escalated";
  const pending = h.pending_approval;
  const activeRole = currentUser ? currentUser.role : "admin";
  const isViewer = activeRole === "viewer";
  const isSupervisorOrAdmin = activeRole === "supervisor" || activeRole === "admin";
  const suggestedAmt = Number(h.suggested_amount ?? 0);
  const needsDual = Boolean(authConfig.dual_approval_enabled && suggestedAmt >= Number(authConfig.dual_approval_threshold ?? 100));
  const sameActorPending = Boolean(pending && currentUser && pending.first_actor === currentUser.user_id);
  const canReview = !isViewer && (!pending || (isSupervisorOrAdmin && !sameActorPending));
  const disAttr = canReview ? "" : " disabled";
  const a2zDisAttr = isViewer ? " disabled" : "";

  let rbacNoticeHtml = "";
  if (isViewer) {
    rbacNoticeHtml = '<div class="rbac-readonly-banner">只读审计权限（viewer）：可查看案件与证据链，无权执行人工复核或提交 A-to-Z 申诉。</div>';
  } else if (pending) {
    if (sameActorPending) {
      rbacNoticeHtml = '<div class="rbac-dual-hint">您已完成本单初审，双人复核制度要求由另一位主管（supervisor）或管理员（admin）执行二审终批。</div>';
    } else if (!isSupervisorOrAdmin) {
      rbacNoticeHtml = '<div class="rbac-dual-hint">高额复核待主管审批：当前账号角色为客服专员（agent），需由主管或管理员完成二审放行。</div>';
    }
  } else if (needsDual && !isSupervisorOrAdmin) {
    rbacNoticeHtml = `<div class="rbac-dual-hint">高额双审提示：建议金额 $${esc(suggestedAmt)} ≥ $${esc(authConfig.dual_approval_threshold)}，您提交后将先进入主管二审队列。</div>`;
  }

  const a2zSection = c.channel === "a2z_claim" ? `
    <div class="a2z-box">
      <div style="display:flex;justify-content:space-between;align-items:center">
        <span style="font-size:12px;font-weight:700">A-to-Z 索赔抗辩函</span>
        <div style="display:flex;gap:6px">
          <button type="button" class="btn btn-soft btn-sm" id="btn-a2z-draft"${a2zDisAttr}>生成草稿</button>
          <button type="button" class="btn btn-primary btn-sm" id="btn-a2z-submit"${a2zDisAttr}>提交抗辩函</button>
        </div>
      </div>
      <textarea id="a2z-draft" class="a2z-draft hidden" placeholder="点击生成草稿或直接编辑抗辩内容..."></textarea>
    </div>` : "";

  const reviewPanelHtml = reviewable ? `
    <div class="card review-card">
      <div class="card-title-row">
        <span class="card-title">人工复核决策台</span>
        ${h.suggested_amount != null ? badge("blue", `建议退款 $${h.suggested_amount}`) : ""}
      </div>
      <div class="review-summary">
        <strong>建议动作：</strong>${esc(ACTION_LABEL[h.suggested_action || v.suggested_action] || "需人工定夺")}
        ${h.suggested_sku ? ` · 补发 SKU：${esc(h.suggested_sku)}` : ""}
        ${h.summary_zh ? `<div class="muted" style="margin-top:4px;font-size:12px">${esc(h.summary_zh)}</div>` : ""}
      </div>
      ${rbacNoticeHtml}
      ${pending ? `<div class="pending-approval-box">
        <strong>待第二位主管复核（双人机制）</strong><br>
        动作：${esc(ACTION_LABEL[pending.action] || pending.action)} · 金额：$${esc(pending.amount)} · 初审人：${esc(pending.first_actor)}
      </div>` : ""}
      ${h.error ? `<div class="gate-alert" style="margin-bottom:0"><div class="gate-alert-title">流转提示</div><div style="font-size:12px">${esc(h.error)}</div></div>` : ""}
      <div class="review-bar">
        <button type="button" class="btn btn-primary" id="btn-confirm"${disAttr}>${pending && isSupervisorOrAdmin && !sameActorPending ? "二审确认并执行" : "确认按建议执行"}</button>
        <button type="button" class="btn" id="btn-modified"${disAttr}>修改后执行</button>
        <button type="button" class="btn btn-danger" id="btn-reject"${disAttr}>拒绝（不执行并关闭）</button>
      </div>
      <div class="review-extra hidden" id="review-extra">
        <div class="review-extra-row">
          <select id="rev-action">
            <option value="">选择执行动作（必选）</option>
            <option value="refund">全额退款</option>
            <option value="partial_refund">部分退款</option>
            <option value="replacement">补发商品</option>
            <option value="reject">拒绝买家诉求</option>
            <option value="investigate">发起调查核实</option>
          </select>
          <input id="rev-amount" type="number" step="0.01" placeholder="退款金额（退款必填）">
        </div>
        <textarea id="rev-note" placeholder="复核备注（将记录至审计日志与 Bad Case 回流依据）"></textarea>
      </div>
      ${a2zSection}
    </div>` : `
    <div class="card review-card">
      <div class="card-title-row">
        <span class="card-title">案件处置结果</span>
        ${badge("closed", "已完成闭环")}
      </div>
      <div class="closed-review-box">
        该案件当前状态为 <strong>${esc(STATUS_LABEL[c.status] || c.status)}</strong>。
        ${h.summary_zh ? `<div style="margin-top:4px">${esc(h.summary_zh)}</div>` : ""}
        <div style="margin-top:4px;font-size:12px">关闭时间：${esc(fmtTime(c.closed_at))}</div>
      </div>
      ${a2zSection}
    </div>`;

  body.innerHTML = `
    <div class="case-header-card">
      <div class="detail-head">
        <div class="detail-head-left">
          <h1>${esc(c.case_no)}</h1>
          ${badge(c.status, STATUS_LABEL[c.status] || c.status)}
          ${c.risk_band ? badge(c.risk_band, { green: "绿 · 低风险", yellow: "黄 · 待确认", red: "红 · 高风险" }[c.risk_band] || c.risk_band) : ""}
          ${c.platform ? badge("blue", PLATFORM_LABEL[c.platform] || c.platform) : ""}
          <span class="case-no-sub">${esc(CHANNEL_LABEL[c.channel] || c.channel)} · ${esc(c.channel_ref)}</span>
        </div>
        ${riskPct != null ? `<div class="risk-meter">
          <span>综合风险分</span>
          <div class="risk-track"><div class="risk-fill ${esc(c.risk_band || "green")}" style="width:${riskPct}%"></div></div>
          <strong>${riskPct} / 100</strong>
        </div>` : ""}
      </div>
      <div class="meta-strip">
        <div class="meta-item"><div class="k">订单号</div><div class="v">${esc(c.order_number || "未关联")}</div></div>
        <div class="meta-item"><div class="k">店铺站点</div><div class="v">${esc(c.store_id || "—")}</div></div>
        <div class="meta-item"><div class="k">问题类型</div><div class="v">${esc(ISSUE_LABEL[c.issue_type] || c.issue_type || "—")}</div></div>
        <div class="meta-item"><div class="k">责任归属</div><div class="v">${esc(LIABILITY_LABEL[c.liability] || c.liability || "—")}</div></div>
        <div class="meta-item"><div class="k">创建时间</div><div class="v">${esc(fmtTime(c.created_at))}</div></div>
      </div>
    </div>

    <div class="decision-hero">
      <div class="card">
        <div class="card-title-row">
          <span class="card-title">Agent 智能判责结论</span>
          <span class="muted" style="font-size:12px">${esc(sourceLabel)}</span>
        </div>
        <div class="verdict-banner">
          <div class="verdict-metric"><div class="k">问题定性</div><div class="v">${esc(ISSUE_LABEL[v.issue_type || c.issue_type] || "—")}</div></div>
          <div class="verdict-metric"><div class="k">责任方</div><div class="v">${esc(LIABILITY_LABEL[v.liability || c.liability] || "—")}</div></div>
          <div class="verdict-metric"><div class="k">建议方案</div><div class="v">${esc(ACTION_LABEL[v.suggested_action] || v.suggested_action || "—")}</div></div>
          <div class="verdict-metric"><div class="k">置信度</div><div class="v">${v.confidence != null ? `${(Number(v.confidence) * 100).toFixed(0)}%` : "—"}</div></div>
        </div>
        ${gatesHtml}
        <div class="reason-box">
          <div class="reason-zh">${esc(v.reason_zh || "暂无中文理由说明")}</div>
          ${v.reason_en ? `<div class="reason-en">${esc(v.reason_en)}</div>` : ""}
        </div>
      </div>
      ${reviewPanelHtml}
    </div>

    <div class="tabs-card">
      <div class="tab-nav" role="tablist">
        <button type="button" class="tab-btn active" data-tab="overview">核心证据总览</button>
        <button type="button" class="tab-btn" data-tab="policy">政策依据 (${policyCount})</button>
        <button type="button" class="tab-btn" data-tab="trace">AI 调用轨迹 (${callCount})</button>
        <button type="button" class="tab-btn" data-tab="raw">原始 JSON 数据</button>
      </div>
      <div id="evidence-tab-pane" class="tab-pane"></div>
    </div>
  `;

  renderEvidenceTabContent(c);
  body.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      currentTab = btn.dataset.tab;
      body.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b === btn));
      renderEvidenceTabContent(c);
    });
  });

  if (reviewable) wireReview();
  if (c.channel === "a2z_claim") wireA2Z(c.id);
}

/* ---------- 人工复核与 A2Z 申诉 ---------- */

function wireReview() {
  $("#btn-confirm").addEventListener("click", () => {
    const extraVisible = !$("#review-extra").classList.contains("hidden");
    submitReview(extraVisible ? "modified" : "confirmed");
  });
  $("#btn-modified").addEventListener("click", () => {
    const extra = $("#review-extra");
    extra.classList.toggle("hidden");
    $("#btn-confirm").textContent = extra.classList.contains("hidden") ? "确认按建议执行" : "提交修改并执行";
  });
  $("#btn-reject").addEventListener("click", () => submitReview("rejected"));
}

async function submitReview(decision) {
  const payload = { decision, reviewer: currentUser ? currentUser.user_id : "workbench" };
  const action = $("#rev-action") ? $("#rev-action").value : "";
  const amount = $("#rev-amount") ? $("#rev-amount").value : "";
  const note = $("#rev-note") ? $("#rev-note").value : "";
  if (decision === "modified" && !action) {
    toast("修改后执行必须选择一个具体动作", true);
    return;
  }
  if (action) payload.action = action;
  if (amount) payload.amount = parseFloat(amount);
  if (note) payload.note = note;

  const resp = await apiFetch(`/api/v1/cases/${encodeURIComponent(currentCaseId)}/review`, {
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
  if (data.status === "pending_second_approval") {
    toast("高额退款已进入双主管二次复核队列");
  } else {
    const executed = data.executed;
    toast(
      executed
        ? `已${decision === "confirmed" ? "确认执行" : "修改执行"}：${ACTION_LABEL[executed.action] || executed.action}（${executed.status}）`
        : "已拒绝并关闭案件"
    );
  }
  await refreshKpiTotals();
  await selectCase(currentCaseId);
}

function wireA2Z(caseId) {
  const draftBtn = $("#btn-a2z-draft");
  const submitBtn = $("#btn-a2z-submit");
  const area = $("#a2z-draft");
  if (!draftBtn || !submitBtn || !area) return;

  draftBtn.addEventListener("click", async () => {
    const resp = await apiFetch(`/api/v1/cases/${encodeURIComponent(caseId)}/a2z-defense`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ dry_run: true, reviewer: currentUser ? currentUser.user_id : "workbench" }),
    });
    if (!resp.ok) {
      toast(`草稿生成失败 ${resp.status}`, true);
      return;
    }
    const data = await resp.json();
    area.value = data.draft || "";
    area.classList.remove("hidden");
    toast("已生成 A-to-Z 抗辩函草稿，可修改后提交");
  });

  submitBtn.addEventListener("click", async () => {
    const content = area.value.trim() || null;
    const resp = await apiFetch(`/api/v1/cases/${encodeURIComponent(caseId)}/a2z-defense`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ dry_run: false, content, reviewer: currentUser ? currentUser.user_id : "workbench" }),
    });
    if (!resp.ok) {
      const detail = await resp.json().catch(() => ({}));
      toast(`提交失败: ${detail.detail || resp.status}`, true);
      return;
    }
    const data = await resp.json();
    area.value = data.draft || "";
    area.classList.remove("hidden");
    toast("A-to-Z 抗辩函已提交并写入审计日志");
  });
}

/* ---------- 运营周报抽屉 ---------- */

async function openWeeklyReport() {
  const modal = $("#report-modal");
  const content = $("#report-content");
  modal.classList.remove("hidden");
  content.innerHTML = '<div class="muted">正在汇总本周售后数据...</div>';

  try {
    const resp = await apiFetch("/api/v1/reports/weekly?format=json");
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const { report } = await resp.json();
    $("#report-range").textContent = `统计周期：${report.week_start} 至 ${report.week_end} · 自动结算金额：$${report.total_refund_amount ?? 0}`;

    const byIssueRows = Object.entries(report.by_issue_type || {}).map(([k, cnt]) =>
      `<tr><td>${esc(ISSUE_LABEL[k] || k)}</td><td>${esc(cnt)}</td></tr>`
    ).join("") || '<tr><td colspan="2" class="muted">暂无数据</td></tr>';

    const byChannelRows = Object.entries(report.by_channel || {}).map(([k, cnt]) =>
      `<tr><td>${esc(CHANNEL_LABEL[k] || k)}</td><td>${esc(cnt)}</td></tr>`
    ).join("") || '<tr><td colspan="2" class="muted">暂无数据</td></tr>';

    content.innerHTML = `
      <div class="report-kpi-grid">
        <div class="ev-kv"><div class="k">本周案件总数</div><div class="v">${esc(report.total_cases ?? 0)} 件</div></div>
        <div class="ev-kv"><div class="k">已自动闭环</div><div class="v" style="color:var(--green)">${esc(report.auto_closed ?? 0)} 件</div></div>
        <div class="ev-kv"><div class="k">转人工复核</div><div class="v" style="color:var(--yellow)">${esc(report.human_reviewed ?? 0)} 件</div></div>
      </div>
      <div class="card">
        <div class="card-title-row"><span class="card-title">按问题类型分布</span></div>
        <table class="io-tbl"><thead><tr><th>问题类型</th><th>案件数</th></tr></thead><tbody>${byIssueRows}</tbody></table>
      </div>
      <div class="card">
        <div class="card-title-row"><span class="card-title">按渠道来源分布</span></div>
        <table class="io-tbl"><thead><tr><th>渠道</th><th>案件数</th></tr></thead><tbody>${byChannelRows}</tbody></table>
      </div>
    `;
  } catch (e) {
    content.innerHTML = `<div class="gate-alert"><div class="gate-alert-title">周报加载失败</div><div>${esc(e.message)}</div></div>`;
  }
}

/* ---------- Toast 与初始化 ---------- */

let toastTimer = null;
function toast(msg, isError = false) {
  const el = $("#toast");
  el.textContent = msg;
  el.classList.toggle("error", isError);
  el.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.add("hidden"), 3200);
}

function syncKpiHighlight() {
  document.querySelectorAll(".kpi-pill").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.kpi === activeKpi);
  });
}

async function refresh() {
  const pill = $("#conn-pill");
  try {
    await refreshKpiTotals();
    const cases = await fetchCases();
    pill.textContent = "在线就绪";
    pill.classList.remove("err");
    const visible = applySearchAndRenderList(cases);
    if (!currentCaseId && visible.length > 0) {
      await selectCase(visible[0].id);
    } else if (visible.length === 0) {
      $("#detail-body").classList.add("hidden");
      $("#detail-empty").classList.remove("hidden");
    }
  } catch (e) {
    pill.textContent = "连接异常";
    pill.classList.add("err");
    toast(`加载失败: ${e.message}`, true);
  }
}

document.querySelectorAll(".kpi-pill").forEach((btn) => {
  btn.addEventListener("click", () => {
    activeKpi = btn.dataset.kpi;
    $("#filter-status").value = "";
    $("#filter-band").value = "";
    if (activeKpi === "awaiting_human") $("#filter-status").value = "awaiting_human";
    else if (activeKpi === "closed") $("#filter-status").value = "closed";
    else if (activeKpi === "red") $("#filter-band").value = "red";
    syncKpiHighlight();
    refresh();
  });
});

$("#btn-refresh").addEventListener("click", refresh);
$("#btn-weekly-report").addEventListener("click", openWeeklyReport);
$("#btn-close-report").addEventListener("click", () => $("#report-modal").classList.add("hidden"));
$("#report-backdrop").addEventListener("click", () => $("#report-modal").classList.add("hidden"));
$("#btn-export-csv").addEventListener("click", async () => {
  try {
    const resp = await apiFetch("/api/v1/reports/weekly?format=csv");
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const blob = await resp.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `weekly_report_${new Date().toISOString().slice(0, 10)}.csv`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  } catch (e) {
    toast(`导出失败: ${e.message}`, true);
  }
});

$("#btn-login-open").addEventListener("click", () => openLoginModal());
$("#btn-login-close").addEventListener("click", closeLoginModal);
$("#login-backdrop").addEventListener("click", closeLoginModal);
$("#login-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  await performLogin($("#login-username").value.trim(), $("#login-password").value);
});

$("#filter-search").addEventListener("input", () => {
  fetchCases().then(applySearchAndRenderList).catch(() => {});
});

["filter-status", "filter-band", "filter-channel", "filter-platform"].forEach((id) => {
  document.getElementById(id).addEventListener("change", () => {
    activeKpi = "custom";
    syncKpiHighlight();
    refresh();
  });
});

async function bootstrap() {
  try {
    const cfgResp = await apiFetch("/api/v1/auth/config", {}, { skipAuthModal: true });
    if (cfgResp.ok) authConfig = await cfgResp.json();
  } catch (_e) {
    // 忽略配置探测异常，按默认无鉴权模式继续
  }

  if (authToken || !authConfig.auth_enabled) {
    try {
      const meResp = await apiFetch("/api/v1/auth/me", {}, { skipAuthModal: true });
      if (meResp.ok) {
        currentUser = await meResp.json();
      } else if (meResp.status === 401) {
        setAuthToken("");
        currentUser = null;
      }
    } catch (_e) {
      // ignore
    }
  }

  renderUserBar();
  if (authConfig.auth_enabled && !currentUser) {
    $("#conn-pill").textContent = "待登录";
    renderList([]);
    openLoginModal();
    return;
  }
  await refresh();
}

bootstrap();
