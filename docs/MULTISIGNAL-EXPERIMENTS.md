# 多体制平台基础实验与复查记录

2026-12-12 · `yeah-4090` · 工程 `/home/yeah/Industry_sponsored_project/Signal_Agent_Platform`

本次从真实录波重新计算了两条时域基线，还做了一次遮蔽复算、两次合成 IQ 作业和一次真实 DSH headless 会话。测试依据为[多体制开发规格](SPEC-MULTISIGNAL.md)。现场可打开[逐次运行、工件哈希及模型证据快照](../runtime/commissioning/multisignal-20261212.json)。实际 IQ、位文件与研究记录在服务器 `runtime/`，源码仓库不包含这些运行产物。

## 1. 先看三次真实时域运行

| 运行与证据 | 前端 | 接受帧 | 译出 / 宣告 | 独立参考逐字一致 | MAC 头 CRC-24 |
|---|---|---:|---:|---:|---:|
| 西电常规 [ccc8bde7ce8f41c2](../runtime/runs/ccc8bde7ce8f41c2/assessment.json) | 480 MS/s，1/1 | 18 | 627 / 627 | 620 / 620，差异 0 bit | 36 / 36 |
| UT 常规 [82a6202324324e37](../runtime/runs/82a6202324324e37/summary.json) | 250 MS/s，48/25 | 10 | 713 / 726 | 缺逐比特真值 | 18 / 18 |
| 西电遮蔽 [5573abd0488e42ab](../runtime/runs/5573abd0488e42ab/research/report.json) | 480 MS/s，1/1 | 18 | 524 / 627 | 517 / 620，103 字待补 | 见[本次统计](../runtime/runs/5573abd0488e42ab/summary.json) |

**西电常规。** 由平台选择指定的 `starlink_ku` 包，运行 MATLAB 时域前端、已知码型译码、最终账本归并、解扰与 MAC 检查、独立逐字验收。7 个无历史参照字按 `new_candidates` 单列。这是已有方案的真实接收复算，`research_restored=0`。逐字核查打开[最终码字账本](../runtime/runs/ccc8bde7ce8f41c2/final/result.json)，按帧、头组、分配、字序号、MCS 联合查找。[前端记录](../runtime/runs/ccc8bde7ce8f41c2/receiver/frontend.json) · [导出 ZIP](../runtime/runs/ccc8bde7ce8f41c2/final/exports.zip)

**UT 常规。** 实际工作采样率为 480 MS/s。250 MS/s 到 480 MS/s 的比例由接收程序根据输入元数据确定。713 个译出字、13 个未解字，160 个记录中 158 个完整，2 个有缺口。MAC 头通过只能支持相应头字段，不能推断整帧 CRC 或业务 BER。UT 1009 帧 MAT 属于另一批已同步频域观测，当前新包接入其首遍接收，本轮未复算整批三遍译码。[前端记录](../runtime/runs/82a6202324324e37/receiver/frontend.json) · [最终账本](../runtime/runs/82a6202324324e37/final/result.json) · [导出 ZIP](../runtime/runs/82a6202324324e37/final/exports.zip)

**遮蔽复算。** 以 MCS 5 为构造题，以 MCS 10 为迁移题。服务冻结策略并重新接收，已用过的观测经历史指纹和角色检查后，两个组都返回 `waiting_for_new_evidence`。因此本次作业是 `partial`，独立裁判 `passed=false`。已能比对的字中差异为 0，缺少的 103 字仍计入验收分母。要增加独立验证，须取得未被使用且无重叠的真实观测。更换请求键只能新建作业。[遮蔽作业账本](../runtime/runs/5573abd0488e42ab/final/result.json) · [逐字裁判](../runtime/runs/5573abd0488e42ab/assessment.json)

**旧证据重放。** 另在隔离目录中复用旧 Demo `574b6e6331ca4a40` 的 524 个首遍译出字和已有 103 个研究回填字，测试新归并代码。合并出 627 字，620/620 有参考字逐位一致，MAC 头 36/36。该结果用于证明归并和评分接线正确，时间和样本独立性沿用旧实验。新平台这次遮蔽作业没有拿到新的矩阵恢复成绩。

三次新作业的 ZIP 均经实际 API 下载、压缩包校验和逐字文件检查。对所有成功字验证信息位和完整码字长度，并与运行目录对应的位文件逐字节比对。位序为 msb0，按有效 bit 长度裁去末字节填充。解扰输出单独保存。

## 2. 通用初探、独立包与模型实验

**预设真值。** 生成 262144 个 cf32le 复样点，采样率 1 MS/s，背景为零，只有 `[180000,190000)` 置为 `0.25+0.25j`。这个信号只在后半段出现。旧版只检查前 131072 点会测得 RMS=0。新算法先分块扫描全程，再选择局部精查窗口。

| 运行 | 路由与结果 |
|---|---|
| [0aa5c1db082a4661](../runtime/runs/0aa5c1db082a4661/summary.json) | 未提示协议，`input_default` 选择 `generic_iq`。全程覆盖 262144 点，全局 RMS 约 0.06905，精查窗口为 `[131072,262144)`，检测活动区间与真值相同。 |
| [bebbfeea9e5a432b](../runtime/runs/bebbfeea9e5a432b/energy_windows.json) | 明确选择 `energy_windows`，同样定位到持续 10 ms 的活动段。两个包共享扫描算法，包间一致性验证集成，检测精度以注入真值评估。 |

[共享扫描器](../core/signal_kit/energy.py)按 128 个复样点一格统计能量，以低分位背景和可配置门限标记活动并精化边界。默认高于第 10 百分位 6 dB。输出最多展示前 256 个候选及独立记录的最强区间。这里用的是零背景理想信号，真实噪声、衰落、连续占用和多信号重叠需要另外测漏检与虚警。

