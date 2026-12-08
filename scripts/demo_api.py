#!/usr/bin/env python3
"""穿综单系统端到端演示 / 自测脚本（仅用标准库）。

用法：
    python3 scripts/demo_api.py [BASE_URL]
默认 BASE_URL=http://127.0.0.1:8000

它会真实走一遍：健康检查 -> 开单(min_moves 演示单A) -> 看逐根穿法/指标/提框预览
-> 织工按单回报 -> 同样穿法重报(幂等) -> 不合格回报(挪固定线) ->
表签发后报变更穿法(409 另开单) -> 新开 min_frames 演示单B -> 排不出的单(5规律4框)
-> 存单列表。任何断言失败以非零码退出。
"""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"

CHECKS: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    CHECKS.append((name, bool(cond), detail))
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f" —— {detail}" if detail else ""))


def call(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    url = BASE.rstrip("/") + path
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        url, data=data, method=method, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8"))
        except Exception:
            return e.code, {"raw": e.read().decode("utf-8", "replace")}


def wait_for_health() -> None:
    for _ in range(40):
        try:
            status, _ = call("GET", "/health")
            if status == 200:
                return
        except Exception:
            pass
        time.sleep(0.5)
    print("服务未就绪：", BASE)
    sys.exit(2)


def show_table(title: str, table: list[dict]) -> None:
    print(f"\n  {title}：")
    for row in table:
        frames = "、".join(f"第{f}框" for f in row["frames"]) or "无"
        print(f"    第{row['weft']:>2}纬  提框：{frames:<12}  提起经纱(1-based)：{row['lifted_threads']}")


# 演示单 A：12 经 / 8 纬 / 4 框，4 种升降规律各 3 根，0 号与 9 号为固定线
ORDER_A = {
    "title": "秋冬斜纹换花纹打样（演示单A·换框最少）",
    "objective": "min_moves",
    "thread_index_base": 0,
    "capacities": [3, 6, 6, 6],
    "threads": [
        {"original_frame": 1, "fixed": True, "name": "经纱01-固定"},
        {"original_frame": 1, "fixed": False, "name": "经纱02"},
        {"original_frame": 2, "fixed": False, "name": "经纱03"},
        {"original_frame": 2, "fixed": False, "name": "经纱04"},
        {"original_frame": 2, "fixed": False, "name": "经纱05"},
        {"original_frame": 3, "fixed": False, "name": "经纱06"},
        {"original_frame": 3, "fixed": False, "name": "经纱07"},
        {"original_frame": 3, "fixed": False, "name": "经纱08"},
        {"original_frame": 4, "fixed": False, "name": "经纱09"},
        {"original_frame": 4, "fixed": True, "name": "经纱10-固定"},
        {"original_frame": 4, "fixed": False, "name": "经纱11"},
        {"original_frame": 2, "fixed": False, "name": "经纱12"},
    ],
    "lift_by_weft": [
        [0, 1, 2, 6, 7, 8],
        [3, 4, 5, 6, 7, 8],
        [0, 1, 2, 6, 7, 8],
        [3, 4, 5, 6, 7, 8],
        [0, 1, 2, 9, 10, 11],
        [3, 4, 5, 9, 10, 11],
        [0, 1, 2, 9, 10, 11],
        [3, 4, 5, 9, 10, 11],
    ],
}
PLAN_A = [1, 1, 1, 2, 2, 2, 3, 3, 3, 4, 4, 4]
TABLE_A = [[1, 3], [2, 3], [1, 3], [2, 3], [1, 4], [2, 4], [1, 4], [2, 4]]
SWAPPED = [1, 1, 1, 3, 3, 3, 2, 2, 2, 4, 4, 4]

# 演示单 B：10 经 / 4 纬 / 5 框，容量偏紧，min_frames 下 H2 组被迫拆两框 -> 占 4 框
ORDER_B = {
    "title": "演示单B·占框最少（容量拆分）",
    "objective": "min_frames",
    "frames": [
        {"frame": 1, "capacity": 4},
        {"frame": 2, "capacity": 4},
        {"frame": 3, "capacity": 2},
        {"frame": 4, "capacity": 2},
        {"frame": 5, "capacity": 2},
    ],
    "threads": [
        {"original_frame": 1, "fixed": True},   # 0 H0
        {"original_frame": 1}, {"original_frame": 1}, {"original_frame": 1},  # 1-3 H0
        {"original_frame": 2, "fixed": True},   # 4 H1
        {"original_frame": 2}, {"original_frame": 2},                         # 5-6 H1
        {"original_frame": 3}, {"original_frame": 4}, {"original_frame": 5},  # 7-9 H2
    ],
    "lift_by_weft": [
        [0, 1, 2, 3, 7, 8, 9],
        [0, 1, 2, 3],
        [4, 5, 6, 7, 8, 9],
        [4, 5, 6],
    ],
}

# 无解单 C：5 种签名 > 4 框
ORDER_C = {
    "title": "无解单C·规律组数超框数",
    "objective": "min_moves",
    "capacities": [8, 8, 8, 8],
    "threads": [{"original_frame": 1} for _ in range(5)],
    "lift_by_weft": [
        [0, 3, 4],
        [1, 3],
        [2, 4],
    ],
}


def main() -> int:
    print(f"=== 穿综单系统端到端演示  BASE={BASE} ===")
    wait_for_health()
    st, meta = call("GET", "/api/meta")
    check("GET /api/meta 200 且上限正确", st == 200 and meta["limits"]["max_frames"] == 6,
          str(meta.get("limits")))

    # ---- 开单 A -------------------------------------------------------------
    st, a = call("POST", "/api/orders", ORDER_A)
    check("开单 A 返回 201", st == 201, f"status={st}")
    if st != 201:
        print(json.dumps(a, ensure_ascii=False, indent=2)); return 1
    no_a = a["order_no"]
    print(f"\n穿综单 A 单号：{no_a}  目标：{a['objective_label']}")
    plan = a["plan"]
    print("逐根穿法（index: 原框 -> 目标框 [固定]）：")
    for row in plan["threading"]:
        flag = "固定" if row["fixed"] else ("换框" if row["moved"] else "留框")
        print(f"  #{row['thread_index']:>2} {row.get('name') or ''}: "
              f"{row['original_frame']} -> {row['target_frame']}  [{flag}]")
    m = plan["metrics"]
    print(f"  换框根数={m['moved_threads']}  占框数={m['occupied_frames']}  "
          f"各框穿线={m['frame_loads']}")
    check("A 逐根穿法为最优期望方案", [r["target_frame"] for r in plan["threading"]] == PLAN_A)
    check("A 换框根数=4", m["moved_threads"] == 4, str(m["moved_threads"]))
    check("A 占框数=4", m["occupied_frames"] == 4, str(m["occupied_frames"]))
    check("A 排单提框预览正确", [e["frames"] for e in plan["lift_table"]] == TABLE_A)
    show_table("A 排单推算提综表（预览）", plan["lift_table"])

    # ---- 织工按单回报 -------------------------------------------------------
    st, rep = call("POST", f"/api/orders/{no_a}/reports",
                   {"reporter": "王师傅（演示）", "thread_frames": PLAN_A})
    check("按单实穿回报 200", st == 200, f"status={st} body={str(rep)[:200]}")
    if st == 200:
        check("回报匹配排单 matched_plan=true", rep["matched_plan"] is True)
        check("实穿提框表与期望一致", [e["frames"] for e in rep["lift_table"]] == TABLE_A)
        show_table("A 正式提综表（按实穿）", rep["lift_table"])
        rid = rep["report_id"]

        # 同样穿法重报
        st, rep2 = call("POST", f"/api/orders/{no_a}/reports", {"thread_frames": PLAN_A})
        check("同样穿法重报幂等返回原表",
              st == 200 and rep2.get("idempotent") is True and rep2.get("report_id") == rid
              and rep2["lift_table"] == rep["lift_table"])

        # 不合格：挪动固定线 0 号
        bad = list(PLAN_A); bad[0] = 2
        st, badrep = call("POST", f"/api/orders/{no_a}/reports", {"thread_frames": bad})
        check("挪固定线的实穿被拒 422 且说明原因",
              st == 422 and badrep.get("stage") == "report_validation"
              and any("固定线" in x for x in badrep.get("reasons", []))
              and "lift_table" not in badrep,
              "；".join(badrep.get("reasons", []))[:160])

        # 表已签发后报合法但不同的穿法 -> 另开单
        st, chg = call("POST", f"/api/orders/{no_a}/reports", {"thread_frames": SWAPPED})
        check("变更穿法被拦截 409 并指引另开单",
              st == 409 and chg.get("stage") == "threading_change"
              and "另开" in chg.get("reasons", [""])[0],
              chg.get("reasons", [""])[0][:160])

    # ---- 新单 B：min_frames -------------------------------------------------
    st, b = call("POST", "/api/orders", ORDER_B)
    check("开单 B 返回 201", st == 201, f"status={st} {str(b)[:200]}")
    if st == 201:
        mb = b["plan"]["metrics"]
        print(f"\n穿综单 B 单号：{b['order_no']} 目标：{b['objective_label']}")
        print(f"  换框根数={mb['moved_threads']}  占框数={mb['occupied_frames']}  "
              f"各框穿线={mb['frame_loads']}")
        for row in b["plan"]["threading"]:
            print(f"  #{row['thread_index']:>2}: {row['original_frame']} -> {row['target_frame']}"
                  f"{' [固定]' if row['fixed'] else (' [换框]' if row['moved'] else ' [留框]')}")
        show_table("B 提框预览", b["plan"]["lift_table"])
        check("B 目标注明为占框数最少", b["objective"] == "min_frames")
        check("B 占框数=4（H2 容量拆分）", mb["occupied_frames"] == 4, str(mb["occupied_frames"]))
        frame_ids_b = [x["frame"] for x in ORDER_B["frames"]]
        caps_b = [x["capacity"] for x in ORDER_B["frames"]]
        check("B 每框不超容量", all(
            mb["frame_loads"][str(f)] <= c for f, c in zip(frame_ids_b, caps_b)
        ))
        # B 第一次就报它自己的排单穿法，应成功发表
        st, rb = call("POST", f"/api/orders/{b['order_no']}/reports",
                      {"thread_frames": [r["target_frame"] for r in b["plan"]["threading"]]})
        check("B 按单回报合格并发表", st == 200 and rb.get("lift_table") is not None,
              str(rb)[:200])

    # ---- 无解单 C -----------------------------------------------------------
    st, c = call("POST", "/api/orders", ORDER_C)
    check("无解单 C 返回 422 planning", st == 422 and c.get("stage") == "planning",
          f"status={st}")
    if st == 422:
        print(f"\n无解单 C 单号：{c.get('order_no')}，原因：")
        for r in c.get("reasons", []):
            print(f"  - {r}")
        check("C 原因指明签名组数超过框数", any("框数不足" in r for r in c["reasons"]))
        st2, gc = call("GET", f"/api/orders/{c['order_no']}")
        check("C 已落库且状态 plan_failed", st2 == 200 and gc["status"] == "plan_failed"
              and gc["plan"] is None)
        st3, rc = call("POST", f"/api/orders/{c['order_no']}/reports",
                       {"thread_frames": [1] * 5})
        check("C 不允许回报（409）", st3 == 409)

    # ---- 存单列表 -----------------------------------------------------------
    st, lst = call("GET", "/api/orders?limit=20")
    check("GET /api/orders 返回存单列表", st == 200 and lst["count"] >= 3, f"count={lst.get('count')}")
    print(f"\n存单列表（最近 {lst.get('count')} 张）：")
    for o in lst.get("orders", [])[:10]:
        print(f"  {o['order_no']}  {o['status']:<11} 目标={o['objective']:<11} "
              f"换框={o.get('moved_threads')} 占框={o.get('occupied_frames')}  "
              f"提综表已发={o['table_issued']}  {o.get('title','')[:24]}")

    passed = sum(1 for _, ok, _ in CHECKS if ok)
    print(f"\n=== 演示自测结果：{passed}/{len(CHECKS)} 项通过 ===")
    for name, ok, detail in CHECKS:
        if not ok:
            print(f"  未通过：{name} {detail}")
    return 0 if passed == len(CHECKS) else 1


if __name__ == "__main__":
    sys.exit(main())
