# Signal_Agent_Platform · 通用物理层信号分析智能体平台

> **仓库位置**：`gpu4090:/home/yeah/Industry_sponsored_project/Signal_Agent_Platform`  
> **黄金基线（零改动保留）**：`gpu4090:/home/yeah/Industry_sponsored_project/Starlink_Signal_Processing`（原 `8765` / `13080` 服务不受任何影响）  
> **平台默认端口**：`127.0.0.1:18765`（核心交互入口为 DeepSeek Harness 对话框 `tui` / `headless` / `web`）  
> **当前交接入口**　[多体制开发规格](docs/SPEC-MULTISIGNAL.md) · [实验报告、运行号与复现步骤](docs/MULTISIGNAL-EXPERIMENTS.md) · [新增协议包指南](docs/PROTOCOL_PACK_GUIDE.md)
>
> 陌生时域录波默认进入 `generic_iq`。指定 `starlink_ku` 才会在无协议提示的原始 IQ 上启动星链接收。独立包 `energy_windows` 复用同一分块扫描器。通过 DSH 可以基于某次运行建立假设、引用实测工件、保存反例并恢复研究状态。

---

## 克隆后先跑通用 IQ 测试

在 Linux 或 WSL 的新目录下执行以下命令。这里用 Python 3.12，基础测试只依赖 NumPy，无需接入 DSH、模型账号或真实采集。

```bash
git clone https://github.com/yyisahandsomeboy/Signal_Agent_Platform.git
cd Signal_Agent_Platform
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install numpy
python -B scripts/check_decoupling.py
python -B -m unittest discover -s tests -p 'test_energy_windows.py' -v
```

两项检查均应输出 `OK`。测试会合成 262144 点的 IQ 录波，检查 `generic_iq` 和 `energy_windows` 能否分别找出位于后半段的信号区间 `[180000, 190000)`。

运行 `bash scripts/start_platform.sh` 启动本地 API，在另一终端执行 `curl -fsS http://127.0.0.1:18765/api/v2/health` 检查服务。接入 DeepSeek Harness 需另行配置本机 DSH，实验沙箱依赖 Linux 的 `bubblewrap`。

仓库包含源代码、协议包、测试和实验说明。实采 IQ、参考数据、编译后的译码器、密钥和运行目录由各自环境单独管理。只有需要复现星链实验且能访问基线资源时，才需要按第 5.1 节链接资源。异机部署可通过 `STARLINK_BASELINE_ROOT` 指定基线目录。

---

## 一、项目定位与设计理念

平台把采集登记、协议路由、分析程序和研究证据分开管理。当前实现覆盖离线采集、仿真实时快照、通用时域初探和星链物理层接收。

1. **协议扩展**。每个协议包声明支持的输入、命令和可选工具。平台检查兼容性、作业身份、退出状态和产物。跨包复用计算放在 `core/signal_kit/`。
2. **信号源解耦（离线录波与实时采集统一）**：抽象 `sources/` 信号源适配层，采用**“快通道低速遥测 + 慢通道不可变快照（Capture Snapshot）”**架构，让硬盘离线文件与未来 USRP / FPGA / ZeroMQ 实时接收机在统一的 `Capture` 资产层合流，既不阻塞高速原始 IQ 热路径，又保证每一次分析可复现、可追溯。
3. **打通 DSH 对话式探索能力**：把外层 DeepSeek Harness 对话框从原来“只能下单查报表的薄壳”，升级为可发现协议包、读取实时源遥测与冻结快照、按协议发起分析、读取产物，并在非盲测探索态直接调用断网只读 **`bwrap` Python 沙箱**（内置 NumPy）进行假设验证的完整交互入口。

---

## 二、三维正交解耦架构详解

### 2.1 系统总体架构图

```mermaid
flowchart TB
    subgraph DSH["交互宿主层 · DeepSeek Harness (TUI / Headless / Web)"]
        User["操作员 / 科研人员"]
        Dialog["DSH 对话框 + 总 SKILL.md<br/>(禁用宿主机 bash/fs/web，所有动作经 signal MCP)"]
        User <--> Dialog
    end

    subgraph CORE["维度一：通用底座 core/（0 处协议硬编码）"]
        MCP["外层 stdio MCP 网关<br/>基础工具和包提供的动态工具"]
        HTTP["回环 REST API 服务 (127.0.0.1:18765)<br/>(core/server.py · /api/v2/* + 兼容 /api/iq/*)"]
        Store["SQLite 持久化存储<br/>(core/storage.py · captures/runs/run_events)"]
        Reg["动态协议注册表<br/>(core/registry.py · 扫描 protocol.yaml)"]
        Worker["协议无关后台调度器<br/>(core/worker.py · 预算/取消/续跑/幂等)"]
        Sandbox["断网只读 bwrap Python 沙箱<br/>(core/sandbox.py · 外层探索与内层研究共用)"]
        Lab["星链内层研究会话<br/>research_v1/harness.py"]
        State["研究状态与证据引用<br/>core/investigation.py"]
    end

    subgraph SRC["维度二：信号源接入层 sources/（数据从哪来）"]
        Off["离线文件源<br/>(sources/offline_file.py · 白名单/SigMF/SHA-256)"]
        Live["实时接收机源<br/>(sources/live_ringbuffer.py · 预留 USRP/ZeroMQ 替换位)"]
        Snap["统一合流边界：不可变 Capture 快照<br/>(含 source_kind / rf_meta / trigger_meta)"]
        Fast["快通道低速遥测<br/>(降采样 PSD / 噪底 / SNR / 突发触发)"]
        Off --> Snap
        Live -->|"freeze_snapshot()"| Snap
        Live -->|"get_telemetry()"| Fast
    end

    subgraph PROTOS["维度三：协议积木包 protocols/（信号怎么解）"]
        P1["积木 #1: protocols/starlink_ku/<br/>adapter.py + receiver_v1 (MATLAB+C++) + research_v1 + judge"]
        P2["积木 #2: protocols/generic_iq/<br/>inspect_runner.py (PSD/占用带宽/包络/自相关周期)"]
        P3["活动区间分析<br/>protocols/energy_windows/"]
        Kit["分块读取与全程扫描<br/>core/signal_kit/energy.py"]
    end

    Dialog <--> MCP <--> HTTP
    HTTP <--> Store
    HTTP <--> Reg
    HTTP <--> Sandbox
    HTTP <--> Fast
    Snap --> Store
    HTTP --> Worker
    Worker -->|"CLI 子进程 --manifest --out<br/>回读 summary.json / events.jsonl / artifacts.json"| P1 & P2 & P3
    P1 -.->|"受控盲测"| Lab
    P2 & P3 --> Kit
    HTTP <--> State
```

