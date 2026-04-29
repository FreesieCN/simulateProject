"""
仿真引擎（SimPy 离散事件）

设计要点：
  1. 每台小车是一个独立的 SimPy Process
  2. 调度器持有任务队列，空闲小车主动请求任务
  3. 小车在两节点间的行驶用 env.timeout(travel_time) 模拟
  4. 每个节点（站台 + 路径节点 + 停车位）均有容量=1的 Resource
  5. 令牌传递：先获取下一节点令牌，再释放当前节点令牌（彻底消除死锁）
  6. 指标实时收集：每完成一个任务记录时间戳
"""
import simpy
import math
from dataclasses import dataclass, field
from collections import deque

from track.graph import (
    TrackGraph, build_track,
    PARKING_NODES, PARKING_NODE_COORDS,
    NODE_RIGHT_CURVE_END,
)
from track.layout import (
    STATION_INFO, PICK_TIME_A1, PICK_TIME_A2A3,
    SPEED_PALLET, TRACK_SWITCH_TIME,
)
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
    finished_tasks: list = field(default_factory=list)    # 完成的 Task 对象列表（按完成顺序）
    sim_end_time: float = 0.0                             # 实际仿真结束时间（所有任务完成时）

    def throughput_per_hour(self, sim_duration: float = 0.0) -> float:
        t = self.sim_end_time if self.sim_end_time > 0 else sim_duration
        if t <= 0:
            return 0.0
        return self.completed_tasks / (t / 3600.0)

    def avg_wait(self) -> float:
        """平均每辆车每个任务的等待时间（先按车取均值，再对各车均值取平均）"""
        if not self.finished_tasks:
            return 0.0
        vehicle_waits: dict = {}
        for task in self.finished_tasks:
            vehicle_waits.setdefault(task.vehicle_id, []).append(
                max(0.0, task.wait_time))
        vehicle_avgs = [sum(v) / len(v) for v in vehicle_waits.values()]
        return sum(vehicle_avgs) / len(vehicle_avgs)

    def avg_cycle(self) -> float:
        """平均每辆车每个任务的完成时间（先按车取均值，再对各车均值取平均）"""
        if not self.finished_tasks:
            return 0.0
        vehicle_cycles: dict = {}
        for task in self.finished_tasks:
            vehicle_cycles.setdefault(task.vehicle_id, []).append(
                max(0.0, task.cycle_time))
        vehicle_avgs = [sum(v) / len(v) for v in vehicle_cycles.values()]
        return sum(vehicle_avgs) / len(vehicle_avgs)


