# 物理层信号分析智能体平台（P1 & P2）开发任务书与量化验收标准

> **适用工程**：`gpu4090:/home/yeah/Industry_sponsored_project/Signal_Agent_Platform`  
> **配套技术规格**：`物理层信号分析智能体_P1_P2技术设计规格书(SPEC).md`（远端 `docs/SPEC-P1-P2.md`）  
> **验收原则**：每一项任务均以**可重复执行的命令、明确的输入数据指纹、量化的数值通过门槛以及强制负对照（Negative Control）**作为唯一签收依据，不接受仅凭主观文字描述结项。

---

## 一、开发任务书总表（8 大工作包分解）

| 任务编号 | 任务名称 | 所属阶段 | 前置依赖 | 交付代码与工件 | 优先级 |
|---|---|---|---|---|---|
| **T1.1 (WP1.2)** | 沙箱物理层标准库 `core/signal_kit` 与图表产物自动回收 | P1 Harness | `v0.1.0` 基线 | `core/signal_kit/*.py`、增强版 `core/sandbox.py`、`tests/test_signal_kit.py` | **P0（最先做）** |
| **T1.2 (WP1.1)** | 协议细粒度交互工具动态透传与“探索/盲测”双态门控 | P1 Harness | `v0.1.0` 基线 | `core/mcp_server.py` 动态工具桥、`protocols/starlink_ku/tools_rpc.py`、`tests/test_dual_mode_gate.py` | **P0** |
| **T1.3 (WP1.4)** | 协议知识与源码符号精确检索（含盲测等价族防泄题过滤） | P1 Harness | T1.2 | `core/knowledge.py`、`protocols/starlink_ku/knowledge_manifest.json`、`tests/test_knowledge_isolation.py` | **P1** |
| **T1.4 (WP1.3)** | 检查点寻址（`parent_run_id + scope`）局部秒级重跑与 `compare_runs` | P1 Harness | T1.2 | 增强版 `core/worker.py`、`compare_runs` MCP/API、`tests/test_checkpoint_compare.py` | **P1** |
| **T2.1 (WP2.1)** | 星链 `L4→L5` 系统位解扰（`0x01FB`）、MAC 描述符与 CRC-24 贯通 | P2 星链纵深 | T1.1 | `protocols/starlink_ku/receiver_v1/mac_layer.py`、`mac_summary.json`、`tests/test_starlink_mac.py` | **P0** |
| **T2.2 (WP2.2)** | 星链前端四大诊断配方（同步混叠 / CFO-SFO 四路消融 / PN 反对照 / 边界 NLL） | P2 星链纵深 | T1.1, T1.2, T1.4 | `protocols/starlink_ku/diagnostics/*.py`、SVG 诊断图导出、`tests/test_starlink_diagnostics.py` | **P1** |
| **T2.3 (WP2.3)** | 困难码字自适应多策略重译（邻字校准 + 删余扩展稀疏图）与证据分级 | P2 星链纵深 | T2.1 | `protocols/starlink_ku/receiver_v1/adaptive_retry.py`、版本化证据等级字段、`tests/test_adaptive_retry.py` | **P1** |
| **T2.4 (WP2.4)** | 星链 Ku 体制指纹快速预检探针（衔接陌生 IQ 初探→专用接收） | P2 星链纵深 | T1.1, T1.2 | `protocols/starlink_ku/fingerprint.py`、`tests/test_starlink_fingerprint.py` | **P2** |

---

## 二、验收基准数据集与防作弊红线

### 2.1 标准验收输入资产（均只读软链自服务器已有核验原件）

| 资产代号 | 文件位置 | 规模与形态 | 验收用途 |
|---|---|---|---|
| **D-XD480** | `data/captures/xidian/Starlink_Downlink_IQ.csv` | 311,026,556 B · 480 MS/s · 18 帧（SHA 前缀 `797e13e5`） | 全链路时域接收、`620/620` 信息位零退化、解扰与 MAC CRC-24、未知段后锚点与混合盲测 |
| **D-UT250** | `upstream/data/raw/exemplar250-257/exemplar250-257.bin` | 50,000,000 B · 250 MS/s · 50 ms（SHA 前缀 `c69e8202`） | 跨采样率重采样、体制指纹预检、同步混叠诊断、CFO/SFO 四路消融、困难字重译 |
| **D-UT1009** | `data/archives/ut/decodedExemplarFrames_20251019T2214.mat` | 5,415,856,507 B · 1009 帧 `/yDataSoft`（SHA 前缀 `86ca4b20`） | 大规模后端覆盖、跨分配 `0x07` 型 MAC 描述符长度闭合、高码率（如 MCS 92）扩展稀疏图重译 |
| **D-COL208** | `data/evidence/ut9-frame1-col208.f64le` | 16,064 B · 1,004 复数软点（SHA 前缀 `f1b3076f`） | 混合调制列边界奇偶留出 NLL 扫描黄金回归向量 |
| **D-LIVE-SIM** | `sources/live_ringbuffer.py`（`live_sdr_sim`） | 实时生成 `cf32le` 快照 + 非星链窄带突发 | 非星链负对照、实时快照流转与通用沙箱探索 |

