"""穿综单签发系统 —— FastAPI 入口。

流程：
  POST /api/orders                 录入新花纹 -> 精确排单 -> 签发穿综单（一单一次）
  GET  /api/orders                 存单列表
  GET  /api/orders/{order_no}      穿综单详情（逐根穿法/指标/排单提框预览）
  POST /api/orders/{order_no}/reports
                                   织工报实穿 -> 校验穿线规则 -> 按实穿发提综表
                                   同穿法重报幂等取原表；已发表后变更穿法须另开单
  GET  /api/orders/{order_no}/reports
                                   回报历史（含不合格原因）
  /docs                            Swagger 演示界面
"""

from __future__ import annotations

import os
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import solver
from .schemas import OrderCreate, ReportCreate
from .storage import Store, order_to_dict

DB_PATH = os.environ.get("THREADING_DB", os.path.join("data", "threading.db"))
store = Store(DB_PATH)

_STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")

app = FastAPI(
    title="穿综单签发系统（FastAPI + SQLite + Docker Compose）",
    version="1.0.0",
    # /docs 改用仓库内本地 Swagger UI 资源，离线演示也能打开
    docs_url=None,
    description=(
        "换花纹打样时，用本系统开**穿综单**：录入新花纹每纬要提起的经线"
        "（≤24 根、≤16 纬）、各线原综框、不能挪的固定线与各框容量（≤6 框），"
        "按「换框根数最少」或「占框数最少」精确排单，给出逐根穿法与指标；"
        "织工凭单回报实穿位置，符合穿线规则即按实穿列出每纬要提的框（提综表）。\n\n"
        "**穿线规则**：①固定线留在原框；②同框的线每纬一起升降（逐纬升降签名必须相同）；"
        "③每框穿线数不超过容量。\n\n"
        "**签发纪律**：SQLite 存单；一张穿综单只签发一次；同样穿法重报取原表；"
        "提综表签发后变更穿法须另开单（POST /api/orders）。\n\n"
        "演示：直接在本页展开 `POST /api/orders`，使用内置示例 Try it out；"
        "再调用回报接口。命令行全流程见仓库 `scripts/demo_api.py`。"
    ),
)

app.mount("/static", StaticFiles(directory=_STATIC_DIR), name="static")


@app.get("/docs", include_in_schema=False)
def custom_swagger_docs() -> HTMLResponse:
    """使用随仓库打包的 Swagger UI 静态资源，保证离线/内网也能演示。"""
    return get_swagger_ui_html(
        openapi_url=app.openapi_url or "/openapi.json",
        title=f"{app.title} · /docs 演示",
        swagger_js_url="/static/swagger-ui-bundle.js",
        swagger_css_url="/static/swagger-ui.css",
    )


# ---------------------------------------------------------------------------
# 异常处理
# ---------------------------------------------------------------------------

@app.exception_handler(RequestValidationError)
async def _on_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    reasons: list[str] = []
    for err in exc.errors():
        loc = [str(x) for x in err.get("loc", []) if x not in ("body",)]
        field = ".".join(loc) if loc else "请求体"
        reasons.append(f"[{field}] {err.get('msg', '参数不合法')}")
    return JSONResponse(
        status_code=422,
        content={"ok": False, "stage": "input", "reasons": reasons},
    )


def _error(status: int, stage: str, reasons: list[str], **extra: Any) -> JSONResponse:
    body: dict[str, Any] = {"ok": False, "stage": stage, "reasons": reasons}
    body.update(extra)
    return JSONResponse(status_code=status, content=body)


# ---------------------------------------------------------------------------
# 输入归一化
# ---------------------------------------------------------------------------

