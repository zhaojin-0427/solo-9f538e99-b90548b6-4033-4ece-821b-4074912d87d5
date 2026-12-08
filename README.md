# 穿综单签发系统（FastAPI + SQLite + Docker Compose）

换个花纹打样时，织工需要知道**哪些经线要重新穿、逐根穿到哪个综框**。
本系统把“开穿综单 → 精确排单 → 织工报实穿 → 按实穿签发每纬提框表（提综表）”
做成一条可审计、可幂等重报的 FastAPI 服务，用 Docker Compose 一键启动，
浏览器打开 <http://localhost:8000/docs> 即可交互式演示。

## 1. 业务规则（硬约束）

录入新花纹：每一纬要提起的经线（**≤ 24 根经线、≤ 16 纬**）、每根线原来的综框、
不能挪的固定线、各框容量（**≤ 6 框**）。排单与实穿校验都必须满足：

1. **固定线留在原框**：`fixed=true` 的经线，目标框/实穿框必须等于 `original_frame`。
2. **同框的线每纬一起升降**：同一综框上所有经线的“逐纬提/不提签名”必须完全相同；
   签名不同的经线物理上不能同框（否则一框升降会误提不该提的线）。
   推论：若花纹有 `T` 种不同升降规律，则至少需要 `T` 个框；`T > 框数` 直接排不出。
3. **容量限制**：每个框穿入经线数不得超过该框容量。

排单目标二选一，响应中始终注明所用目标：

- `min_moves`：**换框根数最少**（目标框 ≠ 原框的经线数最少）；
- `min_frames`：**占框数最少**（至少穿一根线的框数最少）。
  主目标最优后，用另一指标和穿法元组做确定性 tie-break。

产出：**逐根穿法**（每根线：原框 → 目标框、是否固定/换框）、**换框根数**、
**占框数**、各框穿线数、按排单穿法推算的每纬提框预览。

## 2. 签发与回报纪律（SQLite 存单）

- 每张穿综单有唯一单号（`CZYYYYMMDD-XXXXXX`），开单即排单并签发，
  方案只在开单时写入 SQLite，**没有任何改单/重发方案的接口**（一单只签发一次）。
- 织工凭单报 `thread_frames`（与经线顺序一一对应的实穿框号数组，也支持
  `assignments=[{thread_index, frame}]` 逐根形式）：
  - 符合全部穿线规则 → **按实穿推导每纬要提的框**，签发正式提综表；
  - 不合格 → HTTP 422，返回逐条中文原因，**不发提综表**，回报落库为 `rejected`；
  - 排单失败的单（`status=plan_failed`）不允许回报（409），失败原因同样落库可查。
- **同样穿法重报**：以实穿数组的 SHA-256 为穿法指纹，命中该单首次合格回报时
  幂等返回**原表**（`idempotent=true`、同一个 `report_id`，不新增记录）。
- **变更穿法须另开单**：本单提综表已签发后，再报一个不同但合法的穿法，
  返回 409 `stage=threading_change`，附原表与 `POST /api/orders` 开新单指引；
  该次尝试落库为 `blocked_change` 供审计。
- SQLite 数据库文件在容器内 `/data/threading.db`，由 Compose 命名卷
  `threading-data` 持久化，容器重建不丢单。

## 3. Docker Compose 启动（推荐）

```bash
# 在仓库根目录（本文件所在目录）
docker compose up --build -d

# 看启动日志 / 健康检查
docker compose logs -f threading-order
curl http://localhost:8000/health

# 演示入口
open http://localhost:8000/docs        # Swagger UI（静态资源已打包进镜像，离线可开）
# 首页（中文流程说明 + curl 速览）： http://localhost:8000/
# OpenAPI： http://localhost:8000/openapi.json
```

停止：`docker compose down`（保留数据卷）；连数据一起清：
`docker compose down -v`。

端口映射 `8000:8000`，可在 `docker-compose.yml` 修改。

## 4. 本地直接运行（无 Docker 时）

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt        # 运行依赖
.venv/bin/pip install -r requirements-dev.txt    # 自测依赖（pytest/httpx）

# 若用 uv 建环境： uv venv .venv && uv pip install -r requirements-dev.txt

# 启动（数据库默认 ./data/threading.db，可用 THREADING_DB 覆盖）
THREADING_DB=./data/threading.db .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000

# 跑测试（本仓库自带的 .venv 已装好依赖，可直接执行）
.venv/bin/python -m pytest tests/ -q