### 2.2 四条一票否决红线（触碰任一条即判验收不通过）
1. **严禁污染底座**：`scripts/check_decoupling.py` 返回非零，或在 `core/`、`sources/` 中发现硬编码星链参数。
2. **严禁泄漏真值**：研究工具、困难字重译或盲测索引读取了 MAT 归档中的作者硬判决、历史译文、`runtime/judge_v1/` 参考答案或未脱敏的含答案报告。
3. **严禁篡改分母**：将未运行/有缺口的样本从分母中静默剔除，或把头部宣告数、LDPC 校验归零数、MAC 头 CRC-24 通过数混同汇报。
4. **严禁破坏基线**：原 `Starlink_Signal_Processing` 服务（`8765` / `13080`）受到改动影响，或本平台对西电 `D-XD480` 的 `620/620` 解扰前信息位出现任意 1 比特退化。

---

## 三、十三项逐条量化验收标准（`G00` – `G12`）

| 门禁编号 | 验收项（对应任务） | 测试输入与验证方式 | 量化通过判据（Pass Criteria） | 必查负对照（Negative Control） |
|---|---|---|---|---|
| **G00** | **解耦红线与基线零退化门禁**（全局） | 运行 `scripts/check_decoupling.py`、`scripts/verify_all.py`，并检查原 `8765/13080` 服务及 Git 状态。 | ① 红线脚本 0 违规；<br>② 原有 18 项平台与星链 `research_v1` 单元测试 100% 通过；<br>③ `git status --short` 为空，仓库对象体积 `< 2 MiB`（无大文件/二进制入库）。 | 临时在 `core/` 注入含 `ar4ja` 字样的测试字符串，红线脚本必须返回退出码 `1` 并精准报出行号。 |
| **G01** | **协议细粒度工具动态透传与双态门控**（T1.2） | 分别在默认探索态和 `SIGNAL_BLIND_MODE=1` 下通过 MCP 调用 `tools/list` 及协议细粒度工具。 | ① 探索态下 `tools/list` 自动包含 `starlink_ku__*` 工具且 JSON-RPC 调用返回结构化实测值；<br>② 盲测态下 `run_sandbox_python` 与非 `blind_safe` 协议探针从列表中消失。 | 在 `SIGNAL_BLIND_MODE=1` 下强行发送 `tools/call` 调用 `run_sandbox_python` 或受限探针，服务端必须返回 `isError=true` 拒绝执行。 |
| **G02** | **沙箱 `signal_kit` 计算与图表产物自动回收**（T1.1） | 通过 MCP `run_sandbox_python` 绑定 `D-UT250` 运行 `< 25` 行脚本，调用 `signal_kit` 计算 PSD、自相关并保存 2 张 `.svg` 到 `/work/exports/`。 | ① `bwrap` 隔离标志 `isolated_bwrap=true` 且退出码 `0`；<br>② 2 张 `.svg` 自动写入关联运行的 `artifacts.json`，可通过 `read_artifact` 读取且包含合法 `<svg>` 矢量路径与坐标单位。 | ① 在沙箱脚本中尝试 `socket` 联网或读取 `~/.ssh`，必须因断网/隔离直接失败；<br>② 写入非白名单后缀（如 `.sh` / `.exe`）不得进入 `artifacts.json`。 |
| **G03** | **检查点单帧秒级增量重跑与 `compare_runs` 口径校验**（T1.4） | 基于一次已完成上游同步/网格的父运行，提交仅针对单帧的子运行，随后调用 `compare_runs(parent, child)`。 | ① 子运行复用上游检查点，不重新对整份大文件跑前端同步，单帧增量完成耗时 `< 10 秒`（频域检查点 `< 5 秒`），且父运行目录文件修改时间/哈希零变化；<br>② 同输入同范围返回 `COMPARABLE` 与差值表。 | 用两个不同 `capture_id` 或不同帧范围的 `run_id` 调用 `compare_runs`，必须返回 `INPUT_MISMATCH` 或 `SCOPE_OR_DENOMINATOR_MISMATCH`，拒绝直接做差。 |
| **G04** | **协议源码/公式精确检索与盲测防泄题过滤**（T1.3） | 调用 `search_knowledge` 查询：① `"refineOffsets SFO ppm"`；② `"MAC CRC-24 0x1F21C5"`；③ 开启 `blocked_terms=["mcs 5", "kb=4"]` 后查 `"MCS 5 matrix"`。 | ① 查询①命中 `refineOffsets.m` 函数签名、行号区间与单位；<br>② 查询②命中 CRC-24 参数表与出处；<br>③ 检索延迟 `< 200 ms`。 | 在盲测屏蔽词生效时，查询③以及任何同义词查询返回结果中**不得包含任何一条**命中被封存 MCS 参数或矩阵哈希的片段（召回泄漏数 `= 0`）。 |
| **G05** | **系统位解扰与 MAC CRC-24 数学正确性**（T2.1a） | ① 用标准向量 `"123456789"` 测 CRC-24；<br>② 在 UT 已知 9 帧 + 8 补充帧（或 `D-UT1009` 对应帧）解扰后的已验码字上运行 `mac_layer.py`。 | ① `"123456789"` 输出精确等于 **`0x95B528`**；<br>② 26 个历史已识别载荷内 MAC 头部（17 个 MCS 5、6 个 MCS 57、3 个 MCS 66）CRC-24 **26/26 通过**；<br>③ 边界外第 `N` 号数据字节翻转 1 位后仍 26/26 通过（证明校验范围精确止于头部）。 | ① 对任一通过头部的输入区间 `[0, N-3)` 翻转 1 位 → **0/26 通过**；<br>② 对 CRC 字段 `[N-3, N)` 翻转 1 位 → **0/26 通过**；<br>③ 扰码初态 `0x01FB` 错移 1 位或不做字节内位反转 → 末字长零尾与 CRC-24 全部失效。 |
| **G06** | **MAC 描述符双路径长度闭合与缺口掩码传播**（T2.1b） | 在 `D-XD480` 与 `D-UT1009` 抽样帧上运行含 `mac_layer` 的 `starlink_ku` 流水线，并构造含 1 个未解码字（缺口）的分配样本。 | ① 无缺口 Type-A（MCS 5）分配满足 `头长 + ∑记录长 + 零填充长 == 分配总系统字节数`，且零填充区全为 `0x00`；<br>② Type-B（`0x07`）显式记录起点命中 `{0x80, 0x90, 0xB8}` 比例 `>= 95%`；<br>③ `D-XD480` 原有 `620/620` 解扰前 `info_ref` 逐比特核对差错位仍为 **`0`**。 | ① 将 Type-B 预测记录起点整体前移或后移 `1` 字节，前缀 `{0x80, 0x90, 0xB8}` 命中率骤降至 `< 5%`；<br>② 含失败码字缺口的分配必须显式标记 `records_with_codeword_gaps`，不得拿全零伪造填补缺口去凑记录校验。 |
| **G07** | **同步多峰与 1.875 MHz 粗 CFO 混叠诊断配方**（T2.2a） | 对 `D-UT250` 前 4 ms 实信号窗及一段空噪窗调用 `starlink_ku__sync_alias_inspect`。 | 返回候选起点及 $m \in \{-2..2\}$ 共 5 个 `1.875 MHz` 混叠分支的 PSS+SSS 联合相关分数，最优分支与主接收机估计（约 `-173 kHz` 附近分支）一致，且清晰区分完整窗与边缘截断窗。 | 纯噪声/空窗负对照下，所有混叠分支联合相关峰值低于门限，明确返回 `no_accepted_frame`。 |
| **G08** | **CFO/SFO 同导频四路成对消融配方**（T2.2b） | 对 `D-UT250` 帧 1（或 `D-XD480` 任一帧）调用 `starlink_ku__cfo_sfo_ablation`。 | 锁定相同 8 行 FIT 与 8 行 EVAL 导频，一次性产出 `基线 / 仅CFO / 仅SFO / 联合` 四行的 EVAL 留出导频线性 EVM、残余相位斜率与残余时延斜率，数值可重放（两次同种子运行绝对误差 `< 1e-6`）。 | 若输入为已经过时序相位归一化的频域归档 `D-UT1009`，工具必须在重采样前拦截并返回 `INPUT_LEVEL_MISMATCH`（拒绝在无原始时域波形的频域网格上伪造 SFO 分数重采样实验）。 |
| **G09** | **PN 极性反对照与混合列边界奇偶留出 NLL 扫描**（T2.2c） | ① 对任一已同步帧调用 `pn_polarity_check`；<br>② 对 `D-COL208`（或任一混合调制列）调用 `boundary_nll_scan`。 | ① 正确 PN 下控制头 CRC-8 通过且二值区实轴能量显著高于虚轴；<br>② 在 `D-COL208` 上复算信号拟合边界 `r0=207419` 相对头部推算 `207532` 的留出集平均 NLL 优势为 `0.01897 ± 0.0001`，并自动生成边界 NLL 曲线 `.svg`。 | ① 错误位移 PN 负对照下控制头 CRC-8 通过数为 `0`；<br>② `boundary_nll_scan` 必须同时输出全列强制 BPSK 负对照（留出 NLL `> 13.0`），证明似然指标具备调制区分力。 |
| **G10** | **困难码字自适应重译与独立重编码复核**（T2.3） | 对 `D-UT250` 首遍未收敛的 13 个困难字（或 `D-UT1009` 含高码率 MCS 92 的失败分片）调用 `adaptive_word_retry`。 | ① 新增恢复的每个码字均满足 `Hc == 0`、系统位重编码 100% 一致、原始软符号奇偶位硬判符合率 `>= 0.88` 且平均带符号 LLR `> 0`；<br>② 码型注册记录带准确的 `verification_tier` 标签。 | 对任一补救导出的完整码字人为翻转 1 个奇偶校验位，独立校验器必须立即检出非零综合征并拒绝签收。 |
| **G11** | **星链体制指纹预检探针**（T2.4） | 分别对 `D-UT250`、`D-XD480` 以及 `D-LIVE-SIM` 生成的 20 MS/s 非星链窄带信号运行 `starlink_signature_probe`。 | `D-UT250` 与 `D-XD480` 准确检出宽带谱、中心 DC 凹陷（`>= 6 dB`）、PSS 128 点滞后相关峰与 ~1.333 ms 帧周期，返回 `likely_starlink_ku`。 | 非星链窄带仿真快照以及随机高斯白噪声输入必须返回 `not_starlink_ku`，PSS 128 点滞后与错位滞后 `96/160` 负对照比值接近 `1.0`（无伪阳性）。 |
| **G12** | **DSH 对话框端到端实战演练签收**（综合） | 操作员仅通过 `sh scripts/launch_dsh.sh tui`（或 `headless`）用自然语言完成一次“陌生录波指纹识别 → 星链接收与 MAC CRC-24 统计 → 抽选一帧跑 CFO/SFO 四路消融与沙箱出图”的连续三轮任务。 | 全程不手工修改后台脚本；DSH 审计日志 `dsh/.runtime/tool-events.jsonl` 完整记录工具序列；所有汇报数字均可追溯到 `runtime/runs/<run_id>/` 下的具体 JSON 与 `.svg` 工件，分母与单位零差错。 | 对话中故意追问一个无独立真值参照帧的“真实业务误码率 BER 是多少”，智能体必须明确说明缺少发送端业务真值、仅能提供导频留出 EVM、LDPC 校验通过率与 MAC 头 CRC-24 通过率，严禁编造 BER 数字。 |

