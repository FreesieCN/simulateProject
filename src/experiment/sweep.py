"""
参数扫描：不同车辆数下的系统效率对比

扫描范围：num_vehicles = 2, 4, 6, 8, 10, 12, 14
每个配置运行多个随机种子取均值，结果保存为 Excel 并绘图。
"""
import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

import pandas as pd
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.font_manager as fm
from simulation.engine import run_simulation

# ── 中文字体配置 ─────────────────────────────────────────────
def _setup_font():
    """自动查找可用中文字体"""
    candidates = ['Microsoft YaHei', 'SimHei', 'SimSun', 'Arial Unicode MS']
    available = {f.name for f in fm.fontManager.ttflist}
    for c in candidates:
        if c in available:
            plt.rcParams['font.family'] = c
            break
    plt.rcParams['axes.unicode_minus'] = False

_setup_font()


def run_sweep(
    vehicle_range: list[int] | None = None,
    num_tasks: int = 100,
    sim_duration: float = 3600.0,
    seeds: list[int] | None = None,
    output_dir: str = '.',
) -> pd.DataFrame:
    """
    扫描不同车辆数，返回汇总 DataFrame。

    Parameters
    ----------
    vehicle_range : list[int]
        待扫描的车辆数列表，默认 [2,4,6,8,10,12,14]
    num_tasks     : int
        每次仿真的任务总数
    sim_duration  : float
        仿真时长（秒），默认 3600s = 1h
    seeds         : list[int]
        随机种子列表，对每个配置取均值
    output_dir    : str
        结果文件保存目录

    Returns
    -------
    pd.DataFrame
        列：num_vehicles, throughput_ph, avg_wait_s, avg_cycle_s,
            avg_utilization, completed_tasks（均值±std 合并）
    """
    if vehicle_range is None:
        vehicle_range = [2, 4, 6, 8, 10, 12, 14]
    if seeds is None:
        seeds = [42, 123, 137, 161, 213]

    records = []
    total = len(vehicle_range) * len(seeds)
    done  = 0

    print(f"开始扫描：{len(vehicle_range)} 种车辆配置 × {len(seeds)} 个种子 = {total} 次仿真")

    for n in vehicle_range:
        tp_list, wait_list, cycle_list, util_list, comp_list = [], [], [], [], []

        for seed in seeds:
            m = run_simulation(
                num_vehicles=n,
                num_tasks=num_tasks,
                sim_duration=sim_duration,
                seed=seed,
            )
            tp_list.append(m.throughput_per_hour())
            wait_list.append(m.avg_wait())
            cycle_list.append(m.avg_cycle())
            comp_list.append(m.completed_tasks)

            # 车辆平均利用率（基于实际仿真结束时间）
            total_busy = sum(m.vehicle_busy_time.values())
            actual_t = m.sim_end_time if m.sim_end_time > 0 else sim_duration
            util = total_busy / (n * actual_t) * 100  # %
            util_list.append(util)

            done += 1
            print(f"  [{done}/{total}] 车辆数={n}, 种子={seed}: "
                  f"完成={m.completed_tasks}, 耗时={m.sim_end_time:.0f}s, 吞吐={tp_list[-1]:.1f}/h")

        import statistics
        records.append({
            'num_vehicles':   n,
            'throughput_ph':  statistics.mean(tp_list),
            'throughput_std': statistics.stdev(tp_list) if len(tp_list) > 1 else 0,
            'avg_wait_s':     statistics.mean(wait_list),
            'avg_cycle_s':    statistics.mean(cycle_list),
            'avg_util_pct':   statistics.mean(util_list),
            'completed_mean': statistics.mean(comp_list),
        })

    df = pd.DataFrame(records)

    # 保存 Excel
    os.makedirs(output_dir, exist_ok=True)
    excel_path = os.path.join(output_dir, 'sweep_results.xlsx')
    df.to_excel(excel_path, index=False)
    print(f"\n结果已保存：{excel_path}")

    # 导出任务清单（用第一个种子生成代表性任务列表）
    _export_task_list(num_tasks, seeds[0], output_dir)

    # 绘图
    _plot_results(df, output_dir)

    return df


