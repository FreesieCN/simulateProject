"""
Pygame 实时动画

将仿真的 state_log 回放为 2D 轨道俯视图：
  - 轨道绘制为简化的 L 形环
  - 每台小车以彩色圆点显示（有载=实心，空载=空心）
  - 站台以矩形标注
  - 右上角 KPI 面板实时显示吞吐量、等待时间
"""
import sys
import os
import math
import threading
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

import pygame
from track.graph import (
    TrackGraph, build_track,
    NODE_BOTTOM_CURVE_END, NODE_BOTTOM_CURVE_START,
    NODE_TOP_CURVE_START, NODE_TOP_CURVE_END,
    NODE_RIGHT_CURVE_START, NODE_RIGHT_CURVE_END,
    NODE_LEFT_BEND_MID, NODE_OUTER_TOP,
    NODE_BOTTOM_MID_LEFT, NODE_BOTTOM_MID_RIGHT,
    PARKING_NODES, PARKING_NODE_COORDS,
)
from track.layout import STATION_INFO, INBOUND_ONLY, OUTBOUND_ONLY, DUAL

# ── 配色 ────────────────────────────────────────────────────
COLOR_BG        = (245, 245, 240)
COLOR_TRACK     = (180, 180, 180)
COLOR_TRACK_HL  = (120, 120, 120)
COLOR_STATION_IN  = (70, 130, 180)   # 蓝：仅入库
COLOR_STATION_OUT = (220, 80,  80)   # 红：仅出库
COLOR_STATION_DU  = (80, 160,  80)   # 绿：双功能
COLOR_STATION_OCC = (255, 200,  50)  # 黄：占用中
COLOR_VEHICLE   = [
    (220, 50,  50), (50, 120, 220), (50, 180,  80),
    (200, 140,  30), (140,  50, 200), (30, 180, 180),
    (220, 100,  50), (100,  50, 220), (80, 200, 100),
    (200, 50,  120), (50, 200, 150), (180, 180,  50),
    (100, 100, 200), (200, 80,  150),
]
COLOR_TEXT      = (40,  40,  40)
COLOR_PANEL_BG  = (255, 255, 255, 210)

WINDOW_W, WINDOW_H = 1100, 720
FPS = 30


# ── 坐标映射（CAD mm → 屏幕像素）───────────────────────────
# 轨道 CAD 范围（平面看线图层）
_CAD_X_MIN, _CAD_X_MAX = 2748958, 2815000
_CAD_Y_MIN, _CAD_Y_MAX = 694000,  776000

_MARGIN = 60
_TRACK_W = WINDOW_W - 280 - _MARGIN * 2  # 右侧留给 KPI 面板
_TRACK_H = WINDOW_H - _MARGIN * 2

_SCALE = min(_TRACK_W / (_CAD_X_MAX - _CAD_X_MIN),
             _TRACK_H / (_CAD_Y_MAX - _CAD_Y_MIN))


def cad_to_screen(x_mm: float, y_mm: float) -> tuple:
    """CAD 坐标 (mm) → 屏幕像素，Y 轴翻转（CAD Y 向上，屏幕 Y 向下）"""
    sx = int(_MARGIN + (x_mm - _CAD_X_MIN) * _SCALE)
    sy = int(_MARGIN + (_CAD_Y_MAX - y_mm) * _SCALE)
    return sx, sy


def _station_screen_pos(sid: int) -> tuple:
    info = STATION_INFO[sid]
    return cad_to_screen(info['x'], info['y'])


