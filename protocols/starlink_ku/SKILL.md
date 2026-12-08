---
name: starlink-ku-downlink
description: Starlink Ku 波段下行物理层分析协议包口径与操作规范。
---

使用 `starlink_ku` 协议包时遵循以下口径：

1. 输入层级严格区分：`raw_iq`（时域原始录波，支持采样率重采样、同步与 CFO/SFO 评估）与 `observed_frequency_grid`（UT 频域软归档，仅评估网格之后解调/分配/LDPC 译码）。
2. 三种校验分开汇报：配置头 CRC-8、LDPC 综合征归零与重编码一致性、有参照时的逐比特参考一致；不得将头部宣告数写成通过数，也不得将译码收敛写成测得业务 BER。
3. 导出契约：`codeword_ref` / `word_ref` 为发送域完整译后码字，`info_ref` 为解扰前系统信息位，统一 `bit_order=msb0`。
4. 未知 MCS 盲测严格遵循开发/留出隔离与固定种子置乱负对照，未获独立验证的方案保留 `candidate` 状态。
