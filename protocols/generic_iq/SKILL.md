---
name: generic-iq-exploration
description: 对体制未知的原始 IQ 进行全程粗扫和局部精查。
---

1. 通过 `start_run` 选择 `generic_iq`，缺失复采样率或格式时补充元数据。读取 `energy_windows.json`，核查全程 RMS、扫描覆盖和候选区间。按 128 个复样点为一格，以第 10 百分位格功率为背景，默认门限高出 6 dB。与 `energy_windows` 共用计算，两包一致不构成独立证据。
2. `blind_diagnostics.json` 的 `inspection_window` 给出 PSD、时域包络和直流统计的原始复采样点区间，`autocorr_window` 给出自相关输入。区间从 0 起、左闭右开。精查优先从最强活动段开始，文件末端会向前补齐，无候选时取开头。精查点数由 `options.max_samples` 控制，默认 131072，范围 32 到 1048576。PSD 按段移除直流，纯直流输入的带宽读数不用于识别。
3. 以周期峰、窗口和带宽作为候选依据，提出可证伪假设。未检出突发不代表没有信号。日常探索可以用沙箱计算更多区间并检验假设；仅凭能量和周期峰保留协议、调制和编码为未定。
