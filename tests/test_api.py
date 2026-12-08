"""FastAPI 端到端测试：开单、排单、回报、幂等、变更拦截、失败落库、持久化。"""

from __future__ import annotations

import copy

from fastapi.testclient import TestClient

from app.main import app
from app.schemas import DEMO_ORDER_PAYLOAD
from app.storage import Store

client = TestClient(app)

EXPECTED_ASSIGN = [1, 1, 1, 2, 2, 2, 3, 3, 3, 4, 4, 4]
EXPECTED_TABLE = [
    [1, 3], [2, 3], [1, 3], [2, 3],
    [1, 4], [2, 4], [1, 4], [2, 4],
]
SWAPPED = [1, 1, 1, 3, 3, 3, 2, 2, 2, 4, 4, 4]
SWAPPED_TABLE = [
    [1, 2], [2, 3], [1, 2], [2, 3],
    [1, 4], [3, 4], [1, 4], [3, 4],
]


def test_docs_and_health_and_meta():
    assert client.get("/health").status_code == 200
    docs = client.get("/docs")
    assert docs.status_code == 200 and "swagger" in docs.text.lower()
    root = client.get("/")
    assert root.status_code == 200 and "穿综单" in root.text
    meta = client.get("/api/meta").json()
    assert meta["limits"] == {"max_threads": 24, "max_wefts": 16, "max_frames": 6}
    assert [o["value"] for o in meta["objectives"]] == ["min_moves", "min_frames"]


def test_create_order_plan_and_full_report_lifecycle():
    r = client.post("/api/orders", json=DEMO_ORDER_PAYLOAD)
    assert r.status_code == 201, r.text
    data = r.json()
    assert data["ok"] is True
    no = data["order_no"]
    assert no.startswith("CZ") and len(no) == 17  # CZ + 8 位日期 + '-' + 6 位随机
    assert data["status"] == "planned"
    assert data["objective"] == "min_moves"
    assert data["objective_label"] == "换框根数最少"
    plan = data["plan"]
    assert [row["target_frame"] for row in plan["threading"]] == EXPECTED_ASSIGN
    assert plan["metrics"]["moved_threads"] == 4
    assert plan["metrics"]["occupied_frames"] == 4
    assert [e["frames"] for e in plan["lift_table"]] == EXPECTED_TABLE
    assert data["lift_table"] is None  # 正式提综表要等合格实穿回报
    assert data["issued_report_id"] is None

    # 详情接口
    g = client.get(f"/api/orders/{no}")
    assert g.status_code == 200 and g.json()["order_no"] == no

    # 织工按单实穿（与排单一致）-> 签发原表
    r = client.post(f"/api/orders/{no}/reports",
                    json={"reporter": "王师傅", "thread_frames": EXPECTED_ASSIGN})
    assert r.status_code == 200, r.text
    rep = r.json()
    assert rep["ok"] and rep["status"] == "accepted"
    assert rep["matched_plan"] is True and rep["idempotent"] is False
    assert [e["frames"] for e in rep["lift_table"]] == EXPECTED_TABLE
    rid = rep["report_id"]

    g = client.get(f"/api/orders/{no}").json()
    assert g["table_issued"] is True and g["issued_report_id"] == rid
    assert [e["frames"] for e in g["lift_table"]] == EXPECTED_TABLE

    # 同样穿法重报 -> 幂等取原表，不新增回报
    r2 = client.post(f"/api/orders/{no}/reports", json={"thread_frames": EXPECTED_ASSIGN})
    assert r2.status_code == 200
    j2 = r2.json()
    assert j2["idempotent"] is True and j2["report_id"] == rid
    assert j2["lift_table"] == rep["lift_table"]

    # 实穿不合格（挪了固定线 0 号）-> 422 + 原因 + 无提综表
    bad = list(EXPECTED_ASSIGN)
    bad[0] = 2
    r = client.post(f"/api/orders/{no}/reports", json={"thread_frames": bad})
    assert r.status_code == 422
    j = r.json()
    assert j["ok"] is False and j["stage"] == "report_validation"
    assert any("固定线" in reason for reason in j["reasons"])
    assert "lift_table" not in j

    # 表已签发后报“另一种合法穿法” -> 409 要求另开单
    r = client.post(f"/api/orders/{no}/reports", json={"thread_frames": SWAPPED})
    assert r.status_code == 409
    j = r.json()
    assert j["stage"] == "threading_change"
    assert "另开" in j["reasons"][0]
    assert j["existing_report_id"] == rid
    assert [e["frames"] for e in j["original_lift_table"]] == EXPECTED_TABLE

    # 回报历史：接受 1 条 + 不合格 1 条 + 变更拦截 1 条（重报幂等不落行）
    hist = client.get(f"/api/orders/{no}/reports").json()
    assert hist["count"] == 3
    assert [x["status"] for x in hist["reports"]] == ["accepted", "rejected", "blocked_change"]

    # 列表能看到这张单
    lst = client.get("/api/orders").json()
    assert lst["count"] >= 1
    assert any(o["order_no"] == no for o in lst["orders"])


