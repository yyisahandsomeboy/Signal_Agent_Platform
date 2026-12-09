---
name: starlink-ku-downlink
description: Starlink Ku 波段下行物理层 L1->L5 纵深分析协议包口径、诊断工具与操作规范。
---

使用 `starlink_ku` 协议包时遵循以下口径：

1. **输入层级严格区分**：
   - `raw_iq`（时域原始录波）：支持 `starlink_ku__starlink_signature_probe` 四特征体制指纹预检、`starlink_ku__sync_alias_inspect`（5 分支 `1.875 MHz` 粗 CFO 混叠扫描）、`starlink_ku__cfo_sfo_ablation`（锁定 8 行 FIT 奇行 / 8 行 EVAL 偶行导频四路消融）及完整两轮接收。
   - `observed_frequency_grid`（UT 频域软归档）：仅评估频域网格后的校准、控制头、分配、LDPC 译码、MAC 层与边界 NLL；严禁在频域归档上伪造时域 SFO 分数重采样实验（`cfo_sfo_ablation` 会拦截并返回 `INPUT_LEVEL_MISMATCH`）。
2. **四层校验与分母必须分列汇报（严禁混用或编造业务 BER）**：
   - 物理层同步帧数与配置头 CRC-8 通过数；
   - LDPC 综合征归零与重编码一致字数（`ldpc_decoded_words / declared_words`）；
   - 解扰后 MAC 头 CRC-24（`0x01FB` 15 阶逐码字解扰 + `0x1F21C5` CRC-24）通过数（`mac_headers_crc24_passed / mac_headers_candidates`），以及记录完整数 / 含失败码字缺口数 / 宣告总数（`records_complete / records_with_codeword_gaps / records_declared`，不得拿全零填补缺口），跨帧 RLC 拼接仅标注 `candidate_unverified`；
   - 有独立发送端参照时的逐比特一致数（无发送端业务真值时，必须明确说明缺少发送端真值、仅提供导频留出 EVM、LDPC 校验通过率与 MAC 头 CRC-24 通过率，严禁编造业务 BER）。
3. **导出契约与基线兼容**：
   - `codeword_ref` 为发送域完整译后码字，`info_ref` 为解扰前系统信息位（`bit_order=msb0`，严禁改写）；
   - `descrambled_ref` 为逐码字解扰后按 LSB-first 还原的协议字节流；完整 MAC 账本落盘于 `receiver/mac_summary.json`。
4. **困难字自适应重译与证据等级**：
   - `starlink_ku__adaptive_word_retry` 仅可基于同帧邻字与扩展稀疏删余图重译，必须同时满足 `Hc==0`、重编码 100% 一致、原始软符号奇偶位硬判符合率 `>=0.88` 且平均带符号 LLR `>0` 及 MAC 头交叉核验；
   - 未知 MCS 盲测与码型注册标注 `verification_tier`（`tier_1_intra_frame_holdout` / `tier_2_multi_frame_same_capture` / `tier_3_cross_capture_verified`）。
