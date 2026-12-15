# SUBMISSION — 多步骤数据分析 Agent（`scidata-multistep-orchestrator`）

## 好任务

端到端科研数据分析并非一次性“跑完一个脚本”，而是跨越**数据导入对齐 → 清洗与异常审计 → 全特征统计检验/多元回归与敏感性对照 → 出版级可视化 → 报告回填与跨阶段复核**的 5 步长链条。基础 Agent 在此类多步骤任务中普遍存在 5 大顽疾：

1. **中间产物断链与静默污染**：`<LOD` 与 `-999` 混在同列导致数值列在 Pandas 2.x/3.x 下退化为字符串绕过清洗；默认直接删除重复行（如 UCI Concrete 25 行 / Bezdek Iris 1 行）静默改变样本量；传错 SQLite `--table` 或列名时静默回退读错对象。
2. **单变量玩具管线导致的负增益**：对 UCI Wine（13 特征 + 整数 `class`）或 Concrete（8 预测变量）只测 1 列、硬截断 `[:8]`、缺分组描述表与多元 OLS/VIF，甚至出现 `class` 与自身做显著性检验或把第 13 列张冠李戴成另一列统计量的严重错误。
3. **跨阶段数字脱节与假一致校验**：统计表、图件与 Markdown 报告各自手抄数字，或只检查行数是否出现在文本中而未真正独立复算核验。
4. **故障无断点续跑能力**：后半程失败后被迫全流程重跑，或续跑时不验上游哈希导致基于脏文件产出假一致报告。
5. **契约与 JSON 合规隐患**：零方差触发非法裸 `NaN` JSON；JSON Schema 风格 `output_contract` 漏填或盲填 `null` 却报 `completed`。

本 Skill（`scidata-multistep-orchestrator`）以“显式 5 阶段落盘检查点 + SHA-256 校验 `--resume-from` 断点续跑 + 单一事实源 `metrics_store.json` + Stage 5 独立磁盘复算核验”为核心，交付可追溯、可恢复、可核验的端到端科研分析流水线。明确不负责因果推断证明、深度学习建模或修改原始输入数据库。

## 好作品

本 Skill 以包根目录 `SKILL.md` 为入口，基于 Harbor 标准 `scientific-python`（`numpy`/`pandas`/`scipy`/`matplotlib`，**无 `Pillow` 强依赖**）与标准库 `sqlite3`：

- `SKILL.md`：定义 Harbor `/input -> /app/work -> /app/output` 执行流、完整 CLI 参数（含 `--table`/`--sql`/`--group-col`/`--y-col`/`--x-col`/`--dedup-mode`/`--resume-from`/`--extra-result-json`）、Step 3.5 契约核对指引、适用边界与异常处理矩阵。
- `scripts/inspect_case.py`：一站式 CSV/TSV 与只读 SQLite 画像器（编码回退、列名/类型/缺失率/疑似分组列、2 行样本、SQLite 外键及逐表容错、`task.md` 1500 字预览）；完整清单写 `/app/work/case_manifest.json`，stdout 仅输出精简摘要防超 16384-token 上限。
- `scripts/run_multistep_pipeline.py`：**5 阶段检查点编排与独立复算核验引擎**。
  - **Stage 1（`ingest_and_align`）**：支持 `utf-8-sig`/`utf-8`/`gb18030`/`latin1` CSV/TSV/JSON 与 URI 安全只读 SQLite（错 `--table` 严格报 `ValueError`），记录源 SHA-256。
  - **Stage 2（`clean_and_audit`）**：全面兼容 Pandas 2.x/3.x（`is_string_dtype or dtype==object`），统一清洗字符串与数值哨兵（`<LOD`/`NA`/`-999`）并精确计入 `sentinel_cells_nulled`，对 ≥90% 可解析列自动转回 `float64`；默认 `--dedup-mode audit`（仅打 `_exact_duplicate_flag` 不静默删行，显式 `--dedup-mode drop` 才删除）；导出行级证据 `stage2_anomaly_rows.csv`。
  - **Stage 3（`statistical_analysis`）**：自动识别整数/字符串分组列并排除 `id` 与 `group_col`；分组模式输出全部特征的**分组描述统计**与批量检验 + 跨特征 BH-FDR（统一 ANOVA+Student / Welch ANOVA+Welch / Kruskal-Wallis+Mann-Whitney，保存每组 Shapiro-Wilk `(W, p)`）；回归模式覆盖**全部**预测变量单变量相关（无 `[:8]` 截断，`top_result` 严格匹配 `chosen_x`）+ **多元 OLS**（$R^2$/Adj-$R^2$/$F$/$p$/标准化 $\beta$/VIF/残差正态性）；自动附带「原始 vs 去重」与「含 vs 剔除 IQR 离群点」双轨敏感性分析；统一写入 `metrics_store.json`（`allow_nan=False` 严格 RFC 8259）。
  - **Stage 4（`publication_visualization`）**：双面板 Okabe-Ito 出版图（Panel A 主比较/回归拟合；Panel B 全特征效应量/相关排序），自动 CJK 字体探测、长标题换行、`matplotlib.image.imread` 零 Pillow 裁切审计，以及单列/常量数据优雅降级。
  - **Stage 5（`report_backfill_and_verify`）**：仅由 `metrics_store.json` 回填 `analysis_report.md`，并**独立重读 `stage2_cleaned.csv`** 复算总行数、主变量均值、预测变量身份与 Pearson `r`，验证跨阶段数值一致性；`--resume-from` 校验上游 SHA-256 并在日志缺失时自动重建前序阶段记录；`output_contract` 支持语义自动映射并显式列出 `missing_contract_fields`（绝不盲填 `null` 冒充 `completed`）。