def build_plan_input(payload: OrderCreate) -> solver.PlanInput:
    reasons: list[str] = []
    n = len(payload.threads)
    m = len(payload.lift_by_weft)

    if payload.frames is not None:
        frame_ids = [f.frame for f in payload.frames]
        capacities = [f.capacity for f in payload.frames]
    else:
        frame_ids = list(range(1, len(payload.capacities) + 1))  # type: ignore[arg-type]
        capacities = list(payload.capacities)  # type: ignore[arg-type]

    frame_set = set(frame_ids)
    for t in payload.threads:
        if t.original_frame not in frame_set:
            reasons.append(
                f"经线（原框 {t.original_frame}）引用了不存在的综框；合法框号为 {sorted(frame_set)}"
            )

    lifts: list[list[int]] = []
    for w, raw in enumerate(payload.lift_by_weft):
        seen: set[int] = set()
        normalized: list[int] = []
        for idx in raw:
            real = idx - payload.thread_index_base
            if real < 0 or real >= n:
                reasons.append(
                    f"第 {w + 1} 纬提起经线编号 {idx} 越界"
                    f"（编号基址={payload.thread_index_base}，经线共 {n} 根）"
                )
                continue
            if real not in seen:
                seen.add(real)
                normalized.append(real)
        lifts.append(sorted(normalized))

    if reasons:
        raise solver.InputError(reasons)

    return solver.PlanInput(
        n_threads=n,
        n_wefts=m,
        lifts=lifts,
        frame_ids=frame_ids,
        capacities=capacities,
        original_frames=[t.original_frame for t in payload.threads],
        fixed=[t.fixed for t in payload.threads],
        names=[t.name for t in payload.threads],
        objective=payload.objective,
        title=payload.title,
    )


def _order_view(order_no: str) -> dict[str, Any]:
    row = store.get_order_row(order_no)
    if row is None:  # pragma: no cover - 调用前已检查
        raise KeyError(order_no)
    return order_to_dict(row, reports=store.list_reports(order_no))


def _plan_document(inp: solver.PlanInput, result: solver.PlanResult) -> dict[str, Any]:
    return {
        "objective": result.objective,
        "objective_label": result.objective_label,
        "rules": {
            "fixed_threads_must_stay": True,
            "same_frame_lift_together": True,
            "capacity_limit": True,
        },
        "threading": result.threading,
        "metrics": result.metrics,
        "signature_groups": result.signature_groups,
        "lift_table": result.lift_table,
        "note": "lift_table 为按本次排单穿法推算的每纬提框预览；"
        "织工实穿回报合格后，以实穿推导的提综表为正式表。",
    }


# ---------------------------------------------------------------------------
# 健康 / 元信息 / 首页
# ---------------------------------------------------------------------------

@app.get("/health", tags=["系统"])
def health() -> dict[str, Any]:
    return {"status": "ok", "service": "chuanzong-order", "db": store.path}