---

### 2.2 一次完整分析作业的端到端时序

```mermaid
sequenceDiagram
    actor Op as 操作员 (DSH 对话框 / API)
    participant MCP as core/mcp_server.py
    participant API as core/server.py + storage.py
    participant Src as sources/ (offline / live_sdr_sim)
    participant Wk as core/worker.py
    participant Pack as protocols/<id>/ CLI 子进程

    alt 路径 A：使用实时接收机源
        Op->>MCP: 查询实时信道状态并抓一段快照
        MCP->>API: source_telemetry("live_sdr_sim")
        API->>Src: get_telemetry() (低速降采样 PSD 与突发状态)
        Src-->>Op: 返回当前噪底、SNR、是否触发
        MCP->>API: capture_snapshot("live_sdr_sim", duration_ms=2.0)
        API->>Src: freeze_snapshot() 从环形缓冲落盘不可变 cf32
        Src-->>API: 自动登记为 Capture (source_kind="live_snapshot")
    else 路径 B：使用离线 IQ 文件
        Op->>MCP: register_capture(path=...) 或 list_captures()
        API->>Src: 校验目录白名单、读取 SigMF 元数据、算 SHA-256
    end

    Op->>MCP: start_run(capture_id, protocol="starlink_ku" 或 "generic_iq", request_key)
    MCP->>API: POST /api/v2/runs (幂等校验并入队)
    API->>Wk: 后台调度 execute_run(run_id)
    Wk->>Wk: 复核原件 SHA-256，写出不可变 manifest.json
    Wk->>Pack: 按 protocol.yaml 依次启动 receive / research / judge 子进程
    alt 缺采样率或格式不明 (子进程返回退出码 2)
        Pack-->>Wk: 写出 summary.json (status="needs_input")
        Wk-->>Op: 作业挂起等待补充 → 操作员调用 resume_run 续跑
    else 正常完成 (退出码 0)
        Pack-->>Wk: 落盘 summary.json + events.jsonl + artifacts.json
        Wk-->>API: 更新状态为 completed/partial
    end
    Op->>MCP: get_run / list_artifacts / read_artifact
    opt 需进一步验证自定义物理层假设
        Op->>MCP: run_sandbox_python(run_id, code=...)
        MCP->>API: 启动断网只读 bwrap 沙箱挂载 /data 运行 NumPy 脚本
        API-->>Op: 返回精确数值输出与 script_sha256
    end
```

---

### 2.3 五大核心架构原则与硬契约

#### 原则 1：底座零协议污染红线
`core/` 和 `sources/` 严禁出现任何具体协议概念（如 `starlink`、`ar4ja`、`xidian`、`header_group`、`uav_private`）。仓库内置自动化红线脚本 `scripts/check_decoupling.py`，作为回归测试第一关强制检查。

#### 原则 2：语言无关的 CLI 子进程插件协议
考虑到实验室不同方向可能使用 MATLAB、Python 3.9/3.12、C++ 或 GNU Radio，协议包**不采用 Python 类继承耦合**，而是采用与语言和虚拟环境完全解耦的 **目录 + `protocol.yaml` + CLI 子进程** 模式：
- 每个协议位于 `protocols/<protocol_id>/`（以 `_` 或 `.` 开头的目录会被自动忽略，如 `_template`）。
- 平台调度器按 `protocol.yaml` 中的 `commands` 依次执行 `receive`、`research`、`judge`（三个阶段**全部可选**，没有实现的阶段留空即可）。
- 统一传参：`--manifest <run_dir/manifest.json> --out <run_dir>`，并注入环境变量 `SIGNAL_PLATFORM_ROOT`、`SIGNAL_RUN_ID`、`SIGNAL_RUN_DIR`、`SIGNAL_MANIFEST`。
- 统一退出码语义：
  - `0`：本阶段正常完成；
  - `2`：需要操作员补充元数据（如缺失复数采样率或格式歧义），底座自动将作业置为 `needs_input` 并支持补充后 `resume_run`；
  - 其他非零值：阶段失败，底座记录错误并保留 `stage_<name>/execution.log`。

#### 原则 3：三个标准输出文件契约
无论底层是什么协议、什么语言，运行完成后只需在 `<run_dir>` 中写出以下 3 个文件，底座与 DSH 即可统一接管查询、回放、导出与审计：

1. **`summary.json`**（核心摘要 + 协议自由扩展区）：
   ```json
   {
     "contract_version": "1.0",
     "run_id": "a1b2c3d4e5f60708",
     "protocol": "generic_iq",
     "status": "completed",
     "input_sha256": "...",
     "updated_at": "2026-12-08T02:40:00+00:00",
     "message": "人类可读的一句话总结",
     "metrics": { "occupied_bw_95_mhz": 231.445, "top_autocorr_lag": 128 },
     "protocol_data": { "备注": "协议专有结构（如星链 frames/words 或无人机 bursts/hops）放这里，底座只透传" }
   }
   ```
2. **`events.jsonl`**（追加式阶段事件与模型实验收据）：每行一条 JSON，含 `time / stage / message`，研究阶段可附 `tool / reason / evidence_step / args / result`。
3. **`artifacts.json`**（公开产物清单）：列出允许通过 API/MCP 读取或下载的文件（`id / kind / path / label / mime`），底层自动屏蔽 `judge/`、`state/`、`private-policy.json` 等受限路径。

