# 新协议积木包接入模板 (`protocols/_template/`)

> 复制本目录为 `protocols/<你的协议名>/`（例如 `protocols/uav_private/`），去掉开头的下划线 `_`，重启或刷新平台注册表后即可自动发现，**无需修改 `core/` 或 `sources/` 的任何代码**。

## 10 分钟接入指南（支持 Python / MATLAB / C++ / GNU Radio）

1. **编辑 `protocol.yaml`**：填写协议 `id`、`name`、支持的输入格式，以及各阶段命令（`receive`、`research`、`judge` 均为可选，没有的阶段留空即可）。
2. **实现命令入口**（参考 `receive_example.py`）：
   - 平台通过命令行传入 `--manifest <manifest.json> --out <run_dir>`；
   - 从 `manifest.json` 读取 `capture.path`、`capture.sample_rate_hz`、`capture.format`、`capture.rf_meta` 与 `options`；
   - 在 `<run_dir>` 内写出 3 个标准文件：
     - `summary.json`（公共指标放在 `metrics`，协议专有结构放进 `protocol_data`）
     - `events.jsonl`（每行一条阶段日志或实验收据）
     - `artifacts.json`（列出生成的图/表格/二进制文件）
   - 若缺失必要元数据需向操作员追问，写出 `summary.json`（`status: "needs_input"`）并以退出码 `2` 退出即可。
3. **编写 `SKILL.md`**：用简明中文告诉 DeepSeek Harness 对话模型你的协议术语、验证口径与工具使用方式。
4. **验证接入**：
   - 运行 `python3 scripts/check_decoupling.py` 确认未污染底座；
   - 在 DSH 对话中调用 `list_protocols` 即可看到新协议并直接调用 `start_run(protocol="<你的协议名>")`。