@app.get("/api/meta", tags=["系统"])
def meta() -> dict[str, Any]:
    return {
        "limits": {
            "max_threads": solver.LIMIT_THREADS,
            "max_wefts": solver.LIMIT_WEFT,
            "max_frames": solver.LIMIT_FRAMES,
        },
        "objectives": [
            {"value": solver.OBJECTIVE_MIN_MOVES, "label": solver.OBJECTIVE_LABELS[
                solver.OBJECTIVE_MIN_MOVES
            ]},
            {"value": solver.OBJECTIVE_MIN_FRAMES, "label": solver.OBJECTIVE_LABELS[
                solver.OBJECTIVE_MIN_FRAMES
            ]},
        ],
        "threading_rules": [
            "固定线必须留在原框",
            "同一综框上的经线每纬必须一起升降（逐纬签名相同）",
            "每框穿线数不得超过该框容量",
        ],
        "indexing": {
            "threads": "threads 数组顺序即 thread_index（0-based）；"
            "lift_by_weft 默认 0-based，可用 thread_index_base=1 改为第 1 根起编号",
            "frames": "框号 1-based；capacities 按顺序对应第 1..K 框，或用 frames 显式指定",
            "wefts": "lift_by_weft 外层顺序即第 1..M 纬",
        },
        "workflow": [
            "POST /api/orders 开单并精确排单，返回逐根穿法/换框根数/占框数",
            "POST /api/orders/{order_no}/reports 报实穿位置",
            "合格则按实穿返回每纬要提的框（提综表）；同穿法重报返回原表",
            "提综表已签发后变更穿法，须重新 POST /api/orders 另开单",
        ],
    }


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def landing() -> str:
    return """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>穿综单签发系统</title>
<style>
 body{font-family:-apple-system,"Noto Sans CJK SC","Microsoft YaHei",sans-serif;
      max-width:960px;margin:0 auto;padding:32px 20px;color:#1f2937;line-height:1.7}
 h1{font-size:28px;border-bottom:3px solid #b45309;padding-bottom:10px}
 h2{color:#92400e;margin-top:32px;border-left:5px solid #d97706;padding-left:10px}
 code,pre{background:#f5f0e8;border-radius:6px} code{padding:2px 6px;font-size:14px}
 pre{padding:14px;overflow:auto;font-size:13px}
 a.btn{display:inline-block;background:#b45309;color:#fff;padding:10px 22px;
       border-radius:8px;text-decoration:none;font-size:16px;margin:8px 8px 8px 0}
 a.ghost{background:#fff;color:#b45309;border:1px solid #b45309}
 table{border-collapse:collapse;width:100%;margin:12px 0}
 th,td{border:1px solid #d6cbb8;padding:7px 10px;text-align:left;font-size:14px}
 th{background:#faf3e7}
 .ok{color:#15803d;font-weight:600}.warn{color:#b91c1c;font-weight:600}
</style></head><body>
<h1>🧵 穿综单签发系统 <small style="font-size:14px;color:#6b7280">FastAPI · SQLite · Docker Compose</small></h1>
<p>换花纹打样时，本系统告诉织工<strong>哪些经线要重新穿、逐根穿到哪个框</strong>，
并在实穿回报合格后签发<strong>每纬提框表（提综表）</strong>。</p>
<p>
 <a class="btn" href="/docs">打开 /docs 交互式演示（Swagger）</a>
 <a class="btn ghost" href="/redoc">ReDoc 文档</a>
 <a class="btn ghost" href="/api/meta">查看规则与约束 /api/meta</a>
</p>

<h2>穿线规则（硬约束）</h2>
<table>
<tr><th>规则</th><th>说明</th></tr>
<tr><td>固定线留原框</td><td><code>threads[].fixed=true</code> 的经线，排单与实穿都必须在 <code>original_frame</code></td></tr>
<tr><td>同框同升降</td><td>同框经线的“每纬提/不提”签名必须完全一致；签名不同的线不能同框</td></tr>
<tr><td>容量限制</td><td>每框穿线数 ≤ <code>capacities</code> / <code>frames[].capacity</code></td></tr>
<tr><td>规模上限</td><td>经线 ≤ 24，纬数 ≤ 16，综框 ≤ 6</td></tr>
</table>

<h2>两个排单目标（开单时注明）</h2>
<ul>
<li><code>min_moves</code>：<strong>换框根数最少</strong>（目标框≠原框的经线数最少）</li>
<li><code>min_frames</code>：<strong>占框数最少</strong>（至少穿一根线的框数最少）</li>
</ul>
<p>求解器对 ≤6 框做精确枚举，两个目标均为全局最优；返回逐根穿法、换框根数、占框数与每纬提框预览。</p>

<h2>标准流程（curl 速览）</h2>
<pre># 1) 开单排单（请求体可直接在 /docs 的 POST /api/orders 示例里 Try it out）
curl -s -X POST http://localhost:8000/api/orders \\
  -H 'Content-Type: application/json' -d @order.json

# 2) 织工报实穿（数组与 threads 顺序一一对应）
curl -s -X POST http://localhost:8000/api/orders/CZ20261208-XXXXXX/reports \\
  -H 'Content-Type: application/json' \\
  -d '{"reporter":"王师傅","thread_frames":[1,1,1,2,2,2,3,3,3,4,4,4]}'

# 3) 同样穿法再报一次 -> 幂等返回原提综表；改了穿法 -> 409 提示另开单
# 命令行全流程自测：python3 scripts/demo_api.py</pre>

<h2>异常与签发纪律</h2>
<ul>
<li class="warn">排不出方案：HTTP 422 并给出逐条原因，落库 <code>status=plan_failed</code>，不发方案/提综表。</li>
<li class="warn">实穿不合格：HTTP 422 并列出违规原因（挪固定线/超容量/同框升降不一致），不发提综表。</li>
<li class="ok">SQLite 存单（容器卷 <code>threading-data:/data</code>）；一张单只签发一次。</li>
<li class="ok">同样穿法重报（内容哈希相同）返回原表，<code>idempotent=true</code>。</li>
<li class="warn">提综表签发后再报不同穿法：HTTP 409，要求变更穿法另开新单。</li>
</ul>
</body></html>"""


# ---------------------------------------------------------------------------
# 开单
# ---------------------------------------------------------------------------

