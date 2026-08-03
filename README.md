# 多渠道跨境售后纠纷 Agent（客服）

证据驱动的**售后裁决流水线**：多渠道（邮件/站内信/退货工单/A-to-Z 索赔）归一化为 Case →
规则引擎 + LLM + RAG 判定责任（强制证据链）→ 风险闸门分流（自动/人工）→ 动作执行全审计可回滚 →
周报反哺产品供应链。

- 方案设计：[DESIGN.md](./DESIGN.md)
- 技术实现：[IMPLEMENTATION.md](./IMPLEMENTATION.md)（架构/数据模型/状态机/LLM 契约/卡点/准备清单）

---

## 快速启动（5 步）

```bash
# 1. 安装依赖（Python 3.11+）
make install

# 2. 启动本地基础设施（Postgres/Redis/Mailpit）
make infra

# 3. 配置环境变量（LLM key 等）
make env          # 生成 .env，然后编辑填入 ASDA_LLM_API_KEY

# 4. 启动 mock 服务器（无亚马逊账号也能开发）
make mock         # 终端 1，保持运行

# 5. 验证：跑测试 + 端到端冒烟
make test
make smoke        # 需 mock 服务器在运行
```

可选：注入测试邮件到 Mailpit（浏览器开 http://localhost:8025 查看）：
```bash
make seed-mail
```

使用 **uv**（推荐，若已安装）替代 `make install`：
```bash
uv sync            # 安装 workspace 全部包 + dev 组
```

---

## 常用命令（Makefile）

| 命令 | 作用 |
|---|---|
| `make install` | 创建 venv 并安装全部包 + 开发工具 |
| `make infra` | docker compose 启动 Postgres/Redis/Mailpit |
| `make migrate` | 应用数据库迁移（schema_migrations 记录，幂等） |
| `make mock` | 启动 mock 服务器（:8100） |
| `make seed-mail` | 注入测试邮件到 Mailpit |
| `make test` | 跑测试（单元 + Postgres 集成，连不上自动 skip） |
| `make smoke` | 端到端冒烟（需 mock 在跑） |
| `make env` | 从模板生成 `.env` |
| `make lint` | ruff + mypy |

---

## 目录结构

```
├── DESIGN.md / IMPLEMENTATION.md   # 设计与实现文档
├── packages/
│   ├── core/          # Case 模型、状态机、枚举、配置（asda_core）
│   ├── rules/         # 物流异常分析 + 判定决策表 R1-R6（asda_rules）
│   ├── risk/          # 风险评分 + 硬闸门 G1-G5（asda_risk）
│   ├── llm/           # 真实 LLM 客户端：裁决/图片/翻译/抽取（asda_llm）
│   └── connectors/    # Connector 协议 + Mock 实现（asda_connectors）
├── infra/
│   ├── docker-compose.yml          # Postgres(pgvector)/Redis/Mailpit
│   ├── mock/mock_server.py         # 假 SP-API + 物流 + 索赔 + 库存
│   ├── mock/seed_mail.py           # 测试邮件注入
│   └── db/migrations/              # SQL 迁移
├── data/
│   ├── fixtures/       # 合成测试数据（订单/物流/消息/政策/索赔）
│   └── eval/           # 评估集（seed_cases.jsonl）
├── scripts/smoke.py    # 端到端冒烟脚本
└── tests/              # pytest 测试
```

---

## 配置（.env）

复制 `.env.example` → `.env`，最小必需项：

| 变量 | 说明 |
|---|---|
| `ASDA_LLM_API_KEY` | LLM key（裁决/图片分析/翻译/抽取需要；不填则 LLM 相关功能报错） |
| `ASDA_LLM_MODEL` | 主模型，默认 `gpt-4o` |
| `ASDA_LLM_PROVIDER` | `langchain`（默认，LangChain 统一客户端）或 `openai`（兼容直连） |
| `ASDA_LLM_BASE_URL` | OpenAI 兼容端点（DeepSeek/Qwen/GLM/Kimi/本地 vLLM 等）；留空 = OpenAI 官方 |
| `ASDA_LLM_VISION_MODEL` | 图片分析专用视觉模型（主模型无视觉时配）；留空 = 用主模型 |
| `ASDA_MOCK_BASE_URL` | mock 服务器地址，默认 `http://localhost:8100` |

风控阈值（退款上限、破损窗口、A2Z 时限）也可在 `.env` 覆盖，见 `.env.example`。

---

## 当前状态

**✅ 已实现（23 个测试全过 + 冒烟通过）**
- 核心域：Case 模型、状态机（非法迁移拦截）、枚举、配置
- 规则引擎：物流异常识别（停滞/无揽收/延迟上报/FBA 路径）、决策表 R1-R6
- 风险：加权评分、硬闸门 G1-G5、三档分流
- LLM：真实客户端骨架（prompt 契约按文档 §8，接 key 即可用）
- Connector：协议 + Mock 实现（对接 mock_server）
- Mock 环境：假 SP-API/物流/索赔/库存、Mailpit 邮箱、fixtures、评估集
- DB：初始迁移 SQL

**⏳ 待实现（建议顺序）**
1. 流水线编排（LangGraph：normalize → evidence → adjudicate → risk → execute）
2. 执行器（refund/replacement/email 正式实现）
3. SQLAlchemy 仓储层（Case 落库，迁移 SQL 已就绪）
4. FastAPI 服务（人工工作台后端 API）
5. RAG 政策检索（pgvector，fixtures/policies.json 可入库）

---

## 无账号开发说明

整套系统除 LLM 外不需要任何真实电商账号即可开发测试：
mock 服务器模拟 SP-API/物流/索赔/库存，Mailpit 模拟邮箱，fixtures 覆盖判定矩阵全分支
（详见 [data/fixtures/README.md](./data/fixtures/README.md)）。
拿到真实账号后，connector 换成真实实现即可，下游零改动。