# 真机 HTTP 全流程演示/自测（服务起来后另开终端）
/usr/bin/python3 scripts/demo_api.py http://127.0.0.1:8000
```

> 本机环境无 Docker 守护进程，镜像构建未在该环境执行；已用 Python 3.12 虚拟环境
> 按 `requirements.txt` 验证依赖可安装、应用可导入、OpenAPI 可生成（见第 8 节实测）。

## 5. /docs 演示路线

1. 打开 `/docs`，展开 **`POST /api/orders`**，接口自带一个完整中文示例
   （12 经 / 8 纬 / 4 框，4 种升降规律，含 2 根固定线，目标 `min_moves`），
   点 **Try it out → Execute**，得到单号 `CZ...`、`plan.threading` 逐根穿法、
   `metrics.moved_threads=4`、`metrics.occupied_frames=4` 与每纬提框预览。
2. 展开 **`POST /api/orders/{order_no}/reports`**：
   - 把响应里 `plan.threading` 的 `target_frame` 按顺序组成数组填入
     `thread_frames`（即 `[1,1,1,2,2,2,3,3,3,4,4,4]`），Execute →
     200 返回正式 `lift_table`：第 1/3 纬提 `[1,3]` 框、第 2/4 纬 `[2,3]`、
     第 5/7 纬 `[1,4]`、第 6/8 纬 `[2,4]`。
   - 原样再报一次 → `idempotent: true`，返回同一 `report_id` 与原表。
   - 把数组第 1 个值改成 `2`（挪动固定的第 1 根线）→ 422，原因列出固定线违规
     与同框签名冲突，且响应中没有 `lift_table`。
   - 再报合法对调穿法 `[1,1,1,3,3,3,2,2,2,4,4,4]` → 409，提示变更穿法另开单。
3. 可再试内置场景：`objective=min_frames` + 紧容量（`scripts/demo_api.py` 中的
   演示单 B，占框数=4，一组线被容量拆到两框）；以及 5 种签名 / 4 框的无解单 C
   （422 `stage=planning`，原因“至少需要 5 框”，单仍落库）。

命令行一键走完全部 22 项检查：`python3 scripts/demo_api.py`。

## 6. API 摘要

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/health` | 健康检查 |
| GET | `/api/meta` | 规模上限、目标、穿线规则、编号约定、流程 |
| POST | `/api/orders` | 开单 + 精确排单 + 签发；成功 201，排不出 422（单落库 `plan_failed`） |
| GET | `/api/orders` | 存单列表（含关键指标与提表状态） |
| GET | `/api/orders/{order_no}` | 单详情：录入规格、逐根穿法、指标、方案预览表、正式提综表、失败原因 |
| POST | `/api/orders/{order_no}/reports` | 报实穿；合格 200 发提综表；不合格 422；同穿法重报幂等；变更拦截 409 |
| GET | `/api/orders/{order_no}/reports` | 回报历史（accepted/rejected/blocked_change 与原因） |
| GET | `/docs` | 本地打包 Swagger UI；`/` 为中文首页 |

编号约定：`threads` 数组顺序即经线 `thread_index`（0-based）；
`lift_by_weft` 默认 0-based，可用 `thread_index_base=1` 改为“第 1 根起”编号；
框号 1-based，`capacities` 按顺序对应第 1..K 框，或用 `frames:[{frame,capacity}]`
显式指定（框号可非连续，回报时按真实框号）。

### 开单请求最小示例

```json
{
  "title": "某花纹打样",
  "objective": "min_moves",
  "capacities": [4, 4, 4],
  "threads": [
    {"original_frame": 1, "fixed": true},
    {"original_frame": 1},
    {"original_frame": 2},
    {"original_frame": 3}
  ],
  "lift_by_weft": [[0, 2], [1, 3], [0, 3]]
}
```

## 7. 求解算法（为什么是全局最优）

- 先把每根经线压缩成 `M` 位“逐纬升降签名”，按签名分组（`T` 组）。
- 可行穿法等价于：给每个框选一个承载的签名组（或空框），同组线可拆分到多个
  同标签框；固定线强制其原框标签为其签名组。
- 规模上可行实例必有 `T ≤ K ≤ 6`，标签枚举量 `(T+1)^K ≤ 7^6 = 117649`；
  对每个标签，再对每组枚举“实际使用哪些框”的子集（≤ 2^6），用容量与
  “原框零换框机会”公式精确计算该子集下最少换框数，并确定性物化逐根分配。
- 全局按目标取最优：`min_moves` 键 `(换框数, 占框数, 穿法元组)`；
  `min_frames` 键 `(占框数, 换框数, 穿法元组)`。