#### 原则 4：实时采集的「快慢双通道 + 不可变快照」
宽带原始 IQ 速率可达百 MB/s ~ GB/s（星链 480 MS/s ≈ 1.9 GB/s），而大模型与分析脚本是秒~分钟级响应，因此：
- **快通道（低速遥测，不进大模型热路径）**：采集进程持续把原始 IQ 写入环形缓冲，仅以低频向外提供 64-bin 降采样 PSD、噪底、截幅率与突发告警（`get_telemetry()`）。
- **慢通道（按需或触发冻结为不可变快照）**：收到操作员指令或能量触发时，`freeze_snapshot()` 从环形缓冲截取一段固定时长（如 2 ms ~ 50 ms）落盘为不可变文件，写入 `source_kind="live_snapshot"`、`rf_meta`、`trigger_meta` 与 SHA-256，登记为标准 `Capture` 交给下游协议包分析。

#### 原则 5：强隔离执行安全模型
- 外层 DSH 会话通过 `dsh/platform.cordis.patch.yml.in` 禁用宿主机 `tool-bash`、`tool-fs`、`tool-web`、`tool-subagent` 等 10 项高危通用工具，模型只能通过受控 `signal` MCP 操作；
- 外层探索用 `run_sandbox_python` 运行在 **`bubblewrap` (`bwrap`) 隔离容器**中：`--unshare-net`（物理断网）、`--unshare-pid`、`--clearenv`（无 `$HOME` 与 API 凭据）、只读挂载选定 `/data` 目录与 `/opt/site`（NumPy），限制 CPU 时间与内存上限；
- 严格盲测验收时设置环境变量 `SIGNAL_BLIND_MODE=1` 或传 `--no-sandbox` 即可一键关闭外层沙箱。

---

## 三、完整文件树结构与逐文件作用说明

### 3.1 根目录全貌

```text
/home/yeah/Industry_sponsored_project/Signal_Agent_Platform/
├── .gitignore                         # 严格忽略大文件、数据库、.venv、C++ 二进制、日志、私有裁判与凭据
├── README.md                          # 本项目总架构说明书、使用手册与演示脚本
├── docs/
│   ├── ARCHITECTURE.md                # 三维解耦原则、3-JSON 契约与实时源 4 方法精简规范
│   └── PROTOCOL_PACK_GUIDE.md         # 面向师兄/新协议开发者的 4 步积木接入指南
├── core/                              # 通用作业、路由、证据与公共计算
├── sources/                           # 离线、仿真快照、按哈希识别的内置样本
├── protocols/                         # 【协议积木包层】
│   ├── starlink_ku/                   #   积木 #1：Starlink Ku 下行（adapter + receiver_v1 + research_v1）
│   ├── generic_iq/                    #   积木 #2：通用未知 IQ 初探（PSD / 占用带宽 / 自相关）
│   ├── energy_windows/                # 活动窗口与覆盖率
│   └── _template/                     #   新协议空模板（供无人机等私有协议复制填写）
├── dsh/                               # DeepSeek Harness 宿主补丁模板与更新后的总 SKILL.md
├── scripts/                           # 基线软链、平台启动、DSH 启动、解耦红线检查与全量回归
├── tests/                             # 平台架构、双插件、实时快照、沙箱与 MCP 端到端测试
│
│  ── 以下为 .gitignore 排除的只读软链接或本平台独立运行区（不进入 Git）──
├── data/      -> ../Starlink_Signal_Processing/data/               (只读软链)
├── upstream/  -> ../Starlink_Signal_Processing/upstream/           (只读软链)
├── vendor/    -> ../Starlink_Signal_Processing/vendor/             (只读软链)
├── .venv/     -> ../Starlink_Signal_Processing/receiver_v1/.venv/  (只读软链)
└── runtime/                           # 本平台完全独立的运行时持久化区（与原基线完全隔离）
    ├── platform.sqlite3               # 本平台主 SQLite 作业与采集库
    ├── platform.log                   # 18765 服务运行日志
    ├── runs/<run_id>/                 # 每次运行产出的 manifest / summary / events / artifacts
    ├── snapshots/                     # 实时源冻结生成的不可变 .cf32 快照文件
    ├── sandbox/                       # bwrap 沙箱脚本与临时输出区
    └── judge_v1/                      # 软链的只读参照 JSON（跨作业证据库本地独立落盘）
```

---

### 3.2 `core/` —— 协议无关通用底座（10 文件）

| 文件 | 核心类 / 函数 | 详细作用 |
|---|---|---|
| `core/__init__.py` | — | 包标识。 |
| `core/paths.py` | `PLATFORM_ROOT`, `PROTOCOLS_DIR`, `RUNTIME_DIR`, `scientific_python()` | 统一解析平台目录、运行目录与具备 NumPy/h5py 的 Python 解释器路径，支持 `SIGNAL_PLATFORM_ROOT`、`SIGNAL_PLATFORM_RUNTIME`、`SIGNAL_PLATFORM_DB`、`SIGNAL_SCIENTIFIC_PYTHON` 环境变量覆写。 |
| `core/contracts.py` | `ProtocolSpec`, `parse_simple_yaml()`, `write_summary()`, `append_event()`, `write_artifacts()` | 定义 `ProtocolSpec` 协议清单数据结构；提供零第三方依赖的 `protocol.yaml` 解析器；实现 3 个标准输出契约文件（`summary.json` / `events.jsonl` / `artifacts.json`）的原子写入与读取。 |
| `core/registry.py` | `ProtocolRegistry`, `ProtocolNotFound` | 动态扫描 `protocols/*/`（跳过 `_` / `.` 开头目录）加载所有 `protocol.yaml`，解析 `{python}`、`{pack_dir}`、`{platform_root}` 命令占位符，提供默认协议发现与命令装配。 |
| `core/storage.py` | `PlatformStore`, `IdempotencyConflict`, `sha256_file()` | 线程安全的 SQLite 持久化层：管理 `captures`（含实时采集预留字段 `source_kind / source_id / captured_at_utc / rf_meta / trigger_meta`）、`runs`（含 `protocol`、`mode`、幂等 `request_key` 与参数指纹校验）和 `run_events`；服务重启时自动将中断中的 `running` 作业转为可续跑的 `paused`。 |
| `core/worker.py` | `PlatformWorker` | 协议无关的后台多线程作业调度器：复核输入指纹 → 写 `manifest.json` → 按 `protocol.yaml` 顺序执行 `receive → research → judge` 子进程 → 监控墙钟预算（超时自动 `SIGTERM/SIGKILL` 进程组并置为 `paused`）→ 处理退出码 `2`（`needs_input`）→ 归并标准输出契约。 |
| `core/sandbox.py` | `run_sandbox_python()` | 基于 `bubblewrap (bwrap)` 的安全 Python 执行沙箱：独立网络命名空间（断网）、独立 PID、清空宿主环境变量、不暴露项目与 `$HOME` 路径、仅只读挂载选定 `/data` 目录与 `/opt/site`（提供 NumPy）、限制 CPU 与地址空间并截断输出长度。 |
| `core/lab_runner.py` | `run_isolated_lab_session()`, `write_whitelist_guard()`, `find_dsh_binary()` | 通用隔离研究会话启动器：接收任意协议包的 `prompt + lab_mcp + allowed_tools`，动态生成 Cordis 工具白名单守卫脚本与隔离 `DSH_HOME`，以无历史会话模式拉起 Headless DSH，记录 `dispatch.jsonl` 并在退出后调用可选的独立裁判回调。 |
| `core/server.py` | `PlatformService`, `make_handler()`, `main()` | 回环 HTTP REST 服务（默认 `127.0.0.1:18765`）：异步扫描本地已有采集（跳过已登记文件避免重复哈希 5.4 GB 归档），暴露全套 `/api/v2/*` 通用端点、受限工件安全下载以及向后兼容的 `/api/iq/*` 端点。 |
| `core/mcp_server.py` | `PlatformMcpBridge`, `build_tools()`, `handle_line()` | 统一外层 stdio MCP JSON-RPC 2.0 网关：向 DeepSeek Harness 暴露基础工具和协议包动态工具（协议发现、实时源遥测与快照、采集登记、多协议作业控制、产物读取、受控沙箱 Python 与兼容 `iq_*` 别名），自动脱敏、限长并记录审计日志 `dsh/.runtime/tool-events.jsonl`。 |

