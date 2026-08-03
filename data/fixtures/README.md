# Mock 数据层（无账号开发用）

> 用途：在拿到亚马逊卖家/开发者账号之前，用合成数据开发、测试、验证整条流水线。
> 切换到真实环境时，只需把 connector 从 `mock_server` 换成真实 SP-API 实现，下游零改动（Connector 接口隔离）。

## 四层模拟

| 层 | 实现 | 说明 |
|---|---|---|
| 假 SP-API | `infra/mock/mock_server.py` | 订单/退货/站内信/退款端点，读本目录 fixtures |
| 假物流 | 同上（`/tracking` 端点） | 轨迹来自 `shipments.json` |
| 假邮件 | **Mailpit**（`infra/docker-compose.yml`） | 入站走真实 IMAP 轮询、出站走 SMTP、Web UI 看渲染 |
| LLM | 真实 API（用户提供 key） | 裁决/图片分析/翻译/抽取走真实多模态模型，见下节 |

## 邮箱 mock（无业务邮箱也能跑）

```
docker compose up -d mailpit        # SMTP:1025 · IMAP:1143 · Web UI/API:8025
python infra/mock/seed_mail.py      # 把 email 渠道 fixture 注入 Mailpit（含附件）
```

- **入站**：`seed_mail.py` 把 `messages.json` 里 `channel=email` 的消息（现 3 条：回复链脏数据 / PDF 发票附件 / 法语无订单号）构造成真实邮件注入 Mailpit，connector 用真实 IMAP 轮询拉取——轮询、附件下载、去重逻辑全部真实可测
- **出站**：执行器把通知邮件发给 Mailpit SMTP(1025)，浏览器开 http://localhost:8025 查看渲染效果与附件
- **附件**：脚本自动生成占位文件（纯色 PNG / 最小 PDF）；要测真实图片识别时，把真实商品照片放进 `data/fixtures/images/` 替换即可（或改 `seed_mail.py` 附件生成逻辑）
- 真实切换：拿到业务邮箱后，connector 把 IMAP 主机/凭据从 `localhost:1143` 换成真实邮箱即可

## LLM 接入（真实 API）

LLM 不需要电商环境，直接接真实模型。工程骨架中 `packages/llm` 实现真实客户端，需要以下配置（环境变量）：

```
LLM_PROVIDER=openai|anthropic|...   # 按实际供应商
LLM_API_KEY=sk-...                  # 用户提供
LLM_MODEL=...                       # 多模态模型（图片分析 + 裁决），如 gpt-4o
```

四个调用点：**裁决**（规则引擎未命中时，prompt 契约见 IMPLEMENTATION.md §8.2）、**图片分析**（多模态，§8.3）、**翻译**、**实体抽取兜底**（§6.2）。

工程建议（非 mock，是真实调用的工程实践）：
- 翻译/图片分析按内容 sha256 缓存（IMPLEMENTATION.md §8.4 已设计），相同图片不重复调用，同时省成本
- 单测/CI 中若不想每次调用真实 API（成本 + 非确定性），可对固定 fixture 断言时使用**真实调用的结果快照**（录制回放），这不是 mock，而是把已验证的真实结果存为 golden file
- 评估回归（`data/eval/`）需要真实 LLM 输出才能反映线上表现，应跑真实 API

## Mock 服务器端点总览（mock_server.py）

| 端点 | 用途 |
|---|---|
| `GET /orders?updated_after=` | 订单增量轮询 |
| `GET /orders/{order_number}` | 订单详情 |
| `GET /tracking/{tracking_number}` | 物流轨迹 |
| `GET /messages` / `POST /messaging` | 站内信轮询/发送 |
| `POST /refunds` | 退款（幂等） |
| `GET /returns` | 退货申请（FBA 原因码） |
| `GET /claims` | **A-to-Z 索赔（含 response_deadline，测时限扫描）** |
| `POST /a2z/defense` | **提交辩护（mock）** |
| `GET /inventory/{sku}` | **库存检查（SKU-B2 无库存 → 补发转人工分支）** |
| `POST /replacement` | **创建补发单（幂等，返回新追踪号）** |

## 依赖总览（无真实电商环境开发所需）

| 依赖 | 状态 |
|---|---|
| 订单/退货/站内信/退款/索赔 API | ✅ `mock_server.py` |
| 物流轨迹 | ✅ 同上 |
| 库存/补发 | ✅ 同上（含无库存分支） |
| 邮箱（IMAP 入站/SMTP 出站） | ✅ Mailpit |
| LLM（裁决/图片/翻译/抽取） | ✅ 真实 API（用户提供 key，`packages/llm` 实现） |
| 测试数据 + 评估集 | ✅ `data/fixtures/` + `data/eval/` |
| Redis / Postgres+pgvector | ✅ docker-compose 本地真跑（非 mock） |
| 对象存储 | ✅ 本地 `images/` 目录 |
| 人工工作台 / 周报 | 自研模块（非外部依赖） |

## 覆盖矩阵（fixtures 设计目标）

| # | 场景 | 订单 | 物流 | 预期判定 | 预期档位 |
|---|---|---|---|---|---|
| 1 | FBM 破损 + 图片 + 运输窗口内 | orders[0] | 正常签收 2 天前 | seller | green（补发） |
| 2 | FBA 订单破损（无外部轨迹） | orders[1] | 无轨迹（FBA） | seller（政策路径） | yellow（人工确认） |
| 3 | 高价值破损（$189，签收 12 天） | orders[2] | 签收 12 天前 | 证据不足 | red（硬闸门 G1/G3） |
| 4 | 丢件（物流停滞 7 天无更新） | orders[3] | 停滞 7 天 | seller/carrier | green（退款/调查） |
| 5 | 已签收但买家称未收到 | orders[4] | 已签收+签收证明 | buyer（争议） | yellow（发签收证据） |
| 6 | 买家拒收/地址错误 | orders[5] | 派送失败 | buyer | green（拒绝模板） |
| 7 | 恶意买家（A2Z 历史 3 次） | orders[6] | 正常 | 无法判定 | red（硬闸门 G2） |
| 8 | 邮件脏数据（回复链/多语言/威胁差评） | 无订单号 | 无 | 抽取失败或 escalated | red |

## 使用

```bash
# 启动 mock 服务器（需先建工程骨架装依赖）
uvicorn mock_server:app --port 8100

# 用 curl 模拟 connector 轮询
curl localhost:8100/orders?updated_after=2025-06-01T00:00:00Z
curl localhost:8100/tracking/{tracking_number}
```
