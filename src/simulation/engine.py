"""
仿真引擎（SimPy 离散事件）

设计要点：
  1. 每台小车是一个独立的 SimPy Process
  2. 调度器持有任务队列，空闲小车主动请求任务
  3. 小车在两节点间的行驶用 env.timeout(travel_time) 模拟
  4. 站台占用用 SimPy.Resource 控制并发（容量=1）
  5. 指标实时收集：每完成一个任务记录时间戳
"""
import simpy
import math
from dataclasses import dataclass, field
from collections import deque

from track.graph import TrackGraph, build_track
from track.layout import (
    STATION_INFO, PICK_TIME_A1, PICK_TIME_A2A3,
    SPEED_PALLET, TRACK_SWITCH_TIME,
)
from track.graph import NODE_RIGHT_CURVE_END
from .task import Task, TaskType
from .task_generator import TaskGenerator


# ── 仿真统计 ────────────────────────────────────────────────
@dataclass
class SimMetrics:
    completed_tasks: int = 0
    total_wait_time: float = 0.0
    total_cycle_time: float = 0.0
    congestion_events: int = 0
    vehicle_busy_time: dict = field(default_factory=dict)
    vehicle_idle_time: dict = field(default_factory=dict)
    throughput_log: list = field(default_factory=list)   # (sim_time, completed)
    task_log: list = field(default_factory=list)          # ["任务x，y号车，src→dst，已完成"]

    def throughput_per_hour(self, sim_duration: float) -> float:
        if sim_duration <= 0:
            return 0.0
        return self.completed_tasks / (sim_duration / 3600.0)

    def avg_wait(self) -> float:
        if self.completed_tasks == 0:
            return 0.0
        return self.total_wait_time / self.completed_tasks

    def avg_cycle(self) -> float:
        if self.completed_tasks == 0:
            return 0.0
        return self.total_cycle_time / self.completed_tasks


# ── 小车进程 ────────────────────────────────────────────────
class Vehicle:
    def __init__(self, vid: int, env: simpy.Environment,
                 track: TrackGraph, scheduler, metrics: SimMetrics,
                 state_log: list):
        self.vid       = vid
        self.env       = env
        self.track     = track
        self.scheduler = scheduler
        self.metrics   = metrics
        self.state_log = state_log

        self.current_node = NODE_RIGHT_CURVE_END  # 初始位置 P3
        self.loaded   = False
        self.busy     = False
        self._cur_req = None   # 当前持有的站台 Resource.request()

        metrics.vehicle_busy_time[vid] = 0.0
        metrics.vehicle_idle_time[vid] = 0.0

        self.process = env.process(self._run())

    def _run(self):
        env = self.env
        while True:
            # 尝试获取任务（非阻塞）
            task = self.scheduler.try_assign_task(self.vid)

            if task is not None:
                # ── 执行任务 ──────────────────────────────
                # 释放空载循环持有的站台锁（若有）
                self._release_cur()
                self.busy = True
                task.started_at = env.now
                task.vehicle_id = self.vid
                t0 = env.now

                # 步骤1：空车前往取货站（到达时持有站台锁）
                yield env.process(self._drive_to(task.src_station, loaded=False))

                # 步骤2：在取货站装载（已持有锁）
                yield env.timeout(self._pallet_transfer_time())
                self.loaded = True
                # 释放取货站锁，准备离开
                self._release_cur()

                # 步骤3：有载行驶至卸货站
                yield env.process(self._drive_to(task.dst_station, loaded=True))

                # 步骤4：在卸货站卸载（已持有锁）
                yield env.timeout(self._pallet_transfer_time())
                self.loaded = False

                # 若是拣选站，转交站台锁给独立持占进程
                pick_time = self._pick_time(task)
                if pick_time > 0 and self._cur_req is not None:
                    req = self._cur_req
                    self._cur_req = None
                    self.env.process(
                        self._hold_req(task.dst_station, req, pick_time))
                else:
                    self._release_cur()

                # 记录完成
                task.finished_at = env.now
                self.metrics.vehicle_busy_time[self.vid] += env.now - t0
                self.metrics.completed_tasks += 1
                self.metrics.total_wait_time  += task.wait_time
                self.metrics.total_cycle_time += task.cycle_time
                self.metrics.throughput_log.append(
                    (env.now, self.metrics.completed_tasks))
                self.metrics.task_log.append(
                    f"任务{self.metrics.completed_tasks}，{self.vid}号小车，"
                    f"{task.src_station}号站台→{task.dst_station}号站台，已完成"
                )
                self.busy = False

            else:
                # ── 空载循环：仅移动一站，到达后立即重新检查任务 ──
                next_st = self._next_station()
                if next_st is None:
                    yield env.timeout(1.0)
                    continue
                idle_t0 = env.now
                yield env.process(self._drive_to(next_st, loaded=False, lock_dst=False))
                self.metrics.vehicle_idle_time[self.vid] += env.now - idle_t0

    def _next_station(self):
        """返回轨道序列中当前节点之后第一个整数站台"""
        seq = self.track.station_sequence
        cur = self.current_node
        # 找当前节点在序列中的位置（BC_E 出现两次，取第一次）
        try:
            idx = seq.index(cur)
        except ValueError:
            idx = 0
        for offset in range(1, len(seq)):
            node = seq[(idx + offset) % len(seq)]
            if isinstance(node, int):
                return node
        return None

    def _hold_req(self, station_id: int, req, duration: float):
        """独立进程：继续持有已获得的站台锁 duration 秒后释放"""
        yield self.env.timeout(duration)
        self.scheduler.station_res[station_id].release(req)

    def _release_cur(self):
        """释放当前持有的站台锁"""
        if self._cur_req is not None:
            sid, req = self._cur_req
            self.scheduler.station_res[sid].release(req)
            self._cur_req = None

    def _drive_to(self, dst_node, loaded: bool, lock_dst: bool = True):
        """
        沿最短路径行驶至 dst_node。
        - 途经的中间站台：等待其空闲（不超车），但不持锁，到达后立即放行。
        - 目标站台（lock_dst=True）：预获取锁，到达后持有直到任务处理完。
        - 空载循环（lock_dst=False）：不持锁，只保证不与驻留车辆重叠。
        """
        env   = self.env
        track = self.track

        if self.current_node == dst_node:
            if lock_dst and isinstance(dst_node, int) and dst_node in self.scheduler.station_res:
                if self._cur_req is None or self._cur_req[0] != dst_node:
                    res = self.scheduler.station_res[dst_node]
                    req = res.request()
                    yield req
                    self._cur_req = (dst_node, req)
            return

        path, _ = track.shortest_path(self.current_node, dst_node)
        if not path:
            self.metrics.congestion_events += 1
            yield env.timeout(60.0)
            return

        for i in range(len(path) - 1):
            u, v = path[i], path[i + 1]
            edge = track.G[u][v]
            tt = (edge['travel_time_loaded'] if loaded
                  else edge['travel_time_empty'])

            is_station_v = isinstance(v, int) and v in self.scheduler.station_res
            is_dst = (v == dst_node)

            if is_station_v:
                res = self.scheduler.station_res[v]
                if is_dst and lock_dst:
                    # 目标站台：预获取锁并持有
                    req = res.request()
                    if not req.triggered:
                        self.metrics.congestion_events += 1
                    yield req
                    yield env.timeout(tt)
                    self.current_node = v
                    self._log(v, 'driving_loaded' if loaded else 'driving_empty')
                    self._release_cur()
                    self._cur_req = (v, req)
                else:
                    # 途经站台或空载目标：等待空闲后通过，不持锁
                    req = res.request()
                    if not req.triggered:
                        self.metrics.congestion_events += 1
                    yield req
                    res.release(req)   # 立即释放，仅用于等待前车离开
                    yield env.timeout(tt)
                    self.current_node = v
                    self._log(v, 'driving_loaded' if loaded else 'driving_empty')
            else:
                yield env.timeout(tt)
                self.current_node = v
                self._log(v, 'driving_loaded' if loaded else 'driving_empty')

    def _pallet_transfer_time(self) -> float:
        return 1.5

    def _pick_time(self, task: Task) -> float:
        if task.area == 'A1' and task.task_type == TaskType.INBOUND:
            return PICK_TIME_A1
        return PICK_TIME_A2A3

    def _log(self, node, state: str):
        self.state_log.append((self.env.now, self.vid, node, state))


