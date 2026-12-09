# 物理层信号分析智能体平台（P1 & P2）技术设计规格书（SPEC）

> **目标仓库**：`gpu4090:/home/yeah/Industry_sponsored_project/Signal_Agent_Platform`  
> **基线版本**：`v0.1.0-decoupled`  
> **覆盖范围**：P1（Harness 多层协作与实验编排架构升级，WP1.1–WP1.4）与 P2（Starlink Ku 下行 L1→L5 纵深分析扩展，WP2.1–WP2.4）  
> **配套验收文档**：`物理层信号分析智能体_任务书与验收标准(ACCEPTANCE).md`（远端 `docs/ACCEPTANCE-P1-P2.md`）

---

## 1. 设计目标与系统级不变量（Invariants）

本规格书定义在 `Signal_Agent_Platform` 三维解耦骨架之上推进 **Harness 架构升级** 与 **星链物理层→MAC 层纵深分析** 的精确接口、数据格式、算法常量与安全边界。所有新增实现必须满足以下 5 条不可破坏的系统级不变量：

1. **底座零协议污染不变量**：`core/` 与 `sources/` 内不得出现任何具体协议标识符（`starlink`、`ar4ja`、`xidian`、`header_group`、`mcs_list`、`uav_private` 等），每次提交必须通过 `scripts/check_decoupling.py`。
2. **基线向后兼容与零退化不变量**：原有 3-JSON 输出契约（`summary.json`、`events.jsonl`、`artifacts.json`）、`/api/v2/*` 与 `/api/iq/*` 路由、解扰前 LDPC 系统信息位导出（`info_ref`, `bit_order=msb0`）以及西电 18 帧 `620/620` 逐比特参考成绩保持 100% 兼容与零退化。
3. **探索态 / 盲测态双模隔离不变量**：
   - **探索态（`mode="explore"` 或默认日常会话）**：向外层 DSH 对话框开放协议细粒度交互工具、全量本地知识检索与 `bwrap` 沙箱 `signal_kit`；
   - **盲测态（`SIGNAL_BLIND_MODE=1` 或 `mode="blind_trial"`）**：强制关闭外层直通细粒度探针与外层沙箱，检索自动屏蔽目标码空间及其全部等价族别名，研究过程仅允许在 `core/lab_runner.py` 隔离会话内通过白名单工具执行。
4. **统计口径与分母显式化不变量**：物理层同步帧数、配置头 CRC-8 通过数、LDPC 综合征通过数、解扰后 MAC 头 CRC-24 通过数、有独立真值参照的逐比特一致数必须**分列存储与汇报**，严禁混用分母或将校验归零表述为业务误码率（BER）。
5. **沙箱物理断网与无凭据不变量**：所有动态生成或模型编写的 Python 代码必须在 `bwrap`（`--unshare-net --clearenv`）只读数据挂载下执行，不得挂载宿主机 `$HOME`、SSH 密钥、模型 API 凭据或裁判私有目录 `runtime/judge_v1/`。

---

## 2. P1 · Harness 架构深度优化技术规格（WP1.1 – WP1.4）

### 2.1 WP1.1 协议包细粒度工具动态透传与双态门控

#### 2.1.1 `protocol.yaml` 扩展清单结构
允许任意协议积木包在 `protocols/<protocol_id>/protocol.yaml` 中声明可选的 `interactive_tools` 入口（CLI JSON-RPC 模式，保持语言与虚拟环境无关）：

```yaml
interactive_tools:
  command: ["{python}", "{pack_dir}/tools_rpc.py"]
  blind_safe_tools: []   # 盲测态下允许外层直接调用的工具名（默认为空，全部收起）
```

#### 2.1.2 协议工具子进程调用协议（`tools_rpc.py` 契约）
底座 `core/mcp_server.py` 不直接 `import` 协议包代码，而是通过单次或长连接 stdio JSON 行协议调用 `interactive_tools.command`：
- **发现请求**：`{"op": "list_tools"}`  
  返回：`{"tools": [{"name": "cfo_sfo_ablation", "description": "...", "inputSchema": {...}, "blind_safe": false}]}`
- **执行请求**：`{"op": "call_tool", "name": "cfo_sfo_ablation", "arguments": {...}, "platform_root": "...", "runtime_dir": "..."}`  
  返回：`{"ok": true, "result": {...}}` 或 `{"ok": false, "error": "..."}`