# ── 主动画类 ────────────────────────────────────────────────
class TrackAnimator:
    """
    Parameters
    ----------
    sim_runner : callable
        接受 (state_log: list, metrics_holder: list) 参数，
        在后台线程运行仿真并持续追加 state_log 条目
    speed_factor : float
        仿真时间倍速（1=实时，10=10倍速）
    """

    def __init__(self, num_vehicles: int, num_tasks: int = 100,
                 sim_duration: float = 3600.0, seed: int = 42,
                 speed_factor: float = 20.0, use_ga: bool = True,
                 mode: str = ''):
        self.num_vehicles  = num_vehicles
        self.num_tasks     = num_tasks
        self.sim_duration  = sim_duration
        self.seed          = seed
        self.speed_factor  = speed_factor
        # mode 优先；use_ga 为向后兼容参数
        self.mode = mode if mode else ('ga' if use_ga else 'fast')

        self.state_log: list  = []    # (sim_time, vid, node, state)
        self.metrics_holder: list = []  # [SimMetrics] when done
        self._live_metrics = None       # 仿真运行中的实时 metrics 引用
        self._sim_done = False
        self._lock = threading.Lock()

        self.track = build_track()

        # 车辆当前屏幕位置 {vid: (sx, sy)}
        self._vehicle_screen: dict = {}
        # 车辆满载状态 {vid: bool}
        self._vehicle_loaded: dict = {}
        # 站台占用状态 {sid: bool}
        self._station_occupied: dict = {sid: False for sid in STATION_INFO}
        self._stop_flag = False
        self._log_scroll = 0   # 日志区滚动行偏移（0=显示最新）

    def stop(self):
        """外部调用：请求停止动画"""
        self._stop_flag = True

    def run(self) -> bool:
        """
        启动仿真线程，进入 Pygame 主循环。
        返回 True 表示用户选择返回主界面，False 表示直接关闭。
        """
        self._start_sim_thread()

        pygame.init()
        pygame.display.set_caption('RGV 环形轨道仿真')
        screen = pygame.display.set_mode((WINDOW_W, WINDOW_H))
        clock  = pygame.time.Clock()
        font_s = pygame.font.SysFont('simhei', 9)
        font_m = pygame.font.SysFont('microsoftyahei', 16)
        font_l = pygame.font.SysFont('microsoftyahei', 20, bold=True)

        # 预渲染轨道底图
        track_surf = self._render_track(font_s)

        log_idx    = 0
        sim_time   = 0.0
        prev_ticks = pygame.time.get_ticks()

        # ── 倍速输入框状态 ──
        speed_input_active = False   # 文本框是否获得焦点
        speed_input_text   = ''      # 当前输入内容
        # 文本框区域（在 _draw_controls 中绘制，此处定义位置）
        speed_box_rect = pygame.Rect(10, WINDOW_H - 52, 80, 22)

        # ── 任务完成弹窗状态 ──
        finish_popup    = False   # 是否显示弹窗
        finish_timer_ms  = 0       # 弹窗出现时的 ticks
        FINISH_AUTO_MS   = 30_000  # 30 秒自动关闭
        return_to_main   = False
        finish_dismissed = False   # 用户点"否"后不再重复弹窗

        running = True
        while running:
            for event in pygame.event.get():
                if event.type == pygame.QUIT:
                    running = False

                elif event.type == pygame.MOUSEBUTTONDOWN:
                    if finish_popup:
                        # 弹窗按钮点击
                        yes_rect = pygame.Rect(WINDOW_W//2 - 110, WINDOW_H//2 + 20, 90, 34)
                        no_rect  = pygame.Rect(WINDOW_W//2 + 20,  WINDOW_H//2 + 20, 90, 34)
                        if yes_rect.collidepoint(event.pos):
                            return_to_main = True
                            running = False
                        elif no_rect.collidepoint(event.pos):
                            finish_popup      = False
                            finish_dismissed  = True   # 不再重复弹窗
                    else:
                        # 倍速文本框获焦/失焦
                        if speed_box_rect.collidepoint(event.pos):
                            if not speed_input_active:
                                speed_input_active = True
                                speed_input_text   = str(int(self.speed_factor))
                        else:
                            if speed_input_active:
                                # 失去焦点：放弃输入，恢复显示当前倍速
                                speed_input_active = False
                                speed_input_text   = ''

                elif event.type == pygame.KEYDOWN:
                    if speed_input_active:
                        if event.key == pygame.K_RETURN or event.key == pygame.K_KP_ENTER:
                            # 确认输入
                            try:
                                v = float(speed_input_text)
                                self.speed_factor = max(0.0, min(200.0, v))
                            except ValueError:
                                pass
                            speed_input_active = False
                            speed_input_text   = ''
                        elif event.key == pygame.K_ESCAPE:
                            speed_input_active = False
                            speed_input_text   = ''
                        elif event.key == pygame.K_BACKSPACE:
                            speed_input_text = speed_input_text[:-1]
                        else:
                            ch = event.unicode
                            if ch in '0123456789.':
                                speed_input_text += ch
                    else:
                        if event.key == pygame.K_ESCAPE:
                            running = False
                        elif event.key == pygame.K_UP:
                            self.speed_factor = min(self.speed_factor * 2, 200)
                        elif event.key == pygame.K_DOWN:
                            self.speed_factor = max(self.speed_factor / 2, 0)
                        elif event.key == pygame.K_SPACE:
                            # 空格暂停/恢复
                            if self.speed_factor > 0:
                                self._paused_speed = self.speed_factor
                                self.speed_factor  = 0
                            else:
                                self.speed_factor = getattr(self, '_paused_speed', 20.0)

                elif event.type == pygame.MOUSEWHEEL:
                    mx, _ = pygame.mouse.get_pos()
                    if mx >= WINDOW_W - 260:
                        self._log_scroll = max(0, self._log_scroll - event.y)

            if self._stop_flag:
                running = False

            now = pygame.time.get_ticks()
            delta_ms = now - prev_ticks
            prev_ticks = now
            sim_time += delta_ms / 1000.0 * self.speed_factor

            # 消费 state_log 到当前仿真时刻
            with self._lock:
                snapshot = list(self.state_log)

            while log_idx < len(snapshot):
                t, vid, node, state = snapshot[log_idx]
                if t > sim_time:
                    break
                pos = self._node_to_screen(node)
                if pos:
                    self._vehicle_screen[vid] = pos
                self._vehicle_loaded[vid] = (state == 'driving_loaded')
                log_idx += 1

            # 绘制
            screen.fill(COLOR_BG)
            screen.blit(track_surf, (0, 0))
            self._draw_vehicles(screen, font_s)
            self._draw_kpi_panel(screen, font_m, font_l, sim_time)
            self._draw_controls(screen, font_s, font_m,
                                speed_box_rect, speed_input_active, speed_input_text)

            # 任务完成检测：回放追上仿真结束点时弹窗
            if (self._sim_done and log_idx >= len(self.state_log)
                    and not finish_popup and not return_to_main and not finish_dismissed):
                finish_popup    = True
                finish_timer_ms = pygame.time.get_ticks()

            # 绘制弹窗
            if finish_popup:
                elapsed = pygame.time.get_ticks() - finish_timer_ms
                remaining = max(0, (FINISH_AUTO_MS - elapsed) // 1000)
                self._draw_finish_popup(screen, font_m, font_l, remaining)
                if elapsed >= FINISH_AUTO_MS:
                    running = False   # 30 秒自动关闭

            pygame.display.flip()
            clock.tick(FPS)

        pygame.quit()
        return return_to_main

    def _draw_finish_popup(self, screen, font_m, font_l, remaining_s: int):
        """绘制任务完成弹窗"""
        ow, oh = 340, 140
        ox = (WINDOW_W - ow) // 2
        oy = (WINDOW_H - oh) // 2

        # 半透明遮罩
        overlay = pygame.Surface((WINDOW_W, WINDOW_H), pygame.SRCALPHA)
        overlay.fill((0, 0, 0, 120))
        screen.blit(overlay, (0, 0))

        # 弹窗背景
        pygame.draw.rect(screen, (255, 255, 255), (ox, oy, ow, oh), border_radius=8)
        pygame.draw.rect(screen, (180, 180, 180), (ox, oy, ow, oh), 2, border_radius=8)

        # 标题
        title = font_l.render('任务已全部完成！', True, (30, 130, 30))
        screen.blit(title, (ox + (ow - title.get_width()) // 2, oy + 16))

        # 倒计时提示
        hint = font_m.render(f'{remaining_s} 秒后自动关闭', True, (120, 120, 120))
        screen.blit(hint, (ox + (ow - hint.get_width()) // 2, oy + 50))

        # 按钮：是（返回主界面）/ 否（保留）
        yes_rect = pygame.Rect(ox + ow//2 - 110, oy + oh - 46, 90, 34)
        no_rect  = pygame.Rect(ox + ow//2 + 20,  oy + oh - 46, 90, 34)

        mx, my = pygame.mouse.get_pos()
        yes_col = (60, 140, 60)  if yes_rect.collidepoint(mx, my) else (80, 160, 80)
        no_col  = (160, 80, 80)  if no_rect.collidepoint(mx, my)  else (180, 100, 100)

        pygame.draw.rect(screen, yes_col, yes_rect, border_radius=5)
        pygame.draw.rect(screen, no_col,  no_rect,  border_radius=5)

        yes_lbl = font_m.render('是（返回）', True, (255, 255, 255))
        no_lbl  = font_m.render('否（保留）', True, (255, 255, 255))
        screen.blit(yes_lbl, (yes_rect.x + (yes_rect.w - yes_lbl.get_width()) // 2,
                               yes_rect.y + (yes_rect.h - yes_lbl.get_height()) // 2))
        screen.blit(no_lbl,  (no_rect.x  + (no_rect.w  - no_lbl.get_width())  // 2,
                               no_rect.y  + (no_rect.h  - no_lbl.get_height()) // 2))

    # ── 仿真线程 ──────────────────────────────────────────────
    def _start_sim_thread(self):
        from simulation.engine import run_simulation

        def _run():
            log = []
            def progress_cb(env, metrics, slog):
                with self._lock:
                    self.state_log.extend(slog[len(self.state_log):])
                    self._live_metrics = metrics

            m = run_simulation(
                num_vehicles=self.num_vehicles,
                num_tasks=self.num_tasks,
                sim_duration=self.sim_duration,
                seed=self.seed,
                state_log=log,
                progress_callback=progress_cb,
                mode=self.mode,
            )
            with self._lock:
                self.state_log.extend(log[len(self.state_log):])
                self.metrics_holder.append(m)
                self._live_metrics = m
            self._sim_done = True

        t = threading.Thread(target=_run, daemon=True)
        t.start()

    # ── 渲染轨道底图 ──────────────────────────────────────────
    def _render_track(self, font) -> pygame.Surface:
        surf = pygame.Surface((WINDOW_W, WINDOW_H), pygame.SRCALPHA)
        surf.fill((0, 0, 0, 0))

        tc = COLOR_TRACK
        lw = 6

        # ── 路径关键点（来自DXF"路径关键点"图层）────────────────
        P1  = cad_to_screen(2761755, 770494)
        P2  = cad_to_screen(2812064, 770494)
        P3  = cad_to_screen(2812064, 766492)
        P4  = cad_to_screen(2766064, 766491)
        P5  = cad_to_screen(2764064, 696059)
        P6  = cad_to_screen(2762064, 694059)
        P7  = cad_to_screen(2761055, 694059)
        P8  = cad_to_screen(2759055, 696059)
        P9  = cad_to_screen(2764066, 764492)
        P10 = cad_to_screen(2759057, 768492)

        # ── 段1：顶部水平段 P1→P2（含站台1-12）─────────────────
        offp1 = [P1[0] - 4, P1[1]]
        pygame.draw.line(surf, tc, offp1, P2, lw)

        # ── 段2：右端半圆 P2→P3，向右凸出
        # center=midpoint(P2,P3)，r=竖向间距的一半
        # pygame CCW: -pi/2(下)→+pi/2(上) 扫过右侧半圆
        r2 = max(abs(P3[1] - P2[1]) // 2, 1)
        c2 = ((P2[0] + P3[0]) // 2, (P2[1] + P3[1]) // 2)
        pygame.draw.arc(surf, tc,
                        (c2[0] - r2, c2[1] - r2, r2 * 2 + 4, r2 * 2 + 4),
                        -math.pi * 0.5, math.pi * 0.5, lw)

        # ── 段3：返回水平段 P3→P4
        pygame.draw.line(surf, tc, P3, P4, lw)

        # ── 段4：左端四分之一弧 P4→P9（水平→垂直下行）
        # 角点=(P9.x, P4.y)，P4在右，P9在下，右下象限
        # pygame CCW: -pi/2(下)→0(右) 扫过右下象限
        offset4 = 13
        offset4x = offset4
        offset4y = offset4
        c4 = (P9[0] + offset4x, P4[1] + offset4y)
        r4x = abs(P4[0] - P9[0])
        r4y = abs(P9[1] - P4[1])
        pygame.draw.arc(surf, tc,
                        (c4[0] - r4x, c4[1] - r4y, r4x * 2 + 2, r4y * 2 + 2),
                        math.pi * 0.5, -math.pi, lw)

        # ── 段5：外侧垂直下行 P9→P5（含站台13-33）
        offp5 = [P5[0], P5[1] + 4]
        pygame.draw.line(surf, tc, P9, offp5, lw)

        # ── 段6a：底部右侧四分之一弧 P5→P6（垂直下行→左行）
        # 角点=(P6.x, P5.y)，P5在右，P6在下，右下象限
        # pygame CCW: -pi/2(下)→0(右)
        offset5 = 2
        c6a = (P6[0] + offset5, P5[1] + offset5)
        r6ax = abs(P5[0] - P6[0])
        r6ay = abs(P6[1] - P5[1])
        pygame.draw.arc(surf, tc,
                        (c6a[0] - r6ax, c6a[1] - r6ay, r6ax * 2 + 2, r6ay * 2 + 2),
                        -math.pi * 0.5, 0, lw)

        # ── 段6b：底部水平直线 P6→P7
        offp6b = [P6[0] + 4, P6[1]]
        offp7b = [P7[0] - 4, P7[1]]
        pygame.draw.line(surf, tc, offp6b, offp7b, lw)

        # ── 段6c：底部左侧四分之一弧 P7→P8（左行→垂直上行）
        # 角点=(P8.x, P7.y)，P7在右，P8在上，右上象限
        # pygame CCW: 0(右)→+pi/2(上)
        offset6cx = 13
        offset6cy = 10
        c6c = (P8[0] + offset6cx, P7[1] - offset6cy)
        r6cx = abs(P7[0] - P8[0])
        r6cy = abs(P8[1] - P7[1])
        pygame.draw.arc(surf, tc,
                        (c6c[0] - r6cx, c6c[1] - r6cy, r6cx * 2, r6cy * 2),
                        -math.pi, -math.pi * 0.5, lw)

        # ── 段7：内侧垂直上行 P8→P10
        offp8 = [P8[0], P8[1] + 5]
        pygame.draw.line(surf, tc, offp8, P10, lw)

        # ── 段8：左端四分之一弧 P10→P1（垂直上行→水平右行）
        # 角点=(P10.x, P1.y)，P10在下，P1在右，右下象限（椭圆）
        # pygame CCW: -pi/2(下)→0(右)
        c8 = (P10[0], P1[1])
        r8x = abs(P1[0] - P10[0])
        r8y = abs(P10[1] - P1[1])
        pygame.draw.arc(surf, tc,
                        (c8[0] - r8x + 18, c8[1] - r8y + 12, r8x * 2, r8y * 2 + 14),
                        math.pi * 0.5, -math.pi, lw)

        # ── 方向箭头 ──────────────────────────────────────────
        _draw_arrow(surf, P1, P2, tc)          # 顶部→右
        _draw_arrow(surf, P3, P4, tc)          # 返回←左
        _draw_arrow(surf, P9, P5, tc)          # 外侧↓下行
        _draw_arrow(surf, P8, P10, tc)         # 内侧↑上行

        # ── 绘制停车位标记（返回段上的小菱形）────────────────────
        for pk in PARKING_NODES:
            px, py = cad_to_screen(*PARKING_NODE_COORDS[pk])
            size = 5
            pts = [(px, py - size), (px + size, py),
                   (px, py + size), (px - size, py)]
            pygame.draw.polygon(surf, (160, 160, 100), pts)

        # ── 绘制站台（20×20px，大于小车圆点）────────────────────
        for sid, info in STATION_INFO.items():
            sx, sy = cad_to_screen(info['x'], info['y'])
            func = info['func']
            color = (COLOR_STATION_IN  if func == INBOUND_ONLY else
                     COLOR_STATION_OUT if func == OUTBOUND_ONLY else
                     COLOR_STATION_DU)
            pygame.draw.rect(surf, color, (sx - 10, sy - 10, 20, 20))
            pygame.draw.rect(surf, (80, 80, 80), (sx - 10, sy - 10, 20, 20), 1)
            lbl = font.render(str(sid), True, COLOR_TEXT)
            if 1 <= sid <= 12:
                surf.blit(lbl, (sx - lbl.get_width() // 2, sy - 10 - lbl.get_height()))
            else:
                surf.blit(lbl, (sx + 12, sy - 6))

        return surf

    def _draw_vehicles(self, screen, font):
        for vid, (sx, sy) in self._vehicle_screen.items():
            color = COLOR_VEHICLE[vid % len(COLOR_VEHICLE)]
            if getattr(self, '_vehicle_loaded', {}).get(vid, False):
                # 满载：实心原色
                pygame.draw.circle(screen, color, (sx, sy), 9)
            else:
                # 空载：白色填充 + 原色描边
                pygame.draw.circle(screen, (255, 255, 255), (sx, sy), 9)
                pygame.draw.circle(screen, color, (sx, sy), 9, 2)
            lbl = font.render(str(vid), True, color if not getattr(self, '_vehicle_loaded', {}).get(vid, False) else (255, 255, 255))
            screen.blit(lbl, (sx - lbl.get_width() // 2, sy - lbl.get_height() // 2))

    def _draw_kpi_panel(self, screen, font_m, font_l, sim_time: float):
        panel_x = WINDOW_W - 260
        panel_h = WINDOW_H - 20
        panel_rect = pygame.Rect(panel_x, 10, 245, panel_h)
        panel_surf = pygame.Surface((245, panel_h), pygame.SRCALPHA)
        panel_surf.fill((255, 255, 255, 200))
        screen.blit(panel_surf, (panel_x, 10))
        pygame.draw.rect(screen, (180, 180, 180), panel_rect, 1)

        with self._lock:
            live = self._live_metrics
            task_log = list(live.task_log) if live else []

        # 已回放到当前 sim_time 的完成任务数（从 throughput_log 推算）
        if live and live.throughput_log:
            completed = 0
            for t_done, cnt in live.throughput_log:
                if t_done <= sim_time:
                    completed = cnt
                else:
                    break
        else:
            completed = 0

        # 显示时间：任务全部完成后固定显示实际耗时，否则显示回放时间
        end_t = live.sim_end_time if live else 0.0
        all_done = (completed >= self.num_tasks)
        display_time = end_t if (end_t > 0 and all_done) else sim_time
        throughput = completed / (max(display_time, 1) / 3600)

        lines = [
            ('RGV 仿真结果', font_l, (40, 40, 40)),
            (f'仿真时间: {display_time/60:.1f} min', font_m, (80, 80, 80)),
            (f'小车数量: {self.num_vehicles}', font_m, (80, 80, 80)),
            (f'完成任务: {completed} / {self.num_tasks}', font_m, (20, 120, 20)),
            (f'吞吐量: {throughput:.1f} 件/h', font_m, (20, 80, 160)),
        ]

        y = 20
        for text, fnt, color in lines:
            surf = fnt.render(text, True, color)
            screen.blit(surf, (panel_x + 10, 10 + y))
            y += surf.get_height() + 6

        # 图例
        y += 6
        for label, color in [('仅入库站', COLOR_STATION_IN),
                              ('仅出库站', COLOR_STATION_OUT),
                              ('双功能站', COLOR_STATION_DU)]:
            pygame.draw.rect(screen, color, (panel_x + 10, 10 + y, 14, 14))
            lbl = font_m.render(label, True, COLOR_TEXT)
            screen.blit(lbl, (panel_x + 30, 10 + y - 1))
            y += 22

        # 任务完成日志（只显示当前回放时刻已完成的条目）
        visible_log = task_log[:completed]
        y += 10
        pygame.draw.line(screen, (180, 180, 180),
                         (panel_x + 5, 10 + y), (panel_x + 240, 10 + y), 1)
        y += 8
        log_title = font_m.render(f'完成记录 ({len(visible_log)} 条):', True, (60, 60, 60))
        screen.blit(log_title, (panel_x + 10, 10 + y))
        y += log_title.get_height() + 4

        # 日志区可用高度
        log_area_top = 10 + y
        log_area_h   = WINDOW_H - 20 - log_area_top - 4
        if log_area_h < 20:
            return

        font_log  = pygame.font.SysFont('microsoftyahei', 11)
        line_h    = font_log.get_height() + 2
        max_lines = max(1, log_area_h // line_h)

        # 计算滚动范围
        total = len(visible_log)
        max_scroll = max(0, total - max_lines)
        self._log_scroll = min(self._log_scroll, max_scroll)
        start = total - max_lines - self._log_scroll
        start = max(0, start)
        visible = visible_log[start: start + max_lines]

        # 裁剪绘制区域
        clip_rect = pygame.Rect(panel_x + 4, log_area_top, 240, log_area_h)
        screen.set_clip(clip_rect)
        for i, entry in enumerate(visible):
            s = font_log.render(entry, True, (50, 100, 50))
            screen.blit(s, (panel_x + 6, log_area_top + i * line_h))
        screen.set_clip(None)

        # 滚动条
        if total > max_lines:
            sb_x     = panel_x + 240
            sb_h     = log_area_h
            thumb_h  = max(12, sb_h * max_lines // total)
            thumb_y  = log_area_top + (sb_h - thumb_h) * (max_scroll - self._log_scroll) // max(1, max_scroll)
            pygame.draw.rect(screen, (210, 210, 210), (sb_x, log_area_top, 5, sb_h))
            pygame.draw.rect(screen, (140, 140, 200), (sb_x, thumb_y, 5, thumb_h))

    def _draw_controls(self, screen, font_s, font_m,
                        speed_box_rect, active: bool, input_text: str):
        """底部控制栏：倍速输入框 + 快捷键提示"""
        # 倍速标签
        lbl = font_m.render('倍速:', True, (80, 80, 80))
        screen.blit(lbl, (10, WINDOW_H - 52))

        box_x = 10 + lbl.get_width() + 4
        speed_box_rect.x = box_x
        speed_box_rect.y = WINDOW_H - 52

        # 文本框背景
        box_color  = (255, 255, 220) if active else (240, 240, 240)
        border_col = (80, 120, 200)  if active else (180, 180, 180)
        pygame.draw.rect(screen, box_color,  speed_box_rect, border_radius=3)
        pygame.draw.rect(screen, border_col, speed_box_rect, 1, border_radius=3)

        display_str = input_text if active else f'{self.speed_factor:.0f}x'
        txt_surf = font_m.render(display_str, True, (40, 40, 40))
        screen.blit(txt_surf, (speed_box_rect.x + 4,
                               speed_box_rect.y + (speed_box_rect.h - txt_surf.get_height()) // 2))

        # 光标
        if active and (pygame.time.get_ticks() // 500) % 2 == 0:
            cx = speed_box_rect.x + 4 + txt_surf.get_width() + 1
            cy = speed_box_rect.y + 3
            pygame.draw.line(screen, (40, 40, 40), (cx, cy), (cx, cy + speed_box_rect.h - 6), 1)

        # 暂停状态提示
        paused = (self.speed_factor == 0)
        if paused:
            pause_lbl = font_m.render('⏸ 已暂停', True, (200, 80, 20))
            screen.blit(pause_lbl, (speed_box_rect.right + 12, WINDOW_H - 52))

        # 快捷键提示行
        hint = font_s.render(
            'ESC 退出 | ↑↓ 调节倍速 | 空格 暂停/恢复 | 点击倍速框输入后按 Enter 确认',
            True, (140, 140, 140))
        screen.blit(hint, (10, WINDOW_H - 18))

    def _node_to_screen(self, node) -> tuple | None:
        """将轨道节点映射到屏幕坐标"""
        if isinstance(node, int) and node in STATION_INFO:
            info = STATION_INFO[node]
            return cad_to_screen(info['x'], info['y'])
        if node in PARKING_NODE_COORDS:
            return cad_to_screen(*PARKING_NODE_COORDS[node])
        special = {
            NODE_BOTTOM_CURVE_END:   (2759055, 696059),   # P8
            NODE_BOTTOM_CURVE_START: (2764064, 696059),   # P5
            NODE_TOP_CURVE_START:    (2759057, 768492),   # P10
            NODE_TOP_CURVE_END:      (2761755, 770494),   # P1
            NODE_RIGHT_CURVE_START:  (2812064, 770494),   # P2
            NODE_RIGHT_CURVE_END:    (2812064, 766492),   # P3
            NODE_LEFT_BEND_MID:      (2766064, 766491),   # P4
            NODE_OUTER_TOP:          (2764066, 764492),   # P9
            NODE_BOTTOM_MID_LEFT:    (2762064, 694059),   # P6
            NODE_BOTTOM_MID_RIGHT:   (2761055, 694059),   # P7
        }
        if node in special:
            return cad_to_screen(*special[node])
        return None


def _draw_arrow(surf, p1, p2, color, size=8):
    """在线段终点绘制方向箭头"""
    dx, dy = p2[0] - p1[0], p2[1] - p1[1]
    length = math.sqrt(dx*dx + dy*dy)
    if length < 1:
        return
    ux, uy = dx/length, dy/length
    mid = ((p1[0]+p2[0])//2, (p1[1]+p2[1])//2)
    tip = (mid[0] + int(ux*size), mid[1] + int(uy*size))
    left  = (mid[0] + int(-uy*size*0.5 - ux*size*0.5),
             mid[1] + int( ux*size*0.5 - uy*size*0.5))
    right = (mid[0] + int( uy*size*0.5 - ux*size*0.5),
             mid[1] + int(-ux*size*0.5 - uy*size*0.5))
    pygame.draw.polygon(surf, color, [tip, left, right])


def launch_animation(num_vehicles: int = 8, num_tasks: int = 100,
                     sim_duration: float = 3600.0, seed: int = 42,
                     speed_factor: float = 20.0, mode: str = 'ga'):
    """便捷启动函数，便于测试"""
    animator = TrackAnimator(
        num_vehicles=num_vehicles,
        num_tasks=num_tasks,
        sim_duration=sim_duration,
        seed=seed,
        speed_factor=speed_factor,
        mode=mode,
    )
    animator.run()


if __name__ == '__main__':
    launch_animation(num_vehicles=8)