@app.post("/api/orders", status_code=201, tags=["穿综单"])
def create_order(payload: OrderCreate) -> JSONResponse:
    try:
        inp = build_plan_input(payload)
    except solver.InputError as exc:
        return _error(422, "input", exc.reasons)

    spec = inp.to_dict()

    try:
        result = solver.solve(inp)
    except solver.PlanError as exc:
        order_no = store.new_order_no()
        store.insert_order(
            order_no,
            title=inp.title,
            objective=inp.objective,
            status="plan_failed",
            spec=spec,
            plan=None,
            plan_hash=None,
            failure_reasons=exc.reasons,
        )
        return _error(
            422,
            "planning",
            exc.reasons,
            order_no=order_no,
            message="排不出可行穿法：已登记失败穿综单，不签发穿法方案与提综表。",
            order_url=f"/api/orders/{order_no}",
        )

    order_no = store.new_order_no()
    plan_doc = _plan_document(inp, result)
    plan_hash = solver.hash_assignment(result.assignment)
    store.insert_order(
        order_no,
        title=inp.title,
        objective=inp.objective,
        status="planned",
        spec=spec,
        plan=plan_doc,
        plan_hash=plan_hash,
        failure_reasons=None,
    )
    view = _order_view(order_no)
    return JSONResponse(status_code=201, content={"ok": True, "message": "穿综单已签发，排单完成。", **view})


@app.get("/api/orders", tags=["穿综单"])
def list_orders(limit: int = 100) -> dict[str, Any]:
    rows = store.list_order_rows(min(max(limit, 1), 500))
    items: list[dict[str, Any]] = []
    for row in rows:
        d = order_to_dict(row)
        plan = d.get("plan") or {}
        metrics = plan.get("metrics") or {}
        items.append(
            {
                "order_no": d["order_no"],
                "created_at": d["created_at"],
                "title": d["title"],
                "objective": d["objective"],
                "objective_label": d["objective_label"],
                "status": d["status"],
                "table_issued": d["table_issued"],
                "moved_threads": metrics.get("moved_threads"),
                "occupied_frames": metrics.get("occupied_frames"),
                "report_count": d["report_count"],
                "links": d["links"],
            }
        )
    return {"ok": True, "count": len(items), "orders": items}


@app.get("/api/orders/{order_no}", tags=["穿综单"])
def get_order(order_no: str) -> JSONResponse:
    if store.get_order_row(order_no) is None:
        return _error(404, "not_found", [f"穿综单 {order_no} 不存在"])
    return JSONResponse(content={"ok": True, **_order_view(order_no)})


# ---------------------------------------------------------------------------
# 实穿回报
# ---------------------------------------------------------------------------

def _normalize_report_frames(body: ReportCreate, n: int) -> list[int] | JSONResponse:
    if body.thread_frames is not None:
        if len(body.thread_frames) != n:
            return _error(
                422,
                "input",
                [f"thread_frames 长度为 {len(body.thread_frames)}，应与经线数 {n} 一致"],
            )
        return list(body.thread_frames)
    assert body.assignments is not None
    frames: list[int | None] = [None] * n
    for pos in body.assignments:
        if frames[pos.thread_index] is not None:
            return _error(422, "input", [f"thread_index={pos.thread_index} 重复报送"])
        frames[pos.thread_index] = pos.frame
    missing = [i + 1 for i, f in enumerate(frames) if f is None]
    if missing:
        return _error(422, "input", [f"以下经线未报送实穿位置（1-based 序号）：{missing}"])
    return [int(f) for f in frames]  # type: ignore[arg-type]


