"""
基于规则的混合遗传算法调度器（适配 simulateProject）

原始算法来自 D:/毕业设计/算法/pythonProject/main.py — RuleBasedHybridGA
适配要点：
  - Task 字段：src_station/dst_station 替代 start_port/end_port
  - 距离度量：用 TrackGraph.shortest_path() 的行驶时间代替简化连续距离
  - 车辆数量：由 num_vehicles 参数控制，不再硬编码为 4
  - 初始位置：基于各车停车位坐标
"""
import random
import numpy as np
from collections import deque
from typing import List, Dict, Tuple

from .task import Task
from track.graph import TrackGraph, PARKING_NODES, PARKING_NODE_COORDS
from track.layout import SPEED_PALLET


def compute_schedule(
    tasks: list,
    num_vehicles: int,
    track: TrackGraph,
    seed: int = 42,
) -> dict:
    """
    运行 HybridGA，返回每辆车的有序任务列表。

    Parameters
    ----------
    tasks        : list[Task]  仿真任务列表（已含 src_station/dst_station）
    num_vehicles : int         小车数量
    track        : TrackGraph  轨道图（用于计算实际行驶时间）
    seed         : int         随机种子

    Returns
    -------
    dict  {vid: [Task, ...], ...}  — 按执行顺序排列
    """
    random.seed(seed)
    np.random.seed(seed)
    ga = _HybridGA(tasks, num_vehicles, track)
    return ga.run()


# ── 内部实现 ──────────────────────────────────────────────────

