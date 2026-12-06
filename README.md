# 码头指示灯巡检异常筛选

环埠客运码头标识维护组，负责三个泊位的备用灯箱入库台的纯后端工作流。维修岗在恒定夹具焊接灯箱后做参考与实测两次照度读数。单点判断使同批多个偏差互相遮蔽，固定照度又混入参考源日内波动，工单缺少统计证据。向入库台交接基准归一残差、广义 ESD 顺位及需复校的灯箱条码。

## 目录结构

```text
├── backend/                   构建 FastAPI 服务和后台计算进程
│   ├── migrations/            PostgreSQL 建表脚本，定义用户、数据集、计算任务和审核记录
│   ├── scripts/               装载演示账号和样本数据
│   │   └── seed_demo.py       创建演示用户并导入本项目的样本批次
│   ├── src/                   API 和后台任务共用的 Python 源码
│   │   ├── app.py             FastAPI 应用入口，挂载路由和中间件
│   │   ├── worker.py          后台进程入口，领取并执行队列中的计算任务
│   │   ├── domain/            码头指示灯巡检异常筛选的输入约束、算法和样本生成逻辑
│   │   │   ├── contract.py    定义观测字段、取值范围和计算参数
│   │   │   ├── algorithm.py   实现广义 ESD 异常检测
│   │   │   ├── pairing.py     复校灯/正常灯最优配对（最大对数、最小照度差总和、顺位排序）
│   │   │   └── fixture.py     生成演示用的合成观测数据
│   │   ├── tests/             配对算法暴力对照与 PostgreSQL 端到端/并发测试
│   │   ├── models/            读写 PostgreSQL 中的用户、数据集、任务、配对与审计记录
│   │   ├── routes/            提供登录、数据集导入、任务查询、结果审核和配对拆检接口
│   │   ├── schemas/           校验数据集、计算任务和配对请求字段
│   │   └── services/          处理数据导入、执行计算、导出结果与配对开拆流程
│   ├── Dockerfile             构建 API 和后台进程共用的镜像
│   └── requirements.txt       后端 Python 依赖
├── gateway/                   Nginx 入口配置，将 HTTP 请求转发至后端 API
└── docker-compose.yml         配置网关、API、后台进程、PostgreSQL 和 Redis
```

## 本机启动

```bash
cp .env.example .env
docker compose up -d --build --wait
curl --fail http://127.0.0.1:18289/healthz
curl --fail http://127.0.0.1:18289/api/workflow
```

直接访问 API 使用端口 19289，通过网关使用 18289，PostgreSQL 映射至 17789。所有对外端口绑定到回环地址。`/openapi.json` 提供请求与响应结构。Redis、PostgreSQL、API、后台作业和 Nginx 网关各自带健康检查。

首次启动会按 `SEED_DEMO=true` 准备 `dock-indicator-optical-B3.csv` 的合成观测及三种角色。可在容器里执行 `docker compose exec -T backend python -m scripts.seed_demo` 重跑装载。密码 `Local-dock-2026!` 仅供本地演示。非演示部署应设置独立的 `JWT_SECRET` 和 `POSTGRES_PASSWORD`，禁用 `SEED_DEMO`，并按部署环境配置 TLS。手工清理使用 `docker compose down`。只有明确要清除本地数据时才加 `-v`。

| 用户 | 角色权限 |
|---|---|
| analyst | 导入观测、提交计算、浏览并下载已发布产物 |
| reviewer | 审核门槛、记录最终结论、读取审计、下载已发布产物 |
| reader | 查看观测、运行摘要和已发布产物 |

## 按班次交接

1. 分析员在 08:30 从 `POST /api/auth/login` 获得令牌。
2. 值班员通过 `GET /api/indicator-optical-checks` 定位 `dock-indicator-optical-B3.csv`。自有批次通过 `POST /api/indicator-optical-checks` 以名称和 JSON 行导入。
3. 通过 `POST /api/runs` 提交 `dataset_id` 及可选 `parameters`。重复请求复用 `Idempotency-Key`。
4. 运行从 `queued` 进入 `running`，最终保存 `succeeded` 或 `failed`。使用 `GET /api/runs/{id}` 获取结果。该结果的 `handoff.review_ids` 列出待复核项。
5. 审核员检查 广义 ESD 异常检测 指标 `retained_fit_probability`。门槛为 ≥ 0.01，低质量输出只能拒绝。
6. 审核员向 `PUT /api/runs/{id}/review` 写入 `approve` 或 `reject` 及说明。
7. 下游从 `GET /api/runs/{id}/release` 取带输入 SHA-256 的发布清单，并从同前缀的 `release.csv` 获取观测级或特征级交付。

登录请求样例

```bash
curl --fail http://127.0.0.1:18289/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"analyst","password":"Local-dock-2026!"}'
```

后续请求需提供 `Authorization: Bearer <access_token>`。读接口使用 `limit`、`offset` 分页。数据名称在同一工程内唯一，重复上传相同内容返回同一批次 ID。