---

### 3.3 `sources/` —— 信号源接入层（5 文件）

| 文件 | 核心类 / 方法 | 详细作用 |
|---|---|---|
| `sources/__init__.py` | — | 包标识。 |
| `sources/base.py` | `SignalSource` (ABC) | 定义所有信号源必须实现的 **4 方法标准契约**：`get_status()`、`get_telemetry()`、`configure(params)`、`freeze_snapshot(store, ...)`。 |
| `sources/offline_file.py` | `OfflineFileSource` | 离线目录采集源：校验目录白名单（`data/`、`upstream/data/`、`runtime/snapshots/` 防路径穿越），自动识别后缀格式（`.csv` / `.ci16` / `.cf32` / `.mat`）与配套 `.sigmf-meta` 元数据，计算 SHA-256 并登记入库。 |
| `sources/live_ringbuffer.py` | `LiveRingBufferSource` | 实时接收机接入契约的参考实现（ID：`live_sdr_sim`）：支持射频参数配置（载频/采样率/增益/触发门限）、快通道 64-bin 降采样 PSD 遥测，以及 `freeze_snapshot()` 生成含周期 128 伪随机前导的真实 `cf32le` 不可变快照并自动登记为 `live_snapshot` 采集。未来接真硬件时只需替换 `_read_ring_buffer_iq()` 与 `get_telemetry()`。 |
| `sources/registry.py` | `SourceRegistry` | 统一管理 `offline_disk`、`live_sdr_sim` 及未来注册的任意硬件采集源。 |

---

### 3.4 `protocols/` —— 协议积木包层

#### （1）`protocols/starlink_ku/` —— 积木 #1：Starlink Ku 下行完整分析包

| 路径 | 详细作用 |
|---|---|
| `protocol.yaml` | 声明 `id: starlink_ku`、`is_default: false`，为已识别的频域网格提供默认入口，支持 `raw_iq` 与 `observed_frequency_grid`，将 `receive` / `research` / `judge` 三阶段全部指向 `adapter.py`。 |
| `SKILL.md` | 星链物理层分析口径说明（输入层级区分、三种独立校验口径、`bit_order=msb0` 导出约定、负对照要求）。 |
| `adapter.py` | 协议包薄适配器：解析底座传入的 `--manifest` 与 `--out`，按阶段拉起 `receiver_v1.run` / `receiver_v1.archive`、`research_v1.followup`、`receiver_v1.judge`，并将结果投影为标准 `summary.json`、`events.jsonl`、`artifacts.json`（缺采样率或格式时按契约返回退出码 `2`）。 |
| `receiver_v1/run.py`、`front.m`、`decode.py` | 完整保留的星链时域整份 IQ 接收机：支持 480 MS/s（西电）与 250 MS/s（UT）有理重采样至 480 MS/s、PSS/SSS 捕获、两轮 CFO/SFO 估计、BCC+CRC-8 配置头解析、未知段后锚点恢复、软解映射与 C++ `ldpc_worker` 译码。 |
| `receiver_v1/archive.py`、`archive_front.m` | UT 频域归档首遍接收。历史重试模块仍保留，当前适配器尚未串接后两遍。 |
| `receiver_v1/judge.py`、`check_exports.py` | 西电逐字信息位独立裁判（620/620 逐比特核对）及导出完整性自检（可检出单比特校验位篡改）。 |
| `research_v1/followup.py`、`policy.py`、`harness.py`、`harness_v1.py` | 未知 MCS 第二遍研究总协调器、码空间级知识屏蔽策略、隔离内层 DSH 会话调度器。 |
| `research_v1/instrument_v2.py`、`measurement_v2.py`、`guard_v2.mjs`、`prompt_v2.txt`（及 V1 归档） | 7 个受限实验工具（`observe` / `probe_library` / `probe_construction` / `define_constellation` / `decode_candidate` / `python_experiment` / `freeze`）、固定种子置乱负对照、工具白名单守卫与无答案盲测提示词。 |
| `research_v1/algebra.py`、`coordinates.py`、`tables.py`、`casework_v2.py`、`backfill.py`、`evidence_registry.py`、`history.py`、`prepare_ut.py` | CCSDS AR4JA 置换表、发送域 GF(2) 消元与秩等价判定、物理比特坐标仿射变换核验、3+1 留出分题与评分、冻结回填、跨作业证据防重用台账。 |
| `research_v1/test_research.py`、`test_evidence_registry.py` | 完整保留的 10 项星链隔离性、矩阵投影、位序与防泄漏台账单元测试。 |

