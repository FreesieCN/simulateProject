"""
RGV 环形轨道穿梭车仿真系统 — 主入口

用法：
  py -3.12 main.py            # 默认：运行参数扫描 + 输出图表
  py -3.12 main.py animate    # 运行动画（8辆车，20倍速）
  py -3.12 main.py sweep      # 参数扫描并保存 Excel + 图表
  py -3.12 main.py quick      # 快速单次仿真（打印指标）
"""
import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), 'src'))

# 修复 PyQt5 平台插件路径（需在 import PyQt5 之前设置）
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


def cmd_quick():
    from simulation.engine import run_simulation
    print("── 快速仿真（8辆车，100任务）──")
    m = run_simulation(num_vehicles=8, num_tasks=100, sim_duration=3600, seed=42)
    print(f"  完成任务数 : {m.completed_tasks}")
    print(f"  实际耗时   : {m.sim_end_time:.1f} s ({m.sim_end_time/60:.1f} min)")
    print(f"  吞吐量     : {m.throughput_per_hour():.1f} 件/h")
    print(f"  平均等待   : {m.avg_wait():.1f} s")
    print(f"  平均周期   : {m.avg_cycle():.1f} s")
    util = sum(m.vehicle_busy_time.values()) / (8 * m.sim_end_time) * 100
    print(f"  车辆利用率 : {util:.1f} %")


def cmd_sweep():
    from experiment.sweep import run_sweep
    results = run_sweep(
        vehicle_range=[2, 4, 6, 8, 10, 12, 14],
        num_tasks=100,
        sim_duration=3600.0,
        seeds=[42, 123, 137, 161, 213],
        output_dir=os.path.join(os.path.dirname(__file__), 'tmp'),
    )
    print("\n── 扫描结果汇总 ──")
    print(f"{'车辆数':>6} {'吞吐/h':>8} {'等待(s)':>9} {'周期(s)':>9} {'利用率%':>8}")
    for _, row in results.iterrows():
        print(f"{int(row.num_vehicles):>6} {row.throughput_ph:>8.1f} "
              f"{row.avg_wait_s:>9.1f} {row.avg_cycle_s:>9.1f} "
              f"{row.avg_util_pct:>8.1f}")


def cmd_animate():
    from visualization.animator import launch_animation
    print("启动动画（8辆车，20倍速）...")
    print("  ↑↓ 键调节速度，ESC 退出")
    launch_animation(num_vehicles=8, num_tasks=100, sim_duration=3600,
                     seed=42, speed_factor=20.0)


def main():
    mode = sys.argv[1].lower() if len(sys.argv) > 1 else 'gui'

    if mode == 'animate':
        cmd_animate()
    elif mode == 'quick':
        cmd_quick()
    elif mode == 'sweep':
        cmd_sweep()
    else:
        from visualization.gui import launch_gui
        launch_gui(output_dir=os.path.join(os.path.dirname(__file__), 'tmp'))


if __name__ == '__main__':
    main()