## 业务发布接口

审批通过后，`GET /api/runs/{id}/release/lamp-recheck-list` 发布码头指示灯巡检异常筛选的交接结果，主字段为 `relative_lux_error_pct`。
参数 `mode=all|routine|review` 用于筛选，`limit` 和 `offset` 用于分页。
按 `review` 返回分组数量和复核数，可把 `group_totals` 中的键传给 `group` 取得组内分页。
响应包含原始观测批次 SHA-256，便于下游追踪。

## 配对拆检交接

审批通过的复校灯由维修岗与**同批正常灯**配对拆检。配对内核在 `backend/src/domain/pairing.py`：

- 每盏灯最多使用一次；仅当两灯**参考照度**之差不超过 `5` 勒克斯（含边界）时才可配对。
- 先最大化配对数（能配几对配足几对），再在最大基数匹配中最小化各对照度差之和（试验员目标）；求解用整数微勒克斯代价的匈牙利指派，最优性由 `backend/tests/test_pairing.py` 的暴力枚举对照覆盖。
- 输出的拆检单按复校顺位 `recheck_order`（广义 ESD 顺位，越小越靠前）升序排列，维修岗先拆顺位靠前的复校灯。

接口（均需登录令牌，任何已激活角色均可调用；写操作记录审计）：

| 方法与路径 | 作用 |
|---|---|
| `POST /api/lamp-pairings/preview` | 传入 `{"run_id"}`（可选 `max_lux_delta`，默认 5），返回当前未被领取的正常灯上的最优方案与汇总，不落库 |
| `POST /api/lamp-pairings` | 为已审批 run 创建配对会话（`planned`），支持 `Idempotency-Key`；创建时已签发拆检单的复校灯不再入池 |
| `GET /api/lamp-pairings/{id}` | 回读会话、方案快照与全部拆检单 |
| `POST /api/lamp-pairings/{id}/start` | **开拆**：在批次级咨询锁 + `lamp_claims (dataset_id, barcode)` 唯一约束下，读取当前领取台账、对余灯重新配足、原子领取正常灯并逐对签发拆检单；重复调用返回同一批单据（`idempotent_replay=true`），不重复领灯 |
| `GET /api/disassembly-orders/{id}` | 凭拆检单回读 `recheck_barcode`、`normal_barcode`、`recheck_order`（复校顺位）、`lux_delta`（照度差）及两灯参考照度 |
| `POST /api/normal-lamp-claims` | 入库台照常领取正常灯，体 `{"barcode", "run_id" 或 "dataset_id", "note?"}`；已被领走返回 `409 lamp_already_claimed`，复校灯走该接口返回 `422 recheck_lamp_not_normal` |
| `GET /api/normal-lamp-claims?dataset_id=...` | 领取台账 |
| `GET /api/runs/{run_id}/lamp-pairings` | 按审批批次列出配对会话 |

`/api/pairings`、`/api/pairing-orders/{id}` 是同义短路径别名。并发语义：入库台领取与开拆并发时，同一批次的领取/开拆事务按 `pg_advisory_xact_lock(hashtextextended(dataset_id::text,0))` 串行化，数据库唯一约束是最终兜底——先提交者拥有该灯，落败方的开拆会基于最新台账对余灯重新求最优配法。每张拆检单对应一对灯，`disassembly_orders` 上另有 `(run_id, recheck_barcode)` 唯一约束保证同一批复校灯只拆一次。端到端与 8 轮并发竞态验证见 `backend/tests/test_pairing_api.py`（需要 PostgreSQL；不可用时自动跳过）。

## 观测与算法

每行均需提供批次内唯一的 `id`。范围、参数默认值和错误由 `/api/workflow` 与 API 共同约束。

| 字段 | 输入范围 |
|---|---|
| `reference_lux` | 20–1500 |
| `measured_lux` | 1–3000 |

调优字段为 `alpha`。可查阅 `backend/src/domain/algorithm.py` 中的拟合、指标和导出字段。`fixture.py` 固定模拟数据随机种子，作业保存输入哈希及算法参数。演示数据用于验证代码和交接流程，门槛为该模拟团队的验收设置。

## 源码

- `backend/src/domain/` 定义观测、算法、复核门槛和样本。
- `backend/src/routes/`、`schemas/`、`services/`、`models/` 分别处理 HTTP、数据结构、业务和查询。
- `backend/src/worker.py` 执行后台任务。PostgreSQL 保存队列和领取租约，Redis 加速唤醒并执行请求配额。
- `backend/migrations/` 保存数据库约束。角色、作业状态及审核枚举同时见 `backend/src/enums.py`。

本地开发可在宿主机运行 Python 3.11。安装 `backend/requirements.txt` 并设置 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET` 后，在 `backend/` 执行 `uvicorn src.app:app` 及 `python -m src.worker`。也可以直接通过 Compose 验证完整工作流。

License: MIT
