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
from track.graph import NODE_BOTTOM_CURVE_END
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
        self.vid      = vid
        self.env      = env
        self.track    = track
        self.scheduler = scheduler
        self.metrics  = metrics
        self.state_log = state_log       # [(time, vid, node, state), ...]

        self.current_node = NODE_BOTTOM_CURVE_END  # 初始位置
        self.loaded   = False
        self.busy     = False

        metrics.vehicle_busy_time[vid] = 0.0
        metrics.vehicle_idle_time[vid] = 0.0

        self.process = env.process(self._run())

    def _run(self):
        env = self.env
        while True:
            # 向调度器请求任务
            self.busy = False
            task = yield env.process(self.scheduler.request_task(self.vid))

            self.busy = True
            task.started_at = env.now
            task.vehicle_id = self.vid
            t0 = env.now

            # --- 步骤1：空车前往取货站 ---
            yield env.process(self._drive_to(task.src_station, loaded=False))

            # --- 步骤2：占用取货站，装载 ---
            with self.scheduler.station_res[task.src_station].request() as req:
                yield req
                load_time = self._pallet_transfer_time()
                yield env.timeout(load_time)
            self.loaded = True

            # --- 步骤3：有载行驶至卸货站 ---
            yield env.process(self._drive_to(task.dst_station, loaded=True))

            # --- 步骤4：占用卸货站，卸载托盘，然后小车离开 ---
            with self.scheduler.station_res[task.dst_station].request() as req:
                yield req
                yield env.timeout(self._pallet_transfer_time())
            self.loaded = False

            # 如果是作业区1（拣选站），站台继续被占用 PICK_TIME_A1 秒
            # 小车已离开，由独立进程持有站台资源
            pick_time = self._pick_time(task)
            if pick_time > 0:
                self.env.process(
                    self._hold_station(task.dst_station, pick_time))

            # --- 记录完成 ---
            task.finished_at = env.now
            busy_dt = env.now - t0
            self.metrics.vehicle_busy_time[self.vid] = (
                self.metrics.vehicle_busy_time[self.vid] + busy_dt)
            self.metrics.completed_tasks += 1
            self.metrics.total_wait_time  += task.wait_time
            self.metrics.total_cycle_time += task.cycle_time
            self.metrics.throughput_log.append((env.now, self.metrics.completed_tasks))
            self.metrics.task_log.append(
                f"任务{self.metrics.completed_tasks}，{self.vid}号小车，"
                f"{task.src_station}号站台→{task.dst_station}号站台，已完成"
            )

    def _hold_station(self, station_id: int, duration: float):
        """独立进程：占用站台资源一段时间（模拟工人拣选），小车不参与"""
        with self.scheduler.station_res[station_id].request() as req:
            yield req
            yield self.env.timeout(duration)

    def _drive_to(self, dst_node, loaded: bool):
        """沿最短路径行驶至目标节点"""
        env = self.env
        track = self.track
        src = self.current_node

        if src == dst_node:
            return

        path, _ = track.shortest_path(src, dst_node)
        if not path:
            # 找不到路径（理论上不应发生）
            self.metrics.congestion_events += 1
            yield env.timeout(60.0)
            return

        for i in range(len(path) - 1):
            u, v = path[i], path[i+1]
            edge = track.G[u][v]

            tt = (edge['travel_time_loaded'] if loaded
                  else edge['travel_time_empty'])

            # 经过变轨节点额外花费变轨时间
            if str(u).startswith('SW') and not str(u).endswith('X'):
                yield env.timeout(TRACK_SWITCH_TIME)

            yield env.timeout(tt)
            self.current_node = v
            self._log(v, 'driving_loaded' if loaded else 'driving_empty')

    def _pallet_transfer_time(self) -> float:
        """托盘输送时间（距离/速度，简化为固定值）"""
        return 1.5  # s  约 0.45m / 0.3m/s

    def _pick_time(self, task: Task) -> float:
        if task.area == 'A1' and task.task_type == TaskType.INBOUND:
            return PICK_TIME_A1
        return PICK_TIME_A2A3

    def _log(self, node, state: str):
        self.state_log.append((self.env.now, self.vid, node, state))


# ── 调度器 ──────────────────────────────────────────────────
class Scheduler:
    """
    最近空车优先（Nearest Idle Vehicle First）调度器
    任务由外部按 created_at 时间注入，空闲小车等待任务到来。
    """

    def __init__(self, env: simpy.Environment, track: TrackGraph):
        self.env    = env
        self.track  = track
        self.tasks: deque[Task] = deque()   # 运行时动态注入

        # 站台资源（每个站台同时只能服务1辆小车）
        self.station_res = {
            sid: simpy.Resource(env, capacity=1)
            for sid in STATION_INFO
        }

        # 等待任务的小车 {vid: simpy.Event}
        self._waiting: dict[int, simpy.Event] = {}
        self._vehicle_pos: dict[int, object] = {}  # vid → Vehicle

    def register_vehicle(self, vehicle: 'Vehicle'):
        self._vehicle_pos[vehicle.vid] = vehicle

    def request_task(self, vid: int):
        """小车调用此函数等待任务（SimPy generator）"""
        vehicle = self._vehicle_pos[vid]

        while True:
            if self.tasks:
                task = self._nearest_task(vehicle)
                if task:
                    self.tasks.remove(task)
                    return task

            wait_event = self.env.event()
            self._waiting[vid] = wait_event
            yield wait_event

    def _nearest_task(self, vehicle: 'Vehicle') -> 'Task | None':
        best_task = None
        best_time = float('inf')
        for task in self.tasks:
            _, tt = self.track.shortest_path(vehicle.current_node,
                                             task.src_station)
            if tt < best_time:
                best_time = tt
                best_task = task
        return best_task

    def inject_task(self, task: Task):
        """按仿真时钟注入新任务，并唤醒一辆等待的空车"""
        self.tasks.append(task)
        if self._waiting:
            vid, event = next(iter(self._waiting.items()))
            del self._waiting[vid]
            event.succeed()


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
