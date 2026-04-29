"""
RGV 仿真系统 — PyQt5 图形化主界面
"""
import sys
import os
import json
import threading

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

import site as _site
for _sp in _site.getsitepackages():
    if _sp not in sys.path:
        sys.path.append(_sp)

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QLabel, QTextEdit, QMessageBox, QGroupBox,
    QDialog, QFormLayout, QDialogButtonBox, QSpinBox, QComboBox,
)
from PyQt5.QtCore import Qt, QThread, pyqtSignal, QTimer
from PyQt5.QtGui import QFont, QTextCursor


# ── 配置管理 ─────────────────────────────────────────────────
class AppConfig:
    DEFAULTS = {'num_vehicles': 8, 'num_tasks': 100, 'sim_mode': 'ga'}

    def __init__(self, config_path: str):
        self._path = config_path
        self._data = dict(self.DEFAULTS)
        self._load()

    def _load(self):
        try:
            if os.path.exists(self._path):
                with open(self._path, 'r', encoding='utf-8') as f:
                    saved = json.load(f)
                for k, v in saved.items():
                    if k in self._data:
                        if k == 'sim_mode':
                            self._data[k] = str(v)
                        else:
                            self._data[k] = int(v)
        except Exception:
            pass

    def save(self):
        os.makedirs(os.path.dirname(self._path), exist_ok=True)
        with open(self._path, 'w', encoding='utf-8') as f:
            json.dump(self._data, f, ensure_ascii=False, indent=2)

    @property
    def num_vehicles(self) -> int:
        return self._data['num_vehicles']

    @num_vehicles.setter
    def num_vehicles(self, v: int):
        self._data['num_vehicles'] = max(1, min(20, int(v)))

    @property
    def num_tasks(self) -> int:
        return self._data['num_tasks']

    @num_tasks.setter
    def num_tasks(self, v: int):
        self._data['num_tasks'] = max(1, min(500, int(v)))

    @property
    def sim_mode(self) -> str:
        return self._data.get('sim_mode', 'ga')

    @sim_mode.setter
    def sim_mode(self, v: str):
        self._data['sim_mode'] = v if v in ('fcfs', 'fast', 'ga') else 'ga'

    @property
    def use_ga(self) -> bool:
        return self.sim_mode == 'ga'


# ── 设置对话框 ───────────────────────────────────────────────
class SettingsDialog(QDialog):
    def __init__(self, config: AppConfig, parent=None):
        super().__init__(parent)
        self.config = config
        self.setWindowTitle('仿真参数设置')
        self.setMinimumWidth(320)
        self.setFont(QFont('Microsoft YaHei', 10))

        layout = QVBoxLayout(self)
        layout.setSpacing(16)
        layout.setContentsMargins(24, 20, 24, 16)

        title = QLabel('仿真参数设置')
        title.setAlignment(Qt.AlignCenter)
        title.setFont(QFont('Microsoft YaHei', 13, QFont.Bold))
        layout.addWidget(title)

        form = QFormLayout()
        form.setSpacing(12)
        form.setLabelAlignment(Qt.AlignRight)

        # 小车数量
        self.spin_vehicles = QSpinBox()
        self.spin_vehicles.setRange(1, 20)
        self.spin_vehicles.setValue(config.num_vehicles)
        self.spin_vehicles.setMinimumHeight(32)
        self.spin_vehicles.setFont(QFont('Microsoft YaHei', 11))
        self.spin_vehicles.setSuffix('  辆')
        form.addRow(QLabel('小车数量：'), self.spin_vehicles)

        # 任务总数
        self.spin_tasks = QSpinBox()
        self.spin_tasks.setRange(1, 500)
        self.spin_tasks.setValue(config.num_tasks)
        self.spin_tasks.setMinimumHeight(32)
        self.spin_tasks.setFont(QFont('Microsoft YaHei', 11))
        self.spin_tasks.setSuffix('  个')
        form.addRow(QLabel('任务总数：'), self.spin_tasks)

        # 调度模式
        self.combo_mode = QComboBox()
        self.combo_mode.setMinimumHeight(32)
        self.combo_mode.setFont(QFont('Microsoft YaHei', 11))
        self.combo_mode.addItem('原调度模式', 'fcfs')
        self.combo_mode.addItem('在线模式',   'fast')
        self.combo_mode.addItem('GA 模式',    'ga')
        mode_idx = {'fcfs': 0, 'fast': 1, 'ga': 2}
        self.combo_mode.setCurrentIndex(mode_idx.get(config.sim_mode, 2))
        form.addRow(QLabel('调度模式：'), self.combo_mode)

        layout.addLayout(form)

        # 范围提示
        hint = QLabel('小车数量范围：1 ~ 20　　任务总数范围：1 ~ 500')
        hint.setStyleSheet('color: gray; font-size: 9pt;')
        hint.setAlignment(Qt.AlignCenter)
        layout.addWidget(hint)

        # 按钮
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText('保存')
        buttons.button(QDialogButtonBox.Cancel).setText('取消')
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _save(self):
        self.config.num_vehicles = self.spin_vehicles.value()
        self.config.num_tasks    = self.spin_tasks.value()
        self.config.sim_mode     = self.combo_mode.currentData()
        self.config.save()
        self.accept()


