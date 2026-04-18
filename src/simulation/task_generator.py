"""
任务生成器
按 PDF 案例规定的分布（作业区1:2:3 = 2:1:1，出/入库比 1:1）随机生成任务
"""
import random
from .task import Task, TaskType
from track.layout import (
    STATION_INFO, INBOUND_ONLY, OUTBOUND_ONLY, DUAL,
    AREA_TASK_RATIO,
)


class TaskGenerator:
    """
    生成一批仿真任务

    Parameters
    ----------
    total_tasks : int
        任务总数
    seed : int
        随机种子（复现性）
    """

    def __init__(self, total_tasks: int = 200, seed: int = 42):
        self.total_tasks = total_tasks
        self.rng = random.Random(seed)
        self._task_counter = 0

        # 按区域预建站台列表
        self._area_inbound  = {}   # area → 可入库站台列表
        self._area_outbound = {}   # area → 可出库站台列表

        wh_inbound  = []
        wh_outbound = []
        for sid, info in STATION_INFO.items():
            area = info['area']
            func = info['func']
            if area in ('A1', 'A2', 'A3'):
                # 作业区只作为"来源/目的地"
                if func in (INBOUND_ONLY, DUAL):
                    self._area_inbound.setdefault(area, []).append(sid)
                if func in (OUTBOUND_ONLY, DUAL):
                    self._area_outbound.setdefault(area, []).append(sid)
            else:
                # 立体库区
                if func in (INBOUND_ONLY, DUAL):
                    wh_inbound.append(sid)
                if func in (OUTBOUND_ONLY, DUAL):
                    wh_outbound.append(sid)

        self._wh_inbound  = wh_inbound
        self._wh_outbound = wh_outbound

    def generate(self) -> list[Task]:
        """生成完整任务列表（乱序，仿真时按 created_at 排队）"""
        tasks = []

        # 按面积比例分配任务数
        n_tasks = self.total_tasks
        n_a1 = int(n_tasks * AREA_TASK_RATIO['A1'])
        n_a2 = int(n_tasks * AREA_TASK_RATIO['A2'])
        n_a3 = n_tasks - n_a1 - n_a2

        for area, n in [('A1', n_a1), ('A2', n_a2), ('A3', n_a3)]:
            for _ in range(n):
                tasks.append(self._random_task(area))

        self.rng.shuffle(tasks)
        return tasks

    def _random_task(self, area: str) -> Task:
        self._task_counter += 1
        # 出库/入库 各50%
        if self.rng.random() < 0.5:
            # 入库：作业区站台 → 立体库
            src = self.rng.choice(self._area_inbound.get(area, list(STATION_INFO.keys())))
            dst = self.rng.choice(self._wh_inbound)
            ttype = TaskType.INBOUND
        else:
            # 出库：立体库 → 作业区站台
            src = self.rng.choice(self._wh_outbound)
            dst = self.rng.choice(self._area_outbound.get(area, list(STATION_INFO.keys())))
            ttype = TaskType.OUTBOUND

        return Task(
            task_id=self._task_counter,
            task_type=ttype,
            src_station=src,
            dst_station=dst,
            area=area,
        )
