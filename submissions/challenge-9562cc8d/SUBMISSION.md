# SUBMISSION — 科研数据可视化（`scidata-pub-visualizer`）

## 好任务

科研数据可视化并非“随便画张图”，而是从原始数据校验到可投稿图件的完整证据链：基础 Agent 在处理真实科研数据（如含整数类别与主键 `id` 的 SQLite 数据库、多变量连续回归表、含中文列名与缺失占位符的脏 CSV、以及单栏宽度 89 mm 缩放场景）时，极易出现以下高发失败：

1. **数据结构与图型错配**：把整数分类列（如 `class=1/2/3`）误当连续变量做回归，或把行号主键 `id` 当因变量画图；用饼图或传统柱状图掩盖偏态、离群点与样本量。
2. **编码在灰度或色盲视角下失效**：默认调色板或浅黄色在白底/黑白打印中不可辨，发散热图缺少正负数值标注导致灰度对称混淆。
3. **静默丢弃或污染数据**：把缺失分组 `NaN` 强转成字面分组 `'nan'`，用空组污染多重检验 Holm 校正分母，静默截断第 8 列以后的变量，或在 SQLite 表名错误时静默回退读取首表。
4. **导出与复现断裂**：中文列名渲染成豆腐块、PDF 嵌入 Type 3 位图字体、单栏宽度右侧裁切、JSON 写出非法裸 `NaN`，以及交付的绘图脚本不可独立复跑。

本 Skill（`scidata-pub-visualizer`）聚焦“CSV/TSV/JSON/SQLite 科研数据的全自动画像、图型路由、色盲与灰度安全编码、统计标注与独立图注生成、以及带确定性质量门禁的发表级导出与可复跑代码交付”。明确不负责实验设计、复杂统计方法创新、三维曲面渲染或艺术化后期修图。

## 好作品

本 Skill 以 `/app/submission/SKILL.md` 为入口，依赖 Harbor 标准 `scientific-python`（`matplotlib`/`numpy`/`pandas`/`scipy`，可选 `Pillow` 并内置 `matplotlib.image` 回退）与标准库 `sqlite3`，模块分工如下：

- `SKILL.md`：规定 Harbor `/input -> /app/work -> /app/output` 三步执行流、完整 CLI 参数表、自定义多面板图 Python API 复用入口、适用边界与确定性异常处理手册。
- `scripts/inspect_case.py`：**一步到位的数据画像器**。扫描 CSV/TSV/JSON（支持 `utf-8-sig`/`gb18030` 编码回退与常见缺失哨兵值）与只读 SQLite 数据库，输出行列数、精确重复行数、每列 `dtype`/缺失率/唯一值数/数值范围（min/median/max）、疑似主键 `id` 列、疑似整数分类列、疑似日期列与疑似混合脏数值列，并预览 `task.md` 与数据字典清单，大幅减少 Agent 探查轮次。
- `scripts/build_scientific_figure.py`：**出版级绘图与确定性质量门禁引擎**。
  - **智能字段识别与 5 类图型路由**：自动排除主键 `id` 列、识别低基数整数分类列与日期列，支持 `group_compare`（箱线图 + 原始散点 + 带图例均值 ± 95% CI 菱形 + 仅限有效组的 Holm-Bonferroni 显著性括号 + 联立散点）、`scatter_regression`（散点 + OLS 95% 置信带 + 含非线性 `|ρ−r|>0.15` 提示 + 最多保留 12 列的带正负号 Spearman 相关矩阵热图，超限时显式披露省略列）、`distribution`、`time_series`（日期自动刻度 + 分组 ± 95% CI 带）与 `composition`（零基线排序水平条形图，显式拒绝饼图）；支持 `--x-scale`/`--y-scale`（`linear`/`log` 安全检查）、多图防覆盖 `--prefix`、内联/文件双兼容 `--units-json` 与 `--extra-result-json`。
  - **可读性与发表级导出**：基于 `resources/viz_palettes_and_rules.json` 的高对比度 Okabe-Ito 调色板（替换白底低对比度浅黄为 `#882255`）叠加不同散点形状与合法 Matplotlib 线型；单栏（89 mm）双面板自动切换为上下 `2×1` 布局杜绝横向裁切；自动探测容器内 CJK TrueType 字体并在缺失时明确写入 `uncertainty`；启动前自动设置可写 `MPLCONFIGDIR` 兼容只读 `$HOME` 容器；默认导出 `pdf.fonttype=42` 矢量 PDF、`svg.fonttype="none"` 矢量 SVG 与 300 DPI PNG，可选 `--also-export tiff,eps`（LZW 压缩 TIFF 与透明通道压平 EPS）。
  - **确定性质量门禁与真实可复跑交付**：废除硬编码通过标志，实测核验行级数据守恒（`raw_rows == plotted_rows + dropped_rows`）、`ylim` 对数据与误差棒的完整包含、柱状图零基线、PDF 二进制 `/Subtype /Type3` 零命中、PNG 实测像素与物理栏宽误差 ≤ 2 px、四边像素零裁切、以及自动输出亮度灰度预览图（`*_grayscale_audit.png`）与红绿色盲（Deuteranopia）最小 RGB 区分度审计；所有 JSON 均经 `sanitize_json` 清理后以 `allow_nan=False` 严格按 RFC 8259 序列化；生成 `repr` 安全、可直接 `python reproduce_figure.py` 独立重绘的真实复现脚本。