# ── 说明对话框 ───────────────────────────────────────────────
class AboutDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle('程序说明')
        self.setMinimumWidth(380)
        self.setFont(QFont('Microsoft YaHei', 10))

        layout = QVBoxLayout(self)
        layout.setSpacing(16)
        layout.setContentsMargins(28, 24, 28, 20)

        title = QLabel('程序说明')
        title.setAlignment(Qt.AlignCenter)
        title.setFont(QFont('Microsoft YaHei', 13, QFont.Bold))
        layout.addWidget(title)

        text = QLabel(
            '本程序用于仿真建模展示\n'
            '作者：李志远\n\n'
            '原调度模式：按任务到达顺序（FCFS）分配，\n'
            '作为基准对照模式\n\n'
            '在线模式：使用就近规则动态调度，\n'
            '仿真按规则实时进行\n\n'
            'GA 模式：使用组合遗传算法进行预运算，\n'
            '仿真仅用于展示效果'
        )
        text.setAlignment(Qt.AlignLeft)
        text.setFont(QFont('Microsoft YaHei', 11))
        text.setWordWrap(True)
        text.setStyleSheet('line-height: 160%; color: #333;')
        layout.addWidget(text)

        btn = QDialogButtonBox(QDialogButtonBox.Ok)
        btn.button(QDialogButtonBox.Ok).setText('关闭')
        btn.accepted.connect(self.accept)
        layout.addWidget(btn)


# ── 后台任务线程 ─────────────────────────────────────────────
class ScheduleWorker(QThread):
    finished = pyqtSignal(object)   # emits dict of paths
    error    = pyqtSignal(str)

    def __init__(self, output_dir: str, num_vehicles: int, num_tasks: int,
                 metrics=None):
        super().__init__()
        self.output_dir  = output_dir
        self.num_vehicles = num_vehicles
        self.num_tasks   = num_tasks
        self.metrics     = metrics  # pre-existing SimMetrics, or None

    def run(self):
        try:
            from experiment.schedule import generate_schedule
            metrics = self.metrics
            if metrics is None or not metrics.finished_tasks:
                from simulation.engine import run_simulation
                metrics = run_simulation(
                    num_vehicles=self.num_vehicles,
                    num_tasks=self.num_tasks,
                    sim_duration=3600.0,
                    seed=42,
                )
            paths = generate_schedule(metrics, self.num_vehicles, self.output_dir)
            self.finished.emit(paths)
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


class ComparisonWorker(QThread):
    finished = pyqtSignal(str)   # emits image path
    error    = pyqtSignal(str)

    def __init__(self, output_dir: str, num_tasks: int, vehicle_range: list):
        super().__init__()
        self.output_dir    = output_dir
        self.num_tasks     = num_tasks
        self.vehicle_range = vehicle_range

    def run(self):
        try:
            from experiment.sweep import run_comparison_sweep
            run_comparison_sweep(
                vehicle_range=self.vehicle_range,
                num_tasks=self.num_tasks,
                sim_duration=3600.0,
                seeds=[42, 123, 137, 161, 213],
                output_dir=self.output_dir,
            )
            self.finished.emit(os.path.join(self.output_dir, 'comparison_chart.png'))
        except Exception as e:
            self.error.emit(str(e))