- **外层工具命名空间**：`core/mcp_server.py` 自动将协议工具注册为 **`<protocol_id>__<tool_name>`**（在 DSH 内可见为 `mcp__signal__starlink_ku__cfo_sfo_ablation`），避免多协议同名工具冲突。

#### 2.1.3 探索态 vs 盲测态门控矩阵

| 能力项 | 探索态（默认，`SIGNAL_BLIND_MODE!=1`） | 盲测态（`SIGNAL_BLIND_MODE=1`） |
|---|---|---|
| 通用作业与采集工具（`start_run` / `get_run` 等） | 开放 | 开放（禁止传入明文裁判答案） |
| `run_sandbox_python`（外层自由沙箱） | 开放（挂载 `signal_kit`） | **关闭**（从 `tools/list` 移除并拒绝调用） |
| 协议交互工具 `<protocol>__<tool>` | 全部开放 | 仅开放 `blind_safe_tools` 显式声明项（默认全关） |
| `search_knowledge`（领域源码与文档检索） | 全量索引可见 | 按 `policy.blocked_aliases` 先过滤后检索 |

---

### 2.2 WP1.2 沙箱物理层工具箱 `core/signal_kit` 与产物自动回收

#### 2.2.1 挂载方式与目录布局
新增纯 Python + NumPy 标准库 `core/signal_kit/`（零协议专有代码，零 GUI/Matplotlib 重依赖），在 `core/sandbox.py` 启动 `bwrap` 时以 `--ro-bind <PLATFORM_ROOT>/core/signal_kit /opt/signal_kit` 挂载，并将 `/opt` 加入沙箱内 `PYTHONPATH`，使沙箱脚本可直接 `import signal_kit as sk`。

沙箱工作区预先创建可写导出目录 `/work/exports/`。

#### 2.2.2 `signal_kit` 四个标准子模块接口规格

| 子模块 | 必选函数签名 | 输入 / 输出规格 |
|---|---|---|
| `signal_kit.io_utils` | `read_iq(path, fmt="ci16le", offset_samples=0, count=65536) -> np.ndarray`<br>`read_soft_frame(path, col_range=None, bin_range=None, n_cols=300, n_bins=1004) -> np.ndarray` | 返回 `complex64` 一维或二维数组；支持 `ci16le/ci16be/cf32le/cf32be/csv-iq`；越界或非有限值显式报错或返回掩码。 |
| `signal_kit.spectral` | `welch_psd(z, fs_hz, nfft=512) -> dict`<br>`stft_waterfall(z, fs_hz, nfft=256, hop=128, max_rows=128) -> dict`<br>`autocorr_scan(z, min_lag=16, max_lag=4096, win_len=1024) -> dict` | 返回纯数值字典（频率轴 MHz、功率 dB、占用带宽 `occupied_bw_95_mhz`、DC 凹陷指标、Top-K 局部自相关峰值与相位）。 |
| `signal_kit.gf2_utils` | `gf2_rank(bit_matrix) -> int`<br>`syndrome_weight(h_rows, bits) -> int`<br>`lfsr_sequence(seed_bits, taps, length) -> np.ndarray`<br>`crc_bitwise(bits, width, poly, init, xor_out=0) -> int` | 基于 `uint64` 位打包实现 GF(2) 行消元求秩、稀疏校验行综合征统计、通用线性反馈移位寄存器与任意位宽 CRC 计算。 |
| `signal_kit.plot_svg` | `save_psd_svg(out_path, freqs_mhz, psd_db, title="")`<br>`save_constellation_svg(out_path, z, max_points=2000, title="")`<br>`save_series_svg(out_path, x, y, markers=None, title="")`<br>`save_bit_raster_svg(out_path, bits, stride=64, title="")` | 纯标准库生成自包含矢量 `.svg` 图（带坐标轴、单位网格线、统计角标），体积小、清晰度高、无需系统安装字体或 X11。 |

#### 2.2.3 沙箱产物自动回收契约
`run_sandbox_python` 执行结束后扫描 `/work/exports/`：
- **白名单后缀**：`.svg`、`.png`、`.json`、`.csv`、`.txt`、`.bin`；单文件上限 `16 MiB`，单次调用最多回收 `12` 个文件。
- **自动归档规则**：
  - 若调用传入了 `run_id`：将导出文件原子复制到 `runtime/runs/<run_id>/sandbox_exports/<script_sha12>_<filename>`，并自动追加写入该运行的 `artifacts.json`（`kind` 按后缀映射为 `plot` / `table` / `binary` / `report`）；
  - 若未传 `run_id`：保存到 `runtime/sandbox/<script_sha16>/exports/` 并在工具返回值 `exported_artifacts` 列表中返回相对引用与字节大小。

