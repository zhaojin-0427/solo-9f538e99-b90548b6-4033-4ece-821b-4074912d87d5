"""HTTP 请求/响应的数据模型与 OpenAPI 示例。"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .solver import LIMIT_FRAMES, LIMIT_THREADS, LIMIT_WEFT

# 一个可直接在 /docs 里 Try it out 的完整演示单：
# 12 根经线、8 纬、4 框；4 种升降规律各 3 根；
# 0 号与 8 号（1-based 第 1、10 根）为固定线。
DEMO_ORDER_PAYLOAD: dict = {
    "title": "秋冬斜纹换花纹打样（演示单 A·换框最少）",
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
    "note": "4 种升降规律：奇数纬组/偶数纬组/前4纬组/后4纬组",
}


class FrameSpecIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    frame: int = Field(ge=1, le=64, description="综框编号，从 1 开始；多张框单内不得重复")
    capacity: int = Field(ge=1, le=256, description="该框最多可穿的经线根数")


class ThreadIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    original_frame: int = Field(ge=1, le=64, description="该经线当前（原花纹）所在综框号")
    fixed: bool = Field(default=False, description="true=不能挪的固定线，排单与实穿都必须留在原框")
    name: Optional[str] = Field(default=None, max_length=64, description="经线名/编号备注")


class OrderCreate(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"example": DEMO_ORDER_PAYLOAD},
    )

    title: Optional[str] = Field(default=None, max_length=120, description="花纹/打样单名称")
    objective: Literal["min_moves", "min_frames"] = Field(
        default="min_moves",
        description="排单目标：min_moves=换框根数最少；min_frames=占框数最少",
    )
    thread_index_base: Literal[0, 1] = Field(
        default=0,
        description="lift_by_weft 中经线编号的基址：0=数组下标（默认，index 从 0 开始）；"
        "1=织工习惯的第 1 根起编号。threads 数组始终按顺序对应第 0..N-1 根经线。",
    )
    capacities: Optional[list[int]] = Field(
        default=None,
        max_length=LIMIT_FRAMES,
        description="各框容量，按顺序对应第 1..K 框；与 frames 二选一",
    )
    frames: Optional[list[FrameSpecIn]] = Field(
        default=None,
        max_length=LIMIT_FRAMES,
        description="显式框号+容量；与 capacities 二选一（最多 6 框）",
    )
    threads: list[ThreadIn] = Field(
        min_length=1,
        max_length=LIMIT_THREADS,
        description="经线清单，数组顺序即经线 index（第 0 根、第 1 根……），至多 24 根",
    )
    lift_by_weft: list[list[int]] = Field(
        min_length=1,
        max_length=LIMIT_WEFT,
        description="每一纬要提起的经线 index 列表；外层按纬序（第 0 项=第 1 纬），至多 16 纬",
    )
    note: Optional[str] = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def _check_frame_input(self) -> "OrderCreate":
        if (self.capacities is None) == (self.frames is None):
            raise ValueError("capacities 与 frames 必须且只能提供一个")
        if self.capacities is not None:
            if any(c < 1 for c in self.capacities):
                raise ValueError("capacities 中每个容量必须 >= 1")
        if self.frames is not None:
            nums = [f.frame for f in self.frames]
            if len(set(nums)) != len(nums):
                raise ValueError("frames 中的综框编号不得重复")
        return self


class PositionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    thread_index: int = Field(ge=0, le=LIMIT_THREADS - 1, description="经线 index（与开单 threads 顺序一致）")
    frame: int = Field(ge=1, le=64, description="织工实穿的综框号")


class ReportCreate(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "reporter": "织工·王师傅",
                "thread_frames": [1, 1, 1, 2, 2, 2, 3, 3, 3, 4, 4, 4],
                "note": "按排单逐根穿好",
            }
        },
    )

    thread_frames: Optional[list[int]] = Field(
        default=None,
        max_length=LIMIT_THREADS,
        description="实穿框号数组，与开单 threads 一一对应（长度=经线数）",
    )
    assignments: Optional[list[PositionIn]] = Field(
        default=None,
        max_length=LIMIT_THREADS,
        description="逐根实穿位置（thread_index+frame）；与 thread_frames 二选一",
    )
    reporter: Optional[str] = Field(default=None, max_length=64, description="报单织工/班组")
    note: Optional[str] = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def _check_report_shape(self) -> "ReportCreate":
        if (self.thread_frames is None) == (self.assignments is None):
            raise ValueError("thread_frames 与 assignments 必须且只能提供一个")
        return self
