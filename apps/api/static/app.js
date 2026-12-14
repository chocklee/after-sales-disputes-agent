/* ASDA 售后工作台：vanilla JS 单页，调用 /api/v1/cases */
"use strict";

const $ = (sel) => document.querySelector(sel);

const STATUS_LABEL = {
  open: "处理中", evidence_collecting: "采证中", adjudicating: "判定中",
  auto_executing: "执行中", awaiting_human: "待人工", closed: "已关闭", escalated: "异常",
};
const PLATFORM_LABEL = {
  amazon: "Amazon", ebay: "eBay", shopee: "Shopee", aliexpress: "AliExpress",
  temu: "Temu", wish: "Wish", tiktok: "TikTok Shop", other: "独立站/其他",
};
const CHANNEL_LABEL = {
  buyer_message: "站内信", email: "邮件", return_request: "退货申请", a2z_claim: "A2Z 索赔",
};
const ACTION_LABEL = { refund: "退款", replacement: "补发", reject: "拒绝", investigate: "调查", escalate: "转人工" };
const ISSUE_LABEL = {
  lost: "丢件", damaged: "破损", quality: "质量", not_as_described: "与描述不符",
  wrong_item: "发错货", other: "其他",
};
const LIABILITY_LABEL = {
  buyer: "买家", seller: "卖家", carrier: "物流", undetermined: "无法判定",
};
const GATE_LABEL = {
  G1: "金额超限", G1_DAILY: "日累计退款超限", G2: "买家风险", G3: "证据不足", G4: "依据/置信不足", G5: "SKU 清单",
};
const IO_KEY_LABEL = {
  marketplace: "站点", buyer_message_en: "买家消息", order_summary: "订单摘要",
  logistics_summary: "物流摘要", image_analyses: "图片分析", policy_chunks: "政策条款",
  auto_refund_limit: "自动退款上限", query: "检索词", category: "类目", hits: "命中数",
  amount_total: "订单金额", currency: "币种", purchased_at: "购买时间", items: "商品",
  delivered: "已签收", anomalies: "物流异常", time_in_transit_days: "运输天数",
  issue_type: "问题类型", liability: "责任归属", suggested_action: "建议动作",
  confidence: "置信度", needs_human: "需人工", reason_en: "理由(EN)", reason_zh: "理由(中)",
  policy_id: "政策ID", relevance: "相关性", content: "原文", score: "相似度",
  sku: "SKU", title: "商品", quantity: "数量", unit_price: "单价", category_label: "类目",
  has_damage: "破损", damage_type: "破损类型", damage_severity: "严重度", summary_en: "摘要",
  policy_citations: "政策引用", source: "来源", cached: "缓存命中",
  reports_lost: "声称未收到", address_error: "地址错误", threatens_review: "威胁差评/投诉",
  issue_hint: "问题概括",
};

function ioValue(key, v) {
  // 枚举值中文化（未知值原样返回）
  if (key === "issue_type") return ISSUE_LABEL[v] || v;
  if (key === "liability") return LIABILITY_LABEL[v] || v;
  if (key === "suggested_action") return ACTION_LABEL[v] || v;
  if (key === "source") return v === "rule" ? "规则引擎" : v === "llm" ? "LLM 裁决" : v;
  if (key === "has_damage" || key === "delivered" || key === "needs_human") return v ? "是" : "否";
  return v;
}