---

### 2.3 WP1.3 检查点寻址（`CheckpointRef`）、局部增量重跑与 `compare_runs`

#### 2.3.1 增量重跑请求契约（`parent_run_id` + `scope`）
扩展 `start_run`（及 `POST /api/v2/runs`）可选参数：

```json
{
  "capture_id": "cap-797e13e5788f1a54",
  "protocol": "starlink_ku",
  "parent_run_id": "a1b2c3d4e5f60708",
  "scope": {
    "unit": "frame_ids",
    "ids": ["T02"],
    "reuse_stage": "frontend_sync"
  },
  "options": {
    "preset_id": "cfo_only_pass2"
  },
  "request_key": "t02-cfo-only-01"
}
```

- **校验规则**：
  1. `parent_run_id` 必须存在且其 `capture_id`（及 `input_sha256`）与本次请求完全一致，否则返回 HTTP 400 / `PARENT_INPUT_MISMATCH`；
  2. `core/worker.py` 在 `manifest.json` 中写入 `parent_run_dir` 只读路径与 `scope`，协议包适配器据此直接读取父运行已提交的上游检查点（禁止修改父运行目录内的任何文件），仅重算受影响的下游阶段并在 `summary.json` 的 `lineage` 字段记录 `{"parent_run_id": ..., "reused_artifacts": [...], "recomputed_stages": [...]}`。

#### 2.3.2 同口径成对比较工具 `compare_runs`
在 `core/mcp_server.py` 与 `/api/v2/runs/compare` 新增比较接口：
- **输入**：`{"run_a": "<id1>", "run_b": "<id2>"}`
- **三层可比性前置校验**：
  1. `input_sha256` 不同 → 返回 `comparability: "INPUT_MISMATCH"`；
  2. `protocol` 不同 → 返回 `comparability: "PROTOCOL_MISMATCH"`；
  3. `scope` 覆盖单位或样本分母不同 → 返回 `comparability: "SCOPE_OR_DENOMINATOR_MISMATCH"`（仍列出双方数值，但显式标注**不可直接做因果归因**）。
- **可比输出**：当上述三项一致时，返回 `comparability: "COMPARABLE"`，对 `summary.metrics` 中的共同数值指标逐项输出 `{metric, run_a, run_b, delta_b_minus_a}`。

---

### 2.4 WP1.4 协议知识库与源码符号精确检索（`core/knowledge.py`）

#### 2.4.1 索引记录结构与构建机制
每个协议包可在其目录下提供 `knowledge_manifest.json`，声明需要纳入检索的源码目录与文档目录（例如 `starlink_ku` 指向 `protocols/starlink_ku/` 与软链的 `upstream/docs/`、`upstream/notes/`、`upstream/matlab/`）。

`core/knowledge.py` 构建轻量内存/SQLite FTS 索引，每条索引项结构如下：

```json
{
  "chunk_id": "starlink_ku:doc:MCS_PAYLOAD_HEADER_CRC#L73-L81",
  "protocol": "starlink_ku",
  "kind": "doc | symbol_py | symbol_matlab | symbol_cpp | formula",
  "path": "upstream/docs/MCS_PAYLOAD_HEADER_CRC.zh-CN.md",
  "symbol": "CRC-24 parameters",
  "line_start": 73,
  "line_end": 81,
  "tags": ["mac", "crc24", "0x1F21C5"],
  "content_hash": "...",
  "snippet": "..."
}
```

#### 2.4.2 MCP 检索工具与盲测过滤算法
新增外层 MCP 工具 `search_knowledge`：
- **参数**：`{"query": "...", "protocol": "starlink_ku", "kind": "all | code | doc", "limit": 5}`
- **盲测防泄题门控**：当处于盲测作业或传入受限策略 `blocked_terms`（例如盲测 MCS 5 时，策略自动展开封存词表 `["mcs 5", "mcs5", "mcs_5", "code 5", "code5", "kb=4, m=512", "<对应H_sha256>"]`）时，检索器**在召回前先从候选池彻底剔除**路径、标题、标签或正文中命中任意封存词的记录，确保模型无法通过邻近文档或源码注释套取答案。

---

