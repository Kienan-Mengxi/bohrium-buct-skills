# SUBMISSION — 统计分析与结果解读（`scidata-stat-interpreter`）

## 好任务

科研统计分析的核心痛点不在于“能不能算出一个 `p` 值”，而在于**分析前提是否成立、统计口径是否前后一致、多重比较与异常值是否妥善审计、以及结论是否过度解读**。基础 Agent 在处理真实数据集（如 UCI Concrete、Iris Bezdek、Wine 及 SQLite 数据库）时常见 5 类硬伤：

1. **字段角色误判与静默截断**：把整数分类列（如 Wine `class=1/2/3`）误当连续变量回归，或静默截断超过 8 个特征、静默跳过含脏字符的 `TEXT` 数值列、错 `--table` 静默回退读取首表。
2. **前提检验与事后比较口径分裂**：Student t 检验混用 Welch 置信区间、Omnibus 走 Kruskal-Wallis 而事后两两比较混搭 Student t、正态方差不齐缺少 Welch's ANOVA、以及配对 Wilcoxon 效应量丢失方向符号。
3. **退化边界崩溃与非法 JSON**：零方差/常量组导致 `stats.kruskal` 崩溃或写出非法 RFC 8259 字面量 `NaN` 导致外部验证器解析失败。
4. **缺少敏感性对比与诊断可视化**：未检验重复行（如 Concrete 25 条重复行）与 IQR 离群点对结论的稳健性，也未根据分布特征输出可核验的统计诊断图。
5. **只报 `p` 值与过度因果解读**：缺少效应量分级、95% CI、Holm/BH 双重校正与观察性研究边界声明。

本 Skill（`scidata-stat-interpreter`）面向“CSV/TSV/JSON 与只读 SQLite 科研数据的全自动数据审计、前提驱动的参数/非参数路由、效应量与 95% CI 计算、敏感性对比、诊断出图及防过度解读报告生成”。明确不负责实验设计、因果推断建模或复杂多层次贝叶斯模型。

## 好作品

本 Skill 以包根目录 `SKILL.md` 为入口，基于 Harbor 标准 `scientific-python`（`numpy`/`pandas`/`scipy`/`matplotlib`）与标准库 `sqlite3`，模块分工如下：

- `SKILL.md`：规定 Harbor `/input -> /app/work -> /app/output` 三步执行流、完整 CLI 参数（含 `--y-col`、`--paired --pair-cols`、`--cat-cols`、`--sql`、`--prefix`）以及低 Token 读取策略（优先读紧凑 `statistical_report.md` 避免 `cat` 超大 JSON）。
- `scripts/inspect_case.py`：**一站式表结构与样本画像器**。URI 安全只读探测 SQLite 与 CSV/TSV（支持 `utf-8-sig`/`gb18030` 回退），输出列名/类型/缺失数/前 3 行样本/疑似整数分组列、`task.md` 预览及独立 `output_contract`/数据字典文件清单。
- `scripts/run_statistical_analysis.py`：**前提驱动统计、敏感性审计与诊断绘图引擎**。
  - **前置数据审计与零静默截断**：自动排除主键 `id` 列，识别低基数整数分组列（如 `class`），默认分析**全部**目标指标（绝不静默 `[:8]` 截断）；审计脏/TEXT 数值列并在 `--targets` 显式指向非数值列时拒绝空跑；SQLite 错 `--table` 严格抛出 `ValueError`；显式记录被排除的 `n < 2` 分组与每项检验的 `n_excluded_missing`。
  - **方法体系完全统一的统计路由**：真正加载 `resources/stat_decision_rules.json` 对全部效应量输出 `magnitude` 分级；两组独立检验严格匹配 Student t + Pooled 95% CI / Welch t + Welch 95% CI / Mann-Whitney U + Cliff's delta + 向量化 Bootstrap CI；配对检验支持 Paired t（Cohen's dz）与精确带方向符号的 Wilcoxon rank-biserial $r = (T^+ - T^-)/(T^+ + T^-)$；多组检验统一路由 One-way ANOVA + Student / **Welch's ANOVA** + Welch / Kruskal-Wallis + 统一 Mann-Whitney（仅对有效有限 `p` 值做 Holm & BH FDR 校正）；连续回归提供双变量 Pearson/Spearman/OLS 全链路 Holm + BH 校正及 **多元 OLS（含调整 $R^2$、系数 95% CI 与 VIF）**；列联表支持 Chi-square / Fisher's exact + Cramér's V & 95% CI。
  - **敏感性对比、自动诊断图与严格 RFC 8259 JSON**：存在重复行或 IQR 离群点时自动输出 `sensitivity_analysis`（原始 vs 去重 / 剔除 IQR 离群点）；按假设检验结果自动输出诊断 PNG（均值±95% CI、箱线+抖动散点、散点+OLS+残差图）与 `chart_selection` 选型理由；记录 `execution_environment` 版本与命令行指纹；经 `sanitize_json` 清理后以 `allow_nan=False` 严格序列化，严格校验 `output_contract` 绝不静默填 `None` 冒充 `completed`。