#### （2）`protocols/generic_iq/` —— 积木 #2：通用未知 IQ 初探包

| 路径 | 详细作用 |
|---|---|
| `protocol.yaml` | 声明 `id: generic_iq`（`protocol_family: agnostic`），支持 `ci16le` / `cf32le` / `ci16be` / `cf32be` / `csv-iq`。 |
| `SKILL.md` | 指导 DSH 对话模型面对陌生私有协议 IQ 时如何先看 PSD/占用带宽/自相关周期，再用沙箱 Python 提假设验证。 |
| `inspect_runner.py` | 先按块扫描全程 RMS 和活动段，再在有限窗口内估计 PSD、自相关与带宽。输出 `energy_windows.json`、`psd.json` 和 `blind_diagnostics.json`。 |

#### （3）`protocols/_template/` —— 新协议（无人机等）接入模板

| 路径 | 详细作用 |
|---|---|
| `README.md` | 10 分钟接入指南（Python / MATLAB / C++ / GNU Radio 通用步骤）。 |
| `protocol.yaml` | 带详细中文注释的协议清单模板（含 `receive` / `research` / `judge` 可选槽位）。 |
| `SKILL.md` | 新协议 DSH 对话领域知识提示词模板。 |
| `receive_example.py` | 35 行最小可运行 CLI 适配器范例，演示如何读取 `manifest.json` 并写出 3 个标准契约文件。 |

---

### 3.5 `dsh/`、`scripts/`、`tests/`、`docs/` 文件清单

| 文件 | 详细作用 |
|---|---|
| `dsh/platform.cordis.patch.yml.in` | DSH 会话补丁模板：注入 `core/mcp_server.py` 为 `signal` MCP，禁用 10 项宿主机高危通用工具。 |
| `dsh/.dsh/skills/signal-analysis/SKILL.md` | 平台总技能文档：全面对齐多协议路由、实时源遥测/快照冻结、`generic_iq`、`starlink_ku`、`run_sandbox_python` 与汇报口径。 |
| `scripts/link_baseline_data.sh` | 首次初始化脚本：以只读软链接安全复用原基线的 `data/`、`upstream/`、`vendor/`、`.venv`、C++ LDPC worker 与裁判参考 JSON，同时创建本平台独立的 `runtime/` 目录。 |
| `scripts/start_platform.sh` | 启动本平台回环 HTTP 服务（默认 `127.0.0.1:18765`，可通过 `SIGNAL_PLATFORM_PORT` 调整）。 |
| `scripts/launch_dsh.sh` | DSH 启动器：自动渲染 Cordis 补丁指向 `18765`，支持 `tui`（终端对话）、`headless`（单轮脚本）、`web`（浏览器界面）三种模式。 |
| `scripts/check_decoupling.py` | 架构红线检查脚本：正则扫描 `core/` 与 `sources/` 全部 `.py` 文件，存在协议泄漏时返回非零退出码。 |
| `scripts/verify_all.py`、`scripts/verify_multisignal.py` | 前者覆盖架构、接收、研究和状态回归，后者通过在线服务验证无协议提示的合成录波。 |
| `tests/test_core_architecture.py` | 测试红线脚本、双插件注册与 `_template` 跳过、SQLite 实时字段与 `request_key` 幂等冲突、YAML 解析。 |
| `tests/test_generic_iq_and_live_source.py` | 测试 `live_sdr_sim` 冻结快照 → `generic_iq` 检出周期 128 前导、`needs_input` 退出码 `2` 挂起与续跑、`bwrap` 沙箱运行 NumPy 读取 `/data`。 |
| `tests/test_mcp_gateway.py` | 起真实回环 HTTP 测试服，通过 JSON-RPC 2.0 端到端走通 `initialize → tools/list → list_protocols → capture_snapshot → start_run → list_artifacts → run_sandbox_python`。 |
| `docs/ARCHITECTURE.md`、`docs/PROTOCOL_PACK_GUIDE.md` | 架构契约精简规范与面向队友的协议包接入指南。 |

---

## 四、数据契约、REST API 与 MCP 工具全量参考

### 4.1 SQLite 数据库表结构（`runtime/platform.sqlite3`）

- **`captures`**：`id, label, path, sha256, size, input_level, format, sample_rate_hz, metadata_source, source_kind, source_id, captured_at_utc, rf_meta_json, trigger_meta_json, protocol_hint, created_at`
- **`runs`**：`id, capture_id, protocol, mode, state, stage, request_key (UNIQUE), request_fingerprint, options_json, summary_json, error, message, created_at, updated_at`
- **`investigation_events`** 保存各运行的递增版本、幂等键、原请求及研究事件。
- **`run_events`**：`id, run_id, time, stage, message, extra_json`

### 4.2 回环 REST API 速查（`http://127.0.0.1:18765`）

| 端点 | 方法 | 用途 |
|---|---|---|
| `/api/v2/health` · `/api/health` | `GET` | 健康检查，返回已加载的协议包 ID 列表与信号源列表 |
| `/api/v2/protocols` | `GET` | 列出所有已注册协议包元数据与默认协议 |
| `/api/v2/protocols/<id>/skill` | `GET` | 读取指定协议包的 `SKILL.md` |
| `/api/v2/sources` | `GET` | 列出全部信号源状态 |
| `/api/v2/sources/<id>/status` · `/telemetry` | `GET` | 查指定信号源硬件状态或快通道最新遥测 |
| `/api/v2/sources/<id>/configure` | `POST` | 配置实时源载频/采样率/增益/触发门限 |
| `/api/v2/sources/<id>/snapshot` | `POST` | 从实时源环形缓冲冻结不可变快照并返回新 `capture` |
| `/api/v2/captures` · `/api/iq/captures` | `GET` / `POST` | 列出采集或登记离线文件 |
| `/api/v2/runs` · `/api/iq/runs` | `GET` / `POST` | 列出作业（支持 `?protocol=` 过滤）或提交新分析作业（支持 `sync: true` 同步等待） |
| `/api/v2/runs/<id>` · `/report` | `GET` | 查询作业详情、摘要、阶段事件与产物列表 |
| `/api/v2/runs/<id>/artifacts` · `/artifact?path=` | `GET` | 列出或安全下载公开白名单产物 |
| `/api/v2/runs/<id>/resume` · `/cancel` | `POST` | 补充参数/预算续跑或取消运行 |
| `/api/v2/runs/<id>/investigation` | `GET / POST` | 读取或追加基于实测证据的研究记录 |
| `/api/v2/catalog/query` | `POST` | 探索态只读查询编码候选及来源 |
| `/api/v2/sandbox/python` | `POST` | 在 `bwrap` 断网只读沙箱执行短 Python 脚本（可选绑定 `run_id` / `capture_id` 为 `/data`） |