**真实 DSH 决策。** 我们给模型运行号和待检验陈述“整个观测区间安静”，未告知活动区间。要求其从已发布的能量工件核对并记录判断。模型读取当前状态、提交假设、枚举和读取工件、尝试写入证据。一次写入报错后重试成功，最后重新读取研究状态。7 次工具调用中 6 次成功。状态版本 2 的 `e2` 引用 `e1` 并给出 `refute`，附 `energy_windows` 的文件 SHA-256。模型引用了正确的原始样点区间、10 ms 时长和约 3.81% 占用比例。[DSH 调用收据](../runtime/commissioning/a4-headless-20261212.json) · [实测能量文件](../runtime/runs/0aa5c1db082a4661/energy_windows.json) · [研究记录快照](../runtime/commissioning/multisignal-20261212.json)

实验要求模型完成有明确命题的证据核查；数值计算来自工具。此次没有测试自主识别未知通信标准，也没有测试真实无人机信号。两个独立包可以单独安装，第二个完整通信协议的接收能力仍待开发。

## 3. 从远端工程根目录复现

```sh
cd /home/yeah/Industry_sponsored_project/Signal_Agent_Platform
systemctl --user is-active signal-agent-platform.service
curl -fsS http://127.0.0.1:18765/api/v2/health
curl -fsS http://127.0.0.1:18765/api/v2/runs/0aa5c1db082a4661/investigation | python3 -m json.tool
```

本次在用户级 systemd 的临时单元中启动服务，重启主机或用户管理器后按需执行 `bash scripts/start_platform.sh`。旧项目服务用 8765/13080；本项目的 DSH 由 `bash scripts/launch_dsh.sh tui` 或 `bash scripts/launch_dsh.sh web` 调用，连接平台后端 18765。

### 3.1 最小回归与新合成作业

```sh
.venv/bin/python -B scripts/verify_all.py
.venv/bin/python -B scripts/verify_multisignal.py --key "survey-$(date +%s)-"
```

第一条使用临时数据库和临时运行目录。第二条向实际服务登记合成样本并提交两个作业。相同 key 用于读取幂等结果，新 key 用于新计算。缺采样率或格式时，使用 `resume_run` 补全有效元数据。已绑定的解释发生变化时另登记新采集。

### 3.2 查看原生 DSH 会话能取得什么

进入 DSH 后可直接输入以下请求。

> 请用 read_investigation 读取 0aa5c1db082a4661 的现有研究记录，用 list_artifacts 和 read_artifact 核查引用的能量区间。说明观测覆盖、假设为何被否定，以及还需要哪些证据才能确定具体体制。此次只读。

发起新研究时，先读取研究状态，记录 `revision`。用 `record_investigation` 提交 `propose` 或 `question`，随后用 `support`、`refute`、`experiment` 或 `resolve` 引用真实指标或公开工件。每次提交带 `expected_revision` 和幂等 `request_key`。工件的 `artifact_id` 来自 `list_artifacts` 的 `id`，读取文件时使用 `path`。引用另一实验的结果时提供 `evidence_run_id`，平台核对输入指纹和采样解释。完整历史可从 `GET /api/v2/runs/<id>/investigation` 读取。

### 3.3 真实数据重跑

先在 `list_captures` 确认登记的 SHA-256 与采样率。运行脚本通过 API 选择原件，用新请求键提交异步作业。打印的 `id` 可交给 `get_run`。以下示例会启动两次真实计算。

```sh
.venv/bin/python -B - <<'PY'
import json
import uuid
from urllib.request import urlopen, Request

root = "http://127.0.0.1:18765/api/v2/"
with urlopen(root + "captures") as response:
    captures = json.load(response)["captures"]
for prefix, rate in [("797e13e5788f1a54", 480000000), ("c69e82022d45173c", 250000000)]:
    capture = next(c for c in captures if c["sha256"].startswith(prefix) and c["sample_rate_hz"] == rate)
    body = dict(capture_id=capture["id"], protocol="starlink_ku", request_key=uuid.uuid4().hex)
    request = Request(root + "runs", json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urlopen(request) as response:
        print(json.load(response)["run"]["id"])
PY
```

遮蔽实验由操作员在上述西电请求中另设 `mode="blind_trial"`，使用独立请求键并传入以下 `options`。该操作会执行新的接收流程，有新证据时可启动模型研究。

```json
{"hide_mcs":[5,10],"groups":{"5":"construction","10":"migration"}}
```

历史证据在可信侧从已链接的旧参考目录读取。迁移到使用实体文件的独立主机时，以 `STARLINK_BASELINE_EVIDENCE` 指向历史证据库，并在迁移验收中核实旧样本不会重新成为留出字。

### 3.4 编码候选与实验结论

探索态下 `query_code_catalog(n=9216)` 通过只读 CLI 查询相邻的 `Starlink_PHY_Analysis_Agent/broadband_ldpc`。实测返回 2 个直接候选及 2 个条件候选，`verified_against_capture=false`。可用 `SIGNAL_LDPC_CATALOG` 指定其他兼容入口。候选仅用于生成假设，目标矩阵是否有效须另用观测与裁判证明。

## 4. 回归口径

`scripts/verify_all.py` 的架构检查通过，平台 58 项和研究 10 项单元测试通过。覆盖无提示路由、SigMF 数据类型、CSV 全量计数、补充输入、异源工件拒绝、空结果与失败状态、相同字节不同采样解释、研究版本冲突、留出历史、码字导出及跨包调用等。新包单独安装的测试使用主机已有科学计算环境，正式工程仍从旧项目软链接 MATLAB 上游资源、部分可执行程序及 Python 环境。