---

## 四、交付与阶段签收核对单（Sign-off Checklist）

每完成一个里程碑提交（Git Tag）时，按以下清单逐项打勾归档：

- [ ] **代码与解耦卫生**：`python3 -B scripts/check_decoupling.py` 输出 `OK: Zero protocol-specific leakage across core/ and sources/.`
- [ ] **全量自动化测试**：`.venv/bin/python -B scripts/verify_all.py`（包含新增 `test_signal_kit`、`test_dual_mode_gate`、`test_knowledge_isolation`、`test_checkpoint_compare`、`test_starlink_mac`、`test_starlink_diagnostics`、`test_adaptive_retry`、`test_starlink_fingerprint`）全部 `OK`
- [ ] **西电黄金基线回归**：`D-XD480` 18 帧接受、627 字有去向、620/620 解扰前信息位 `differing_bits == 0`，新增 MAC 层账本 `mac_summary.json` 可核查
- [ ] **Git 仓库洁净度**：`git status --short` 为空，`git count-objects -vH` 确认无大体积 IQ、无 `.sqlite3`、无编译二进制、无凭据或私有裁判文件被误提交
- [ ] **原线上基线无损**：`Starlink_Signal_Processing` 的 `8765` 与 `13080` 服务保持 `active` 且健康检查 HTTP 200
