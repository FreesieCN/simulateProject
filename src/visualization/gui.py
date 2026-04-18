"""
RGV 仿真系统 — PyQt5 图形化主界面

三个功能按钮：
  1. 开始/结束动画  → 在独立线程启动/停止 Pygame 动画窗口
  2. 生成调度方案   → 运行参数扫描（35次仿真），保存 Excel + 图表
  3. 生成图片       → 仅生成 sweep_chart.png（需先运行调度方案）

任务日志区：实时显示已完成任务记录（通过轮询 animator 的 metrics）
"""
import sys
import os
import threading

# 修复 PyQt5 在部分 Windows 环境下找不到平台插件的问题
def _fix_qt_plugin_path():
    try:
        import PyQt5
        plugin_path = os.path.join(os.path.dirname(PyQt5.__file__),
                                   'Qt5', 'plugins', 'platforms')
        if os.path.exists(plugin_path):
            os.environ.setdefault('QT_QPA_PLATFORM_PLUGIN_PATH', plugin_path)
    except Exception:
        pass

_fix_qt_plugin_path()

# 确保 site-packages 在 sys.path 中（子线程 import 时可能丢失）
import site as _site
for _sp in _site.getsitepackages():
    if _sp not in sys.path:
        sys.path.append(_sp)

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QLabel, QTextEdit, QMessageBox, QProgressBar,
    QGroupBox,
)
from PyQt5.QtCore import Qt, QThread, pyqtSignal, QTimer
from PyQt5.QtGui import QFont, QTextCursor


# ── 后台任务线程 ─────────────────────────────────────────────
class SweepWorker(QThread):
    finished = pyqtSignal(str)   # 完成后发送结果路径
    error    = pyqtSignal(str)

    def __init__(self, output_dir: str):
        super().__init__()
        self.output_dir = output_dir

    def run(self):
        try:
            from experiment.sweep import run_sweep
            run_sweep(
                vehicle_range=[2, 4, 6, 8, 10, 12, 14],
                num_tasks=100,
                sim_duration=3600.0,
                seeds=[42, 123, 137, 161, 213],
                output_dir=self.output_dir,
            )
            self.finished.emit(self.output_dir)
        except Exception as e:
            self.error.emit(str(e))


class ChartWorker(QThread):
    finished = pyqtSignal(str)
    error    = pyqtSignal(str)

    def __init__(self, output_dir: str):
        super().__init__()
        self.output_dir = output_dir

    def run(self):
        try:
            import pandas as pd
            from experiment.sweep import _plot_results
            excel_path = os.path.join(self.output_dir, 'sweep_results.xlsx')
            if not os.path.exists(excel_path):
                self.error.emit(f'未找到数据文件：{excel_path}\n请先点击"生成调度方案"')
                return
            df = pd.read_excel(excel_path)
            _plot_results(df, self.output_dir)
            self.finished.emit(os.path.join(self.output_dir, 'sweep_chart.png'))
        except Exception as e:
            self.error.emit(str(e))