function renderAdjudicateInput(inp) {
  // LLM 裁决输入：字段表格 + 商品/政策条款子表格（比逐行 kv 更清晰）
  if (!inp || typeof inp !== "object") return fmtKV(inp);
  const os = inp.order_summary || {};
  const ls = inp.logistics_summary || {};
  const items = (os.items || []).map((i) =>
    `<tr><td>${esc(i.sku || "")}</td><td>${esc(i.title || "")}</td><td>${esc(i.category || "")}</td><td>${esc(i.quantity ?? "")}</td><td>${esc(os.currency || "")} ${esc(i.unit_price ?? "")}</td></tr>`
  ).join("");
  const chunks = (inp.policy_chunks || []).map((c) =>
    `<tr><td>${esc(c.policy_id || "")}</td><td class="tbl-text">${esc(c.content || "")}</td><td>${esc(c.score ?? "")}</td></tr>`
  ).join("");
  const anomalies = (ls.anomalies || []).map((a) => esc(ANOMALY_LABEL[a] || a)).join("、") || "无";
  const imgs = (inp.image_analyses || []).map((ia) => esc(ia.summary_en || ia.damage_type || "")).join("; ") || "无";
  const rows = [
    ["站点", esc(inp.marketplace || "—")],
    ["买家消息", `<div class="io-text">${esc(inp.buyer_message_en || "")}</div>`],
    ["订单摘要", `金额 ${esc(String(os.amount_total ?? "—"))} ${esc(os.currency || "")} · 购买时间 ${esc(fmtTime(os.purchased_at))}`
      + (items ? `<table class="io-tbl"><thead><tr><th>SKU</th><th>商品</th><th>类目</th><th>数量</th><th>单价</th></tr></thead><tbody>${items}</tbody></table>` : "")],
    ["物流摘要", `已签收 ${ls.delivered ? "是" : "否"} · 运输天数 ${esc(ls.time_in_transit_days ?? "—")} · 异常 ${anomalies}`],
    ["图片分析", imgs],
    ["政策条款", chunks
      ? `<table class="io-tbl"><thead><tr><th>政策ID</th><th>原文</th><th>相似度</th></tr></thead><tbody>${chunks}</tbody></table>`
      : "无（未检索到政策）"],
    ["自动退款上限", esc(String(inp.auto_refund_limit ?? "—"))],
  ];
  return `<table class="io-tbl io-kv"><tbody>${rows.map(([k, v]) => `<tr><th>${esc(k)}</th><td>${v}</td></tr>`).join("")}</tbody></table>`;
}

function renderRagOutput(chunks) {
  // 政策检索模型输出：命中条款表格（ID/原文/相似度）；空结果显示提示
  if (!Array.isArray(chunks) || chunks.length === 0) {
    return '<span class="muted">无（未检索到政策）</span>';
  }
  const rows = chunks.map((c) =>
    `<tr><td>${esc(c.policy_id || "")}</td><td class="tbl-text">${esc(c.content || "")}</td><td>${c.score ?? ""}</td></tr>`
  ).join("");
  return `<table class="io-tbl"><thead><tr><th>政策ID</th><th>原文</th><th>相似度</th></tr></thead><tbody>${rows}</tbody></table>`;
}

function renderAdjudicateOutput(v) {
  // LLM 裁决模型输出：判定字段表格（含理由行）+ 政策引用子表
  if (!v || typeof v !== "object") return fmtKV(v);
  const boolText = (x) => (x ? "是" : "否");
  const rows = [
    ["问题类型", esc(ISSUE_LABEL[v.issue_type] || v.issue_type || "—")],
    ["责任归属", esc(LIABILITY_LABEL[v.liability] || v.liability || "—")],
    ["建议动作", esc(ACTION_LABEL[v.suggested_action] || v.suggested_action || "—")],
    ["置信度", esc(String(v.confidence ?? "—"))],
    ["需人工", boolText(v.needs_human)],
    ["判定来源", v.source === "rule" ? "规则引擎" : v.source === "llm" ? "LLM 裁决" : esc(v.source || "—")],
    ["理由(中)", v.reason_zh ? `<div class="io-text">${esc(v.reason_zh)}</div>` : "—"],
    ["理由(EN)", v.reason_en ? `<div class="io-text">${esc(v.reason_en)}</div>` : "—"],
  ];
  const citations = (v.policy_citations || []).map((c) =>
    `<tr><td>${esc(c.policy_id || "")}</td><td>${esc(c.relevance || "")}</td></tr>`
  ).join("");
  return `<table class="io-tbl io-kv"><tbody>${rows.map(([k, val]) => `<tr><th>${esc(k)}</th><td>${val}</td></tr>`).join("")}</tbody></table>`
    + (citations ? `<table class="io-tbl" style="margin-top:6px"><thead><tr><th>政策引用</th><th>相关性</th></tr></thead><tbody>${citations}</tbody></table>` : "");
}