- `resources/stat_decision_rules.json`、`templates/result_template.json`、`examples/minimal_example.md`、`scripts/self_test.py`：规则表、契约模板、示例与 6 场景对抗回归自检套件。

## 好效果

> 说明：官方 3 个正式案例的“基础 Agent vs 加载 Skill”对照由平台 Harbor 统一执行；以下为本地 Python 3.14 科学计算环境运行 `python -B scripts/self_test.py` 的 **6 场景回归实测结果（全部 PASS）**：

1. **Case 1 — UCI Wine 形态 SQLite（路径含 `#`、整数 `class`、13 维特征）**：URI 编码安全读取，自动识别整数 `class` 并排除 `id`，**完整分析全部 13 个特征**（零截断），输出效应量分级、环境版本指纹及 4 张假设匹配诊断 PNG 图。
2. **Case 2 — 错 SQLite `--table` 诚实性测试**：传入不存在表名严格抛出 `ValueError`，拒绝静默读取首表。
3. **Case 3 — UCI Concrete 形态 CSV（含 5 条重复行 + 离群点）**：双变量 Pearson/Spearman/OLS 均附带 Holm & BH FDR 校正，多元 OLS 输出调整 $R^2=0.5039$ 与各变量 VIF，并自动生成 `deduplicated_check` 与 `iqr_outlier_trimmed_check` 敏感性对照。
4. **Case 4 — 全常量组与分常量组零方差保护**：`stats.kruskal` 不崩溃，`result.json` 零裸 `NaN`（严格 RFC 8259），退化配对的 `p_holm` 如实为 `null` 而非捏造 `1.0`。
5. **Case 5 — 脏数值字符串列（`"<0.1"`/`"?"`/`"12.5 mg"`）**：前置审计准确标出并拒绝在 `--targets` 指向脏列时空跑 `completed`。
6. **Case 6 — 配对 Wilcoxon 符号验证 + 列联表 Cramér's V + `--prefix` + `partial` 契约诚实性**：`a-b` 负差与 `b-a` 正差的 `rank_biserial_r` 方向符号完全准确；2×2 列联表自动路由 Fisher/Chi-square 并输出 Cramér's V；缺失自定义 `output_contract` 字段时诚实标为 `status="partial"`。

### 本地合成对照（常见基础脚本失误 vs `scidata-stat-interpreter` 确定性防线）

| 常见 AI 统计失误（本地对抗复测） | `scidata-stat-interpreter` 实测防线 |
|---|---|
| 整数 `class` 被当连续变量回归 / 超过 8 列静默截断 | 自动识别整数分组列并排除 `id`，全量分析 13 特征零截断 |
| Student t 混用 Welch CI / Kruskal 混搭参数事后比较 | 同口径 Pooled CI、新增 Welch's ANOVA、Omnibus 与 Post-hoc 方法族完全统一 |
| Wilcoxon 效应量丢失方向符号 | 按非零差秩和精确计算带符号 `rank_biserial_r` |
| 零方差组崩溃或写出非法 `NaN` JSON | 退化分支优雅降级 + `allow_nan=False` 严格 RFC 8259 校验 |
| 缺重复行/离群点稳健性验证与诊断出图 | 自动输出 `sensitivity_analysis` 与假设匹配诊断 PNG 预览图 |

**已知限制**：默认多元 OLS 不自动引入高阶交互项或样条非线性项；若数据存在复杂嵌套分层结构（重复测量混合效应模型），需在脚本导出的清洗与描述统计基础上由专业建模包补充。