### 4.3 外层 DSH `signal` MCP 工具

| 类别 | 工具名 | 核心作用 |
|---|---|---|
| **协议发现** | `list_protocols`、`get_protocol_skill` | 列出已安装协议积木包；按需读取某协议的分析口径与规则。 |
| **实时信号源** | `list_sources`、`source_status`、`source_telemetry`、`capture_snapshot` | 查设备参数、读快通道降采样 PSD/突发告警、一键冻结环形缓冲切片生成 `capture_id`。 |
| **采集与作业** | `list_captures`、`register_capture`、`start_run`、`list_runs`、`get_run`、`resume_run`、`cancel_run` | 离线登记与全生命周期作业调度（按 `protocol` 路由，支持幂等 `request_key` 与缺参续跑）。 |
| **产物查看** | `list_artifacts`、`read_artifact` | 列举并限长读取已发布的 JSON/文本结果。运行摘要通过 `get_run` 获取。 |
| **实验记录** | `read_investigation`、`record_investigation`、`query_code_catalog` | 读取研究状态、提交证据、查询候选。 |
| **自由探索沙箱** | `run_sandbox_python` | 在断网只读 `bwrap` 沙箱执行 NumPy 分析脚本（`SIGNAL_BLIND_MODE=1` 时自动关闭）。 |
| **旧版兼容别名** | `iq_captures`、`iq_runs`、`iq_start`、`iq_evidence` | 完整保留原有星链 Demo 对话习惯与脚本兼容性。 |

---

## 五、环境部署、启停与日常使用方法

### 5.1 首次初始化与回归校验（在 `gpu4090` 上执行）

```bash
cd /home/yeah/Industry_sponsored_project/Signal_Agent_Platform

# 1. 只读软链大体积基线数据与 .venv（零磁盘复制，零修改原基线）
bash scripts/link_baseline_data.sh

# 2. 跑通架构检查、平台与研究回归
.venv/bin/python -B scripts/verify_all.py
```

### 5.2 启动、查看与停止平台后端（端口 `18765`）

```bash
cd /home/yeah/Industry_sponsored_project/Signal_Agent_Platform

# 远端本次启动使用用户级 transient unit。新主机无该单元时用 bash scripts/start_platform.sh 前台运行。
systemctl --user is-active signal-agent-platform.service
journalctl --user -u signal-agent-platform.service -n 50 --no-pager
curl -fsS http://127.0.0.1:18765/api/v2/health
curl -fsS http://127.0.0.1:18765/api/v2/captures | python3 -m json.tool
```

### 5.3 四种交互使用方式

#### 方式 A：DSH 终端对话框（推荐日常主力入口）
```bash
cd /home/yeah/Industry_sponsored_project/Signal_Agent_Platform
sh scripts/launch_dsh.sh tui
```

#### 方式 B：DSH 单轮无界面命令（适合批处理与脚本集成）
```bash
cd /home/yeah/Industry_sponsored_project/Signal_Agent_Platform
sh scripts/launch_dsh.sh headless '请调用 list_protocols 和 list_captures，汇总当前平台支持的协议包和已登记采集。'
```

#### 方式 C：DSH Web 浏览器界面（使用独立端口 `13085`，不冲突基线 `13080`）
```bash
# 服务器端启动
cd /home/yeah/Industry_sponsored_project/Signal_Agent_Platform
sh scripts/launch_dsh.sh web --host 127.0.0.1 --port 13085

# 本地电脑开端口转发后用输出的登录 URL 访问
ssh -NT -o ExitOnForwardFailure=yes -L 127.0.0.1:13085:127.0.0.1:13085 gpu4090
```

#### 方式 D：REST API 直接调用（curl 示例）
```bash
# 1. 从实时仿真源冻结 2 ms 快照
curl -fsS -X POST http://127.0.0.1:18765/api/v2/sources/live_sdr_sim/snapshot \
  -H "Content-Type: application/json" \
  -d '{"duration_ms": 2.0, "trigger_reason": "manual_demo", "protocol_hint": "generic_iq"}'

# 2. 对返回的新 capture_id 同步运行 generic_iq 初探
curl -fsS -X POST http://127.0.0.1:18765/api/v2/runs \
  -H "Content-Type: application/json" \
  -d '{"capture_id": "<上一步返回的id>", "protocol": "generic_iq", "request_key": "curl-demo-01", "sync": true}'
```

### 5.4 如何接入新协议（以师兄的无人机私有协议为例）

```bash
cd /home/yeah/Industry_sponsored_project/Signal_Agent_Platform
cp -r protocols/_template protocols/uav_private
```
1. 编辑 `protocols/uav_private/protocol.yaml`：改 `id: uav_private`、`name: 无人机私有协议`，在 `commands.receive` 填实际命令（无论是 Python、MATLAB 还是 C++ 均可）：
   - Python：`["/path/to/uav_venv/bin/python", "{pack_dir}/uav_rx.py"]`
   - MATLAB：`["/bin/bash", "{pack_dir}/run_matlab_uav.sh"]`
   - C++ / GNU Radio：`["{pack_dir}/uav_detector_bin"]`
2. 入口脚本读取 `--manifest` 里的 `capture.path / sample_rate_hz / rf_meta`，往 `--out` 写出 `summary.json`、`events.jsonl`、`artifacts.json`。
3. 在 `protocols/uav_private/SKILL.md` 写明该协议分析规则，运行 `python3 scripts/check_decoupling.py` 确认无底座污染后重启 `18765`，DSH 对话框调用 `list_protocols` 即刻发现并可用。