- `resources/pipeline_spec.json`、`templates/result_template.json`、`examples/minimal_example.md`、`scripts/self_test.py`：阶段契约、模板、最小示例与 8 场景对抗回归自检脚本。

## 好效果

> 说明：官方 3 个正式案例的“基础 Agent vs 加载 Skill”评测由平台 Harbor 统一执行；以下为本机运行 `python -B scripts/self_test.py` 的 **8 场景对抗回归实测结果（全部 PASS）**：

1. **Case 1 — Wine 14 列（整数 `class` + 13 特征）**：自动识别整数 `class` 且永不自比较，全量批量检验 13 个特征 + 13 组分组描述表，Stage 5 独立复算 `parity=True`。
2. **Case 2 — 第 13 列 `--y-col alcohol --x-col proline`**：严格匹配 `proline` 统计量（杜绝张冠李戴），同步输出多元 OLS 与 VIF。
3. **Case 3 — `<LOD` + `-999` 混合哨兵（Pandas 3.x 兼容）**：成功转回 `float64` 并清空全部哨兵（`sentinel_cells_nulled=2`、准确均值 `7.457` 而非 `-19.36`），输出 `stage2_anomaly_rows.csv`。
4. **Case 4 — 错 SQLite `--table` 拒止**：严格在 Stage 1 诚实失败，绝不静默回退首表。
5. **Case 5 — 全等常量 3 组**：安全降级不崩溃，`stage3_stats.json` 与 `metrics_store.json` 零裸 `NaN`（严格 RFC 8259）。
6. **Case 6 — 单数值列**：Stage 4 自动降级绘单变量直方图，不触发 `df[[None, None]]` 崩溃。
7. **Case 7 — GBK 中文 CSV + 重复行（`--dedup-mode audit`）**：无乱码解码，默认保留全部 6 行不静默删行，同时输出 `dedup_sensitivity` 敏感性对照。
8. **Case 8 — 删日志后 `--resume-from 4` + JSON Schema `output_contract`**：校验上游 SHA-256 并自动重建 5/5 阶段记录；自动语义映射 `cleaning_summary`/`statistical_results`/`figures`，缺失自定义字段诚实标为 `status="partial"` 与 `missing_contract_fields`。

### 本地合成故障注入消融对照（无校验单脚本 vs `scidata-multistep-orchestrator`）

| 对抗场景（本地合成消融） | 无检查点普通脚本 | `scidata-multistep-orchestrator`（本 Skill 实测） |
|---|---|---|
| `<LOD` + `-999` 混在同列（Pandas 3.x） | `-999` 漏洗导致均值崩坏至 `-19.36` | 清洗全部哨兵并自动转回 `float64`，均值精确 `7.457` + 导出异常行表 |
| 第 13 列 `--x-col` / 整数 `class` | 截断 `[:8]` 张冠李戴或漏检整数分组 | 全量特征无截断 + Stage 5 独立重算校验预测变量身份与 Pearson `r` |
| Concrete/Iris 精确重复行 | 静默删行改变样本量且无敏感性说明 | 默认 `audit` 保留原行 + 自动产出 raw vs dedup 敏感性对照 |
| 中断后 `--resume-from 4` | 需全流程重跑或丢失前序阶段日志 | 校验上游 CSV SHA-256 并自动重建完整 5/5 阶段日志 |

**已知限制**：当前流水线聚焦单主表或经 SQL `JOIN` 聚合后的单一分析宽表；若需跨多张独立表进行复杂多表外键清洗与合并，建议先在 Stage 1 通过 `--sql` 完成只读联表查询后再进入 5 阶段编排。