@app.post("/api/orders/{order_no}/reports", tags=["实穿回报"])
def submit_report(order_no: str, body: ReportCreate) -> JSONResponse:
    row = store.get_order_row(order_no)
    if row is None:
        return _error(404, "not_found", [f"穿综单 {order_no} 不存在"])
    order = _order_view(order_no)

    if order["status"] == "plan_failed":
        return _error(
            409,
            "order_not_plannable",
            [f"穿综单 {order_no} 排单失败（{order.get('failure_reasons')}），未签发方案，不能回报实穿"],
            order_no=order_no,
        )

    inp = solver.PlanInput.from_dict(order["spec"])
    frames_or_err = _normalize_report_frames(body, inp.n_threads)
    if isinstance(frames_or_err, JSONResponse):
        return frames_or_err
    frames = frames_or_err
    threading_hash = solver.hash_assignment(frames)

    # 1) 同样穿法重报：取原表（幂等）
    original = store.find_accepted_report(order_no, threading_hash)
    if original is not None:
        return JSONResponse(
            content={
                "ok": True,
                "idempotent": True,
                "order_no": order_no,
                "report_id": original["report_id"],
                "created_at": original["created_at"],
                "reporter": original["reporter"],
                "threading_hash": threading_hash,
                "actual_thread_frames": frames,
                "metrics": original["metrics"],
                "lift_table": original["lift_table"],
                "message": "同样穿法重报：返回该穿法首次签发的原提综表。",
            }
        )

    # 2) 校验穿线规则
    validation = solver.validate_assignment(inp, frames)
    if not validation.ok:
        report_id = store.insert_report(
            order_no,
            threading_hash=threading_hash,
            thread_frames=frames,
            status="rejected",
            reporter=body.reporter,
            note=body.note,
            reasons=validation.errors,
            metrics=validation.metrics,
            lift_table=None,
        )
        return _error(
            422,
            "report_validation",
            validation.errors,
            order_no=order_no,
            report_id=report_id,
            threading_hash=threading_hash,
            message="实穿不符合穿线规则，不发提综表；请按原因更正后重报。",
        )

    # 3) 本单已签发过提综表，且本次是不同穿法 -> 变更穿法须另开单
    issued_report_id = order["issued_report_id"]
    if issued_report_id is not None:
        prev = store.get_report(int(issued_report_id))
        reasons = [
            f"本单提综表已由第 {issued_report_id} 次合格实穿签发"
            f"（穿法哈希 {(prev or {}).get('threading_hash', '')[:16]}…）；"
            "本次回报的穿法与已签发穿法不同。按签发纪律，变更穿法须另开穿综单"
            "（POST /api/orders 录入新穿法/新花纹），本单不再签发第二张提综表。"
        ]
        report_id = store.insert_report(
            order_no,
            threading_hash=threading_hash,
            thread_frames=frames,
            status="blocked_change",
            reporter=body.reporter,
            note=body.note,
            reasons=reasons,
            metrics=validation.metrics,
            lift_table=validation.lift_table,
        )
        return _error(
            409,
            "threading_change",
            reasons,
            order_no=order_no,
            report_id=report_id,
            existing_report_id=issued_report_id,
            original_lift_table=(prev or {}).get("lift_table"),
            new_order_hint={"method": "POST", "path": "/api/orders", "description": "用变更后的花纹/穿法数据另开一张穿综单"},
        )

    # 4) 首次合格实穿：按实穿签发提综表（一单只签发一次）
    report_id = store.insert_report(
        order_no,
        threading_hash=threading_hash,
        thread_frames=frames,
        status="accepted",
        reporter=body.reporter,
        note=body.note,
        reasons=None,
        metrics=validation.metrics,
        lift_table=validation.lift_table,
    )
    issued = store.issue_table(order_no, report_id, validation.lift_table or [])
    if not issued:  # 并发兜底
        return _error(409, "already_issued", ["该单提综表已被并发签发，请勿重复签发"])

    matched_plan = threading_hash == order["plan_hash"]
    return JSONResponse(
        status_code=200,
        content={
            "ok": True,
            "idempotent": False,
            "order_no": order_no,
            "report_id": report_id,
            "status": "accepted",
            "matched_plan": matched_plan,
            "reporter": body.reporter,
            "threading_hash": threading_hash,
            "actual_thread_frames": frames,
            "metrics": validation.metrics,
            "lift_table": validation.lift_table,
            "change_notice": None
            if matched_plan
            else "本次实穿与排单建议穿法不同，但符合全部穿线规则；已按实穿签发提综表。"
            "若要把该变更穿法作为正式签发方案，请另开穿综单。",
            "message": "实穿符合穿线规则，已按实穿列出每纬要提的框（提综表）。",
            "order_url": f"/api/orders/{order_no}",
        },
    )


@app.get("/api/orders/{order_no}/reports", tags=["实穿回报"])
def list_reports(order_no: str) -> JSONResponse:
    if store.get_order_row(order_no) is None:
        return _error(404, "not_found", [f"穿综单 {order_no} 不存在"])
    reports = store.list_reports(order_no)
    return JSONResponse(
        content={"ok": True, "order_no": order_no, "count": len(reports), "reports": reports}
    )
