"""穿综单核心域逻辑：花纹升降规律分组、精确排单、实穿校验、提综表推导。

业务规则（来自任务说明）：
1. 新花纹逐纬给出每纬要提起的经线（至多 24 根经线、16 纬）。
2. 每根经线有原综框；不能挪的线（固定线）必须留在原框。
3. 同框的线每纬必须一起升降 —— 因此同一综框上的所有经线，其“逐纬升降签名”
   必须完全相同；签名不同的经线绝不能同框。
4. 每个综框穿线数不得超过该框容量；综框至多 6 个。
5. 排单目标二选一：
   - min_moves ：换框根数（目标框 != 原框的经线数）最少；
   - min_frames：占框数（至少穿了一根线的框数）最少。
   主目标最优后，用另一指标做确定性 tie-break。

规模很小（N<=24, K<=6，且可行时不同签名组数 T<=K<=6），
采用“框 -> 签名组”的标签枚举 (T+1)^K <= 7^6，再对每个标签做
分组子集枚举与容量/换框最优分配，保证两个目标都是全局精确最优。
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from typing import Any

LIMIT_THREADS = 24
LIMIT_WEFT = 16
LIMIT_FRAMES = 6

OBJECTIVE_MIN_MOVES = "min_moves"
OBJECTIVE_MIN_FRAMES = "min_frames"
OBJECTIVES = (OBJECTIVE_MIN_MOVES, OBJECTIVE_MIN_FRAMES)
OBJECTIVE_LABELS: dict[str, str] = {
    OBJECTIVE_MIN_MOVES: "换框根数最少",
    OBJECTIVE_MIN_FRAMES: "占框数最少",
}


class InputError(ValueError):
    """输入数据本身不符合录入约束。"""

    def __init__(self, reasons: list[str]):
        super().__init__("; ".join(reasons))
        self.reasons = reasons


class PlanError(Exception):
    """排不出可行方案。"""

    def __init__(self, reasons: list[str]):
        super().__init__("; ".join(reasons))
        self.reasons = reasons


@dataclass
class PlanInput:
    """归一化后的排单输入。所有框号均为 1-based 的真实框号。"""

    n_threads: int
    n_wefts: int
    #: lifts[w] = 第 w 纬（0-based）要提起的经线 index 列表（0-based，已去重排序）
    lifts: list[list[int]]
    #: 综框编号（1..K 或调用方显式给出的编号），长度 K
    frame_ids: list[int]
    #: 与 frame_ids 对齐的各框容量
    capacities: list[int]
    #: 每根经线（按数组顺序即 index）的原框号
    original_frames: list[int]
    #: 每根经线是否为不能挪的固定线
    fixed: list[bool]
    objective: str = OBJECTIVE_MIN_MOVES
    names: list[str | None] = field(default_factory=list)
    title: str | None = None

    @property
    def frame_count(self) -> int:
        return len(self.frame_ids)

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "objective": self.objective,
            "thread_count": self.n_threads,
            "weft_count": self.n_wefts,
            "lift_by_weft": [list(w) for w in self.lifts],
            "frame_ids": list(self.frame_ids),
            "capacities": list(self.capacities),
            "threads": [
                {
                    "original_frame": self.original_frames[i],
                    "fixed": bool(self.fixed[i]),
                    "name": self.names[i] if i < len(self.names) else None,
                }
                for i in range(self.n_threads)
            ],
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "PlanInput":
        threads = d["threads"]
        return cls(
            n_threads=d["thread_count"],
            n_wefts=d["weft_count"],
            lifts=[list(w) for w in d["lift_by_weft"]],
            frame_ids=list(d["frame_ids"]),
            capacities=list(d["capacities"]),
            original_frames=[t["original_frame"] for t in threads],
            fixed=[bool(t["fixed"]) for t in threads],
            objective=d.get("objective", OBJECTIVE_MIN_MOVES),
            names=[t.get("name") for t in threads],
            title=d.get("title"),
        )


@dataclass
class Validation:
    ok: bool
    errors: list[str]
    assignment: list[int]
    metrics: dict[str, Any]
    lift_table: list[dict[str, Any]] | None


# ---------------------------------------------------------------------------
# 签名 / 提综表 / 指标
# ---------------------------------------------------------------------------

def build_signatures(inp: PlanInput) -> tuple[list[tuple[int, ...]], list[set[int]]]:
    """返回每根经线的逐纬升降签名，以及每纬被提起经线集合。"""
    lifted_sets = [set(w) for w in inp.lifts]
    signatures: list[tuple[int, ...]] = []
    for i in range(inp.n_threads):
        signatures.append(tuple(1 if i in ws else 0 for ws in lifted_sets))
    return signatures, lifted_sets


def compute_metrics(inp: PlanInput, assignment: list[int]) -> dict[str, Any]:
    loads = {fid: 0 for fid in inp.frame_ids}
    for frame in assignment:
        if frame in loads:
            loads[frame] += 1
    comparable = min(inp.n_threads, len(assignment))
    moved_indices = [
        i
        for i in range(comparable)
        if assignment[i] != inp.original_frames[i]
    ]
    return {
        "total_threads": inp.n_threads,
        "moved_threads": len(moved_indices),
        "occupied_frames": sum(1 for v in loads.values() if v > 0),
        "frame_loads": {str(fid): loads[fid] for fid in inp.frame_ids},
        "moved_thread_indices": moved_indices,
    }


def derive_lift_table(inp: PlanInput, assignment: list[int]) -> list[dict[str, Any]]:
    """按实穿（或排单）穿法推导每纬要提的框。

    前提：assignment 通过 validate_assignment（同框签名一致）。此时
    “某纬提起经线所属的框集合”就是该纬必须一起提起的综框集合。
    """
    table: list[dict[str, Any]] = []
    for w in range(inp.n_wefts):
        lifted_idx = sorted(inp.lifts[w])
        frames = sorted({assignment[i] for i in lifted_idx})
        table.append(
            {
                "weft": w + 1,
                "frames": frames,
                "lifted_thread_indices": lifted_idx,
                "lifted_threads": [i + 1 for i in lifted_idx],
            }
        )
    return table


def validate_assignment(inp: PlanInput, assignment: list[int]) -> Validation:
    """校验一份实穿位置是否满足全部穿线规则，返回结构化结果。"""
    errors: list[str] = []
    n = inp.n_threads
    valid_frame_set = set(inp.frame_ids)

    def label(i: int) -> str:
        name = inp.names[i] if i < len(inp.names) and inp.names[i] else None
        return f"第{i + 1}根经线" + (f"（{name}）" if name else "")

    if not isinstance(assignment, list):
        return Validation(
            ok=False,
            errors=["实穿位置必须是与经线一一对应的框号数组"],
            assignment=[],
            metrics=compute_metrics(inp, []),
            lift_table=None,
        )
    if len(assignment) != n:
        errors.append(
            f"实穿位置长度为 {len(assignment)}，应与经线数 {n} 一致（每根经线报一个实穿框号）"
        )

    for i, frame in enumerate(assignment):
        if isinstance(frame, bool) or not isinstance(frame, int) or frame not in valid_frame_set:
            errors.append(
                f"{label(i)}（index={i}）所报框号 {frame!r} 无效，"
                f"合法框号为 {sorted(valid_frame_set)}"
            )

    # 固定线必须留在原框
    for i in range(min(n, len(assignment))):
        frame = assignment[i]
        if isinstance(frame, int) and frame in valid_frame_set:
            if inp.fixed[i] and frame != inp.original_frames[i]:
                errors.append(
                    f"{label(i)}是不能挪的固定线，原在第 {inp.original_frames[i]} 框，"
                    f"实穿却在第 {frame} 框；固定线必须留在原框"
                )

    # 容量
    loads = {fid: 0 for fid in inp.frame_ids}
    for frame in assignment:
        if isinstance(frame, int) and frame in loads:
            loads[frame] += 1
    for fid, cap in zip(inp.frame_ids, inp.capacities):
        if loads[fid] > cap:
            errors.append(
                f"第 {fid} 框实穿 {loads[fid]} 根经线，超过该框容量 {cap} 根"
            )

    # 同框线每纬一起升降：同框经线签名必须一致
    signatures, _ = build_signatures(inp)
    members_by_frame: dict[int, list[int]] = {}
    for i, frame in enumerate(assignment):
        if isinstance(frame, int) and frame in valid_frame_set and i < n:
            members_by_frame.setdefault(frame, []).append(i)
    for fid, members in sorted(members_by_frame.items()):
        base_sig = signatures[members[0]]
        bad = [i for i in members if signatures[i] != base_sig]
        if bad:
            diff_wefts: list[int] = []
            for w in range(inp.n_wefts):
                bits = {signatures[i][w] for i in members}
                if len(bits) > 1:
                    diff_wefts.append(w + 1)
            show = "、".join(f"第{i + 1}根" for i in members[:6])
            more = f" 等{len(members)}根" if len(members) > 6 else ""
            errors.append(
                f"第 {fid} 框上的 {show}{more} 升降规律不一致"
                f"（在第 {','.join(map(str, diff_wefts[:8]))} 纬有提/不提分歧）；"
                f"同框的线每纬必须一起升降，规律不同的经线不能同框"
            )

    metrics = compute_metrics(inp, assignment)
    ok = not errors
    table = derive_lift_table(inp, assignment) if ok else None
    return Validation(ok=ok, errors=errors, assignment=list(assignment), metrics=metrics, lift_table=table)


# ---------------------------------------------------------------------------
# 精确排单
# ---------------------------------------------------------------------------

@dataclass
class _Group:
    gid: int
    signature: tuple[int, ...]
    members: list[int]
    pinned: dict[int, int]  # 框号 -> 该框上属于本组的固定线数


@dataclass
class _SubsetOption:
    frames: tuple[int, ...]
    moves: int
    zero: dict[int, int]


def _preflight(inp: PlanInput, signatures: list[tuple[int, ...]], gid_of: list[int]) -> list[str]:
    reasons: list[str] = []
    k = inp.frame_count

    if inp.n_threads < 1:
        reasons.append("经线数至少为 1")
    if inp.n_wefts < 1:
        reasons.append("纬数至少为 1")
    if inp.n_threads > LIMIT_THREADS:
        reasons.append(f"经线至多 {LIMIT_THREADS} 根，当前 {inp.n_threads} 根")
    if inp.n_wefts > LIMIT_WEFT:
        reasons.append(f"纬数至多 {LIMIT_WEFT}，当前 {inp.n_wefts} 纬")
    if k > LIMIT_FRAMES:
        reasons.append(f"综框至多 {LIMIT_FRAMES} 个，当前 {k} 个")

    valid_frames = set(inp.frame_ids)
    for i, orig in enumerate(inp.original_frames):
        if orig not in valid_frames:
            reasons.append(f"第{i + 1}根经线的原框号 {orig} 不在录入框号 {sorted(valid_frames)} 中")

    total_cap = sum(inp.capacities)
    if total_cap < inp.n_threads:
        reasons.append(
            f"各框容量合计 {total_cap} 根，小于经线总数 {inp.n_threads} 根，总容量不足"
        )

    # 同一原框上的固定线若签名不同 -> 物理上不可能
    fixed_on_frame: dict[int, list[int]] = {}
    for i in range(inp.n_threads):
        if inp.fixed[i]:
            fixed_on_frame.setdefault(inp.original_frames[i], []).append(i)
    for fid, ids in sorted(fixed_on_frame.items()):
        gids = {gid_of[i] for i in ids if i < len(gid_of)}
        if len(gids) > 1:
            labels = "、".join(f"第{i + 1}根" for i in ids)
            reasons.append(
                f"第 {fid} 框上的固定线 {labels} 属于不同的逐纬升降规律；"
                f"固定线不能挪框而同框又必须同升降，冲突无解"
            )
        cap = inp.capacities[inp.frame_ids.index(fid)] if fid in valid_frames else None
        if cap is not None and len(ids) > cap:
            reasons.append(
                f"第 {fid} 框有 {len(ids)} 根固定线，已超过该框容量 {cap} 根"
            )

    t = len(set(signatures))
    if t > k:
        reasons.append(
            f"新花纹共有 {t} 种不同的逐纬升降规律；同框线必须同规律，"
            f"每种规律至少占用一个框，而只有 {k} 个综框，框数不足（至少需要 {t} 框）"
        )
    return reasons


def _evaluate_subset(
    inp: PlanInput, group: _Group, chosen: tuple[int, ...]
) -> _SubsetOption | None:
    """评估某组使用 chosen 这些框（含必须保留固定线的 P 框）时的最少换框数。"""
    cap_of = {fid: cap for fid, cap in zip(inp.frame_ids, inp.capacities)}
    chosen_set = set(chosen)
    for p in group.pinned:
        if p not in chosen_set:
            return None

    fixed_total = sum(group.pinned.values())
    nonfixed = len(group.members) - fixed_total

    residual: dict[int, int] = {}
    for fid in chosen:
        used_by_fixed = group.pinned.get(fid, 0)
        residual[fid] = cap_of[fid] - used_by_fixed
        if residual[fid] < 0:
            return None
    if sum(residual.values()) < nonfixed:
        return None

    # 每根非固定线只有“留在原框”这一种零换框机会；按原框汇总可零换框的线数。
    stay_candidates: dict[int, int] = {}
    for i in group.members:
        if not inp.fixed[i]:
            o = inp.original_frames[i]
            if o in chosen_set:
                stay_candidates[o] = stay_candidates.get(o, 0) + 1

    zero: dict[int, int] = {}
    max_stay = 0
    for fid in chosen:
        z = min(residual[fid], stay_candidates.get(fid, 0))
        zero[fid] = z
        max_stay += z
    moves = nonfixed - max_stay
    return _SubsetOption(frames=tuple(sorted(chosen)), moves=moves, zero=zero)


def _materialize_group(
    inp: PlanInput, group: _Group, opt: _SubsetOption, assignment: list[int]
) -> None:
    """按最优子集选项生成该组每根线的具体目标框（确定性填充）。"""
    # 固定线直接回原框
    for i in group.members:
        if inp.fixed[i]:
            assignment[i] = inp.original_frames[i]

    cap_of = {fid: cap for fid, cap in zip(inp.frame_ids, inp.capacities)}
    residual = {
        fid: cap_of[fid] - group.pinned.get(fid, 0) - opt.zero.get(fid, 0)
        for fid in opt.frames
    }

    # 零换框：原框恰为所选框的非固定线，优先留下（按经线序号取前 z 根）
    buckets: dict[int, list[int]] = {}
    for i in sorted(group.members):
        if not inp.fixed[i]:
            o = inp.original_frames[i]
            if o in opt.frames:
                buckets.setdefault(o, []).append(i)
    for fid in sorted(opt.frames):
        z = opt.zero.get(fid, 0)
        for i in buckets.get(fid, [])[:z]:
            assignment[i] = fid

    # 其余必须换框的线，按框号、经线序号确定性地填入剩余容量
    remaining = [i for i in sorted(group.members) if assignment[i] == 0]
    for i in remaining:
        for fid in sorted(opt.frames):
            if residual.get(fid, 0) > 0:
                assignment[i] = fid
                residual[fid] -= 1
                break
        else:  # pragma: no cover - 可行性已在评估时保证
            raise PlanError([f"内部错误：升降组 {group.gid} 容量分配失败"])


def solve(inp: PlanInput) -> PlanResult:
    """求全局最优穿法。返回 PlanResult；无解抛 PlanError(reasons)。"""
    if inp.objective not in OBJECTIVES:
        raise InputError([f"未知目标 {inp.objective!r}，可选 {OBJECTIVES}"])

    signatures, _ = build_signatures(inp)
    sig_to_gid: dict[tuple[int, ...], int] = {}
    groups: list[_Group] = []
    gid_of_thread: list[int] = []
    for i, sig in enumerate(signatures):
        if sig not in sig_to_gid:
            gid = len(groups)
            sig_to_gid[sig] = gid
            groups.append(_Group(gid=gid, signature=sig, members=[], pinned={}))
        gid = sig_to_gid[sig]
        gid_of_thread.append(gid)
        groups[gid].members.append(i)

    # 固定线计入所属组的 pinned
    for i in range(inp.n_threads):
        if inp.fixed[i]:
            g = groups[gid_of_thread[i]]
            fid = inp.original_frames[i]
            g.pinned[fid] = g.pinned.get(fid, 0) + 1

    pre = _preflight(inp, signatures, gid_of_thread)
    if pre:
        raise PlanError(pre)

    k = inp.frame_count
    t = len(groups)
    frame_numbers = list(inp.frame_ids)

    best_key: tuple[Any, ...] | None = None
    best_assignment: list[int] | None = None

    # 标签编码：0 = 该框空；code g+1 = 该框承载第 g 个签名组
    for labeling in itertools.product(range(t + 1), repeat=k):
        label_gid: list[int | None] = [
            None if code == 0 else code - 1 for code in labeling
        ]

        # 固定线所在框的标签必须等于其签名组
        pin_ok = True
        for i in range(inp.n_threads):
            if inp.fixed[i]:
                if label_gid[inp.frame_ids.index(inp.original_frames[i])] != gid_of_thread[i]:
                    pin_ok = False
                    break
        if not pin_ok:
            continue

        frames_of_group: list[list[int]] = [[] for _ in range(t)]
        for pos, gid in enumerate(label_gid):
            if gid is not None:
                frames_of_group[gid].append(frame_numbers[pos])
        if any(not frames_of_group[g] for g in range(t)):
            # 每个签名组至少要有一个框承载
            continue

        # 每组在其被分配的框中选实际使用子集，按本次目标取组内最优
        choices: list[_SubsetOption] = []
        feasible = True
        for g, group in enumerate(groups):
            f_list = frames_of_group[g]
            pinned = tuple(sorted(group.pinned))
            if any(p not in f_list for p in pinned):
                feasible = False
                break
            optional = [f for f in f_list if f not in group.pinned]
            local_best: _SubsetOption | None = None
            local_key: tuple[Any, ...] | None = None
            for mask in range(1 << len(optional)):
                chosen = tuple(
                    sorted(
                        list(pinned)
                        + [optional[b] for b in range(len(optional)) if (mask >> b) & 1]
                    )
                )
                opt = _evaluate_subset(inp, group, chosen)
                if opt is None:
                    continue
                if inp.objective == OBJECTIVE_MIN_MOVES:
                    key = (opt.moves, len(opt.frames), opt.frames)
                else:
                    key = (len(opt.frames), opt.moves, opt.frames)
                if local_key is None or key < local_key:
                    local_key = key
                    local_best = opt
            if local_best is None:
                feasible = False
                break
            choices.append(local_best)

        if not feasible:
            continue

        assignment = [0] * inp.n_threads
        for g, group in enumerate(groups):
            _materialize_group(inp, group, choices[g], assignment)

        # 防御性复核：枚举产物必须满足全部硬规则
        check = validate_assignment(inp, assignment)
        if not check.ok:
            continue

        metrics = check.metrics
        assign_tuple = tuple(assignment)
        if inp.objective == OBJECTIVE_MIN_MOVES:
            key = (metrics["moved_threads"], metrics["occupied_frames"], assign_tuple)
        else:
            key = (metrics["occupied_frames"], metrics["moved_threads"], assign_tuple)

        if best_key is None or key < best_key:
            best_key = key
            best_assignment = list(assignment)

    if best_assignment is None:
        raise PlanError(
            [
                "在固定线位置、各框容量与“同框同升降”约束下，枚举全部框分配仍无可行穿法；"
                "请放宽容量、减少固定线或增加综框后重开单"
            ]
        )

    metrics = compute_metrics(inp, best_assignment)
    lift_table = derive_lift_table(inp, best_assignment)
    threading_rows = [
        {
            "thread_index": i,
            "thread_no": i + 1,
            "name": inp.names[i] if i < len(inp.names) and inp.names[i] else None,
            "original_frame": inp.original_frames[i],
            "fixed": bool(inp.fixed[i]),
            "target_frame": best_assignment[i],
            "moved": best_assignment[i] != inp.original_frames[i],
        }
        for i in range(inp.n_threads)
    ]
    group_info = [
        {
            "group": g.gid,
            "weft_signature": list(g.signature),
            "threads": list(g.members),
            "thread_nos": [i + 1 for i in g.members],
            "signature_wefts": [w + 1 for w in range(inp.n_wefts) if g.signature[w] == 1],
        }
        for g in groups
    ]

    return PlanResult(
        assignment=best_assignment,
        objective=inp.objective,
        objective_label=OBJECTIVE_LABELS[inp.objective],
        moved_threads=metrics["moved_threads"],
        occupied_frames=metrics["occupied_frames"],
        metrics=metrics,
        lift_table=lift_table,
        threading=threading_rows,
        signature_groups=group_info,
    )


@dataclass
class PlanResult:
    assignment: list[int]
    objective: str
    objective_label: str
    moved_threads: int
    occupied_frames: int
    metrics: dict[str, Any]
    lift_table: list[dict[str, Any]]
    threading: list[dict[str, Any]]
    signature_groups: list[dict[str, Any]]


def hash_assignment(assignment: list[int]) -> str:
    """穿法内容指纹：同样穿法重报时据此取原表。"""
    import hashlib
    import json

    payload = json.dumps(list(assignment), separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