## 3. P2 · Starlink Ku 下行全栈分析技术规格（WP2.1 – WP2.4）

### 3.1 WP2.1 `L4 → L5` 贯通：系统位解扰、MAC 头描述符与 CRC-24

#### 3.1.1 逐码字系统位解扰数学规格
保持原有 `info_ref`（解扰前 LDPC 系统信息位，`msb0`）完全不变，新增解扰与协议字节还原算子 `protocols/starlink_ku/receiver_v1/mac_layer.py`：
1. **输入要求**：已通过 LDPC 校验（`Hc = 0` 且重编码一致）的单个码字系统位序列 $u[0..K-1]$（长度 $K$ 为 8 的整数倍）。若某字未通过译码，不对其强行解扰，而是在分配级字节流中将该字对应的 $K/8$ 字节区间标记为缺口（`gap_mask = True`）。
2. **15 阶加性扰码生成**（每个码字从首位独立复位）：
   - 串行序列前 15 位（索引 $0..14$）固定为 `0x01FB` 的 15 位二进制高位在前展开：`[0,0,0,0,0,0,1,1,1,1,1,1,0,1,1]`；
   - 对 $n \ge 15$，递推关系为：
     $$s[n] = s[n - 14] \oplus s[n - 15]$$
   - 组内位反转掩码：对每个字节块 $B = 0, 8, 16, \dots, K-8$ 及块内偏移 $j \in \{0..7\}$，掩码位 $m[B + j] = s[B + (7 - j)]$；
   - 解扰比特：$d[i] = u[i] \oplus m[i]$。
3. **协议字节还原约定**：解扰比特每 8 位一组 $d[8k .. 8k+7]$，其中最早的位 $d[8k]$ 为该协议字节的最低有效位（LSB，即小端位序打包）：
   $$\text{byte}[k] = \sum_{j=0}^{7} d[8k + j] \cdot 2^{j}$$
   导出文件记为 `descrambled_ref`（保存还原后的协议字节流）。

#### 3.1.2 MAC 头部识别与 CRC-24 校验规格
在每个分配段（若首字有效无缺口）的协议字节流起始处检查 MAC 头部：
1. **头部长度与类型判定**：
   - 读取前 2 字节小端无符号整数 $N = \text{byte}[0] + 256 \cdot \text{byte}[1]$（单位：字节，含长度字段本身与末尾 3 字节 CRC-24；合法范围 $8 \le N \le 512$ 且不超过当前分配段连续有效字节前缀长度）。
   - **Type-A 头部（第一控制组常见，如 MCS 5）**：`byte[2:5] == b"\x01\xF0\x0F"`；
   - **Type-B 头部（第二控制组首分配常见，如 MCS 57 / 66）**：`byte[2] == 0x07`。
2. **CRC-24 精确参数**：
   - 位宽：`24`
   - 生成多项式反馈掩码：`0x1F21C5`（完整多项式 `0x11F21C5`）
   - 初始寄存器：`0xFFFFFF`
   - 输出异或：`0x000000`
   - 输入/输出反射：按接收比特顺序 $d[0 .. 8(N-3)-1]$ 逐位送入 MSB-first 移位寄存器（不反射），计算结果与头部末尾 24 位 $d[8(N-3) .. 8N-1]$ 按相同位序打包的 24 位无符号整数精确相等；
   - **标准自检测试向量**：ASCII 字符串 `"123456789"`（按标准字节 MSB-first 送入同一寄存器函数）必须输出 **`0x95B528`**。

#### 3.1.3 MAC 描述符双路径长度闭合与四级状态口径
对通过 CRC-24 的 MAC 头部进一步解析记录描述表：
- **Type-A（单分配闭合型）**：依次解析 `01 F0 0F`（5 字节项，后 2 字节小端右移 4 位为记录字节长）、`10 00 FF 60`（6 字节项，后 2 字节小端为记录字节长）及末尾零填充项；核验 `头部长 + ∑记录长 + 零填充长 == 分配段总系统字节数`，且零填充区间在无缺口时全为 `0x00`。
- **Type-B（跨分配长度表 `0x07` 型）**：按描述项首字节低 4 位解析：`0x3`（5 字节项：高 12 位记为候选流标识 `stream_id_candidate`，后 3 字节小端右移 4 位为记录长度）、`0x7`（2 字节短项）、`0xF`（2 字节终止项及后续 `0xFF` 填充至 CRC）；结合后续分配有效字节与末字长零尾（连续 $\ge 8$ 个 `0x00`）定位记录起点，并统计记录首字节命中 `{0x80, 0x90, 0xB8}` 的比例及 $\pm 1$ 字节错移负对照比例。
- **输出工件 `receiver/mac_summary.json`**：分列汇报四个层级计数（禁止混为一谈）：
  1. `ldpc_decoded_words / declared_words`
  2. `mac_headers_crc24_passed / mac_headers_candidates`
  3. `records_complete / records_with_codeword_gaps / records_declared`
  4. `cross_frame_rlc_candidates`（标注 `candidate_unverified`，不宣称内层 RLC CRC 已证实）

