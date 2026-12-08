---
name: uav-private-protocol-template
description: 无人机物理层私有协议分析技能模板（请按实际协议补充同步、跳频、解调与校验规则）。
---

当分析本协议采集数据时：
1. 调用 `start_run(capture_id=..., protocol="uav_private_example")` 执行确定性检测/解调。
2. 读取 `get_run` 中的 `summary.metrics` 与 `summary.protocol_data`，严格区分“检测到的突发数”“解调通过帧数”与“CRC 通过帧数”。
3. 如需探索未知前导、跳频规律或编码参数，优先使用 `run_sandbox_python` 在只读沙箱中提出可证伪假设并保留负对照。
