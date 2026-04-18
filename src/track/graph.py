"""
轨道有向图模型

将环形轨道抽象为有向图：
  - 节点：每个站台 + 若干关键路径点（弯道切点）
  - 有向边：单向行驶段，属性 distance(m) 和 speed_limit(m/s)

行驶方向：底部弯道 → 上行直段（经过作业区站台）→ 左上弯道
          → 右行直段（经过立体库区站台）→ 右端大弯 → 返回下行直段
          → 底部弯道（循环）
"""

import math
import networkx as nx
from .layout import (
    ALL_STATIONS, STATION_INFO,
    SPEED_STRAIGHT, SPEED_CURVE,
    ARC_QUARTER, ARC_HALF, CURVE_RADIUS,
    VERTICAL_BOTTOM_Y_MM, VERTICAL_TOP_Y_MM,
    HORIZONTAL_LEFT_X_MM, HORIZONTAL_RIGHT_X_MM,
)

# ── 特殊节点 ID ─────────────────────────────────────────────
NODE_BOTTOM_CURVE_START = 'BC_S'  # 底部弯道起点（右侧进入）
NODE_BOTTOM_CURVE_END   = 'BC_E'  # 底部弯道终点（进入上行直段）
NODE_TOP_CURVE_START    = 'TC_S'  # 顶部左上弯道起点
NODE_TOP_CURVE_END      = 'TC_E'  # 顶部左上弯道终点（进入水平段）
NODE_RIGHT_CURVE_START  = 'RC_S'  # 右端大弯起点
NODE_RIGHT_CURVE_END    = 'RC_E'  # 右端大弯终点（返回）


def _dist_mm_to_m(d_mm: float) -> float:
    return abs(d_mm) / 1000.0


def _travel_time(distance_m: float, speed_m_s: float,
                 accel: float = 0.5) -> float:
    """匀加减速行驶时间（三角形/梯形速度曲线）"""
    if distance_m <= 0:
        return 0.0
    d_accel = speed_m_s ** 2 / (2 * accel)
    if 2 * d_accel >= distance_m:
        return 2 * math.sqrt(distance_m / accel)
    else:
        t_accel = speed_m_s / accel
        t_const = (distance_m - 2 * d_accel) / speed_m_s
        return 2 * t_accel + t_const


