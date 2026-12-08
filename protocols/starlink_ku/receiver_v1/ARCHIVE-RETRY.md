# UT 已知码型的软观测补救

输入是归档接收运行的帧账本、软资源网格和首遍通过的发送码字。流程只用于已知码型接收。跨字学习的量是本次采集的通道、星座中心和噪声方差。矩阵和位标签固定为该 MCS 的登记配置，历史信息位与作者硬判决未进入运算。

## 如何复现

在远端项目根目录运行。每遍使用单独目录；同版本、同输入可从已完成的帧检查点继续。给 `--out` 换新目录即可进行独立重跑。

```sh
rx=runtime/iq/e2cda37ae388479e/receiver
s2=runtime/iq/e2cda37ae388479e/archive-rescue
s3=runtime/iq/e2cda37ae388479e/archive-refinement
python3 -m receiver_v1.archive_rescue --receiver-dir "$rx" --out "$s2" --workers 12
python3 -m receiver_v1.check_archive_rescue --receiver-dir "$rx" --out "$s2"
python3 -m receiver_v1.archive_refinement --receiver-dir "$rx" --prior "$s2" --out "$s3" --workers 12
```

- 第二遍按帧提取首遍失败字，用同帧已验证码字重建对应的调制符号，拟合频率相关的复增益。按邻近的同阶星座估计中心与噪声，重新计算软信息；对适用码型启用登记的稀疏母图，必要时迭代解映射。
- 第三遍只选择前两遍都未通过的字。来自这两遍的已验证邻字提供校准样本，已有字占用的位置和顺序互相核对。接收机用软符号概率拟合局部增益、直流偏置、噪声，再利用 LDPC 外信息更新符号先验。该步骤调用项目现成的 `upstream/tools/recover_ut_ldpc_feedback.py` 中的数值函数。
- 每个新增字必须在发送坐标下收敛、重编码一致，观测的奇偶位硬判符合率至少 0.88，平均带符号 LLR 为正。运算输出完整码字和解扰前信息位，均按 MSB-first 打包。
- 独立复核读取实际导出的文件，核查各字身份、区间、长度、系统位前缀和完整发送码字的全部校验行。没有参考信息位的字只能报告上述证据。曾在烟测副本中翻转一位奇偶位，核验准确返回非零综合征。
- `report.json` 只包含本遍新通过的字。通过 `frame_id / header_group / allocation_id / word_ordinal / mcs` 回填。首次运行的失败账本保留。每遍的 `manifest.json` 记录上游指纹及实施版本，`verification.json` 记录独立复核总数和报告指纹。后续显示各遍增量时应先核对签收指纹，再做互斥合并。

2026-11-30 的实际第二遍共尝试 9,752 字，新增 7,970 个通过字，完整导出核对 130,539,520 个发送码位。第三遍使用同一采集继续处理该次余下的 1,782 字，其成绩见独立运行目录的报告和验证工件。