- 每个候选产物都再过一遍与回报同一套 `validate_assignment` 硬规则复核。
- 测试中另有**暴力枚举 `K^N` 全部穿法**的对拍（40 组随机小实例 × 2 目标 =
  80 个参数化用例），求解器指标与暴力最优完全一致。

## 8. 自测与实测结果（2026-12-08，本环境）

- `.venv/bin/python -m pytest tests/ -q`：**98 passed**
  - 求解器：演示单 A 精确期望（换框 4、占框 4、8 纬提框表逐框一致）、
    合法对调穿法推导、固定线/容量/签名冲突三类校验、三类无解原因；
  - 性质对拍：80 个随机小实例与暴力枚举最优一致；
  - API：docs/meta、开单全流程、幂等重报、422 不合格、409 变更拦截、
    新单首次实穿可不同于排单并按实出表、`index_base=1` 与 `assignments` 别名、
    无解单落库与回报拦截、全部输入上限/越界 422、SQLite 重开文件持久化与
    `issued_report_id` 单次签发。
- `python3 scripts/demo_api.py http://127.0.0.1:8000`（真实 uvicorn HTTP）：
  **22/22 项检查通过，退出码 0**。关键实测：
  - 演示单 A（`CZ20261208-7F5120`）：逐根穿法
    `[1,1,1,2,2,2,3,3,3,4,4,4]`，换框 4 根（第 3、6、9、12 根），占框 4，
    各框 3 根（1 框容量 3 刚好）；
  - 按单回报 → 正式提综表与期望逐纬一致；重报 `idempotent=true` 同 `report_id=1`；
  - 挪固定线回报 → 422，原因同时指出固定线违规与第 2 框签名分歧；
  - 签发后报合法对调穿法 → 409 `threading_change` 并附原表；
  - 演示单 B（`min_frames`）：占框 4（H2 组 3 根被容量 2 的框拆到第 3、5 框），
    换框 1，回报合格发表；
  - 无解单 C：422 并落库 `plan_failed`，原因“5 种规律 > 4 框，至少需要 5 框”，
    回报被 409 拦截。
- 静态检查：`pyflakes app scripts tests` 无告警；`py_compile` 通过。
- 容器等价验证：用 `uv` 建 Python 3.12 环境按 `requirements.txt` 安装
  fastapi 0.165.2 / uvicorn 0.56.0 / pydantic 2.14.4 成功，`app.main:app`
  导入、`app.openapi()` 生成 5 个路径正常；`docker-compose.yml` YAML 解析与
  端口/卷配置校验通过；本地打包的 Swagger 资源经 HTTP 验证
  `bundle.js 200 (1,806,268 bytes)`、`swagger-ui.css 200 (205,828 bytes)`。

## 9. 目录结构

```
app/
  main.py        # FastAPI 路由、归一化、签发/幂等/变更状态机、本地 /docs、首页
  schemas.py     # Pydantic 模型、约束、/docs 内置示例 DEMO_ORDER_PAYLOAD
  solver.py      # 签名分组、精确枚举排单、规则校验、指标、提综表推导、哈希
  storage.py     # SQLite 表结构、存单/回报/单次签发/幂等查询
  static/        # 本地 Swagger UI 资源（离线 /docs）
tests/
  conftest.py    # 测试专用临时 SQLite
  test_solver.py # 求解器单测 + 80 组暴力对拍
  test_api.py    # TestClient 端到端 + 持久化
scripts/
  demo_api.py    # 零依赖真机全流程演示/自测（22 项断言）
Dockerfile
docker-compose.yml
requirements.txt / requirements-dev.txt
```

## 10. 待补事项 / 已知限制

1. **未在本机实际执行 `docker compose build/up`**：该环境没有 Docker CLI/守护进程
   （也无 `/var/run/docker.sock`）；已用同版本 Python 3.12 依赖安装与 YAML 校验
   做了等价验证。在有 Docker 的机器上首次启动会从 PyPI 拉依赖（构建期需要网络）。
2. 未做鉴权/多用户与织工身份体系；`reporter` 仅作记录。如需车间使用，建议在
   反向代理后加认证与 HTTPS。
3. 排单目标目前为单目标 + 确定性 tie-break；未提供“换框数与占框数加权”等
   多目标选项（算法已具备扩展为 Pareto 前沿的枚举基础）。
4. 输入编号以 JSON 数组 index/1-based 约定为准，暂不支持上传 Excel/CSV 花本文件；
   如需可在 `POST /api/orders` 前加导入适配器。
5. Swagger UI 静态资源为 `swagger-ui-dist@5` 官方文件直接入库，未加完整性校验；
   升级时重新下载即可。