class _HybridGA:
    """
    基于规则的混合遗传算法（适配版）

    染色体编码：整数列表，任务ID + 分隔符0
      例：[1,3,2, 0, 5,4,6]  → 车0执行任务1,3,2；车1执行任务5,4,6
    """

    # ── 遗传算法参数（与论文一致）──
    POPULATION_SIZE = 100
    MAX_GENERATIONS  = 500
    ELITE_SIZE       = 2
    k1, k2           = 0.9, 0.8   # 交叉概率
    k3, k4           = 0.2, 0.1   # 变异概率

    def __init__(self, tasks: List[Task], num_vehicles: int, track: TrackGraph):
        self.tasks        = list(tasks)
        self.num_vehicles = num_vehicles
        self.track        = track
        self.num_tasks    = len(tasks)
        self._task_map    = {t.task_id: t for t in tasks}

        # 预计算所有涉及节点对的行驶时间（避免重复 Dijkstra）
        nodes = set()
        for t in tasks:
            nodes.add(t.src_station)
            nodes.add(t.dst_station)
        for n in PARKING_NODES[:num_vehicles]:
            nodes.add(n)
        nodes = list(nodes)
        self._dist_cache: Dict = {}
        for a in nodes:
            for b in nodes:
                if a != b:
                    _, tt = track.shortest_path(a, b)
                    self._dist_cache[(a, b)] = tt

        # λ参数：loading_time / cycle_time（用轨道上最长单步时间估算周长）
        loading_time = 1.5
        all_tt = list(self._dist_cache.values())
        track_cycle = sum(sorted(all_tt)[-4:]) if all_tt else 100.0
        self.lambda_param = loading_time / (track_cycle + 1e-6)

        # 各车初始节点（停车位）
        self.shuttle_init_nodes = [PARKING_NODES[i % len(PARKING_NODES)]
                                   for i in range(num_vehicles)]

        self.best_chromosome = None
        self.best_fitness    = -float('inf')

    # ── 距离（查预计算缓存）────────────────────────────────────
    def _dist(self, node_a, node_b) -> float:
        if node_a == node_b:
            return 0.0
        v = self._dist_cache.get((node_a, node_b))
        if v is not None:
            return v
        _, tt = self.track.shortest_path(node_a, node_b)
        self._dist_cache[(node_a, node_b)] = tt
        return tt

    # ── STDF 规则初始化调度 ──────────────────────────────────
    def _stdf_schedule(self) -> Dict[int, List[Task]]:
        """最短行驶时间优先（STDF）规则生成初始解"""
        schedule   = {i: [] for i in range(self.num_vehicles)}
        cur_node   = list(self.shuttle_init_nodes)   # 各车当前节点
        remaining  = self.tasks.copy()

        # 按 src_station 分组，同源站台按 src→dst 距离降序（规则2）
        groups: Dict = {}
        for t in remaining:
            groups.setdefault(t.src_station, []).append(t)
        for station in groups:
            groups[station].sort(
                key=lambda t: self._dist(t.src_station, t.dst_station),
                reverse=True,
            )

        while remaining:
            min_count = min(len(schedule[i]) for i in range(self.num_vehicles))
            candidates = [i for i in range(self.num_vehicles)
                          if len(schedule[i]) == min_count]

            best_shuttle = best_task = None
            min_d = float('inf')

            for vid in candidates:
                for station, tasks_at in groups.items():
                    if not tasks_at:
                        continue
                    d = self._dist(cur_node[vid], station)
                    if d < min_d:
                        min_d, best_shuttle, best_task = d, vid, tasks_at[0]

            if best_shuttle is None:
                break

            schedule[best_shuttle].append(best_task)
            remaining.remove(best_task)
            groups[best_task.src_station].remove(best_task)
            cur_node[best_shuttle] = best_task.dst_station

        return schedule

    # ── 规则3：相邻任务优化（同车内贪心重排）────────────────────
    def _rule3_optimize(self, schedule: Dict[int, List[Task]]) -> Dict[int, List[Task]]:
        for vid, tasks in schedule.items():
            if len(tasks) < 2:
                continue
            optimized = []
            cur_node = self.shuttle_init_nodes[vid]
            remaining = tasks.copy()
            while remaining:
                best = min(remaining, key=lambda t: self._dist(cur_node, t.src_station))
                optimized.append(best)
                remaining.remove(best)
                cur_node = best.dst_station
            schedule[vid] = optimized
        return schedule

    # ── 编码 / 解码 ──────────────────────────────────────────
    def _encode(self, schedule: Dict[int, List[Task]]) -> List[int]:
        chrom = []
        for vid in range(self.num_vehicles):
            for t in schedule[vid]:
                chrom.append(t.task_id)
            chrom.append(0)
        if chrom and chrom[-1] == 0:
            chrom.pop()
        return chrom

    def _decode(self, chrom: List[int]) -> Dict[int, List[Task]]:
        schedule = {i: [] for i in range(self.num_vehicles)}
        vid = 0
        for gene in chrom:
            if gene == 0:
                vid = min(vid + 1, self.num_vehicles - 1)
            else:
                t = self._task_map.get(gene)
                if t:
                    schedule[vid].append(t)
        return schedule

    # ── 适应度 ───────────────────────────────────────────────
    def _fitness(self, chrom: List[int]) -> float:
        schedule = self._decode(chrom)

        # 目标1：总行驶时间
        total_time = 0.0
        for vid, tasks in schedule.items():
            cur = self.shuttle_init_nodes[vid]
            for t in tasks:
                total_time += self._dist(cur, t.src_station)
                total_time += self._dist(t.src_station, t.dst_station)
                cur = t.dst_station

        # 目标2：初始堵塞估计（各车起始节点两两距离过近）
        blocking = 0
        for i in range(self.num_vehicles):
            for j in range(i + 1, self.num_vehicles):
                if self._dist(self.shuttle_init_nodes[i],
                              self.shuttle_init_nodes[j]) < 5.0:
                    blocking += 1

        max_time = float(self.num_tasks * 2 * 200)   # 宽松上界（200s/段）
        norm_time = max(0.0, 1.0 - total_time / (max_time + 1e-6))

        max_block = self.num_vehicles * (self.num_vehicles - 1) // 2
        norm_block = 1.0 - (blocking / max_block) if max_block > 0 else 1.0

        # 自适应权重
        delta = 1.0 / (norm_time  + 1e-6)
        beta  = 1.0 / (norm_block + 1e-6)
        w_t = (self.lambda_param / (delta + self.lambda_param)) * beta
        w_b = (self.lambda_param / (beta  + self.lambda_param)) * delta
        s   = w_t + w_b
        return (w_t / s) * norm_time + (w_b / s) * norm_block

    # ── 遗传算子 ─────────────────────────────────────────────
    def _pc(self, f: float, avg: float, fmax: float) -> float:
        if f > avg:
            return self.k1 * np.sin(
                (np.pi / 2) * (fmax - f) / (fmax - avg + 1e-6))
        return self.k2

    def _pm(self, f: float, avg: float, fmax: float) -> float:
        if f > avg:
            return self.k3 * np.sin(
                (np.pi / 2) * (fmax - f) / (fmax - avg + 1e-6))
        return self.k4

    def _crossover(self, p1: List[int], p2: List[int], pc: float
                   ) -> Tuple[List[int], List[int]]:
        if random.random() > pc or min(len(p1), len(p2)) < 2:
            return p1.copy(), p2.copy()
        n = min(len(p1), len(p2))
        a = random.randint(1, n - 1)
        b = random.randint(a, n - 1)
        c1 = self._repair(p1[:a] + p2[a:b] + p1[b:])
        c2 = self._repair(p2[:a] + p1[a:b] + p2[b:])
        return c1, c2

    def _mutate(self, chrom: List[int], pm: float) -> List[int]:
        if random.random() > pm or len(chrom) < 2:
            return chrom.copy()
        m = chrom.copy()
        op = random.randint(1, 4)
        if op == 1:
            i, j = random.sample(range(len(m)), 2)
            m[i], m[j] = m[j], m[i]
        elif op == 2:
            i = random.randrange(len(m))
            if m[i] != 0:
                used = set(g for g in m if g != 0)
                avail = [t.task_id for t in self.tasks if t.task_id not in used]
                if avail:
                    m[i] = random.choice(avail)
        elif op == 3:
            i, j = sorted(random.sample(range(len(m)), 2))
            m[i:j+1] = m[i:j+1][::-1]
        else:
            task_idx = [k for k, g in enumerate(m) if g != 0]
            if len(task_idx) >= 2:
                src = random.choice(task_idx)
                tid = m.pop(src)
                m.insert(random.randrange(len(m) + 1), tid)
        return m

    def _repair(self, chrom: List[int]) -> List[int]:
        """修复染色体：消除重复任务，补全缺失任务"""
        all_ids = {t.task_id for t in self.tasks}
        counts: Dict[int, int] = {}
        for g in chrom:
            if g != 0:
                counts[g] = counts.get(g, 0) + 1

        used    = set(g for g in chrom if g != 0)
        missing = list(all_ids - used)

        # 消除重复：第2次及以后出现的重复 ID 替换为缺失任务
        repaired = chrom.copy()
        seen: Dict[int, int] = {}
        for i, g in enumerate(repaired):
            if g != 0:
                seen[g] = seen.get(g, 0) + 1
                if seen[g] > 1 and missing:
                    repaired[i] = missing.pop(0)
                    seen[repaired[i]] = 1

        # 补全仍然缺失的任务（追加到染色体末尾，归入最后一辆车）
        still_missing = all_ids - {g for g in repaired if g != 0}
        repaired.extend(still_missing)
        return repaired

    def _tournament(self, pop: List, fits: List[float], k: int = 3) -> List:
        selected = []
        n = len(pop)
        for _ in range(n):
            idx = random.sample(range(n), k)
            best = max(idx, key=lambda i: fits[i])
            selected.append(pop[best].copy())
        return selected

    # ── 主运行 ───────────────────────────────────────────────
    def run(self) -> Dict[int, List[Task]]:
        print(f"HybridGA 预调度：{self.num_tasks} 任务 / {self.num_vehicles} 辆车 "
              f"/ 种群 {self.POPULATION_SIZE} / {self.MAX_GENERATIONS} 代")

        # 初始种群
        stdf = self._stdf_schedule()
        pop  = [self._encode(stdf),
                self._encode(self._rule3_optimize(stdf))]
        while len(pop) < self.POPULATION_SIZE:
            sched = {i: [] for i in range(self.num_vehicles)}
            for t in self.tasks:
                sched[random.randrange(self.num_vehicles)].append(t)
            for i in sched:
                random.shuffle(sched[i])
            pop.append(self._encode(sched))

        best_chrom = None
        best_fit   = -float('inf')

        for gen in range(self.MAX_GENERATIONS):
            fits = [self._fitness(c) for c in pop]
            gmax = max(fits)
            gavg = float(np.mean(fits))

            if gmax > best_fit:
                best_fit   = gmax
                best_chrom = pop[fits.index(gmax)].copy()

            if (gen + 1) % 50 == 0:
                print(f"  [{gen+1}/{self.MAX_GENERATIONS}] "
                      f"best={best_fit:.4f} avg={gavg:.4f}")

            selected = self._tournament(pop, fits)
            elites   = [pop[i].copy()
                        for i in np.argsort(fits)[-self.ELITE_SIZE:]]

            new_pop = elites[:]
            while len(new_pop) < self.POPULATION_SIZE:
                i1, i2 = random.randrange(len(selected)), random.randrange(len(selected))
                p1, p2  = selected[i1], selected[i2]
                pc = self._pc(min(fits[i1], fits[i2]), gavg, gmax)
                c1, c2 = self._crossover(p1, p2, pc)
                c1 = self._mutate(c1, self._pm(fits[i1], gavg, gmax))
                c2 = self._mutate(c2, self._pm(fits[i2], gavg, gmax))
                new_pop.append(c1)
                if len(new_pop) < self.POPULATION_SIZE:
                    new_pop.append(c2)
            pop = new_pop

        if best_chrom is None:
            best_chrom = pop[0]

        schedule = self._decode(best_chrom)
        total = sum(len(v) for v in schedule.values())
        print(f"HybridGA 完成：最佳适应度={best_fit:.4f}，分配任务数={total}")
        return schedule