# ── 主窗口 ───────────────────────────────────────────────────
class RGVMainWindow(QMainWindow):
    def __init__(self, output_dir: str):
        super().__init__()
        self.output_dir = output_dir
        self.animator   = None
        self._anim_thread = None
        self._sweep_worker = None
        self._chart_worker = None

        self.setWindowTitle('RGV 环形轨道穿梭车仿真系统')
        self.setMinimumSize(480, 560)

        self._build_ui()

        # 轮询定时器：更新任务日志
        self._poll_timer = QTimer(self)
        self._poll_timer.timeout.connect(self._poll_task_log)
        self._poll_timer.setInterval(500)

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setSpacing(12)
        root.setContentsMargins(20, 16, 20, 16)

        # 标题
        title = QLabel('RGV 环形轨道穿梭车仿真系统')
        title.setAlignment(Qt.AlignCenter)
        title.setFont(QFont('Microsoft YaHei', 15, QFont.Bold))
        root.addWidget(title)

        # ── 控制按钮组 ──
        btn_group = QGroupBox('控制面板')
        btn_layout = QVBoxLayout(btn_group)
        btn_layout.setSpacing(10)

        # 按钮1：开始/结束动画
        row1 = QHBoxLayout()
        self.btn_anim = QPushButton('开始动画')
        self.btn_anim.setMinimumHeight(40)
        self.btn_anim.setFont(QFont('Microsoft YaHei', 11))
        self.btn_anim.clicked.connect(self._toggle_animation)
        self.lbl_anim_status = QLabel('状态：未启动')
        self.lbl_anim_status.setStyleSheet('color: gray;')
        row1.addWidget(self.btn_anim, 2)
        row1.addWidget(self.lbl_anim_status, 3)
        btn_layout.addLayout(row1)

        # 按钮2：生成调度方案
        row2 = QHBoxLayout()
        self.btn_sweep = QPushButton('生成调度方案')
        self.btn_sweep.setMinimumHeight(40)
        self.btn_sweep.setFont(QFont('Microsoft YaHei', 11))
        self.btn_sweep.clicked.connect(self._run_sweep)
        self.lbl_sweep_status = QLabel('运行参数扫描，保存 Excel')
        self.lbl_sweep_status.setStyleSheet('color: gray;')
        row2.addWidget(self.btn_sweep, 2)
        row2.addWidget(self.lbl_sweep_status, 3)
        btn_layout.addLayout(row2)

        # 按钮3：生成图片
        row3 = QHBoxLayout()
        self.btn_chart = QPushButton('生成图片')
        self.btn_chart.setMinimumHeight(40)
        self.btn_chart.setFont(QFont('Microsoft YaHei', 11))
        self.btn_chart.clicked.connect(self._run_chart)
        self.lbl_chart_status = QLabel('保存 sweep_chart.png')
        self.lbl_chart_status.setStyleSheet('color: gray;')
        row3.addWidget(self.btn_chart, 2)
        row3.addWidget(self.lbl_chart_status, 3)
        btn_layout.addLayout(row3)

        root.addWidget(btn_group)

        # ── 任务日志区 ──
        log_group = QGroupBox('任务完成记录')
        log_layout = QVBoxLayout(log_group)
        self.log_text = QTextEdit()
        self.log_text.setReadOnly(True)
        self.log_text.setFont(QFont('Microsoft YaHei', 10))
        self.log_text.setMinimumHeight(200)
        self.log_text.setStyleSheet('background: #f8f8f8; color: #2a6a2a;')
        log_layout.addWidget(self.log_text)
        root.addWidget(log_group)

        self._log_count = 0   # 已显示的日志条数

    # ── 按钮响应 ─────────────────────────────────────────────
    def _toggle_animation(self):
        if self._anim_thread and self._anim_thread.is_alive():
            # 停止动画
            if self.animator:
                self.animator.stop()
            self.btn_anim.setText('开始动画')
            self.lbl_anim_status.setText('状态：已停止')
            self.lbl_anim_status.setStyleSheet('color: gray;')
            self._poll_timer.stop()
            self._log_count = 0
        else:
            # 启动动画
            self._start_animation()

    def _start_animation(self):
        from visualization.animator import TrackAnimator

        self.animator = TrackAnimator(
            num_vehicles=8,
            num_tasks=100,
            sim_duration=3600.0,
            seed=42,
            speed_factor=20.0,
        )

        def _run():
            self.animator.run()
            # 动画结束后更新按钮状态（跨线程用 QTimer.singleShot）
            from PyQt5.QtCore import QTimer as _QT
            _QT.singleShot(0, self._on_anim_done)

        self._anim_thread = threading.Thread(target=_run, daemon=True)
        self._anim_thread.start()

        self.btn_anim.setText('结束动画')
        self.lbl_anim_status.setText('状态：运行中')
        self.lbl_anim_status.setStyleSheet('color: green; font-weight: bold;')
        self._log_count = 0
        self._poll_timer.start()

    def _on_anim_done(self):
        self.btn_anim.setText('开始动画')
        self.lbl_anim_status.setText('状态：已完成')
        self.lbl_anim_status.setStyleSheet('color: #555;')
        self._poll_timer.stop()

    def _run_sweep(self):
        if self._sweep_worker and self._sweep_worker.isRunning():
            return
        self.btn_sweep.setEnabled(False)
        self.lbl_sweep_status.setText('运行中，请稍候...')
        self.lbl_sweep_status.setStyleSheet('color: #a06000; font-weight: bold;')
        os.makedirs(self.output_dir, exist_ok=True)
        self._sweep_worker = SweepWorker(self.output_dir)
        self._sweep_worker.finished.connect(self._on_sweep_done)
        self._sweep_worker.error.connect(self._on_worker_error)
        self._sweep_worker.start()

    def _on_sweep_done(self, out_dir: str):
        self.btn_sweep.setEnabled(True)
        path = os.path.join(out_dir, 'sweep_results.xlsx')
        self.lbl_sweep_status.setText(f'已保存：{path}')
        self.lbl_sweep_status.setStyleSheet('color: green;')
        QMessageBox.information(self, '完成', f'调度方案已保存：\n{path}')

    def _run_chart(self):
        if self._chart_worker and self._chart_worker.isRunning():
            return
        self.btn_chart.setEnabled(False)
        self.lbl_chart_status.setText('生成中...')
        self.lbl_chart_status.setStyleSheet('color: #a06000; font-weight: bold;')
        self._chart_worker = ChartWorker(self.output_dir)
        self._chart_worker.finished.connect(self._on_chart_done)
        self._chart_worker.error.connect(self._on_worker_error)
        self._chart_worker.start()

    def _on_chart_done(self, img_path: str):
        self.btn_chart.setEnabled(True)
        self.lbl_chart_status.setText(f'已保存：{img_path}')
        self.lbl_chart_status.setStyleSheet('color: green;')
        QMessageBox.information(self, '完成', f'图表已保存：\n{img_path}')

    def _on_worker_error(self, msg: str):
        self.btn_sweep.setEnabled(True)
        self.btn_chart.setEnabled(True)
        self.lbl_sweep_status.setStyleSheet('color: red;')
        self.lbl_chart_status.setStyleSheet('color: red;')
        QMessageBox.critical(self, '错误', msg)

    # ── 任务日志轮询 ─────────────────────────────────────────
    def _poll_task_log(self):
        if not self.animator:
            return
        with self.animator._lock:
            live = self.animator._live_metrics
            if live is None:
                return
            logs = list(live.task_log)

        new_entries = logs[self._log_count:]
        if new_entries:
            for entry in new_entries:
                self.log_text.append(entry)
            self._log_count = len(logs)
            # 自动滚动到底部
            self.log_text.moveCursor(QTextCursor.End)

    def closeEvent(self, event):
        if self.animator:
            self.animator.stop()
        event.accept()


# ── 启动函数 ─────────────────────────────────────────────────
def launch_gui(output_dir: str | None = None):
    if output_dir is None:
        output_dir = os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(__file__))), 'tmp'
        )
    app = QApplication.instance() or QApplication(sys.argv)
    win = RGVMainWindow(output_dir=output_dir)
    win.show()
    sys.exit(app.exec_())


if __name__ == '__main__':
    launch_gui()
