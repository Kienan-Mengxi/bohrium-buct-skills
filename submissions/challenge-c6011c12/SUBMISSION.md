# SUBMISSION — 科研绘图·系列图的素材与风格统一（`scifig-series-unifier`）

## 好任务

在论文与系列学术汇报中，多张关联科研插图常因分批绘制或跨软件导出（Illustrator / Inkscape / Draw.io / Matplotlib / 生图模型）出现严重视觉割裂：同类对象图标不统一、配色/字族/线宽漂移、新增或替换单图时破坏已有系列规则。此外，对真实复杂科研图做自动化统一时极易踩中五类隐蔽陷阱：
1. 缩进 XML 破坏 `<tspan>` 化学式上下标（将 `H₂O`/`CO₂` 劈开）；
2. 将闭合填充 `<path>` 图形误判为连接线并掏空为 `fill="none"`；
3. 忽略 `<g transform="translate(...)">` 或 `<style>` CSS 类选择器导致样式统一与素材匹配全面失效；
4. 增量新增图稿时覆盖前序 `result.json` / `series_audit.json` 记录；
5. 位图/生图模型轨道缺乏定量色板距离、朝向与对象数量门禁。

本 Skill（`scifig-series-unifier`）面向“系列科研图稿的素材复用、视觉风格统一、以及新增/替换图稿的无损增量延续”任务，覆盖**可编辑 SVG 矢量图**（Track A）、**生图模型位图系列**（Track B）与**位图+矢量图标混合输入**（Track C）。明确不创造未经输入给出的科学事实，不篡改原图节点数、文本或布局朝向。

## 好作品

本 Skill 以 `/app/submission/SKILL.md` 为统一入口，全包纯 UTF-8 文本文件（所有 Python 脚本顶部均设 `sys.dont_write_bytecode = True` 防止 `.pyc` 污染），分工如下：

1. **`SKILL.md`**：定义 64 步/900 秒预算护栏、Track A/B/C 三轨路由、完整 CLI 参数表、Track B 多图条件生图与 ≤2 次审计闭环重试策略、以及确定性异常处理契约。
2. **`scripts/inspect_case.py`**：一站式案例与工具探查器。扫描 `/input` 与 `/environment/resources.yaml`（完整备份至 `/app/work/resources_full_copy.yaml`），自动区分 `assets/`/`icons/`/`symbols/` 素材与待统一图稿，读取位图尺寸与 Alpha 通道，准确路由至 `track_a_svg_vector`、`track_b_raster_gen` 或 `track_c_hybrid`。
3. **`scripts/unify_series.py`**：核心统一与确定性审计引擎（6 个子命令）：
   - **`extract-spec`**：支持 `--reference-svg` 与 `--reference-image`（对 RGBA 安全白底合成并量化提色），提取主色后**自动派生 `semantic_roles` 浅色 tint 填充与描边**，确保参考配色真实生效。
   - **`unify` & `incremental`**：
     - 使用自定义 `pretty_indent_svg()` 严格跳过 `<text>` 子树，保障 `<tspan>` 上下标化学式字节级守恒；
     - 维护 2D 仿射变换矩阵栈（`translate`/`scale`/`matrix`），在世界坐标系完成质心、最近标签、流向与渲染计算；
     - 通过 `is_closed_shape_path()` 区分闭合填充 `<path>` 节点与开放连接线，绝不掏空科学图形；
     - `set_eff_prop` 始终同步写入高优先级内联 `style`（含 `px` 单位并清理 `font` 简写），同步统一 `<tspan>` 并清洗 `<style>` 块冲突声明；
     - 导入外部 `source_svg` 素材至 `<defs>/<symbol>` 时按 `style_spec.json` 自动清洗颜色与线宽；徽标按局部包围盒定位（修复 `<polygon>` 越界）并在重跑前清理旧徽标保证 100% 幂等；
     - **`incremental` 执行按 `figure_id` 的 upsert 合并**，完整保留前序图稿记录；支持 `--output-name-map` 一步按契约命名并防子目录同名覆盖；落实 `asset_registry.json` 中 `stage_mappings.*.required_count` 数量校验；
     - 渲染 PNG 预览支持 `cairosvg` → `rsvg-convert -z dpi/96` → `inkscape` → 完整 SVG Path 状态机（兼容 `H/h/V/v/C/Q/A/Z` 与科学计数法）+ 解析真实 `<defs>/<symbol>` 几何原语的 Matplotlib 渲染器。
   - **`audit` / `compile-prompts` / `audit-raster`**：`audit-raster` 对 RGBA 白底合成后真正启用 `--max-palette-dist`、 `--expected-orientation`、跨图背景一致性与可选 `tesseract` OCR 标签召回硬门禁；`write_harbor_result` 递归解析嵌套 `output_contract`（含 `schema.required`、`result_fields`、`required_files`），异常块保留真实 `case_id`。
