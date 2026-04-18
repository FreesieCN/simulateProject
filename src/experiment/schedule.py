"""
调度方案导出

基于单次仿真的 SimMetrics（含完整 Task 对象），生成：
  1. schedule.xlsx    — 调度执行记录（每任务一行，含时间戳、小车、站台等详情）
  2. task_list.xlsx   — 任务清单（任务基本信息）
  3. summary.xlsx     — 绩效汇总（KPI 指标）
"""
import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

import pandas as pd
from track.layout import STATION_INFO


def generate_schedule(metrics, num_vehicles: int, output_dir: str) -> dict[str, str]:
    """
    根据仿真 metrics 导出调度方案。

    Parameters
    ----------
    metrics      : SimMetrics   仿真结果（需含 finished_tasks）
    num_vehicles : int          本次仿真小车数量
    output_dir   : str          输出目录

    Returns
    -------
    dict  {'schedule': path, 'task_list': path, 'summary': path}
    """
    os.makedirs(output_dir, exist_ok=True)
    paths = {}

    paths['schedule']  = _export_schedule(metrics, output_dir)
    paths['task_list'] = _export_task_list(metrics, output_dir)
    paths['summary']   = _export_summary(metrics, num_vehicles, output_dir)

    return paths


def _export_schedule(metrics, output_dir: str) -> str:
    """调度执行记录：每条已完成任务的详细执行信息"""
    rows = []
    for seq, task in enumerate(metrics.finished_tasks, start=1):
        src_info = STATION_INFO.get(task.src_station, {})
        dst_info = STATION_INFO.get(task.dst_station, {})
        rows.append({
            '序号':           seq,
            '任务编号':        task.task_id,
            '执行小车':        f'{task.vehicle_id} 号车',
            '任务类型':        '入库' if task.task_type.name == 'INBOUND' else '出库',
            '所属区域':        task.area,
            '取货站台':        task.src_station,
            '取货区域':        src_info.get('area', ''),
            '卸货站台':        task.dst_station,
            '卸货区域':        dst_info.get('area', ''),
            '任务创建时间(s)':  round(task.created_at, 1),
            '开始执行时间(s)':  round(task.started_at, 1),
            '完成时间(s)':     round(task.finished_at, 1),
            '等待时间(s)':     round(task.wait_time, 1),
            '周期时间(s)':     round(task.cycle_time, 1),
        })

    df = pd.DataFrame(rows)
    path = os.path.join(output_dir, 'schedule.xlsx')
    with pd.ExcelWriter(path, engine='openpyxl') as writer:
        df.to_excel(writer, index=False, sheet_name='调度执行记录')
        _auto_col_width(writer.sheets['调度执行记录'], df)
    print(f'调度方案已保存：{path}')
    return path


def _export_task_list(metrics, output_dir: str) -> str:
    """任务清单：任务基本信息（来源于仿真实际执行的任务）"""
    rows = []
    for task in metrics.finished_tasks:
        src_info = STATION_INFO.get(task.src_station, {})
        dst_info = STATION_INFO.get(task.dst_station, {})
        rows.append({
            '任务编号':         task.task_id,
            '任务类型':         '入库' if task.task_type.name == 'INBOUND' else '出库',
            '所属区域':         task.area,
            '取货站台':         task.src_station,
            '取货区域':         src_info.get('area', ''),
            '卸货站台':         task.dst_station,
            '卸货区域':         dst_info.get('area', ''),
            '计划创建时间(s)':   round(task.created_at, 1),
        })

    df = pd.DataFrame(rows)
    path = os.path.join(output_dir, 'task_list.xlsx')
    with pd.ExcelWriter(path, engine='openpyxl') as writer:
        df.to_excel(writer, index=False, sheet_name='任务清单')
        _auto_col_width(writer.sheets['任务清单'], df)
    print(f'任务清单已保存：{path}')
    return path


def _export_summary(metrics, num_vehicles: int, output_dir: str) -> str:
    """绩效汇总：整体 KPI 指标"""
    end_t = metrics.sim_end_time if metrics.sim_end_time > 0 else 1.0

    # 各车利用率
    util_rows = []
    for vid in range(num_vehicles):
        busy = metrics.vehicle_busy_time.get(vid, 0.0)
        idle = metrics.vehicle_idle_time.get(vid, 0.0)
        util = busy / end_t * 100 if end_t > 0 else 0.0
        util_rows.append({
            '小车编号':    f'{vid} 号车',
            '忙碌时间(s)': round(busy, 1),
            '空闲时间(s)': round(idle, 1),
            '利用率(%)':   round(util, 1),
        })

    avg_util = (sum(metrics.vehicle_busy_time.values()) / (num_vehicles * end_t) * 100
                if end_t > 0 else 0.0)

    kpi_rows = [
        {'指标':       '小车数量',    '数值': num_vehicles,                    '单位': '辆'},
        {'指标':       '完成任务数',  '数值': metrics.completed_tasks,         '单位': '个'},
        {'指标':       '仿真总耗时',  '数值': round(end_t, 1),                 '单位': 's'},
        {'指标':       '仿真总耗时',  '数值': round(end_t / 60, 2),            '单位': 'min'},
        {'指标':       '系统吞吐量',  '数值': round(metrics.throughput_per_hour(), 2), '单位': '件/h'},
        {'指标':       '平均等待时间','数值': round(metrics.avg_wait(), 1),     '单位': 's'},
        {'指标':       '平均周期时间','数值': round(metrics.avg_cycle(), 1),    '单位': 's'},
        {'指标':       '车辆平均利用率','数值': round(avg_util, 1),             '单位': '%'},
    ]

    path = os.path.join(output_dir, 'summary.xlsx')
    with pd.ExcelWriter(path, engine='openpyxl') as writer:
        df_kpi = pd.DataFrame(kpi_rows)
        df_kpi.to_excel(writer, index=False, sheet_name='绩效汇总')
        _auto_col_width(writer.sheets['绩效汇总'], df_kpi)

        df_util = pd.DataFrame(util_rows)
        df_util.to_excel(writer, index=False, sheet_name='各车利用率')
        _auto_col_width(writer.sheets['各车利用率'], df_util)

    print(f'绩效汇总已保存：{path}')
    return path


def _auto_col_width(ws, df: pd.DataFrame):
    """自动调整列宽"""
    for i, col in enumerate(df.columns, start=1):
        max_len = max(
            len(str(col)),
            df[col].astype(str).str.len().max() if len(df) > 0 else 0
        )
        ws.column_dimensions[ws.cell(1, i).column_letter].width = min(max_len + 4, 40)