### 5.5 如何接入真实实时硬件接收机（USRP / FPGA / ZeroMQ）

在 `sources/` 下新建 `sources/usrp_receiver.py`，继承 `sources.base.SignalSource`（或继承 `LiveRingBufferSource`），只替换两处：
1. `get_telemetry()`：从你的高速采集守护进程（ZeroMQ PUB / 共享内存 / 本地 socket）读取最新 1 帧低速降采样 PSD 与丢包计数；
2. `freeze_snapshot()`：向守护进程发送冻结指令，把环形缓冲最近 `duration_ms` 毫秒的原始 IQ 落盘到 `runtime/snapshots/`（或 `/dev/shm`），调用 `store.upsert_capture(source_kind="live_snapshot", ...)` 返回 `capture_id`。

然后在 `sources/registry.py` 注册该实例即可——下游所有协议包与 DSH 对话工具**零修改直接支持实时分析**。

### 5.6 Git 仓库管理与推送私有 GitHub 检查清单

```bash
cd /home/yeah/Industry_sponsored_project/Signal_Agent_Platform

# 推送前核查：确保无大文件、无凭据、无未跟踪运行产物
git status --short
git count-objects -vH        # 正常应保持在 < 1 MiB 级别

# 绑定你的私有 GitHub / 内网 GitLab 仓库并推送
git remote add origin <你的私有仓库地址>
git push -u origin main --tags
```

---

## 六、完整现场演示脚本（5 套可直接照讲的演示路线）

### 演示前 30 秒检查清单

```bash
# 确认本平台 (18765) 与原星链基线 (8765 / 13080) 同时在线互不干扰
curl -fsS http://127.0.0.1:18765/api/v2/health && echo ""
curl -fsS http://127.0.0.1:8765/api/health && echo ""
systemctl --user is-active starlink-signal-demo.service starlink-dsh-web.service
```

---

### 路线 1：架构解耦与自动化门禁演示（2 分钟）

**展示重点**：向导师或评审直观证明“真正解耦成功、且没有破坏原星链能力”。

```bash
cd /home/yeah/Industry_sponsored_project/Signal_Agent_Platform
git log --oneline                  # 展示清晰的 8 步模块化提交历史与 v0.1.0-decoupled 标签
.venv/bin/python -B scripts/verify_all.py
```
**讲解要点**：
- 第 1 关 `check_decoupling.py` 证明 `core/` 与 `sources/` 里 **0 处星链硬编码**；
- 第 2 关 8 项测试证明双插件发现、实时源冻结快照流转、缺参挂起续跑、`bwrap` 断网沙箱与 MCP 对话链全通；
- 第 3 关 10 项原生星链 `research_v1` 单元测试全绿，证明星链底层研究与防泄漏裁判零退化。

---

### 路线 2：DSH 对话框驱动「实时接收机快慢双通道」演示（3 分钟）

启动 `sh scripts/launch_dsh.sh tui`，依次发送以下 2 轮对话：

- **第 1 轮（摸清环境与实时信道状态）**：
  > 请调用 `list_protocols`、`list_sources` 和 `source_telemetry`（查 `live_sdr_sim`），告诉我目前支持哪些协议包，以及实时源当前的载频、采样率、噪底和突发触发状态。
- **第 2 轮（实时冻结快照 → 自动转通用初探）**：
  > 请调用 `capture_snapshot` 从 `live_sdr_sim` 冻结一段 2 ms 快照，然后立即用 `generic_iq` 协议包同步分析这个快照（`sync: true`），汇报它的采样点数、占用带宽和检测到的自相关周期峰滞后。

**预期实测亮点**：模型自动完成“查遥测 → 冻结生成 `live_snapshot` → 调度 `generic_iq` 子进程”，在真实冻结的 `cf32` 波形上检出周期 `128`（或其倍频）前导自相关峰，全程无需离开对话框。

---

### 路线 3：陌生原始 IQ 通用初探 + `bwrap` 断网沙箱深挖（3 分钟）

继续在 DSH 对话框中演示如何用**不依赖星链先验**的方式分析真实原始录波：

- **第 1 轮（用 `generic_iq` 扫描真实 UT 250 MS/s 原始 IQ）**：
  > 请调用 `list_captures` 找到 `exemplar250-257`（250 MS/s），不要用星链接收机，先用 `generic_iq` 协议包同步分析它，给我汇报时长、RMS、截幅率和 95% 占用带宽。
  - *(实测预期：`50.0 ms`，`12,500,000` 样点，截幅率 `0.0`，95% 占用带宽约 `231.45 MHz`。)*
- **第 2 轮（在断网只读沙箱里写 Python 脚本进一步验证假设）**：
  > 请调用 `run_sandbox_python` 把刚才那个 `run_id` 挂载到 `/data`，写一段 NumPy 脚本读取 `/data/psd.json`，找出功率最高的 Top-5 频率点以及直流中心（±3 MHz 内）相对带内均值的凹陷深度（dB）。

**预期实测亮点**：展示模型拥有类似 Codex 的自由编程探索能力，同时完全运行在断网、无凭据、只读 `/data` 的 `bwrap` 沙箱中，安全合规可落地内网。

---

### 路线 4：Starlink Ku 协议积木包实战 + 原基线对比（5 分钟）

- **在 `Signal_Agent_Platform` 中演示星链包真实执行**：
  > 请先调用 `get_protocol_skill(protocol="starlink_ku")` 读取星链分析规范，再对 `decodedExemplarFrames_20251019T2214` 发起一次 `starlink_ku` 分析（options 传 `limit=1, workers=1, skip_research=true`），汇报这一帧的宣告码字数和译码通过数。
  - *(实测预期：经 `core.worker → protocols/starlink_ku/adapter.py → MATLAB R2024a + C++ ldpc_worker`，返回 `1 帧，19/19 码字译码通过`。)*
- **对照原黄金基线展示完整 18 帧盲测成果**：如需展示耗时较长的整份西电 480 MS/s 18 帧混合盲测与 MCS 5（24 步构造）/ MCS 10（9 步迁移）完整收据，直接打开未改动的原基线服务（`8765` / `13080`）查看 `574b6e6331ca4a40`（`620/620` 逐比特一致、差错位 `0`），说明两套服务并存互补。

---

