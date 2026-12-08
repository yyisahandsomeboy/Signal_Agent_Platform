# Signal_Agent_Platform 架构规范

## 1. 三维正交解耦原则

1. **底座无关协议（`core/`）**：`core/` 只理解“采集资产、协议 ID、CLI 子进程、预算状态机、3 个 JSON 契约和沙箱执行”，通过 `scripts/check_decoupling.py` 强制禁止任何协议专有词进入底座。
2. **数据与协议解耦（`sources/` → `Capture` 合流）**：离线大文件与实时硬件接收机（USRP / FPGA / ZeroMQ）通过统一的不可变 `Capture` 记录合流；实时采集走“快通道低速遥测 + 慢通道环形缓冲冻结快照”，绝不让大模型阻塞高速原始 IQ 热路径。
3. **协议即目录（`protocols/<id>/`）**：通过 `protocol.yaml` + CLI 子进程 + 3 个输出文件（`summary.json`、`events.jsonl`、`artifacts.json`）实现完全语言无关、虚拟环境隔离的积木式插拔。

## 2. 三个标准输出契约

每次运行落盘至 `runtime/runs/<run_id>/`：

- `summary.json`：`{contract_version, run_id, protocol, status, input_sha256, updated_at, message, metrics, protocol_data}`
- `events.jsonl`：每行一条 `{time, stage, message, ...}`（兼容模型工具收据 `tool / reason / evidence_step / args / result`）
- `artifacts.json`：`{contract_version, updated_at, artifacts: [{id, kind, path, label, mime}]}`

## 3. 实时采集源 4 方法契约（`sources/base.py`）

新增真实硬件采集源时，实现 `SignalSource` 的 4 个方法并注册进 `sources/registry.py`：
1. `get_status()`：设备在线态、采样率、载频、增益、缓冲与丢包计数
2. `get_telemetry()`：低速降采样 PSD、噪底、SNR 与突发触发态
3. `configure(params)`：调谐与触发门限配置（可选）
4. `freeze_snapshot(store, ...)`：从环形缓冲切出不可变 IQ 文件并自动写入 `PlatformStore` 返回 `capture_id`