function fmtKV(obj, depth = 0) {
  // 模型输入/输出可读渲染：key: value 行 + 嵌套缩进（不裸 JSON）
  if (obj == null) return '<span class="muted">—</span>';
  if (typeof obj === "string") return `<span class="io-text">${esc(obj)}</span>`;
  if (typeof obj !== "object") return esc(String(obj));
  const pad = `padding-left:${Math.min(depth * 14, 56)}px`;
  if (Array.isArray(obj)) {
    return obj.map((x, i) =>
      `<div class="io-line" style="${pad}"><span class="muted">#${i + 1}</span> ${typeof x === "object" ? fmtKV(x, depth + 1) : esc(String(ioValue("", x)))}</div>`
    ).join("");
  }
  return Object.entries(obj).map(([k, v]) => {
    const label = IO_KEY_LABEL[k] || k;
    if (typeof v === "object" && v !== null) {
      return `<div class="io-line" style="${pad}"><span class="k">${esc(label)}</span></div>${fmtKV(v, depth + 1)}`;
    }
    return `<div class="io-line" style="${pad}"><span class="k">${esc(label)}</span><span>${esc(String(ioValue(k, v ?? "")))}</span></div>`;
  }).join("");
}

/* ---------- 证据链可读渲染 ---------- */
const EVIDENCE_LABEL = {
  message_text: "买家消息", order_snapshot: "订单快照", logistics_event: "物流分析",
  tracking_events: "物流轨迹", image_analysis: "图片分析", policy_citation: "政策引用",
  signal_analysis: "意图信号", llm_call: "LLM 调用",
};
const TRACK_EVENT_LABEL = {
  picked_up: "已揽收", in_transit: "运输中", out_for_delivery: "派送中",
  delivered: "已签收", failed: "派送失败", returned: "退回寄件人",
  exception: "异常", unknown: "未知",
};
const ANOMALY_LABEL = {
  no_pickup_48h: "揽收超 48h", stalled_7d: "转运停滞超 7 天",
  delivery_failed: "派送失败", returned_to_sender: "退回寄件人",
  delivered_but_claimed_lost: "签收争议（买家称未收到）", late_damage_report: "延迟报破损",
};
const SIGNAL_LABEL = {
  reports_lost: "声称未收到", reports_damage: "报告破损", wants_return: "退货意愿",
  address_error: "地址错误", refused: "拒收", threatens_review: "威胁差评/投诉",
};
const LLM_TOOL_LABEL = {
  translate: "翻译", analyze_signals: "意图信号抽取", adjudicate: "LLM 裁决",
  "rag.retrieve": "政策检索 (RAG)", analyze_image: "图片分析",
  extract_policy_query: "政策检索词提炼", tracking_normalize: "物流事件归一化",
  draft_email_reply: "邮件回复生成",
};

function fmtTime(s) {
  if (!s) return "—";
  return String(s).replace("T", " ").replace("Z", "").slice(0, 16);
}

function evSection(inner, raw) {
  // 主视图可读；原始 JSON 折叠保留（审计用）
  return `<div class="ev-card">${inner}
    <details class="ev-raw"><summary>查看原始数据</summary><pre>${esc(raw)}</pre></details>
  </div>`;
}

