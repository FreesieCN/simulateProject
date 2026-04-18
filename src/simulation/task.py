"""
任务数据结构
"""
from dataclasses import dataclass, field
from enum import Enum, auto


class TaskType(Enum):
    INBOUND  = auto()   # 入库：作业区 → 立体库
    OUTBOUND = auto()   # 出库：立体库 → 作业区


@dataclass
class Task:
    task_id:    int
    task_type:  TaskType
    src_station: int        # 取货站台编号
    dst_station: int        # 卸货站台编号
    area:        str        # 所属作业区 ('A1','A2','A3')
    created_at:  float = 0.0  # 任务创建仿真时间 (s)
    started_at:  float = 0.0  # 小车开始执行时间 (s)
    finished_at: float = 0.0  # 任务完成时间 (s)
    vehicle_id:  int   = -1   # 执行本任务的小车编号

    @property
    def wait_time(self) -> float:
        return self.started_at - self.created_at

    @property
    def cycle_time(self) -> float:
        return self.finished_at - self.created_at
