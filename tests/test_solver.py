"""求解器与规则校验的单元/性质测试。

运行：.venv/bin/python -m pytest tests/ -q
"""

from __future__ import annotations

import itertools
import random

import pytest

from app import solver
from app.solver import PlanInput, PlanError, validate_assignment


# ---------------------------------------------------------------------------
# 固定演示单 A（与 app.schemas.DEMO_ORDER_PAYLOAD 一致）
# ---------------------------------------------------------------------------

DEMO_LIFTS = [
    [0, 1, 2, 6, 7, 8],
    [3, 4, 5, 6, 7, 8],
    [0, 1, 2, 6, 7, 8],
    [3, 4, 5, 6, 7, 8],
    [0, 1, 2, 9, 10, 11],
    [3, 4, 5, 9, 10, 11],
    [0, 1, 2, 9, 10, 11],
    [3, 4, 5, 9, 10, 11],
]
DEMO_ORIG = [1, 1, 2, 2, 2, 3, 3, 3, 4, 4, 4, 2]
DEMO_FIXED = [True, False, False, False, False, False, False, False, False, True, False, False]
DEMO_CAPS = [3, 6, 6, 6]
EXPECTED_ASSIGN = [1, 1, 1, 2, 2, 2, 3, 3, 3, 4, 4, 4]
EXPECTED_TABLE_FRAMES = [
    [1, 3], [2, 3], [1, 3], [2, 3],
    [1, 4], [2, 4], [1, 4], [2, 4],
]


def demo_input(objective: str = "min_moves") -> PlanInput:
    return PlanInput(
        n_threads=12,
        n_wefts=8,
        lifts=[list(w) for w in DEMO_LIFTS],
        frame_ids=[1, 2, 3, 4],
        capacities=list(DEMO_CAPS),
        original_frames=list(DEMO_ORIG),
        fixed=list(DEMO_FIXED),
        objective=objective,
        names=[f"经纱{i+1:02d}" for i in range(12)],
        title="演示单A",
    )


def test_demo_a_min_moves_exact():
    res = solver.solve(demo_input("min_moves"))
    assert res.assignment == EXPECTED_ASSIGN
    assert res.moved_threads == 4
    assert res.occupied_frames == 4
    assert res.objective_label == "换框根数最少"
    assert [row["moved"] for row in res.threading] == [
        False, False, True, False, False, True, False, False, True, False, False, True
    ]
    assert [entry["frames"] for entry in res.lift_table] == EXPECTED_TABLE_FRAMES
    # 每纬提框反推的经线集合必须与录入花纹完全一致
    for w, entry in enumerate(res.lift_table):
        lifted_by_frames = sorted(
            i for i, f in enumerate(res.assignment) if f in entry["frames"]
        )
        assert lifted_by_frames == sorted(DEMO_LIFTS[w])


def test_demo_a_min_frames_same_when_t_equals_k():
    res = solver.solve(demo_input("min_frames"))
    assert res.occupied_frames == 4  # 4 种签名至少要 4 框
    assert res.moved_threads == 4
    assert res.assignment == EXPECTED_ASSIGN
    assert res.objective_label == "占框数最少"


def test_demo_a_swap_legal_report_changes_frame_table():
    """把 G1/G2 两组的框号对调（固定线所在 1、4 框不动）是合法变更穿法。"""
    inp = demo_input()
    swapped = [1, 1, 1, 3, 3, 3, 2, 2, 2, 4, 4, 4]
    v = validate_assignment(inp, swapped)
    assert v.ok, v.errors
    assert [e["frames"] for e in v.lift_table] == [
        [1, 2], [2, 3], [1, 2], [2, 3],
        [1, 4], [3, 4], [1, 4], [3, 4],
    ]
    assert v.metrics["moved_threads"] == 7  # 第3/4/5/7/8/9/12 根相对原框换了框


# ---------------------------------------------------------------------------
# 规则校验的负面用例
# ---------------------------------------------------------------------------

def test_report_rejects_moving_fixed_thread():
    inp = demo_input()
    bad = list(EXPECTED_ASSIGN)
    bad[0] = 2  # 0 号是固定线，原框 1
    v = validate_assignment(inp, bad)
    assert not v.ok
    assert any("固定线" in e and "第1根" in e for e in v.errors)
    assert v.lift_table is None


def test_report_rejects_capacity_overflow():
    inp = demo_input()
    bad = list(EXPECTED_ASSIGN)
    # 把 1 号也塞进 1 框（1 框容量 3，现有 0/1/2 共 3 根）-> 4 根超容
    bad[1] = 1  # 本来就是 1；改为把 3 号塞入 1 框
    bad[3] = 1
    v = validate_assignment(inp, bad)
    assert not v.ok
    assert any("容量" in e and "第 1 框" in e for e in v.errors)


def test_report_rejects_signature_mixing():
    inp = demo_input()
    bad = list(EXPECTED_ASSIGN)
    bad[2] = 2  # 2 号属 G0（奇纬），塞进 G1 所在的 2 框（偶纬）
    v = validate_assignment(inp, bad)
    assert not v.ok
    assert any("升降规律不一致" in e and "第 2 框" in e for e in v.errors)