function renderEvidenceList(evidence) {
  const list = evidence || [];
  // 意图信号抽取的调用详情合并进"意图信号"卡片；政策引用与 LLM 调用分别合并成组展示
  const sigCalls = list.filter((e) => e.evidence_type === "llm_call" && e.payload.tool === "analyze_signals");
  const citations = list.filter((e) => e.evidence_type === "policy_citation");
  const llmCalls = list.filter((e) => e.evidence_type === "llm_call" && e.payload.tool !== "analyze_signals");
  const others = list.filter((e) => e.evidence_type !== "policy_citation" && e.evidence_type !== "llm_call");

  const parts = others.map((e) => {
    const p = e.payload || {};
    const raw = JSON.stringify(p, null, 1);
    const head = `<div class="ev-head"><span class="e-type">${esc(EVIDENCE_LABEL[e.evidence_type] || e.evidence_type)}</span>
      <span class="muted">${fmtTime(e.created_at)}</span></div>`;

    switch (e.evidence_type) {
      case "message_text":
        return evSection(`${head}<div class="ev-msg">${esc(p.text || "")}</div>`
          + (p.event_id ? `<div class="muted">事件 ${esc(p.event_id)}</div>` : ""), raw);

      case "signal_analysis": {
        const signals = Object.entries(SIGNAL_LABEL).map(([k, label]) =>
          `<span class="sig ${p[k] ? "on" : "off"}">${p[k] ? "●" : "○"} ${label}</span>`
        ).join(" ");
        const hint = p.issue_hint ? `<div class="muted">问题概括：${esc(p.issue_hint)}</div>` : "";
        // 信号来源 + LLM 调用详情（正则命中无调用记录）
        const call = sigCalls[0];
        const src = call
          ? `<span class="muted">信号来源：LLM 语义分析${call.payload.cached ? "（缓存命中）" : ""} · ${call.payload.ms}ms</span>`
          : `<span class="muted">信号来源：规则匹配</span>`;
        const llmDetail = call ? `<details class="ev-raw"><summary>LLM 调用详情</summary>
          <div class="io-box">
            ${call.payload.input !== undefined ? `<div class="io-sub">模型输入</div>${fmtKV(call.payload.input)}` : ""}
            ${call.payload.output !== undefined ? `<div class="io-sub">模型输出</div>${fmtKV(call.payload.output)}` : ""}
          </div></details>` : "";
        return evSection(`${head}<div class="ev-signals">${signals}</div>${hint}${src}${llmDetail}`, raw);
      }

      case "order_snapshot": {
        const items = (p.items || []).map((i) =>
          `<div class="ev-line"><span class="ev-title">${esc(i.title || i.sku || "—")}</span>`
          + `<span class="muted">SKU ${esc(i.sku || "—")} × ${i.quantity ?? 1}${i.category ? ` · ${esc(i.category)}` : ""}</span>`
          + `<span>${esc(p.currency || "")} ${i.unit_price ?? ""}</span></div>`
        ).join("");
        return evSection(`${head}
          <div class="ev-grid">
            <div class="kv"><div class="k">订单号</div><div class="v">${esc(p.order_number || "—")}</div></div>
            <div class="kv"><div class="k">金额</div><div class="v">${esc(p.currency || "")} ${esc(p.amount_total ?? "—")}</div></div>
            <div class="kv"><div class="k">购买时间</div><div class="v">${fmtTime(p.purchased_at)}</div></div>
            <div class="kv"><div class="k">履约渠道</div><div class="v">${esc(p.fulfillment_channel || "—")}</div></div>
          </div>
          ${items ? `<div class="ev-sub">商品明细</div>${items}` : ""}`, raw);
      }

      case "tracking_events": {
        const events = (p.events || []).map((ev) => {
          const proofHtml = ev.proof
            ? `<div class="muted">签收证明：${esc(ev.proof.signature || ev.proof.reason || "")}${ev.proof.address ? ` · ${esc(ev.proof.address)}` : ""}${ev.proof.photo ? " · 照片" : ""}</div>`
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
        return evSection(`${head}${carrier ? `<div class="ev-sub">${esc(carrier)}</div>` : ""}
          <div class="timeline">${events || `<div class="muted">无轨迹事件</div>`}</div>`, raw);
      }

      case "logistics_event": {
        const anomalies = (p.anomalies || []).map((a) =>
          `<div class="ev-line"><span class="badge red">${esc(ANOMALY_LABEL[a.type] || a.type)}</span>`
          + `${a.reason ? `<span class="muted">${esc(a.reason)}</span>` : ""}`
          + `${a.location ? `<span class="muted">${esc(a.location)}</span>` : ""}</div>`
        ).join("");
        const proof = p.delivery_proof || {};
        const proofParts = [
          proof.signature && `签名 ${esc(proof.signature)}`,
          proof.address && `地址 ${esc(proof.address)}`,
          proof.photo && "附照片",
        ].filter(Boolean);
        return evSection(`${head}
          <div class="ev-grid">
            <div class="kv"><div class="k">是否签收</div><div class="v">${p.delivered ? "已签收" : "未签收"}</div></div>
            <div class="kv"><div class="k">签收时间</div><div class="v">${fmtTime(p.delivered_at)}</div></div>
            <div class="kv"><div class="k">运输天数</div><div class="v">${p.time_in_transit_days ?? "—"}</div></div>
            <div class="kv"><div class="k">外部轨迹</div><div class="v">${p.has_external_tracking ? "有" : "无（FBA）"}</div></div>
          </div>
          ${proofParts.length ? `<div class="ev-sub">签收证明</div><div class="muted">${proofParts.join(" · ")}</div>` : ""}
          ${anomalies ? `<div class="ev-sub">物流异常</div>${anomalies}` : ""}`, raw);
      }

      case "image_analysis": {
        const damage = p.has_damage
          ? `<span class="badge red">破损：${esc(p.damage_type || "—")}${p.damage_severity ? `（${esc(p.damage_severity)}）` : ""}</span>`
          : `<span class="badge green">无明显破损</span>`;
        const conf = p.confidence != null ? `置信度 ${(p.confidence * 100).toFixed(0)}%` : "";
        return evSection(`${head}<div class="ev-line">${damage} <span class="muted">${esc(p.image_ref || "")} · ${conf}</span></div>`
          + (p.summary_en ? `<div class="muted">${esc(p.summary_en)}</div>` : ""), raw);
      }

      default: {
        // 未知类型降级：按 key: value 平铺（不再裸 JSON）
        const rows = Object.entries(p).map(([k, v]) => {
          const val = typeof v === "object" && v !== null ? JSON.stringify(v) : String(v ?? "");
          return `<div class="ev-line"><span class="k">${esc(k)}</span><span class="muted">${esc(val).slice(0, 120)}</span></div>`;
        }).join("");
        return evSection(`${head}${rows || `<div class="muted">无内容</div>`}`, raw);
      }
    }
  }).filter(Boolean);

  if (citations.length) parts.push(renderCitationGroup(citations));
  if (llmCalls.length) parts.push(renderLlmCallGroup(llmCalls));
  return parts.join("") || `<div class="muted">无证据记录</div>`;
}

/* ---------- 政策引用合并展示（多条引用一张卡） ---------- */

function renderCitationGroup(citations) {
  const body = citations.map((e) => {
    const p = e.payload || {};
    const full = p.content ? `<details class="ev-raw"><summary>政策原文（${p.content.length} 字）</summary>
      <div class="cit-full">${esc(p.content)}</div></details>` : "";
    return `<div class="ev-line"><span class="ev-title">${esc(p.policy_id || "—")}</span>
      <span class="muted">${esc(p.relevance || "")}</span></div>${full}`;
  }).join('<div class="ev-sep"></div>');
  return `<div class="ev-card"><div class="ev-head"><span class="e-type">政策引用</span>
    <span class="muted">${citations.length} 条</span></div>${body}</div>`;
}

/* ---------- LLM 调用合并展示（多次调用一张卡） ---------- */

function renderLlmCallGroup(calls) {
  const body = calls.map((e) => {
    const p = e.payload || {};
    const raw = JSON.stringify(p, null, 1);
    const tool = LLM_TOOL_LABEL[p.tool] || p.tool || "—";
    // 区分工具类型：adjudicate 才是判定来源；其余是证据采集辅助工具
    const kindBadge = p.tool === "adjudicate"
      ? `<span class="badge" style="background:var(--blue-bg);color:var(--blue)">裁决</span>`
      : `<span class="badge" style="background:var(--gray-bg);color:var(--gray)">辅助</span>`;
    const okBadge = p.ok === false ? `<span class="badge red">失败</span>` : `<span class="badge green">成功</span>`;
    const ms = p.ms != null ? `${p.ms}ms` : "";
    let basis = "";
    if (p.tool === "rag.retrieve") {
      basis = `检索到 ${p.hits ?? 0} 条政策：${esc((p.policy_ids || []).join(", ") || "无")}`;
    } else if (p.tool === "adjudicate") {
      basis = `判定 ${esc(ISSUE_LABEL[p.issue] || p.issue || "—")} / ${esc(LIABILITY_LABEL[p.liability] || p.liability || "—")} · ${esc(ACTION_LABEL[p.action] || p.action || "—")} · 置信度 ${p.confidence ?? "—"}`
        + (p.citations?.length ? ` · 引用 ${esc(p.citations.join(", "))}` : "")
        + (p.policy_chunks != null ? ` · 依据 ${p.policy_chunks} 条政策` : "");
    } else if (p.tool === "translate") {
      basis = `${p.chars_in ?? "—"} 字符 → ${p.chars_out ?? "—"} 字符`;
    } else if (p.tool === "extract_policy_query") {
      basis = `提炼检索词：${esc(p.query || "")}`;
    } else if (p.tool === "tracking_normalize") {
      basis = `归一化 ${p.unknown_count ?? "—"} 条未知事件 → ${p.resolved ?? "—"} 条解析`;
    }
    if (p.error) basis += ` · 错误：${esc(p.error)}`;
    // 模型完整输入/输出（默认折叠，可回放审计）；裁决输入用表格展示
    const ioBlock = (p.input !== undefined || p.output !== undefined)
      ? `<div class="io">
          ${p.input !== undefined ? `<details class="ev-raw"${p.tool === "adjudicate" ? " open" : ""}><summary>模型输入</summary><div class="io-box">${p.tool === "adjudicate" ? renderAdjudicateInput(p.input) : fmtKV(p.input)}</div></details>` : ""}
          ${p.output !== undefined ? `<details class="ev-raw"><summary>模型输出</summary><div class="io-box">${
            p.tool === "rag.retrieve" ? renderRagOutput(p.output)
            : p.tool === "adjudicate" ? renderAdjudicateOutput(p.output)
            : fmtKV(p.output)
          }</div></details>` : ""}
        </div>` : "";
    return `<div class="ev-line">${kindBadge} ${okBadge}
        <span class="ev-title">${esc(tool)}</span><span class="muted">${ms}</span></div>
        ${basis ? `<div class="muted">${basis}</div>` : ""}${ioBlock}
        <details class="ev-raw"><summary>查看原始数据</summary><pre>${esc(raw)}</pre></details>`;
  }).join('<div class="ev-sep"></div>');
  return `<div class="ev-card"><div class="ev-head"><span class="e-type">LLM 调用</span>
    <span class="muted">${calls.length} 次</span></div>${body}</div>`;
}

let currentCaseId = null;
let currentCase = null;

/* ---------- 列表 ---------- */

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

  const resp = await fetch(`/api/v1/cases?${params}`);
  if (!resp.ok) throw new Error(`加载失败 ${resp.status}`);
  return (await resp.json()).cases;
}

function badge(cls, text) {
  return `<span class="badge ${esc(cls)}">${esc(text)}</span>`;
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
      ? `<div class="verdict-line">${esc(ISSUE_LABEL[c.issue_type] || c.issue_type)} / ${esc(LIABILITY_LABEL[c.liability] || c.liability || "—")} · ${esc(ACTION_LABEL[verdict.suggested_action] || verdict.suggested_action || "—")}${verdict.confidence != null ? ` (${esc((verdict.confidence * 100).toFixed(0))}%)` : ""}</div>`
      : "";
    return `<div class="case-item ${c.id === currentCaseId ? "active" : ""}" data-id="${esc(c.id)}">
      <div class="row1">
        <span class="case-no">${esc(c.case_no)}</span>
        ${badge(c.status, STATUS_LABEL[c.status] || c.status)}
        ${c.risk_band ? badge(c.risk_band, { green: "绿", yellow: "黄", red: "红" }[c.risk_band] || c.risk_band) : ""}
      </div>
      <div class="row2">
        <span class="order">${esc(c.order_number || "无订单号")}</span>
        <span>${esc(CHANNEL_LABEL[c.channel] || c.channel)}</span>
        ${c.platform ? `<span class="badge blue">${esc(PLATFORM_LABEL[c.platform] || c.platform)}</span>` : ""}
        <span>${esc((c.created_at || "").slice(0, 10))}</span>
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
  const resp = await fetch(`/api/v1/cases/${encodeURIComponent(id)}`);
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

  const evidenceHtml = renderEvidenceList(c.evidence);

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
      ${c.risk_band ? badge(c.risk_band, { green: "绿", yellow: "黄", red: "红" }[c.risk_band] || c.risk_band) : ""}
      <span class="case-no-sub">${esc(CHANNEL_LABEL[c.channel] || c.channel)} · ${esc(c.channel_ref)}</span>
    </div>

    <div class="grid">
      <div class="kv"><div class="k">订单号</div><div class="v">${esc(c.order_number || "—")}</div></div>
      <div class="kv"><div class="k">平台</div><div class="v">${c.platform ? esc(PLATFORM_LABEL[c.platform] || c.platform) : "—"}</div></div>
      <div class="kv"><div class="k">问题类型</div><div class="v">${esc(ISSUE_LABEL[c.issue_type] || c.issue_type || "—")}</div></div>
      <div class="kv"><div class="k">责任归属</div><div class="v">${esc(LIABILITY_LABEL[c.liability] || c.liability || "—")}</div></div>
      <div class="kv"><div class="k">风险评分</div><div class="v">${c.risk_score != null ? esc(c.risk_score) : "—"}</div></div>
      <div class="kv"><div class="k">创建时间</div><div class="v">${esc(c.created_at || "—")}</div></div>
      <div class="kv"><div class="k">关闭时间</div><div class="v">${esc(c.closed_at || "—")}</div></div>
    </div>

    <div class="section">
      <h2>Agent 判定</h2>
      <div class="kv-row"><div class="k">判定来源</div><div class="v">${v.source === "rule" ? "规则引擎" : v.source === "llm" ? "LLM 裁决" : esc(v.source || "—")}
        ${(() => {
          // 说明：有 LLM 调用但非裁决时给出提示，避免"调用了大模型=LLM 判定"的误解
          const calls = (c.evidence || []).filter((e) => e.evidence_type === "llm_call");
          const adj = calls.filter((e) => e.payload.tool === "adjudicate");
          if (v.source === "rule" && calls.length > 0 && adj.length === 0) {
            return `<div class="muted" style="font-size:12px;margin-top:2px">规则引擎命中，未走 LLM 裁决；LLM 仅辅助 ${calls.length} 次（信号抽取/翻译/政策检索）</div>`;
          }
          if (adj.length > 0) {
            return `<div class="muted" style="font-size:12px;margin-top:2px">LLM 裁决 ${adj.length} 次 + 辅助调用 ${calls.length - adj.length} 次</div>`;
          }
          return "";
        })()}
      </div></div>
      <div class="kv-row"><div class="k">建议动作</div><div class="v">${esc(ACTION_LABEL[v.suggested_action] || v.suggested_action || "—")}</div></div>
      <div class="kv-row"><div class="k">置信度</div><div class="v">${v.confidence != null ? esc(v.confidence) : "—"}</div></div>
      <div class="kv-row"><div class="k">政策引用</div>
        <div class="v">${(v.policy_citations || []).map((p) =>
          `<div class="cit"><div><span class="ev-title">${esc(p.policy_id)}</span>
            ${p.relevance ? `<span class="muted"> · ${esc(p.relevance)}</span>` : ""}</div>
            ${p.content ? `<div class="cit-preview">${esc(p.content).slice(0, 160)}${p.content.length > 160 ? "…" : ""}</div>` : ""}
          </div>`
        ).join("") || "无"}</div></div>
      <div class="kv-row"><div class="k">理由(中)</div><div class="v">${esc(v.reason_zh || "—")}</div></div>
      <div class="kv-row"><div class="k">理由(EN)</div><div class="v">${esc(v.reason_en || "—")}</div></div>
    </div>

    <div class="section">
      <h2>交接包（转人工上下文）</h2>
      <div class="kv-row"><div class="k">摘要</div>
        <div class="v">
          <div class="handoff-flags">
            ${badge("blue", CHANNEL_LABEL[c.channel] || c.channel)}
            <span class="badge">订单 ${esc(c.order_number || "未知")}</span>
            ${c.issue_type ? badge("blue", ISSUE_LABEL[c.issue_type] || c.issue_type) : ""}
            ${c.liability ? badge(c.liability === "undetermined" ? "red" : "green", LIABILITY_LABEL[c.liability] || c.liability) : ""}
            ${h.suggested_action ? badge("green", ACTION_LABEL[h.suggested_action] || h.suggested_action) : ""}
          </div>
          ${h.summary_zh ? `<div class="muted" style="font-size:12px;margin-top:4px">${esc(h.summary_zh)}</div>` : ""}
        </div>
      </div>
      <div class="kv-row"><div class="k">建议动作</div><div class="v">${esc(ACTION_LABEL[h.suggested_action] || h.suggested_action || "—")}</div></div>
      <div class="kv-row"><div class="k">建议金额</div><div class="v">${h.suggested_amount != null ? esc(h.suggested_amount) : "—"}</div></div>
      <div class="kv-row"><div class="k">补发 SKU</div><div class="v">${esc(h.suggested_sku || "—")}</div></div>
      <div class="kv-row"><div class="k">风险标记</div>
        <div class="v"><div class="handoff-flags">${(h.risk_flags || []).map((f) => badge("red", `${f} · ${GATE_LABEL[f] || ""}`)).join("") || "—"}</div></div>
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

  const resp = await fetch(`/api/v1/cases/${encodeURIComponent(currentCaseId)}/review`, {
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
["filter-status", "filter-band", "filter-channel", "filter-platform"].forEach((id) => {
  document.getElementById(id).addEventListener("change", refresh);
});

refresh();