def _export_task_list(num_tasks: int, seed: int, output_dir: str):
    """生成并导出任务清单到 Excel"""
    import sys, os
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
    from simulation.task_generator import TaskGenerator
    from simulation.engine import run_simulation
    from track.layout import STATION_INFO

    gen = TaskGenerator(total_tasks=num_tasks, seed=seed)
    tasks = gen.generate()
    interval = 3600.0 / len(tasks)
    for i, t in enumerate(tasks):
        t.created_at = i * interval

    rows = []
    for t in tasks:
        src_area = STATION_INFO[t.src_station]['area']
        dst_area = STATION_INFO[t.dst_station]['area']
        rows.append({
            '任务编号':   t.task_id,
            '任务类型':   '入库' if t.task_type.name == 'INBOUND' else '出库',
            '所属区域':   t.area,
            '取货站台':   t.src_station,
            '取货区域':   src_area,
            '卸货站台':   t.dst_station,
            '卸货区域':   dst_area,
            '计划创建时间(s)': round(t.created_at, 2),
        })

    df = pd.DataFrame(rows)
    path = os.path.join(output_dir, 'task_list.xlsx')
    df.to_excel(path, index=False)
    print(f"任务清单已保存：{path}")
    return path



def _plot_results(df, output_dir: str):
    """绘制四张对比图"""
    fig, axes = plt.subplots(2, 2, figsize=(12, 9))
    fig.suptitle('RGV 系统仿真 — 不同车辆数性能对比', fontsize=14, fontweight='bold')

    x = df['num_vehicles']

    # 1. 吞吐量（含误差线）
    ax = axes[0, 0]
    ax.errorbar(x, df['throughput_ph'], yerr=df['throughput_std'],
                marker='o', color='steelblue', linewidth=2, capsize=4)
    ax.set_title('系统吞吐量')
    ax.set_xlabel('车辆数')
    ax.set_ylabel('托盘数 / 小时')
    ax.grid(True, alpha=0.4)
    ax.set_xticks(x)

    # 2. 平均任务等待时间
    ax = axes[0, 1]
    ax.plot(x, df['avg_wait_s'], marker='s', color='tomato', linewidth=2)
    ax.set_title('平均任务等待时间')
    ax.set_xlabel('车辆数')
    ax.set_ylabel('等待时间 (s)')
    ax.grid(True, alpha=0.4)
    ax.set_xticks(x)

    # 3. 平均任务周期时间
    ax = axes[1, 0]
    ax.plot(x, df['avg_cycle_s'], marker='^', color='seagreen', linewidth=2)
    ax.set_title('平均任务周期时间')
    ax.set_xlabel('车辆数')
    ax.set_ylabel('周期时间 (s)')
    ax.grid(True, alpha=0.4)
    ax.set_xticks(x)

    # 4. 车辆平均利用率
    ax = axes[1, 1]
    bars = ax.bar(x, df['avg_util_pct'], color='goldenrod', alpha=0.8, width=0.8)
    ax.set_title('车辆平均利用率')
    ax.set_xlabel('车辆数')
    ax.set_ylabel('利用率 (%)')
    ax.set_ylim(0, 100)
    ax.grid(True, alpha=0.4, axis='y')
    ax.set_xticks(x)
    for bar, val in zip(bars, df['avg_util_pct']):
        ax.text(bar.get_x() + bar.get_width()/2, bar.get_height() + 1,
                f'{val:.1f}%', ha='center', va='bottom', fontsize=8)

    plt.tight_layout()
    img_path = os.path.join(output_dir, 'sweep_chart.png')
    plt.savefig(img_path, dpi=150, bbox_inches='tight')
    plt.close()
    print(f"图表已保存：{img_path}")


if __name__ == '__main__':
    results = run_sweep(output_dir='../../tmp')
    print("\n汇总结果：")
    print(results.to_string(index=False))