def test_report_rejects_bad_frame_and_length():
    inp = demo_input()
    v = validate_assignment(inp, [1, 2, 3])
    assert not v.ok and any("长度" in e for e in v.errors)
    v2 = validate_assignment(inp, [9] * 12)
    assert not v2.ok and any("无效" in e for e in v2.errors)


# ---------------------------------------------------------------------------
# 无解场景
# ---------------------------------------------------------------------------

def test_infeasible_more_signatures_than_frames():
    # 5 根线各自有不同的 3 纬升降签名（3 纬可表达 8 种签名），只有 4 框
    n, m, k = 5, 3, 4
    sigs = [(1, 0, 0), (0, 1, 0), (0, 0, 1), (1, 1, 0), (1, 0, 1)]
    lifts = [sorted(i for i, s in enumerate(sigs) if s[w]) for w in range(m)]
    inp = PlanInput(
        n_threads=n, n_wefts=m, lifts=lifts,
        frame_ids=[1, 2, 3, 4], capacities=[n] * k,
        original_frames=[1] * n, fixed=[False] * n,
    )
    with pytest.raises(PlanError) as ei:
        solver.solve(inp)
    assert any("不同的逐纬升降规律" in r and "框数不足" in r for r in ei.value.reasons)


def test_infeasible_fixed_conflict_same_frame():
    # 1 框上两根固定线签名不同 -> 无解
    lifts = [[0], [1]]
    inp = PlanInput(
        n_threads=2, n_wefts=2, lifts=lifts,
        frame_ids=[1, 2], capacities=[4, 4],
        original_frames=[1, 1], fixed=[True, True],
    )
    with pytest.raises(PlanError) as ei:
        solver.solve(inp)
    assert any("固定线" in r and "冲突无解" in r for r in ei.value.reasons)


def test_infeasible_total_capacity():
    inp = PlanInput(
        n_threads=6, n_wefts=1, lifts=[[0, 1, 2, 3, 4, 5]],
        frame_ids=[1], capacities=[2],
        original_frames=[1] * 6, fixed=[False] * 6,
    )
    with pytest.raises(PlanError) as ei:
        solver.solve(inp)
    assert any("容量合计" in r for r in ei.value.reasons)


# ---------------------------------------------------------------------------
# 与暴力枚举对拍：随机小实例上验证两个目标的全局最优性
# ---------------------------------------------------------------------------

def _brute_optimum(inp: PlanInput, objective: str):
    """枚举 K^N 种框分配，用同一套硬规则过滤，返回最优指标键。"""
    best = None
    for combo in itertools.product(inp.frame_ids, repeat=inp.n_threads):
        assign = list(combo)
        v = validate_assignment(inp, assign)
        if not v.ok:
            continue
        met = v.metrics
        if objective == "min_moves":
            key = (met["moved_threads"], met["occupied_frames"], tuple(assign))
        else:
            key = (met["occupied_frames"], met["moved_threads"], tuple(assign))
        if best is None or key < best:
            best = key
    return best


@pytest.mark.parametrize("seed", range(40))
@pytest.mark.parametrize("objective", ["min_moves", "min_frames"])
def test_solver_matches_brute_force(seed, objective):
    rng = random.Random(1000 + seed)
    n = rng.randint(1, 7)
    m = rng.randint(1, 4)
    k = rng.randint(1, 4)
    frame_ids = list(range(1, k + 1))

    # 随机签名（可能出现 T>K 的无解实例）
    sigs = [tuple(rng.randint(0, 1) for _ in range(m)) for _ in range(n)]
    lifts = [sorted(i for i, s in enumerate(sigs) if s[w] == 1) for w in range(m)]

    capacities = [rng.randint(1, max(1, n)) for _ in range(k)]
    # 偶尔给紧容量
    if seed % 3 == 0:
        capacities = [rng.randint(1, 2) for _ in range(k)]
    original = [rng.choice(frame_ids) for _ in range(n)]
    fixed = [rng.random() < 0.3 for _ in range(n)]
    # 偶尔制造同框固定冲突（交给求解器报无解）

    inp = PlanInput(
        n_threads=n, n_wefts=m, lifts=lifts,
        frame_ids=frame_ids, capacities=capacities,
        original_frames=original, fixed=fixed, objective=objective,
    )
    brute = _brute_optimum(inp, objective)

    if brute is None:
        with pytest.raises(PlanError):
            solver.solve(inp)
        return

    res = solver.solve(inp)
    # 求解产物自身必须合法
    v = validate_assignment(inp, res.assignment)
    assert v.ok, v.errors
    if objective == "min_moves":
        got = (res.moved_threads, res.occupied_frames)
        want = (brute[0], brute[1])
    else:
        got = (res.occupied_frames, res.moved_threads)
        want = (brute[0], brute[1])
    assert got == want, f"seed={seed} obj={objective} got={got} want={want}\ninp={inp}"


def test_hash_stable_and_distinct():
    assert solver.hash_assignment([1, 1, 2]) == solver.hash_assignment([1, 1, 2])
    assert solver.hash_assignment([1, 1, 2]) != solver.hash_assignment([1, 2, 1])
