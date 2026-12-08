# 离线接收器与裁判

此目录在服务器运行。时域入口接收整份复数 IQ，频域入口读取已同步的 UT `/yDataSoft`。两条入口共享已知码矩阵、软解映射、LDPC 和工件格式。

## 时域输入

```sh
python3 -m receiver_v1.run --input data/captures/xidian/Starlink_Downlink_IQ.csv --sample-rate 480000000 --format csv-iq --out runtime/example-xidian
python3 -m receiver_v1.run --input upstream/data/raw/exemplar250-257/exemplar250-257.bin --sample-rate 250000000 --format ci16le --out runtime/example-ut-iq
```

CSV 允许 I,Q、I_data,Q_data 或 real,imag 列名和无头两列数值。裸二进制支持 ci16le、cf32le、ci16be、cf32be、ci16le-qi 和 cf32le-qi；数据长度须是完整复样本的整数倍。命令行的格式与复采样率由调用方确定，交互补充与格式候选试算由 DSH 作业层负责。新增采样率使用 MATLAB 有理重采样，当前两份真实采集验证过的输入样率分别为 480 MS/s 和 250 MS/s。前端内存里保留整段转换后的样点，较长采集须按主机可用内存安排。

接收机在 480 MS/s 工作采样率下按窗口扫描整份录波的 SSS 模板，联合两个采样相位和一组载偏模板。每个候选的载频估计来自该帧的循环前缀，使用 SSS 消解频率混叠，然后用分离的拟合/评估导频处理相位与时钟漂移。报告记录补偿值、导频 EVM 和参与筛选的配置头。只有第一配置头 CRC、终止和布局都接受的候选才进入分配账本，其余候选保留拒绝原因。UT、西电的 PN 模型与符号正负由头部观测筛选。

加 `--hide-mcs 5` 或其他按逗号分隔的 MCS 标识，可以生成隐藏档位后的受限接收结果。隐藏首段 MCS 5 时，第二头由已公开的 BCC 前缀和 CRC 独立扫出。对于有后续已知分配的未知段，允许竞争多个其他已知档位的资源宽度，用后段两个真实字、错移对照和重编码甄别。条件不足时保留可能区间。接收器只把已获准的矩阵用于已知字译码。研究运行必须另外屏蔽目标组及最终留出负载，不能把完整 IQ 或每帧的 `soft_ref` 原路径交给研究模型。

## 结果与坐标

`result.json` 给出 frames、allocations、words、coverage、counts 和输入指纹。`frontend.json` 保留原始样点覆盖、每帧开始/结束、拒绝候选及原始头字段。`events.jsonl` 和 `front.log` 支持进度回看。起点可以为负值，代表首个同步序列的一部分在录波开始前已发出，同时明确报告已观测区间。

- 每个 `soft_ref` 指向帧内行优先于时隙的资源流，小端 complex64 交织实虚部，每项占 8 字节。每个 OFDM 数据时隙有 1004 个去导频载波，先按频率升序再按时隙向后。按 `[resource_start, resource_end)` 切出码字。位置不能确定时读 `envelope_start`、`envelope_end` 和分配的边界证据。
- 逐字的 `codeword_ref` 导出实际发送坐标的完整译后 LDPC 码字，`info_ref` 导出逐字解扰前的系统信息位。文件均按 MSB-first 打包，尾字节只按声明长度取有效位。位置信息以帧号、头组、分配序号、字序号与显式 MCS 标识联结。
- 译码统计分别保留译前/译后综合征、最优迭代、硬判决改位数、软符合读数与独立重编码比较。无参考信息位时据此报告候选。单字失败不阻止同一分配或后续分配继续计算。
- 输入、软件版本或盲测清单变化需指定新输出目录。同一作业恢复时使用已提交的前端检查点。接收锁防止多个工作进程同时改写同一作业。

## 西电独立验收

```sh
receiver_v1/.venv/bin/python -m receiver_v1.judge prepare
receiver_v1/.venv/bin/python -m receiver_v1.judge score --work runtime/example-xidian --out runtime/judge_v1/example-xidian-score.json
```

裁判私有的参考源在 `runtime/judge_v1/`。程序按历史帧、组、分配及字序号识别每条参考，利用历史分配字节和每字复位的已知解扰序列恢复 LDPC 信息位，正向重算每个分配的字节，并检查历史记录中的 K 和宣告数量。历史未解的 7 个字不作为已知比特答案。正式比对核实采集指纹、各帧原始坐标、每个身份与位数，另外报告缺失、重复、多余、差错以及新增候选。裁判附件仅由评测者或独立评分服务打开。

## UT 频域归档与断点

```sh
python3 -m receiver_v1.archive --input data/archives/ut/decodedExemplarFrames_20251019T2214.mat --out runtime/example-ut-grid --workers 4
python3 -m receiver_v1.archive_judge --work runtime/example-ut-grid --out runtime/judge_v1/example-ut-grid-score.json
```

归档程序只打开 `/yDataSoft`，逐个读取已校正的 1024×301 软网格，用真实导频校准幅相、去 PN、重解配置头并对各字执行译码/重编码。输入层明确写为 `observed_frequency_grid`。没有时域采样起点和原始 CFO 测量。MAT 文件内作者的硬判决、现有位答案、历史覆盖表与历史分段不参与接收。当前归档模式使用已知配置库，开发和最终留出隔离由单独的研究作业执行。

`progress.json` 原子公布已完成帧数及分片索引。每个 `frames/A0000/result.json` 带本帧原始字段、分配、逐字状态和导出引用，所有本帧路径相对该文件目录。该帧的 `frontend.json` 和 `grid.cf32` 为软观测检查点。中断后按原参数重新进入同一输出目录，只处理未提交的前端/译码分片；SHA-256 将归档、接收逻辑、模型和帧选取与运行绑定。测试前缀时显式给 `--limit 2` 并使用独立输出目录。归档裁判只对照历史每帧数量和成功数量，报告口径有别于西电逐信息位裁判。

## 依赖与构建

服务端已安装能运行项目脚本的 MATLAB R2024a、编译器和 receiver_v1/.venv。创建等价环境时使用 Python 3.12、NumPy、h5py，MATLAB 需要重采样与滤波所用的 Signal Processing Toolbox 及项目原有运行依赖。

```sh
uv venv --python 3.12 receiver_v1/.venv
uv pip install --python receiver_v1/.venv/bin/python numpy==2.5.5 h5py==3.16.0
g++ -std=c++17 -O3 upstream/tools/ldpc_archive_worker.cpp -o receiver_v1/ldpc_worker
```

若 MATLAB 不在 PATH，设置 `SIGNAL_MATLAB` 为绝对可执行路径。native worker 源码来自工程内已有的 LDPC 工具，矩阵在 `upstream/matlab/protocol_receiver/models/`。计算不使用模型 API；模型如何提出假设和冻结外部实验由 DSH 研究工具负责。