# ── 小车进程 ────────────────────────────────────────────────
class Vehicle:
    def __init__(self, vid: int, env: simpy.Environment,
                 track: TrackGraph, scheduler, metrics: SimMetrics,
                 state_log: list, num_tasks: int):
        self.vid        = vid
        self.env        = env
        self.track      = track
        self.scheduler  = scheduler
        self.metrics    = metrics
        self.state_log  = state_log
        self.num_tasks  = num_tasks

        # 每辆车从其对应停车位出发（vid 0→PK_0, ... 7→PK_7）
        self.current_node = PARKING_NODES[vid % len(PARKING_NODES)]
        self.loaded   = False
        self.busy     = False

        # 当前持有的节点令牌 (node_id, Request) — 始终持有当前位置
        self._cur_token = None

        metrics.vehicle_busy_time[vid] = 0.0
        metrics.vehicle_idle_time[vid] = 0.0

        self.process = env.process(self._run())

    def _run(self):
        env = self.env
        # 先获取初始停车位令牌
        init_node = self.current_node
        init_req = self.scheduler.node_res[init_node].request()
        yield init_req
        self._cur_token = (init_node, init_req)
        self._log(init_node, 'idle')

        parked = False

        while True:
            # 所有任务完成后，绕行一圈再停入停车位
            if not parked and self.metrics.completed_tasks >= self.num_tasks:
                target_park = PARKING_NODES[self.vid % len(PARKING_NODES)]
                # 先走到轨道上任意一个非停车段节点（TC_S），再绕回停车位
                # 直接 _drive_to(target_park)：单向环路径自然绕一整圈
                if self.current_node != target_park:
                    yield env.process(self._drive_to(target_park))
                else:
                    # 已在停车位，绕行一圈：先走到下一个节点再回来
                    seq = self.track.station_sequence
                    try:
                        idx = seq.index(self.current_node)
                    except ValueError:
                        idx = 0
                    next_nd = seq[(idx + 1) % len(seq)]
                    yield env.process(self._drive_to(next_nd))
                    yield env.process(self._drive_to(target_park))
                parked = True
                self._log(self.current_node, 'parked')

            if parked:
                # 永久停在停车位，持有令牌直到仿真结束
                yield env.timeout(86400.0)
                return

            task = self.scheduler.try_assign_task(self.vid)

            if task is not None:
                self.busy = True
                task.started_at = env.now
                task.vehicle_id = self.vid
                t0 = env.now

                # 步骤1：空车前往取货站台
                yield env.process(self._drive_to(task.src_station))

                # 步骤2：装载（持有站台令牌期间）
                yield env.timeout(self._pallet_transfer_time())
                self.loaded = True

                # 步骤3：有载行驶至卸货站台
                yield env.process(self._drive_to(task.dst_station))

                # 步骤4：卸载
                yield env.timeout(self._pallet_transfer_time())
                self.loaded = False

                # 步骤5：拣选站额外占用时间（在卸货后继续持有令牌）
                pick_time = self._pick_time(task)
                if pick_time > 0:
                    yield env.timeout(pick_time)

                # 卸货站令牌在离开时（下一次 _drive_to 或空载循环）自动传递
                # 记录任务完成
                task.finished_at = env.now
                self.metrics.vehicle_busy_time[self.vid] += env.now - t0
                self.metrics.completed_tasks += 1
                # GA预调度模式下 created_at 为计划时间，等待/周期时间用实际执行跨度
                wait = max(0.0, task.wait_time)
                cycle = task.finished_at - task.started_at + wait
                self.metrics.total_wait_time  += wait
                self.metrics.total_cycle_time += max(0.0, task.cycle_time)
                self.metrics.finished_tasks.append(task)
                self.metrics.throughput_log.append(
                    (env.now, self.metrics.completed_tasks))
                self.metrics.task_log.append(
                    f"任务{self.metrics.completed_tasks}，{self.vid}号小车，"
                    f"{task.src_station}号站台→{task.dst_station}号站台，已完成"
                )
                # 所有任务完成时记录结束时间并触发终止事件
                if self.metrics.completed_tasks >= self.num_tasks:
                    self.metrics.sim_end_time = env.now
                    if not self.scheduler.done_event.triggered:
                        self.scheduler.done_event.succeed()
                self.busy = False

            else:
                # 无任务：沿轨道正常前进一步（GA模式和在线模式统一）
                next_nd = self._next_node()
                if next_nd is None:
                    yield env.timeout(1.0)
                    continue
                idle_t0 = env.now
                yield env.process(self._drive_to(next_nd))
                self.metrics.vehicle_idle_time[self.vid] += env.now - idle_t0

    def _next_node(self):
        """返回序列中当前节点之后的下一个节点"""
        seq = self.track.station_sequence
        cur = self.current_node
        try:
            idx = seq.index(cur)
        except ValueError:
            idx = 0
        for offset in range(1, len(seq)):
            node = seq[(idx + offset) % len(seq)]
            if node != cur:
                return node
        return None

    def _drive_to(self, dst_node):
        """
        令牌传递行驶：对路径上每一步，先获取下一节点令牌，
        再释放当前节点令牌，确保任意时刻每节点至多一辆车。
        """
        env   = self.env
        track = self.track

        if self.current_node == dst_node:
            yield env.timeout(0)
            return

        path, _ = track.shortest_path(self.current_node, dst_node)
        if not path or len(path) < 2:
            self.metrics.congestion_events += 1
            yield env.timeout(5.0)
            return

        for i in range(len(path) - 1):
            u, v = path[i], path[i + 1]
            edge = track.G[u][v]
            tt = (edge['travel_time_loaded'] if self.loaded
                  else edge['travel_time_empty'])

            # 获取下一节点令牌（如无可用则等待）
            next_res = self.scheduler.node_res.get(v)
            if next_res is not None:
                req = next_res.request()
                if not req.triggered:
                    self.metrics.congestion_events += 1
                yield req
                next_token = (v, req)
            else:
                next_token = None

            # 行驶到下一节点
            yield env.timeout(tt)
            self.current_node = v
            self._log(v, 'driving_loaded' if self.loaded else 'driving_empty')

            # 释放上一节点令牌
            if self._cur_token is not None:
                old_node, old_req = self._cur_token
                old_res = self.scheduler.node_res.get(old_node)
                if old_res is not None:
                    old_res.release(old_req)
            self._cur_token = next_token

    def _pallet_transfer_time(self) -> float:
        return 1.5

    def _pick_time(self, task: Task) -> float:
        # 拣选时间取决于卸货站台所在区域，而非任务的来源区域
        dst_area = STATION_INFO.get(task.dst_station, {}).get('area', '')
        if dst_area == 'A1' and task.task_type == TaskType.INBOUND:
            return PICK_TIME_A1
        return PICK_TIME_A2A3

    def _log(self, node, state: str):
        self.state_log.append((self.env.now, self.vid, node, state))