- `resources/viz_palettes_and_rules.json`、`templates/result_template.json`、`examples/minimal_example.md`、`scripts/self_test.py`：可复用配色/规则表、输出契约模板、最小示例与 7 项回归自检套件。

## 好效果

### 1. 本地合成数据 7 项端到端回归实测

我们在本地独立 Python 3.14 科学计算环境（`matplotlib 3.11.2`、`scipy 1.18.1`、`pandas 3.1.2`、`Pillow 13.0.0`）运行 `python -B scripts/self_test.py`，**全部 7 项回归测试 100% 通过**：

1. **Case 1a — `inspect_case.py` 一站式画像**：准确识别 SQLite `wine` 表的 `suspected_id_columns=['id']` 与 `suspected_group_columns=['class']`。
2. **Case 1b — SQLite UCI Wine 形态（`id` + 整数 `class`）与独立复跑验证**：`--mode auto` 自动排除 `id` 并将整数 `class` 正确路由至 `group_compare`，内联 `--units-json` 正常解析，PDF `/Subtype /Type3` 计数为 `0`，生成 `figure_main_grayscale_audit.png`，`data_parity_verified=True`，且子进程直接执行生成的 `reproduce_figure.py` 退出码为 `0`。
3. **Case 1c — 错表名负向诚实性测试**：传入不存在的 `--table nonexistent_table` 时拒绝静默回退，返回非零退出码并写入 `status="failed"`、`data_parity_verified=False` 的 `result.json`。
4. **Case 2 — Concrete 9 列 + 5 条精确重复行 + 单栏（89 mm）+ TIFF/EPS 导出**：热图完整保留全部 9 列无静默丢弃，单栏自动切换上下 `2×1` 布局实现四边零裁切（`clip_pass=True`），`figure_caption.md` 明确披露 5 条重复行，同步导出 LZW TIFF 与压平 EPS。
5. **Case 3 — 中文列名 + 脏数值占位符（`"-"`/`"缺失"`）+ 缺失分组 `NaN` + 空组（`n=0`）**：自动清洗混合数值列、分组前剥离缺失分组（不产生 `'nan'` 假分组）、仅对 3 个有效组做 Holm 校正（3 对而非被空组污染的 6 对），且 `figure_manifest.json` 严格不含裸 `NaN`（符合 RFC 8259）。
6. **Case 4 — 常量列回归保护**：`x` 方差为 0 时安全跳过 OLS 并绘出原始散点与诚实说明，不触发 `ValueError` 崩溃。
7. **Case 5 — 时间序列 + 构成水平条形图 + 多图 `--prefix` 防覆盖 + `output_contract` 诚实性**：同一输出目录以不同 `--prefix` 生成双图互不覆盖；当 `case.json` 声明本脚本无法自动填充的自定义必填字段时，诚实标为 `status="partial"` 并在 `uncertainty` 提示补齐，不以 `None` 冒充 `completed`。

### 2. 本地合成规范性对照（Naive Matplotlib Baseline vs `scidata-pub-visualizer`）

> 注：以下为基于上述本地合成测试集的确定性规范项对照，非平台官方评测分。

| 规范核验项 | Naive Matplotlib 脚本（常见基础实现） | `scidata-pub-visualizer`（本 Skill 实测） |
|---|---|---|
| SQLite 整数分类列 + `id` 自动识别 | 易将 `class` 当连续变量回归或把 `id` 当因变量 | 自动排除 `id` 并识别整数分类列路由至 `group_compare` |
| 单栏 89 mm 双面板布局防裁切 | 强行 `1×2` 横排，易触发右侧标签/色条裁切 | 自动切换 `2×1` 纵排，`clip_pass=True` |
| PDF 字体嵌入类型 | 默认 `fonttype=3`（Type 3 位图字体，投稿拒稿） | 强制 `pdf.fonttype=42` + 二进制审计 `type3_font_count == 0` |
| 灰度打印与色盲可辨性 | 无灰度预览，易含白底低对比度颜色 | 高对比度 Okabe-Ito + 形状/线型冗余 + 自动输出 `*_grayscale_audit.png` 与 CVD 量化审计 |
| 脏数据 / 空组 / 错表名诚实性 | 易崩溃、`NaN` 污染 Holm 分母或静默回退首表 | 严格隔离缺失组与空组、RFC 8259 零裸 `NaN`、错表名诚实报 `failed` |
| 独立可复跑代码交付 | 常仅给文字建议或硬编码路径片段 | 自动生成 `repr` 安全的 `reproduce_figure.py` 并经子进程实测复跑通过 |

**已知限制**：对于超多类别（>8 组）数据，默认保留前 7 高频组并将其余归入 `Other` 并在图注与 `anomalies` 中显式列出被合并类别；若案例要求特定高度定制多面板图（如配对散点矩阵或生存曲线），Agent 可通过 `SKILL.md` 第 4 节的 Python API 直接复用本 Skill 的样式、字体、色板与确定性审计模块。