class TrackGraph:
    """
    环形轨道有向图（单向大圈）

    Attributes
    ----------
    G : nx.DiGraph
        节点：站台编号(int) 或 特殊节点ID(str)
        边属性：
          distance           : float  行驶距离（m）
          speed              : float  限速（m/s）
          is_curve           : bool   是否弯道段
          travel_time_empty  : float  空载行驶时间（s）
          travel_time_loaded : float  有载行驶时间（s）
    station_sequence : list[int]
        沿行驶方向排列的站台顺序（用于可视化位置计算）
    """

    def __init__(self):
        self.G = nx.DiGraph()
        self.station_sequence: list = []   # 沿轨道方向的节点顺序（含特殊节点）
        self._build()

    # ── 公开接口 ────────────────────────────────────────────

    def travel_time(self, u, v, loaded: bool = True) -> float:
        """获取两相邻节点间的行驶时间（秒）"""
        data = self.G[u][v]
        accel = 0.5 if loaded else 1.0
        return _travel_time(data['distance'], data['speed'], accel)

    def shortest_path(self, src, dst) -> tuple:
        """
        最短时间路径（空载，用于调度决策）
        返回 (节点列表, 总时间(s))
        """
        try:
            path = nx.shortest_path(self.G, src, dst,
                                    weight='travel_time_empty')
            total = sum(self.G[path[i]][path[i+1]]['travel_time_empty']
                        for i in range(len(path)-1))
            return path, total
        except (nx.NetworkXNoPath, nx.NodeNotFound):
            return [], float('inf')

    def arc_position(self, node) -> float:
        """返回节点在轨道上的弧长位置（m），从 BC_E 出发"""
        return self._arc_pos.get(node, 0.0)

    # ── 图构建 ──────────────────────────────────────────────

    def _build(self):
        G = self.G

        for nid in [NODE_BOTTOM_CURVE_START, NODE_BOTTOM_CURVE_END,
                    NODE_TOP_CURVE_START, NODE_TOP_CURVE_END,
                    NODE_RIGHT_CURVE_START, NODE_RIGHT_CURVE_END]:
            G.add_node(nid)

        for sid, info in STATION_INFO.items():
            G.add_node(sid, **info)

        # 构建各段，顺序对应真实轨道顺时针方向：
        # BC_E → (内侧上行，无站台) → TC_S → TC_E
        #      → (顶部水平，站台1-12) → RC_S → RC_E
        #      → (外侧下行，站台13-33) → BC_S → BC_E
        seq = []
        seq.append(NODE_BOTTOM_CURVE_END)
        # 内侧垂直上行：BC_E → TC_S（无站台，直连）
        inner_up_dist = _dist_mm_to_m(VERTICAL_TOP_Y_MM - VERTICAL_BOTTOM_Y_MM)
        self._add_edge(NODE_BOTTOM_CURVE_END, NODE_TOP_CURVE_START,
                       inner_up_dist, SPEED_STRAIGHT)
        seq.append(NODE_TOP_CURVE_START)

        # 左上四分之一弯：TC_S → TC_E
        self._add_edge(NODE_TOP_CURVE_START, NODE_TOP_CURVE_END,
                       ARC_QUARTER, SPEED_CURVE, is_curve=True)
        seq.append(NODE_TOP_CURVE_END)

        # 顶部水平段：TC_E → 站台1-12 → RC_S（按 X 升序）
        seq += self._build_horizontal_segment()
        seq.append(NODE_RIGHT_CURVE_START)

        # 右端半圆弯：RC_S → RC_E
        self._add_edge(NODE_RIGHT_CURVE_START, NODE_RIGHT_CURVE_END,
                       ARC_HALF, SPEED_CURVE, is_curve=True)
        seq.append(NODE_RIGHT_CURVE_END)

        # 外侧垂直下行：RC_E → 站台13-33 → BC_S（按 Y 降序）
        seq += self._build_vertical_segment()
        seq.append(NODE_BOTTOM_CURVE_START)

        # 底部复合弯：BC_S → BC_E（两个四分之一弧 + 1009mm 直线）
        bottom_dist = 2 * ARC_QUARTER + _dist_mm_to_m(1009)
        self._add_edge(NODE_BOTTOM_CURVE_START, NODE_BOTTOM_CURVE_END,
                       bottom_dist, SPEED_CURVE, is_curve=True)
        seq.append(NODE_BOTTOM_CURVE_END)   # 闭环

        self.station_sequence = seq

        for u, v, data in G.edges(data=True):
            data['travel_time_empty']  = _travel_time(
                data['distance'], data['speed'], accel=1.0)
            data['travel_time_loaded'] = _travel_time(
                data['distance'], data['speed'], accel=0.5)

        self._arc_pos = {}
        pos = 0.0
        for i in range(len(seq) - 1):
            u, v = seq[i], seq[i+1]
            self._arc_pos[u] = pos
            if G.has_edge(u, v):
                pos += G[u][v]['distance']
        self._arc_pos[seq[-1]] = pos

    def _add_edge(self, u, v, distance, speed, is_curve=False):
        self.G.add_edge(u, v, distance=max(distance, 0.001),
                        speed=speed, is_curve=is_curve)

    def _build_horizontal_segment(self) -> list:
        """顶部水平段：站台1-12（作业区1），按 X 升序"""
        h_stations = sorted(
            [(sid, info) for sid, info in STATION_INFO.items()
             if info['area'] == 'A1'],
            key=lambda x: x[1]['x']
        )

        from itertools import groupby
        x_groups = []
        for x_val, grp in groupby(h_stations, key=lambda x: x[1]['x']):
            x_groups.append((x_val, list(grp)))

        prev_nodes = [NODE_TOP_CURVE_END]
        prev_x = HORIZONTAL_LEFT_X_MM
        seq_ids = []

        for x_val, group in x_groups:
            gap_m = _dist_mm_to_m(x_val - prev_x)
            curr_ids = [sid for sid, _ in group]
            seq_ids.extend(curr_ids)
            for pn in prev_nodes:
                for cn in curr_ids:
                    self._add_edge(pn, cn, gap_m, SPEED_STRAIGHT)
            prev_nodes = curr_ids
            prev_x = x_val

        gap_to_right = _dist_mm_to_m(HORIZONTAL_RIGHT_X_MM - prev_x)
        for pn in prev_nodes:
            self._add_edge(pn, NODE_RIGHT_CURVE_START, gap_to_right, SPEED_STRAIGHT)

        return seq_ids

    def _build_vertical_segment(self) -> list:
        """外侧垂直下行：站台13-33（作业区2/3 + 立体库区），按 Y 降序"""
        v_stations = sorted(
            [(sid, info) for sid, info in STATION_INFO.items()
             if info['area'] in ('A2', 'A3', 'WH')],
            key=lambda x: -x[1]['y']   # Y 降序（从上到下）
        )

        from itertools import groupby
        y_groups = []
        for y_val, grp in groupby(v_stations, key=lambda x: round(x[1]['y'], -1)):
            y_groups.append((y_val, list(grp)))

        # 外侧下行从 RC_E 出发，RC_E 对应 Y=766492（P3），向 Y 减小方向行驶
        prev_nodes = [NODE_RIGHT_CURVE_END]
        prev_y = 766492   # RC_E Y坐标（P3）
        seq_ids = []

        for y_val, group in y_groups:
            gap_m = _dist_mm_to_m(abs(prev_y - y_val))   # Y 降序，取绝对值
            curr_ids = [sid for sid, _ in group]
            seq_ids.extend(curr_ids)
            for pn in prev_nodes:
                for cn in curr_ids:
                    self._add_edge(pn, cn, gap_m, SPEED_STRAIGHT)
            if len(curr_ids) == 2:
                x_dist = _dist_mm_to_m(abs(group[0][1]['x'] - group[1][1]['x']))
                self._add_edge(curr_ids[0], curr_ids[1], x_dist, SPEED_STRAIGHT)
                self._add_edge(curr_ids[1], curr_ids[0], x_dist, SPEED_STRAIGHT)
            prev_nodes = curr_ids
            prev_y = y_val

        gap_to_bottom = _dist_mm_to_m(abs(prev_y - VERTICAL_BOTTOM_Y_MM))
        for pn in prev_nodes:
            self._add_edge(pn, NODE_BOTTOM_CURVE_START, gap_to_bottom, SPEED_STRAIGHT)

        return seq_ids


def build_track() -> TrackGraph:
    """工厂函数，返回轨道图实例"""
    return TrackGraph()