# ── 调度器 ──────────────────────────────────────────────────
class Scheduler:
    """调度器：支持 fcfs / fast / ga 三种模式"""

    def __init__(self, env: simpy.Environment, track: TrackGraph, mode: str = 'fast'):
        self.env   = env
        self.track = track
        self.mode  = mode
        self.tasks: deque[Task] = deque()
        self.done_event = env.event()   # 所有任务完成时触发

        # 所有节点（站台 + 路径节点 + 停车节点）均有容量=1的令牌资源
        self.node_res: dict = {}
        for sid in STATION_INFO:
            self.node_res[sid] = simpy.Resource(env, capacity=1)
        for nid in [
            'BC_S', 'BC_E', 'TC_S', 'TC_E',
            'RC_S', 'RC_E', 'LB_M', 'OT', 'BML', 'BMR',
        ]:
            self.node_res[nid] = simpy.Resource(env, capacity=1)
        for pk in PARKING_NODES:
            self.node_res[pk] = simpy.Resource(env, capacity=len(PARKING_NODES))

        self._vehicles: dict[int, 'Vehicle'] = {}
        self._pre_assigned: dict[int, deque] = {}

    def load_pre_schedule(self, schedule: dict):
        """加载 GA 预调度结果，启用预分配模式"""
        self._pre_assigned = {vid: deque(tasks) for vid, tasks in schedule.items()}

    def register_vehicle(self, vehicle: 'Vehicle'):
        self._vehicles[vehicle.vid] = vehicle

    def try_assign_task(self, vid: int) -> 'Task | None':
        """
        非阻塞任务分配。
        预分配模式：从本车私有队列头部取任务。
        FCFS：取队列最早到达的任务。
        在线模式：选全局队列中行驶时间最短的任务。
        """
        if self._pre_assigned:
            q = self._pre_assigned.get(vid, deque())
            return q.popleft() if q else None
        if not self.tasks:
            return None
        if self.mode == 'fcfs':
            return self.tasks.popleft()
        # fast：在线最近任务策略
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
    num_tasks: int = 100,
    sim_duration: float = 3600.0,
    seed: int = 42,
    state_log: list | None = None,
    progress_callback=None,
    mode: str = 'fast',
) -> SimMetrics:
    """
    运行一次仿真，直到所有任务完成为止（不受 sim_duration 硬截断）。

    Parameters
    ----------
    num_vehicles  : int    小车数量
    num_tasks     : int    任务总数
    sim_duration  : float  任务注入窗口（秒）；任务在此时间范围内均匀投放
    seed          : int    随机种子
    state_log     : list   可选，收集 (time, vid, node, state) 记录
    progress_callback : callable(env, metrics, state_log) 每10s调用一次
    mode          : str   'fcfs' | 'fast' | 'ga'

    Returns
    -------
    SimMetrics  （metrics.sim_end_time 为实际完成时间）
    """
    env     = simpy.Environment()
    track   = build_track()
    metrics = SimMetrics()
    if state_log is None:
        state_log = []

    import random as _random
    _random.seed(seed)
    gen = TaskGenerator(total_tasks=num_tasks, seed=seed)
    tasks = gen.generate()
    mean_interval = sim_duration / num_tasks
    t_arrive = 0.0
    for task in tasks:
        interval = max(0.0, _random.gauss(mean_interval, mean_interval * 0.3))
        t_arrive += interval
        task.created_at = t_arrive

    scheduler = Scheduler(env, track, mode=mode)

    # GA 预调度（仿真前离线计算，替换在线最近任务策略）
    if mode == 'ga':
        from simulation.ga_scheduler import compute_schedule
        pre_schedule = compute_schedule(tasks, num_vehicles, track, seed=seed)
        scheduler.load_pre_schedule(pre_schedule)

    # 创建小车（从各自停车位出发）
    vehicles = [Vehicle(i, env, track, scheduler, metrics, state_log, num_tasks)
                for i in range(num_vehicles)]
    for v in vehicles:
        scheduler.register_vehicle(v)

    # 任务注入进程（GA模式下仍注入以维持 created_at 时间戳，但调度器忽略全局队列）
    def task_injector():
        for task in sorted(tasks, key=lambda t: t.created_at):
            yield env.timeout(max(0, task.created_at - env.now))
            if not scheduler._pre_assigned:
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

    # 运行直到所有任务完成（done_event 触发），无硬性时间上限
    env.run(until=scheduler.done_event)
    return metrics
