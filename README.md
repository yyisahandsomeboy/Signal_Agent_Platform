# Signal_Agent_Platform · 通用物理层信号分析智能体平台（三维解耦架构）

本仓库是将原 Starlink 专用物理层分析 Demo 重构为 **「通用底座 (`core/`) + 信号源接入层 (`sources/`) + 协议积木包 (`protocols/`)」** 三维解耦架构后的独立 Git 工程。

- 原 `Starlink_Signal_Processing` 目录及服务（`8765` / `13080`）**零改动留作黄金基线**。
- 本平台默认运行在独立回环端口 `127.0.0.1:18765`，以 **DeepSeek Harness（DSH）对话框**为核心交互入口。

## 一、三维解耦目录结构

```text
Signal_Agent_Platform/
├── core/                  # 通用底座（经 check_decoupling.py 自动核验 0 处硬编码星链/无人机字段）
│   ├── paths.py           # 平台统一路径解析
│   ├── contracts.py       # 3 个标准输出契约（summary.json / events.jsonl / artifacts.json）与 protocol.yaml 解析
│   ├── registry.py        # 动态扫描 protocols/*/protocol.yaml 的协议注册表
│   ├── storage.py         # SQLite 持久化（含 source_kind / rf_meta / trigger_meta 实时字段）
│   ├── worker.py          # 协议无关的后台子进程调度器（预算/取消/续跑/幂等）
│   ├── sandbox.py         # bwrap 断网限额 Python 沙箱执行器（供内层研究与外层对话共用）
│   ├── lab_runner.py      # 通用隔离 Headless DSH 研究会话启动器
│   ├── server.py          # 回环 REST 服务（/api/v2/* + 向后兼容 /api/iq/*）
│   └── mcp_server.py      # 统一外层 DSH stdio MCP 网关
├── sources/               # 插槽一：信号源接入层（离线文件与实时流在 Capture Snapshot 合流）
│   ├── base.py            # SignalSource 4 方法标准契约（get_status / get_telemetry / configure / freeze_snapshot）
│   ├── offline_file.py    # 离线目录采集源（含 SigMF 元数据识别与白名单校验）
│   ├── live_ringbuffer.py # 实时接收机环形缓冲参考实现（快通道遥测 + 慢通道快照冻结）
│   └── registry.py        # 信号源注册表
├── protocols/             # 插槽二：协议积木包（插拔式独立目录，支持任意语言 CLI）
│   ├── starlink_ku/       # 积木 #1：Starlink Ku 下行完整接收、未知 MCS 研究与独立裁判
│   ├── generic_iq/        # 积木 #2：不认体制的通用未知 IQ 初探（PSD/带宽/包络/自相关）
│   └── _template/         # 积木模板：留给无人机或其他私有协议 10 分钟接入
├── dsh/                   # DeepSeek Harness 补丁与更新后的总 SKILL.md
├── scripts/               # 软链基线数据、启动服务、DSH 启动器、解耦红线检查与全量回归
├── docs/                  # 架构规范与协议包接入指南
└── tests/                 # 核心解耦、双插件、实时快照与 MCP 端到端测试
```

## 二、快速启动与使用

```bash
cd /home/yeah/Industry_sponsored_project/Signal_Agent_Platform

# 1. 首次运行：只读软链接基线大文件（data/、upstream/、.venv、C++ LDPC worker），零磁盘复制
bash scripts/link_baseline_data.sh

# 2. 运行全量架构红线 + 平台单测 + 原星链回归测试
.venv/bin/python -B scripts/verify_all.py

# 3. 启动平台后端（默认监听 127.0.0.1:18765）
bash scripts/start_platform.sh

# 4. 在另一终端启动 DeepSeek Harness 对话框（TUI / Headless / Web）
sh scripts/launch_dsh.sh tui
```

## 三、在 DSH 对话框里的典型用法

- **查看已安装协议包与信号源**：“调用 `list_protocols` 和 `list_sources`，告诉我当前支持哪些协议和实时源。”
- **实时接收机快通道查询与冻结快照**：“查看 `live_sdr_sim` 的状态和最新遥测，然后调用 `capture_snapshot` 冻结一段 2 ms 快照，用 `generic_iq` 分析它的占用带宽和自相关周期。”
- **运行星链接收与分析**：“用 `starlink_ku` 对已登记的西电 480 MS/s 或 UT 250 MS/s 录波发起分析并汇报同步与译码统计。”
- **自由沙箱 Python 探索**：“调用 `run_sandbox_python` 挂载该运行目录到 `/data`，写一段 NumPy 脚本分析频谱主峰分布。”

## 四、给师兄（无人机）或新协议的接入方式

直接复制 `protocols/_template/` 为 `protocols/uav_private/`，按 [docs/PROTOCOL_PACK_GUIDE.md](docs/PROTOCOL_PACK_GUIDE.md) 填写 `protocol.yaml` 与 CLI 入口，**无需修改 `core/` 或 `sources/` 的任何代码**。