# ── 调度器 ──────────────────────────────────────────────────
class Scheduler:
    """最近空车优先调度器，小车主动轮询任务（空闲时循环行驶）"""

    def __init__(self, env: simpy.Environment, track: TrackGraph):
        self.env   = env
        self.track = track
        self.tasks: deque[Task] = deque()

        self.station_res = {
            sid: simpy.Resource(env, capacity=1)
            for sid in STATION_INFO
        }
        self._vehicles: dict[int, 'Vehicle'] = {}

    def register_vehicle(self, vehicle: 'Vehicle'):
        self._vehicles[vehicle.vid] = vehicle

    def try_assign_task(self, vid: int) -> 'Task | None':
        """非阻塞：若有任务则分配最近任务，否则返回 None"""
        if not self.tasks:
            return None
        vehicle = self._vehicles[vid]
        best_task, best_time = None, float('inf')
        for task in self.tasks:
            _, tt = self.track.shortest_path(vehicle.current_node,
                                             task.src_station)
            if tt < best_time:
                best_time, best_task = tt, task
        if best_task:
            self.tasks.remove(best_task)
        return best_task

    def inject_task(self, task: Task):
        self.tasks.append(task)


# ── 仿真主函数 ───────────────────────────────────────────────
def run_simulation(
    num_vehicles: int = 8,
    num_tasks: int = 200,
    sim_duration: float = 3600.0,
    seed: int = 42,
    state_log: list | None = None,
    progress_callback=None,
) -> SimMetrics:
    """
    运行一次仿真

    Parameters
    ----------
    num_vehicles  : int    小车数量
    num_tasks     : int    任务总数
    sim_duration  : float  仿真时长（秒）
    seed          : int    随机种子
    state_log     : list   可选，收集 (time, vid, node, state) 记录
    progress_callback : callable(env, metrics, state_log) 每10s调用一次

    Returns
    -------
    SimMetrics
    """
    env     = simpy.Environment()
    track   = build_track()
    metrics = SimMetrics()
    if state_log is None:
        state_log = []

    # 生成任务（均匀分布在仿真时间内）
    gen = TaskGenerator(total_tasks=num_tasks, seed=seed)
    tasks = gen.generate()
    interval = sim_duration / len(tasks)
    for i, task in enumerate(tasks):
        task.created_at = i * interval

    scheduler = Scheduler(env, track)

    # 创建小车
    vehicles = [Vehicle(i, env, track, scheduler, metrics, state_log)
                for i in range(num_vehicles)]
    for v in vehicles:
        scheduler.register_vehicle(v)

    # 任务注入进程（按 created_at 注入）
    def task_injector():
        for task in sorted(tasks, key=lambda t: t.created_at):
            yield env.timeout(max(0, task.created_at - env.now))
            scheduler.inject_task(task)

    env.process(task_injector())

    # 进度回调
    def progress_process():
        while True:
            yield env.timeout(10.0)
            if progress_callback:
                progress_callback(env, metrics, state_log)

    if progress_callback:
        env.process(progress_process())

    env.run(until=sim_duration)
    return metrics