def test_first_valid_report_may_differ_and_table_follows_actual():
    """新单第一次就报与排单不同但合法的穿法：按实穿出表。"""
    payload = copy.deepcopy(DEMO_ORDER_PAYLOAD)
    payload["title"] = "演示单A2-实穿对调"
    no = client.post("/api/orders", json=payload).json()["order_no"]

    r = client.post(f"/api/orders/{no}/reports", json={"thread_frames": SWAPPED})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["matched_plan"] is False
    assert j["change_notice"]
    assert [e["frames"] for e in j["lift_table"]] == SWAPPED_TABLE
    rid = j["report_id"]

    # 同样穿法重报取原表
    r2 = client.post(f"/api/orders/{no}/reports", json={"thread_frames": SWAPPED})
    assert r2.status_code == 200 and r2.json()["idempotent"] is True
    assert r2.json()["report_id"] == rid

    # 再报第三种穿法（= 排单原法）属于变更 -> 拦截
    r3 = client.post(f"/api/orders/{no}/reports", json={"thread_frames": EXPECTED_ASSIGN})
    assert r3.status_code == 409 and r3.json()["stage"] == "threading_change"


def test_report_assignments_alias_and_index_base_one():
    # 用 thread_index+frame 的逐根形式回报；同时验证 index_base=1 的开单归一化
    payload = copy.deepcopy(DEMO_ORDER_PAYLOAD)
    payload["title"] = "编号基址1演示"
    payload["thread_index_base"] = 1
    # 把 lift 下标整体 +1（1-based）
    payload["lift_by_weft"] = [[i + 1 for i in w] for w in payload["lift_by_weft"]]
    no = client.post("/api/orders", json=payload)
    assert no.status_code == 201, no.text
    no_no = no.json()["order_no"]

    positions = [{"thread_index": i, "frame": f} for i, f in enumerate(EXPECTED_ASSIGN)]
    r = client.post(f"/api/orders/{no_no}/reports", json={"assignments": positions, "reporter": "李织工"})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["matched_plan"] is True
    assert [e["frames"] for e in j["lift_table"]] == EXPECTED_TABLE


