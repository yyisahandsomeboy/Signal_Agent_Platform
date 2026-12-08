# 协议积木包接入指南（面向无人机及其他私有协议）

本指南面向新协议开发者（例如实验室无人机物理层协议分析）。

## 接入只需 4 步

1. 复制模板：`cp -r protocols/_template protocols/<你的协议ID>`
2. 编辑 `protocol.yaml`：
   - 设置 `id`、`name`、`supported_formats`
   - 在 `commands` 中登记已实现的阶段（`receive`、`research`、`judge` 均可选，可用 Python、MATLAB、C++ 或 Shell 脚本包装）
   - 支持 `{python}`、`{pack_dir}`、`{platform_root}` 占位符
3. 实现 CLI 入口：
   - 接收 `--manifest <manifest.json> --out <run_dir>`
   - 输出 `summary.json`、`events.jsonl`、`artifacts.json`
   - 缺少必填参数时写 `status: "needs_input"` 并 `exit(2)`，平台会自动挂起等待操作员补充后 `resume`
4. 编写 `SKILL.md`：向 DSH 对话模型说明你的协议术语、成功判据与注意事项

## 接入校验命令

```bash
.venv/bin/python -B scripts/check_decoupling.py
.venv/bin/python -B -m unittest tests/test_core_architecture.py
```
