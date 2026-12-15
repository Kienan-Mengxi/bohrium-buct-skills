# SUBMISSION — 科研数据清洗与处理（`scidata-evidence-cleaner`）

## 好任务

科研原始表与文献汇总转录表在进入统计分析前，普遍存在高度隐蔽的存储、编码与口径故障：

1. **存储与编码静默损毁**：UTF-16 BOM 在常规读取下写出大量 `\x00` 字节；CP1252 中的科研符号（`µg/mL`、`°C`、`Müller`）若盲目用 `gb18030` 解码会被静默译成中文乱码（如 `礸/mL`、`癈`）；表头前 `#` 注释/标题行与重复列名会导致静默截断。
2. **数值与 SI 单位静默算错**：科学计数法（`1.5e-2`、`1e-6`）若正则回溯不当会被拆成行内单位错 100–100 万倍；欧式 3 位小数（`0,005`）易被误当千分位放大 1000 倍；SI 前缀若做 `.lower()` 折叠会把 `mPa` 错成 `MPa`（差 10⁹ 倍）、把 `mM` 错成 `mm`。
3. **缺失语义混淆与长表口径失控**：`<LOD`/`>ULOQ`、`-999` 哨兵值与真实测量 `0` 混为一谈；高 `<LOD` 数值列被误判为字符串整列漏洗；配对单位列位于数值列之前（`id,unit,val`）时换算失败却篡改单位；长表按 `metric` 列分发的单位与 QC 上下限无法表达；同主键不同值冲突被静默丢弃。

本 Skill（`scidata-evidence-cleaner`）面向“数据字典与清洗工单驱动的可复现科研表清洗与独立磁盘对账质量报告”任务，严格遵循汇总表转录口径：**绝不从汇总表推断总体统计量，绝不对缺失或非法源值做均值/零值静默插补**，仅在保留原始哈希快照与逐单元格变更日志的前提下执行确定性修复、大小写敏感可逆单位换算、主键冲突显式审计与 6 项独立磁盘对账。明确不负责下游推断统计建模、图表出版排版或数据库权限运维。

## 好作品

本 Skill 以 `/app/submission/SKILL.md` 为入口，核心全部基于 Python 3.9+ 标准库（零强第三方依赖，按需条件支持 `openpyxl`/`pyyaml`），模块分工如下：

- `SKILL.md`：定义 Harbor `/input -> /app/work -> /app/output` 三步执行流，**内嵌完整 `compiled_workorder.json` 标准 Schema**、单/多表与非 CSV 调用路径、适用边界与异常处理手册。
- `scripts/inspect_case.py`：**表头感知的只读输入分类器**。为所有原始输入计算 SHA-256 哈希快照，读取 CSV 真实表头区分数据字典与业务数据表（避免 `field_measurements.csv`、`sample_metadata.csv` 被误判为字典），列出 SQLite 表结构并预览 `task.md`。
- `scripts/clean_scientific_data.py`：**核心确定性清洗与 6 项独立磁盘对账引擎**。
  - **多源输入与表结构修复**：原生支持 CSV/TSV、JSON 记录数组、只读 SQLite（`--table`）与可选 Excel；自动处理 UTF-32/UTF-16/UTF-8 BOM、无 BOM UTF-16、智能 `gb18030` vs `cp1252` 消歧、前导 `#` 注释/标题行跳过、重复列名消歧（`val__dup2`）、保留列名防冲突与超长行截断审计。
  - **严格数值与大小写敏感 SI 单位换算**：先判纯数值正则防 `1.5e-2` 被正则回溯误拆；列级欧式小数证据 + 前导 `0,` 保护防 `0,005` 变 `5.0`；无损整数/高精度 `.15g` 格式化（`-0.0` 归零，11 位整数不截断）；覆盖 12 类物理量的大小写敏感换算表（`mPa`≠`MPa`、`mM`≠`mm`、`C`→`°C`）；支持长表 `metric_column` + `per_metric_rules`、两阶段配对单位列更新、聚合表 `±`/`<LOD`/`>ULOQ`/脚注符号解析、以及样本量 ≥ 8 时的描述性 IQR/MAD 稳健离群点标注（`qc_stat_outlier`，仅标注不插补不删行）。
  - **主键冲突审计与 6 项独立磁盘对账**：保留分隔符边界的键规范化（`S-01`=`s_01` 但 `A-12`≠`A1-2`），显式检出同主键不同值冲突并推入 `human_confirmation_needed`（支持 `flag_conflicts` 保留冲突行）；支持 `--output-name` 与 `--audit-columns {inline,separate,none}`；重读磁盘 CSV 执行 6 项独立硬断言（行数、内存与磁盘独立列计数、数值列 100% 有限浮点、零 `\x00/\ufeff/\ufffd/\u200b` 残留字节、主键唯一性、QC 标记一致性）；支持严格字典/工单报错（JSON/YAML/CSV）与诚实 `output_contract` 校验（缺自定义必填字段标 `partial` 绝不静默填 `None`）。