def test_planning_failure_is_stored_and_blocks_reports():
    sigs = [(1, 0, 0), (0, 1, 0), (0, 0, 1), (1, 1, 0), (1, 0, 1)]
    lifts = [sorted(i for i, s in enumerate(sigs) if s[w]) for w in range(3)]
    payload = {
        "title": "无解单-5规律4框",
        "objective": "min_frames",
        "capacities": [8, 8, 8, 8],
        "threads": [{"original_frame": 1} for _ in range(5)],
        "lift_by_weft": lifts,
    }
    r = client.post("/api/orders", json=payload)
    assert r.status_code == 422
    j = r.json()
    assert j["ok"] is False and j["stage"] == "planning"
    assert any("框数不足" in reason for reason in j["reasons"])
    no = j["order_no"]

    g = client.get(f"/api/orders/{no}")
    assert g.status_code == 200
    assert g.json()["status"] == "plan_failed"
    assert g.json()["plan"] is None
    assert g.json()["failure_reasons"]

    r = client.post(f"/api/orders/{no}/reports", json={"thread_frames": [1] * 5})
    assert r.status_code == 409 and r.json()["stage"] == "order_not_plannable"


def test_input_constraints_return_422():
    # 经线超 24
    p = copy.deepcopy(DEMO_ORDER_PAYLOAD)
    p["threads"] = [{"original_frame": 1} for _ in range(25)]
    p["lift_by_weft"] = [[0]] * 16
    r = client.post("/api/orders", json=p)
    assert r.status_code == 422 and r.json()["stage"] == "input"

    # 框超 6
    p2 = copy.deepcopy(DEMO_ORDER_PAYLOAD)
    p2["capacities"] = [1] * 7
    r = client.post("/api/orders", json=p2)
    assert r.status_code == 422 and r.json()["stage"] == "input"

    # 纬超 16
    p3 = copy.deepcopy(DEMO_ORDER_PAYLOAD)
    p3["lift_by_weft"] = [[0]] * 17
    r = client.post("/api/orders", json=p3)
    assert r.status_code == 422

    # 提起经线下标越界（归一化阶段）
    p4 = copy.deepcopy(DEMO_ORDER_PAYLOAD)
    p4["lift_by_weft"] = [[99]] + p4["lift_by_weft"][1:]
    r = client.post("/api/orders", json=p4)
    assert r.status_code == 422 and any("越界" in x for x in r.json()["reasons"])

    # capacities 与 frames 同时给 / 都不给
    p5 = copy.deepcopy(DEMO_ORDER_PAYLOAD)
    p5["frames"] = [{"frame": 1, "capacity": 3}]
    r = client.post("/api/orders", json=p5)
    assert r.status_code == 422

    # 回报长度不符 / 单不存在
    no = client.post("/api/orders", json=DEMO_ORDER_PAYLOAD).json()["order_no"]
    r = client.post(f"/api/orders/{no}/reports", json={"thread_frames": [1, 2, 3]})
    assert r.status_code == 422 and "长度" in r.json()["reasons"][0]
    r = client.post("/api/orders/CZ00000000-NOPE00/reports", json={"thread_frames": EXPECTED_ASSIGN})
    assert r.status_code == 404


def test_sqlite_persistence_and_single_issuance(tmp_path):
    db = tmp_path / "data" / "threading.db"
    s1 = Store(str(db))
    no = s1.new_order_no()
    s1.insert_order(
        no, title="持久化核对", objective="min_moves", status="planned",
        spec={"thread_count": 1}, plan={"metrics": {}}, plan_hash="hash-plan",
        failure_reasons=None,
    )
    rid = s1.insert_report(
        no, threading_hash="abc", thread_frames=[1], status="accepted",
        reporter=None, note=None, reasons=None, metrics={"moved_threads": 0},
        lift_table=[{"weft": 1, "frames": [1], "lifted_threads": [1]}],
    )
    assert s1.issue_table(no, rid, [{"weft": 1, "frames": [1]}]) is True
    assert s1.issue_table(no, rid, []) is False  # 一单只签发一次
    s1.close()

    s2 = Store(str(db))  # 模拟容器/进程重启后重新打开同一个 SQLite 文件
    row = s2.get_order_row(no)
    assert row is not None and row["issued_report_id"] == rid
    found = s2.find_accepted_report(no, "abc")
    assert found is not None and found["report_id"] == rid
    assert found["lift_table"][0]["frames"] == [1]
    s2.close()