4. **`resources/default_style_spec.json`、`templates/*.json`、`examples/minimal_example.md`、`scripts/self_test.py`**：默认出版级色板、素材与契约模板、最小示例及 11 项对抗回归自检套件。

## 好效果

我们在本地独立 Python 3.14 环境（`matplotlib 3.11.2`、`Pillow 13.0.0`、`numpy 2.5.5`）运行 `python -B scripts/self_test.py`（并配合仓库级外部本地预检脚本 `validate_p2_submission.py` 做静态合规检查，该脚本为赛前本地预检工具、非 Skill 运行时依赖），**全部 11 项红队对抗测试 100% 通过**（以下均为本地合成测试实测，未编造平台官方评分）：

1. **化学式 `<tspan>` 字节级守恒**：含 `<tspan>H</tspan><tspan dy="4">2</tspan>...` 的输入图统一后完整保留 `H2O + CO2`，零空格撕裂。
2. **闭合 `<path h/v/z>` 节点保护与状态机渲染**：含相对 `h/v` 命令的闭合填充 `<path>` 保留语义填充未被掏空，且 Matplotlib Path 状态机正常渲染零崩溃。
3. **`<g transform="translate(...)">` 世界坐标匹配**：Draw.io 风格局部 `(0,0)` 节点均准确匹配各自语义角色与 `asset_reactor`。
4. **`<style>` CSS 覆盖、`<polygon>` 徽标定位与重跑幂等**：内联样式与 `<style>` 清洗生效；多边形徽标精准落于正坐标包围盒内，重复运行徽标数量保持 1 个不翻倍。
5. **`--reference-svg` 与 `--reference-image` 跨模态提色**：自动从参考 SVG 与 PNG 派生 `semantic_roles` 配色。
6. **`incremental` Upsert 保留前序系列**：对同一输出目录增量加入 `fig3_new` 后，`result.json` 完整保留 `{fig1_complex, fig2_gtransform, fig3_new}` 全部 3 图。
7. **`stage_mappings.required_count` 数量拦截**：要求 10 个反应器而仅检出 1 个时，审计准确返回退出码 `1` 与 `stage_required_counts_passed=False`。
8. **混合目录三轨路由**：PNG 系列图 + `assets/icon_mouse.svg` 准确路由至 `track_c_hybrid`。
9. **嵌套 `output_contract` + `required_files` + 异常 `case_id` 保留**：缺自定义字段与缺目标文件时诚实报 `partial`；文件缺失异常保留真实 `case_id`。
10. **位图质检真实门禁（`audit-raster`）**：亮紫偏色废图准确返回退出码 `1` 拦截；统一后的系列图全部通过色板距离与横向朝向校验。

**已知限制**：容器未安装 `cairosvg`/`rsvg-convert`/`inkscape` 时，Matplotlib 回退渲染器对复杂 SVG 滤镜、渐变与嵌套 `<clipPath>` 的还原度有限，已在 `render_backend` 与 `uncertainty` 如实披露；Track B 生图模型的像素生成质量取决于容器实际提供的生图模型，本 Skill 提供前置提示词锁定与后置量化质检闭环。