---

### 3.2 WP2.2 星链物理层前端四大诊断配方规格

全部封装在 `protocols/starlink_ku/diagnostics/` 并通过 WP1.1 `tools_rpc.py` 暴露给外层 DSH 对话框：

| 诊断工具名 | 必填输入 | 核心计算与控制变量 | 必含输出字段与负对照 |
|---|---|---|---|
| `sync_alias_inspect` | `capture_id`, `window_start_sample`, `window_samples` | 在指定样点窗运行 PSS 128×8 滑动粗相关，对每个粗峰枚举 $\widehat f_0 + m \cdot (F_s / 128)$（$m \in \{-2,-1,0,1,2\}$，240 MS/s 下间隔 `1.875 MHz`）的 PSS+SSS 2112 点联合复相关得分。 | `candidates[]`（起点、5 个混叠分支得分、主次分支比、窗完整性、接受/拒绝原因）及空窗噪声基线峰值。 |
| `cfo_sfo_ablation` | `run_id`（或 `capture_id`）, `frame_id` | 锁定同一帧同步起点、同一信道平滑窗与同一组导频分工（FIT 奇行 `489,491,493,495,529,531,533,535`；EVAL 偶行 `490,492,494,496,530,532,534,536`），从第一轮名义流检查点并排执行 `V0_pass1_baseline`、`V1_cfo_only`、`V2_sfo_only`、`V3_joint_cfo_sfo`。 | 四变体在同一 EVAL 导频上的线性 EVM、残余相位斜率（rad/col）、残余时延斜率（samples/col）、内点列数与推荐保留变体（若斜率改善但 EVAL EVM 恶化，如实报告指标冲突）。 |
| `pn_polarity_check` | `run_id`, `frame_id` | 在同一校准网格上比较：① 默认 `utexas_verified_pairclock` PN 锚点；② 备选对齐模型；③ 循环错移 1 列的错误 PN 负对照。 | 二值控制区实轴能量占比、控制头 BCC 重编码硬位差、CRC-8 通过数。 |
| `boundary_nll_scan` | `run_id`, `frame_id`, `ofdm_column`, `left_constellation`, `right_constellation` | 提取该列 1,004 个去导频校准复观测，按 `r0 % 2 == 0`（502 拟合点）与 `r0 % 2 == 1`（502 留出点）拆分，扫描候选变点 `r0` 的混合高斯负对数似然（NLL），并对比头部推算位置与全列低阶调制（BPSK）负对照。 | `header_r0_score`、`best_fit_r0_score`、`delta_eval_mean_nll`、`bpsk_negative_control`、相邻已知档位码字在候选边界下的译码校验结果，以及一张边界 NLL 曲线 `.svg` 工件。 |

---

### 3.3 WP2.3 困难码字自适应多策略重译与码型证据分级

#### 3.3.1 困难字三级补救流水线（`adaptive_word_retry`）
针对已知 MCS 但首遍未通过（`decode_status != "decoded"`）的码字，提供可由调度器或对话按预算触发的补救器（严禁读取任何历史真值或作者硬判决）：
1. **策略 S1（邻字辅助局部信道与星座中心重校准）**：利用同帧相邻已通过码字的重编码理想符号，重估局部子带复增益、残余相位偏置与噪声方差后重算 LLR；
2. **策略 S2（保留未发送删余奇偶变量的扩展稀疏译码图）**：对高码率重删余档位（如 $D \ge 512$ 的 MCS 88 / 92 / 93），切换为未消元的母图稀疏校验矩阵（未知删余位赋零 LLR），避免 GF(2) 消元后行重暴增引起的和积/最小和环路退化；
3. **策略 S3（±1~2 资源微移与 LLR 温度尺度扫描）**：仅在配置头边界存在已知不确定掩码时，在容许范围内测试微移与 LLR 尺度因子（`scale in {0.02, 0.04, 0.08}`）。

