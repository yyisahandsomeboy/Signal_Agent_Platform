# 协议积木包接入指南（面向无人机及其他私有协议）

本指南面向新协议开发者（例如实验室无人机物理层协议分析）。

## 接入只需 4 步

1. 复制模板：`cp -r protocols/_template protocols/<你的协议ID>`
2. 编辑 `protocol.yaml`：
   - 设置 `id`、`name`、`supported_formats`
   - 在 `commands` 中登记已实现的阶段（`receive` 必填，`research` 和 `judge` 可选，可用 Python、MATLAB、C++ 或 Shell 脚本包装）
   - 支持 `{python}`、`{pack_dir}`、`{platform_root}` 占位符
3. 实现 CLI 入口：
   - 接收 `--manifest <manifest.json> --out <run_dir>`
   - 使用 `effective_input` 确认本次实际采样解释。声明支持的输入层、格式、默认模式。默认路由只由指定的包提供，其他包通过显式 ID 或采集提示选择。
   - 输出 `summary.json`、`events.jsonl`、`artifacts.json`。摘要中 `run_id`、`protocol`、`input_sha256` 和契约版本必须与当前作业一致，明确返回 completed 或 partial。产物使用唯一 ID 与运行目录内相对路径。空产物清单也须写出。
   - 若需要跨运行指标对比，在摘要的 `comparison_support` 中声明相同口径的单位、观测集合摘要、分母与算法版本。新协议无足够可比信息时只保留原始描述。
   - 参考 [energy_windows 的命令入口](../protocols/energy_windows/receive.py) 和 [端到端回归](../tests/test_multisignal.py)。
   - 缺少必填参数时写 `status: "needs_input"` 并 `exit(2)`，平台会自动挂起等待操作员补充后 `resume`
4. 编写 `SKILL.md`：向 DSH 对话模型说明你的协议术语、成功判据与注意事项

## 接入校验命令

```bash
.venv/bin/python -B scripts/check_decoupling.py
.venv/bin/python -B scripts/verify_all.py
```