# ── 主窗口 ───────────────────────────────────────────────────
class RGVMainWindow(QMainWindow):
    def __init__(self, output_dir: str):
        super().__init__()
        self.output_dir = output_dir
        self.config     = AppConfig(os.path.join(output_dir, 'config.json'))
        self.animator   = None
        self._anim_thread     = None
        self._schedule_worker = None
        self._chart_worker    = None
        self._comparison_worker = None

        self.setWindowTitle('RGV 环形轨道穿梭车仿真系统')
        self.setMinimumSize(500, 580)

        self._build_ui()

        self._poll_timer = QTimer(self)
        self._poll_timer.timeout.connect(self._poll_task_log)
        self._poll_timer.setInterval(500)

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setSpacing(12)
        root.setContentsMargins(20, 16, 20, 16)

        # 标题行（标题 + ? 说明按钮 + ⚙ 设置按钮）
        title_row = QHBoxLayout()
        title = QLabel('RGV 环形轨道穿梭车仿真系统')
        title.setAlignment(Qt.AlignCenter)
        title.setFont(QFont('Microsoft YaHei', 15, QFont.Bold))
        title_row.addWidget(title, 1)

        btn_style = (
            'QPushButton{background:#f0f0f0;border:1px solid #bbb;border-radius:4px;}'
            'QPushButton:hover{background:#e0e8f8;}'
        )

        self.btn_about = QPushButton('?')
        self.btn_about.setFixedSize(32, 32)
        self.btn_about.setFont(QFont('Microsoft YaHei', 12, QFont.Bold))
        self.btn_about.setStyleSheet(btn_style)
        self.btn_about.setToolTip('程序说明')
        self.btn_about.clicked.connect(self._open_about)
        title_row.addWidget(self.btn_about)

        self.btn_settings = QPushButton('⚙ 设置')
        self.btn_settings.setFixedSize(72, 32)
        self.btn_settings.setFont(QFont('Microsoft YaHei', 10))
        self.btn_settings.setStyleSheet(btn_style)
        self.btn_settings.clicked.connect(self._open_settings)
        title_row.addWidget(self.btn_settings)
        root.addLayout(title_row)

        # 当前配置提示
        self.lbl_config = QLabel()
        self._refresh_config_label()
        self.lbl_config.setAlignment(Qt.AlignCenter)
        self.lbl_config.setStyleSheet('color: #555; font-size: 10pt;')
        root.addWidget(self.lbl_config)

        # ── 控制按钮组 ──
        btn_group = QGroupBox('控制面板')
        btn_layout = QVBoxLayout(btn_group)
        btn_layout.setSpacing(10)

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

        row2 = QHBoxLayout()
        self.btn_sweep = QPushButton('生成调度方案')
        self.btn_sweep.setMinimumHeight(40)
        self.btn_sweep.setFont(QFont('Microsoft YaHei', 11))
        self.btn_sweep.clicked.connect(self._run_schedule)
        self.lbl_sweep_status = QLabel('导出调度记录、任务清单、绩效汇总')
        self.lbl_sweep_status.setStyleSheet('color: gray;')
        row2.addWidget(self.btn_sweep, 2)
        row2.addWidget(self.lbl_sweep_status, 3)
        btn_layout.addLayout(row2)

        row3 = QHBoxLayout()
        self.btn_comparison = QPushButton('生成对比结果')
        self.btn_comparison.setMinimumHeight(40)
        self.btn_comparison.setFont(QFont('Microsoft YaHei', 11))
        self.btn_comparison.clicked.connect(self._run_comparison)
        self.lbl_comparison_status = QLabel('多车辆数仿真对比，保存图表')
        self.lbl_comparison_status.setStyleSheet('color: gray;')
        row3.addWidget(self.btn_comparison, 2)
        row3.addWidget(self.lbl_comparison_status, 3)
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

        self._log_count = 0

    def _refresh_config_label(self):
        mode_labels = {'fcfs': '原调度模式', 'fast': '在线模式', 'ga': 'GA 模式'}
        mode_label = mode_labels.get(self.config.sim_mode, self.config.sim_mode)
        self.lbl_config.setText(
            f'当前配置：小车数量 {self.config.num_vehicles} 辆　'
            f'任务总数 {self.config.num_tasks} 个　调度模式：{mode_label}'
        )

    # ── 设置 ────────────────────────────────────────────────
    def _open_settings(self):
        dlg = SettingsDialog(self.config, self)
        if dlg.exec_() == QDialog.Accepted:
            self._refresh_config_label()
            if self._anim_thread and self._anim_thread.is_alive():
                self.lbl_anim_status.setText('状态：运行中（重启后生效）')

    def _open_about(self):
        AboutDialog(self).exec_()

    # ── 动画控制 ────────────────────────────────────────────
    def _toggle_animation(self):
        if self._anim_thread and self._anim_thread.is_alive():
            if self.animator:
                self.animator.stop()
            self.btn_anim.setText('开始动画')
            self.lbl_anim_status.setText('状态：已停止')
            self.lbl_anim_status.setStyleSheet('color: gray;')
            self._poll_timer.stop()
            self._log_count = 0
        else:
            self._start_animation()

    def _start_animation(self):
        from visualization.animator import TrackAnimator

        self.animator = TrackAnimator(
            num_vehicles=self.config.num_vehicles,
            num_tasks=self.config.num_tasks,
            sim_duration=3600.0,
            seed=42,
            speed_factor=20.0,
            mode=self.config.sim_mode,
        )

        def _run():
            returned = self.animator.run()
            from PyQt5.QtCore import QTimer as _QT
            if returned:
                _QT.singleShot(0, self._on_anim_returned)
            else:
                _QT.singleShot(0, self._on_anim_done)

        self._anim_thread = threading.Thread(target=_run, daemon=True)
        self._anim_thread.start()

        self.btn_anim.setText('结束动画')
        self.lbl_anim_status.setText(
            f'状态：运行中（{self.config.num_vehicles} 辆车 / {self.config.num_tasks} 任务）'
        )
        self.lbl_anim_status.setStyleSheet('color: green; font-weight: bold;')
        self._log_count = 0
        self._poll_timer.start()

    def _on_anim_done(self):
        self.btn_anim.setText('开始动画')
        self.lbl_anim_status.setText('状态：已完成')
        self.lbl_anim_status.setStyleSheet('color: #555;')
        self._poll_timer.stop()

    def _on_anim_returned(self):
        """用户在弹窗选择"是（返回）"后回到主界面"""
        self.btn_anim.setText('开始动画')
        self.lbl_anim_status.setText('状态：已返回主界面')
        self.lbl_anim_status.setStyleSheet('color: #555;')
        self._poll_timer.stop()
        self.log_text.clear()
        self._log_count = 0

    # ── 调度方案 ────────────────────────────────────────────
    def _run_schedule(self):
        if self._schedule_worker and self._schedule_worker.isRunning():
            return
        self.btn_sweep.setEnabled(False)
        self.lbl_sweep_status.setText('生成中，请稍候...')
        self.lbl_sweep_status.setStyleSheet('color: #a06000; font-weight: bold;')
        os.makedirs(self.output_dir, exist_ok=True)

        # 优先使用动画已完成的仿真结果
        metrics = None
        if self.animator:
            with self.animator._lock:
                live = self.animator._live_metrics
                if live and live.finished_tasks:
                    metrics = live

        self._schedule_worker = ScheduleWorker(
            self.output_dir,
            self.config.num_vehicles,
            self.config.num_tasks,
            metrics=metrics,
        )
        self._schedule_worker.finished.connect(self._on_schedule_done)
        self._schedule_worker.error.connect(self._on_worker_error)
        self._schedule_worker.start()

    def _on_schedule_done(self, paths: dict):
        self.btn_sweep.setEnabled(True)
        self.lbl_sweep_status.setText(f'已保存至：{self.output_dir}')
        self.lbl_sweep_status.setStyleSheet('color: green;')
        msg = '\n'.join([
            '调度方案已导出：',
            f'  调度记录：{paths.get("schedule", "")}',
            f'  任务清单：{paths.get("task_list", "")}',
            f'  绩效汇总：{paths.get("summary", "")}',
        ])
        QMessageBox.information(self, '完成', msg)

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

    # ── 对比结果 ────────────────────────────────────────────
    def _run_comparison(self):
        if self._comparison_worker and self._comparison_worker.isRunning():
            return
        self.btn_comparison.setEnabled(False)
        self.lbl_comparison_status.setText('仿真中，请稍候...')
        self.lbl_comparison_status.setStyleSheet('color: #a06000; font-weight: bold;')
        os.makedirs(self.output_dir, exist_ok=True)
        self._comparison_worker = ComparisonWorker(
            self.output_dir,
            self.config.num_tasks,
            vehicle_range=[2, 4, 6, 8, 10, 12, 14],
        )
        self._comparison_worker.finished.connect(self._on_comparison_done)
        self._comparison_worker.error.connect(self._on_comparison_error)
        self._comparison_worker.start()

    def _on_comparison_done(self, img_path: str):
        self.btn_comparison.setEnabled(True)
        self.lbl_comparison_status.setText(f'已保存：{img_path}')
        self.lbl_comparison_status.setStyleSheet('color: green;')
        QMessageBox.information(self, '完成', f'对比图表已保存：\n{img_path}')

    def _on_comparison_error(self, msg: str):
        self.btn_comparison.setEnabled(True)
        self.lbl_comparison_status.setText('生成失败')
        self.lbl_comparison_status.setStyleSheet('color: red;')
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
