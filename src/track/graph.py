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
NODE_BOTTOM_CURVE_START = 'BC_S'  # 底部弯道起点（右侧进入）= P5
NODE_BOTTOM_CURVE_END   = 'BC_E'  # 底部弯道终点（进入上行直段）= P8
NODE_TOP_CURVE_START    = 'TC_S'  # 顶部左上弯道起点 = P10
NODE_TOP_CURVE_END      = 'TC_E'  # 顶部左上弯道终点（进入水平段）= P1
NODE_RIGHT_CURVE_START  = 'RC_S'  # 右端大弯起点 = P2
NODE_RIGHT_CURVE_END    = 'RC_E'  # 右端大弯终点（返回）= P3
NODE_LEFT_BEND_MID      = 'LB_M'  # 返回段→外侧下行的左转弯中点 = P4
NODE_OUTER_TOP          = 'OT'    # 外侧下行起点（P4弯后） = P9
NODE_BOTTOM_MID_LEFT    = 'BML'   # 底部弯道中段左端 = P6
NODE_BOTTOM_MID_RIGHT   = 'BMR'   # 底部弯道中段右端 = P7

# ── 返回段停车节点 ────────────────────────────────────────────
# RC_E(X=2812064) → PK_0..PK_7 → LB_M(X=2766064), Y=766492
# 等间距：46000mm / 9 ≈ 5111mm
_PK_Y = 766492
_PK_SPACING = 46000 / 9  # ≈5111mm
PARKING_NODES = [f'PK_{i}' for i in range(8)]
PARKING_NODE_COORDS = {
    f'PK_{i}': (int(2812064 - (i + 1) * _PK_SPACING), _PK_Y)
    for i in range(8)
}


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
                    NODE_RIGHT_CURVE_START, NODE_RIGHT_CURVE_END,
                    NODE_LEFT_BEND_MID, NODE_OUTER_TOP,
                    NODE_BOTTOM_MID_LEFT, NODE_BOTTOM_MID_RIGHT]:
            G.add_node(nid)

        for pk in PARKING_NODES:
            G.add_node(pk)

        for sid, info in STATION_INFO.items():
            G.add_node(sid, **info)

        # 构建各段，顺序对应真实轨道顺时针方向：
        # BC_E(P8) → 站台19-33 → TC_S(P10) → TC_E(P1)
        #          → 站台1-12 → RC_S(P2) → RC_E(P3)
        #          → LB_M(P4) → OT(P9) → 站台13-18 → BC_S(P5)
        #          → BML(P6) → BMR(P7) → BC_E(P8)
        seq = []
        seq.append(NODE_BOTTOM_CURVE_END)

        # 内侧垂直上行：BC_E(P8) → 站台19-33 → TC_S(P10)
        seq += self._build_inner_segment()
        seq.append(NODE_TOP_CURVE_START)

        # 左上四分之一弯：TC_S(P10) → TC_E(P1)
        self._add_edge(NODE_TOP_CURVE_START, NODE_TOP_CURVE_END,
                        ARC_QUARTER, SPEED_CURVE, is_curve=True)
        seq.append(NODE_TOP_CURVE_END)

        # 顶部水平段：TC_E(P1) → 站台1-12 → RC_S(P2)
        seq += self._build_horizontal_segment()
        seq.append(NODE_RIGHT_CURVE_START)

        # 右端半圆弯：RC_S(P2) → RC_E(P3)
        self._add_edge(NODE_RIGHT_CURVE_START, NODE_RIGHT_CURVE_END,
                        ARC_HALF, SPEED_CURVE, is_curve=True)
        seq.append(NODE_RIGHT_CURVE_END)

        # 返回水平段：RC_E(P3) → PK_0..PK_7 → LB_M(P4)（总距46000mm，等分9段）
        pk_chain = [NODE_RIGHT_CURVE_END] + PARKING_NODES + [NODE_LEFT_BEND_MID]
        for i in range(len(pk_chain) - 1):
            u, v = pk_chain[i], pk_chain[i + 1]
            seg_dist = _dist_mm_to_m(_PK_SPACING)
            self._add_edge(u, v, seg_dist, SPEED_STRAIGHT)
        seq.extend(PARKING_NODES)
        seq.append(NODE_LEFT_BEND_MID)

        # 左转四分之一弯：LB_M(P4) → OT(P9)
        self._add_edge(NODE_LEFT_BEND_MID, NODE_OUTER_TOP,
                        ARC_QUARTER, SPEED_CURVE, is_curve=True)
        seq.append(NODE_OUTER_TOP)

        # 外侧垂直下行：OT(P9) → 站台13-18 → BC_S(P5)
        seq += self._build_vertical_segment()
        seq.append(NODE_BOTTOM_CURVE_START)

        # 底部右四分之一弧：BC_S(P5) → BML(P6)
        self._add_edge(NODE_BOTTOM_CURVE_START, NODE_BOTTOM_MID_LEFT,
                        ARC_QUARTER, SPEED_CURVE, is_curve=True)
        seq.append(NODE_BOTTOM_MID_LEFT)

        # 底部水平直线：BML(P6) → BMR(P7)（1009mm）
        self._add_edge(NODE_BOTTOM_MID_LEFT, NODE_BOTTOM_MID_RIGHT,
                        _dist_mm_to_m(1009), SPEED_CURVE)
        seq.append(NODE_BOTTOM_MID_RIGHT)

        # 底部左四分之一弧：BMR(P7) → BC_E(P8)
        self._add_edge(NODE_BOTTOM_MID_RIGHT, NODE_BOTTOM_CURVE_END,
                        ARC_QUARTER, SPEED_CURVE, is_curve=True)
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

    def _build_inner_segment(self) -> list:
        """内侧垂直上行：站台19-33（立体库区），按编号升序（Y从小到大）"""
        wh_stations = sorted(
            [(sid, info) for sid, info in STATION_INFO.items()
            if info['area'] == 'WH'],
            key=lambda x: x[0]
        )

        # BC_E(P8, X=2759055, Y=696059) 为起点
        prev_node = NODE_BOTTOM_CURVE_END
        prev_x, prev_y = 2759055, 696059
        seq_ids = []

        for sid, info in wh_stations:
            dist = _dist_mm_to_m(math.hypot(info['x'] - prev_x, info['y'] - prev_y))
            self._add_edge(prev_node, sid, dist, SPEED_STRAIGHT)
            seq_ids.append(sid)
            prev_node = sid
            prev_x, prev_y = info['x'], info['y']

        # 末站 → TC_S(P10, X=2759057, Y=768492)
        dist_to_top = _dist_mm_to_m(math.hypot(2759057 - prev_x, 768492 - prev_y))
        self._add_edge(prev_node, NODE_TOP_CURVE_START, dist_to_top, SPEED_STRAIGHT)

        return seq_ids

    def _build_vertical_segment(self) -> list:
        """外侧垂直下行：站台13-18（作业区2/3），按编号升序（Y从大到小）"""
        v_stations = sorted(
            [(sid, info) for sid, info in STATION_INFO.items()
            if info['area'] in ('A2', 'A3')],
            key=lambda x: x[0]
        )

        # OT(P9, X=2764066, Y=764492) 为起点
        prev_node = NODE_OUTER_TOP
        prev_x, prev_y = 2764066, 764492
        seq_ids = []

        for sid, info in v_stations:
            dist = _dist_mm_to_m(math.hypot(info['x'] - prev_x, info['y'] - prev_y))
            self._add_edge(prev_node, sid, dist, SPEED_STRAIGHT)
            seq_ids.append(sid)
            prev_node = sid
            prev_x, prev_y = info['x'], info['y']

        # 末站 → BC_S(P5, X=2764064, Y=696059)
        dist_to_bottom = _dist_mm_to_m(math.hypot(2764064 - prev_x, 696059 - prev_y))
        self._add_edge(prev_node, NODE_BOTTOM_CURVE_START, dist_to_bottom, SPEED_STRAIGHT)

        return seq_ids


def build_track() -> TrackGraph:
    """工厂函数，返回轨道图实例"""
    return TrackGraph()