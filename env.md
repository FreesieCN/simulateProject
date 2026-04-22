# 项目环境文档

## 运行环境

| 项目 | 版本 |
|------|------|
| Python | 3.12.3 (CPython, 64-bit, Windows) |
| 操作系统 | Windows 11 Home China |

## 核心依赖

| 包名 | 版本 | 用途 |
|------|------|------|
| simpy | 4.1.1 | 离散事件仿真引擎 |
| networkx | 3.6.1 | 轨道有向图 & 最短路径 |
| numpy | 2.2.2 | 遗传算法数值计算 |
| pandas | 3.0.2 | 实验结果汇总 & Excel 导出 |
| openpyxl | 3.1.5 | Excel 文件读写（pandas 后端） |
| matplotlib | 3.10.0 | 对比图表 & 站台布局图导出 |
| pygame | 2.6.1 | 动画可视化（实时回放） |
| PyQt5 | 5.15.11 | GUI 主界面 |

## 项目结构

```
simulateProject/
├── main.py                  # 主入口（gui / animate / quick / sweep）
├── src/
│   ├── track/
│   │   ├── layout.py        # 站台坐标、速度、时间常量
│   │   └── graph.py         # TrackGraph 有向图模型（弧长、行驶时间）
│   ├── simulation/
│   │   ├── task.py          # Task 数据类
│   │   ├── task_generator.py# 随机任务生成器
│   │   ├── engine.py        # SimPy 仿真引擎（Vehicle / Scheduler）
│   │   └── ga_scheduler.py  # 遗传算法预调度器
│   ├── experiment/
│   │   ├── schedule.py      # 单次调度实验
│   │   └── sweep.py         # 参数扫描（多车辆数对比）
│   └── visualization/
│       ├── animator.py      # Pygame 动画回放
│       └── gui.py           # PyQt5 主界面
├── tmp/                     # 输出文件（Excel、图表、截图）
├── tests/                   # 测试文件
└── env.md                   # 本文件
```

## 启动方式

```bash
# GUI 主界面（默认）
py -3.12 main.py

# 快速单次仿真（打印指标）
py -3.12 main.py quick

# 动画回放（8辆车，20倍速）
py -3.12 main.py animate

# 参数扫描（在线 vs GA，生成对比图表）
py -3.12 main.py sweep
```

## 仿真模式说明

| 模式 | 说明 |
|------|------|
| 快速模式（在线调度） | 车辆空闲时就近抢任务，无预运算 |
| GA 模式 | 仿真前用遗传算法离线分配任务序列，按序执行 |

GA 参数（`ga_scheduler.py`）：

| 参数 | 值 |
|------|----|
| 种群大小 | 100 |
| 迭代代数 | 50 |
| 交叉概率 | 0.85 |
| 变异概率 | 0.15 |
| 精英数 | 2 |

## 输出文件

| 文件 | 内容 |
|------|------|
| `tmp/sweep_results_online.xlsx` | 在线调度各车辆数指标 |
| `tmp/sweep_results_ga.xlsx` | GA调度各车辆数指标 |
| `tmp/comparison_chart.png` | 在线 vs GA 四指标对比图 |
| `tmp/task_list.xlsx` | 代表性任务清单 |
| `tmp/track_layout.png` | 轨道站台布局图 |
| `tmp/kpi_panel.png` | KPI面板示意图 |