#### 3.3.2 补救通过的硬门槛（防伪收敛）
任何经补救收敛的码字，必须**同时满足**以下 4 项独立条件方可标记为 `decoded`（并记录 `evidence_role="adaptive_rescue"`）：
1. 发送域有效校验矩阵全部方程归零（`Hc == 0`）；
2. 系统位经 $H_p^{-1} H_u u$ 重编码得到的全部发送比特与译码输出逐位一致；
3. 发送奇偶位在原始接收软符号上的硬判决符号符合率 **$\ge 0.88$**，且平均带符号一致性 LLR **$> 0$**；
4. 若该字位于含有已知 MAC 头部的分配首字，解扰后 MAC CRC-24 不得因该补救字出现已知格式违例（辅助交叉核验）。

#### 3.3.3 注册表码型证据等级字段
在码型注册记录中强制附加 `verification_tier` 枚举字段：
- `tier_1_intra_frame_holdout`：仅由单帧 3+1 留出证实；
- `tier_2_multi_frame_same_capture`：同一次采集跨多帧留出证实；
- `tier_3_cross_capture_verified`：至少在两次独立采集（如 UT 与西电，或不同日期采集）上均通过校验与负对照。

---

### 3.4 WP2.4 星链体制指纹预检探针（`starlink_signature_probe`）

在未指定协议或选定 `generic_iq` 初探后，可通过 `<protocol>__signature_probe` 对任意 `raw_iq` 采集做轻量体制匹配检查（不启动重量级完整译码）：
1. **四项可测物理指纹**：
   - **F1 带宽特征**：采样率 $\ge 240\text{ MS/s}$ 时 95% 能量占用带宽位于 `[215, 245] MHz`（窄带采样时标注 `bandwidth_truncated`）；
   - **F2 中心直流凹陷**：基带中心 $\pm 1.5\text{ MHz}$ 平均功率低于带内两侧参考均值的凹陷深度 $\Delta_{\text{DC}} \ge 6\text{ dB}$；
   - **F3 PSS 重复结构**：在 240 MS/s 名义重采样流上，滞后 `128` 样点（8 段重复包络）的局部滑动自相关峰值显著高于错位滞后 `96 / 160` 负对照（峰值比 $\ge 2.5$）；
   - **F4 帧周期特征**：相关峰或突发包络时间间隔命中 $1/750\text{ s} \approx 1.3333\text{ ms}$（容差 $\pm 0.015\text{ ms}$）。
2. **判定输出**：返回 `{verdict: "likely_starlink_ku | partial_match | not_starlink_ku", matched_features: [...], negative_controls: {...}, recommended_protocol: ...}`。该结论仅作为路由建议，正式立帧仍以配置头 CRC-8 为准。

---

## 4. 文件变更落点映射表

| 工作包 | 新增或修改的目标路径（均在 `Signal_Agent_Platform` 内） | 是否触碰 `core/` |
|---|---|---|
| **WP1.1** | `core/contracts.py`、`core/registry.py`、`core/mcp_server.py`、`protocols/starlink_ku/tools_rpc.py` | 是（仅通用透传机制） |
| **WP1.2** | `core/signal_kit/{__init__,io_utils,spectral,gf2_utils,plot_svg}.py`、`core/sandbox.py`、`core/server.py` | 是（100% 通用数学与绘图） |
| **WP1.3** | `core/storage.py`、`core/worker.py`、`core/mcp_server.py`、`core/server.py` | 是（通用检查点与 Diff） |
| **WP1.4** | `core/knowledge.py`、`core/mcp_server.py`、`protocols/starlink_ku/knowledge_manifest.json` | 是（通用索引，清单归协议包） |
| **WP2.1** | `protocols/starlink_ku/receiver_v1/mac_layer.py`、`protocols/starlink_ku/adapter.py` | **否** |
| **WP2.2** | `protocols/starlink_ku/diagnostics/{sync_alias,cfo_sfo,pn_check,boundary_nll}.py` | **否** |
| **WP2.3** | `protocols/starlink_ku/receiver_v1/adaptive_retry.py`、`protocols/starlink_ku/receiver_v1/decode.py` | **否** |
| **WP2.4** | `protocols/starlink_ku/fingerprint.py`、`protocols/starlink_ku/tools_rpc.py` | **否** |