### 路线 5：现场演示“10 分钟插上第 3 块协议积木”（给导师 / 师兄演示扩展性）

```bash
cd /home/yeah/Industry_sponsored_project/Signal_Agent_Platform

# 1. 复制模板为新协议包
cp -r protocols/_template protocols/uav_demo
sed -i 's/uav_private_example/uav_demo/g' protocols/uav_demo/protocol.yaml

# 2. 验证底座无需任何修改，自动发现第 3 个协议包
.venv/bin/python -B -c "from core.registry import ProtocolRegistry; print(ProtocolRegistry().ids())"
# 输出: ['generic_iq', 'starlink_ku', 'uav_demo']

# 3. 验证解耦红线依然 100% 通过后清理演示目录
.venv/bin/python -B scripts/check_decoupling.py
rm -rf protocols/uav_demo
```

---

## 七、故障排查速查表

| 现象 | 排查命令与原因 | 解决方式 |
|---|---|---|
| `18765` 端口连不上 | `ps aux \| grep core.server`、`tail -n 40 runtime/platform.log` | 执行 `nohup bash scripts/start_platform.sh > runtime/platform.log 2>&1 < /dev/null &` 重新拉起 |
| 找不到 `data/`、`.venv` 或 `ldpc_worker` | 首次拉取 Git 仓库后尚未建立只读软链 | 运行 `bash scripts/link_baseline_data.sh` |
| `run_sandbox_python` 报缺少 `numpy` 或 `bwrap` | 检查 `which bwrap` 及 `.venv/bin/python -c "import numpy"` | 安装 `bubblewrap` 并确保 `.venv` 软链有效 |
| 作业停在 `needs_input` | 裸 IQ 缺少 `sample_rate_hz` 或 `format`（协议包返回退出码 `2`） | 调用 `resume_run` 或 `POST /api/v2/runs/<id>/resume` 补填参数后自动继续 |
| 作业停在 `paused` | 达到 `budget_seconds` 预算上限或服务中途重启 | 调用 `resume_run` 补充预算秒数即可从检查点续跑 |
| `scripts/check_decoupling.py` 报错 | 在 `core/` 或 `sources/` 中误写入了协议专有标识符 | 将协议专有逻辑移回 `protocols/<id>/` 后重跑红线检查 |

---

## 八、P1 Harness 升级与 P2 Starlink L1→L5 纵深能力（v0.2.0-p1-p2）

在 `v0.1.0-decoupled` 三维解耦基线之上，`v0.2.0-p1-p2` 新增 8 大工作包能力，同时保持底座 `core/` 与 `sources/` 零协议污染、西电 18 帧 `620/620` 零退化及原有 `8765/13080` 服务无损并存：

1. **沙箱物理层标准库与产物自动回收（WP1.2 / G02）**：新增 `core/signal_kit/{io_utils,spectral,gf2_utils,plot_svg}.py`，`core/sandbox.py` 以只读挂载 `/opt/signal_kit`（`import signal_kit as sk`），自动回收 `/work/exports/` 白名单产物（`.svg/.png/.json/.csv/.txt/.bin`，单文件 `<=16 MiB`，最多 12 个）并归档至关联运行的 `artifacts.json`。
2. **协议细粒度交互工具动态透传与双态门控（WP1.1 / G01）**：协议包通过 `protocol.yaml` 的 `interactive_tools` 声明 CLI JSON-RPC 入口（`protocols/starlink_ku/tools_rpc.py`），外层 MCP 自动注册为 `<protocol_id>__<tool>`；`SIGNAL_BLIND_MODE=1` 盲测态强制隐藏并拦截 `run_sandbox_python` 与非 `blind_safe_tools` 协议探针。
3. **协议知识与源码符号精确检索（WP1.4 / G04）**：`core/knowledge.py` + `protocols/starlink_ku/knowledge_manifest.json` 暴露 `search_knowledge` MCP 工具，盲测态按等价族别名表在召回前先剔除封存条目，实现零泄漏检索。
4. **检查点寻址局部增量重跑与三层可比性校验（WP1.3 / G03）**：`start_run` / `POST /api/v2/runs` 支持 `parent_run_id + scope` 只读复用父运行前端检查点秒级增量重跑；`compare_runs` / `/api/v2/runs/compare` 强制执行输入指纹、协议与范围/分母三层前置校验。
5. **Starlink L4→L5 系统位解扰、MAC 描述符与 CRC-24（WP2.1 / G05–G06）**：`protocols/starlink_ku/receiver_v1/mac_layer.py` 在保持解扰前 `info_ref`（`msb0`）不变的前提下，完成逐码字 `0x01FB` 解扰、`descrambled_ref` 导出、MAC 头 `0x1F21C5` CRC-24 校验（自检向量 `"123456789" -> 0x95B528`）、Type-A/Type-B 描述符长度闭合与失败码字缺口掩码传播，输出分母显式分列的 `receiver/mac_summary.json`。
6. **Starlink 前端四大诊断配方（WP2.2 / G07–G09）**：`protocols/starlink_ku/diagnostics/` 提供 `sync_alias_inspect`、`cfo_sfo_ablation`（锁定 8 行 FIT 奇行 / 8 行 EVAL 偶行导频，拒绝在频域归档上伪造时域 SFO 重采样）、`pn_polarity_check` 与 `boundary_nll_scan`（含 SVG 曲线输出），通过 `starlink_ku__*` 暴露。
7. **困难码字三级自适应重译与证据等级（WP2.3 / G10）**：`protocols/starlink_ku/receiver_v1/adaptive_retry.py` 集成邻字信道重校准、高码率删余扩展稀疏译码图与 LLR 温度/微移扫描，执行 `Hc==0`、重编码一致、奇偶硬判符合率 `>=0.88`、平均带符号 LLR `>0` 与 MAC 交叉核验四道硬门槛；码型注册记录附带 `verification_tier` 枚举。
8. **Starlink Ku 体制指纹预检探针（WP2.4 / G11）**：`protocols/starlink_ku/fingerprint.py` 提供轻量四特征预检（带宽、中心 DC 凹陷、PSS 128 点滞后 vs 96/160 负对照、~1.333 ms 帧周期），衔接陌生 IQ 初探到专用接收。