- `scripts/batch_clean.py`：多表批量清洗与**跨表主键对齐审计器**（输出公共键、各表孤儿键数与明细至 `batch_alignment_report.json`）。
- `resources/unit_and_missing_rules.json`、`templates/result_template.json`、`examples/minimal_example.md`、`scripts/self_test.py`：可复用规则表、对齐的输出契约模板、示意样例与 6 组对抗回归自检脚本。

## 好效果

> 说明：官方 3 个正式案例的“基础 Agent vs 加载 Skill”对照评测由平台 Harbor 统一执行；以下为本机可复跑的 6 组对抗测试集实测结果（`python -B scripts/self_test.py`）。

### 1. 本地 6 组对抗回归实测（全部 PASS）

1. **Case 1 — 科学计数法 + `0,005` + 11 位大整数 + `<LOD`/`>ULOQ`/真值 `0` + `±` + `#` 注释头**：`1.5e-2`→`0.015`、`1e-6`→`1e-6`、`1e5`→`100000`、`0,005`→`0.005`、`12345678901` 原样保留、真值 `0` 保留、`<0.05` 与 `>100` 语义分标且 `imputed_cells=0`、`12.5 ± 1.2` 提取 `12.5` 并在日志记录 `±1.2`、6 项独立磁盘对账 `parity_verified=True`。
2. **Case 2 — CP1252 与 UTF-16 LE BOM 编码对抗**：CP1252 含 `µg/mL`、`°C`、`Müller` 无乱码正确解码（无 `gb18030` 误译）；UTF-16 LE BOM 清洗后磁盘零 `\x00` 残留且 `parity_verified=True`。
3. **Case 3 — 大小写敏感 SI 单位换算**：`500 mPa`→`5e-7 MPa`（无 10⁹ 倍错误），`10 mM` 转 `mm` 诚实标为 `qc_unit_mismatch`，`25 C`→`25 °C`，`300.15 K`→`27 °C`。
4. **Case 4 — 倒序配对单位列（`id,unit,val`）+ 长表 `per_metric_rules` + 高 `<LOD` 列推断**：`S2` 单位不兼容时原样保留 `mmol/L` 不篡改；`sparse_lod` 列（3/5 为 `<LOD`/`ND`）正确推断为 `numeric` 并清洗。
5. **Case 5 — 重复列名 + 主键冲突 + 边界键防误并 + 分离审计列**：`S-01`/`s_01` 值冲突检出 `has_value_conflict=True` 并入 `human_confirmation_needed`；`A-12` 与 `A1-2` 保持独立不误并；`--audit-columns separate` 生成结构纯净的 `pure_cleaned.csv` 与配套 `pure_cleaned_audit_flags.csv`。
6. **Case 6 — `inspect_case.py` 表头分类 + 严格字典报错 + `batch_clean.py` 跨表对齐 + 诚实 `partial` 契约**：`field_measurements.csv` 与 `sample_metadata.csv` 均正确归入 `tables`；不存在的 `--dict` 路径非零退出并写 `status="failed"`；多表批量清洗准确输出公共键与孤儿键审计。

### 2. 本地对抗集对照（默认 `csv` / `pandas.read_csv` vs `scidata-evidence-cleaner`）

| 核验维度（本地合成对抗集） | 默认 `csv` / `pandas.read_csv` | `scidata-evidence-cleaner`（本 Skill 实测） |
|---|---|---|
| CP1252 (`µg/mL`, `°C`, `Müller`) & UTF-16 BOM | 报错或写出 `\x00`/乱码 | 自动消歧与无损解码，磁盘零 `\x00`/`\ufffd` |
| 裸科学计数法 + `0,005` + SI 大小写 (`mPa`/`MPa`) | 混合字符串无法计算，需手写脆弱正则 | 100% 精确解析与大小写敏感可逆换算 |
| `<LOD` / `>ULOQ` / 哨兵值 / 真值 `0` 区分 | 易混为 `NaN` 或误用 `fillna(0)` | 严守 0 静默插补，语义分列计数并保留真值 `0` |
| 主键冲突 & 跨表主键对齐 | `drop_duplicates` 静默丢弃冲突行 | 显式检出冲突列并入人工复核，支持跨表孤儿键审计 |
| 磁盘质量报告一致性 | 无自动对账 | 6 项独立磁盘硬断言实时校验 `parity_verified` |

**已知限制**：对于未收录的冷门复合领域单位或整列均 ≤12 的斜杠日期（如 `03/04/2026`），脚本拒绝猜测，会原样保留并标记至 `human_confirmation_needed`；YAML 字典若在未安装 PyYAML 的极简环境中运行，需按 `SKILL.md` 第 3 节先编译为 `compiled_workorder.json`。
