# SUBMISSION — 学术 PPT 模板与格式适配（`scippt-template-adapter`）

## 好任务

把已有学术演示稿或论文材料迁移到指定单位/会议模板（`.pptx`/`.potx`，常伴随 `4:3 ↔ 16:9` 比例变化与深浅色母版切换），绝不是“统一换背景色”。基础 Agent 在该任务中极易触发五类灾难性失效：
1. **误抓页脚/日期占位符与遗留幽灵空框**：真实模板版式自带 `DATE/FOOTER/SLIDE_NUMBER` 占位符，朴素代码按坐标排序直接把正文和图表塞进底部 0.35 英寸日期框；
2. **静默丢数据与矢量图崩溃**：忽略 `GroupShape`、漏抓插入在 Picture Placeholder 里的科研图（`shape_type == PLACEHOLDER`）、仅迁移单页首张表、把 EMF/SVG 强行改名 `.png` 导致 PIL 崩溃，或压平纯文本丢掉 `CO₂`/`10⁻⁴` 上下标与缩进层级；
3. **伪继承与字体覆盖**：硬刷 `Calibri` 覆盖目标模板 `theme1.xml` 主题字体，且未写 `<a:ea>` 东亚字体属性导致中英混排失效；
4. **中文文件名双 `.pptx` 自覆盖与纯 PDF 盲区**：仅按英文关键词选模板时把首文件同时当成源稿与模板；
5. **伪校验与机构名污染**：对深色模板硬算白底对比度谎报 WCAG 通过、Pillow 假预览误报 `completed`、或把无关机构名印进页脚。

本 Skill（`scippt-template-adapter`）聚焦“真实 `.pptx`/`.potx` 母版/主题/版式/占位符继承、学术富文本与全要素无损提取、真实背景对比度自适应、字号阶梯与自动续页防溢出、等比图表锁与多表无重叠迁移、全册 `evidence_map.json` 以及导出 PDF 真实回检闭环”。明确不脱离源材料编造科研结论或重写底层科学图表。

## 好作品

本 Skill 以 `/app/submission/SKILL.md` 为入口，全包纯 UTF-8 文本文件（所有脚本均置 `sys.dont_write_bytecode = True` 杜绝 `.pyc` 污染），分工如下：

1. **`SKILL.md`**：定义「源 PPTX + 模板」与「论文 PDF + 模板」双路径、`--manifest` 一键自动接线（消除 `--config` 缺失路径坑）、`--audit-only` 离线横向审计入口及诚实渲染/对比度契约。
2. **`scripts/analyze_template_and_source.py`**：目标模板与全要素源材料解析器。
   - 安全打开 `.pptx` 与 `.potx` 模板，直接解析 `theme1.xml` 主题字体/色板与母版 `<p:bg>` 真实背景（实色/方案色/图片纹理）；
   - 支援中英文关键词（`模板/母版/目标/规范/底板` vs `原稿/初稿/源稿`）与 `case.json` 显式路径，**先定模板再严格选取 `src != tpl`**；无起始 `.pptx` 时自动全量提取论文 PDF 文本与 `pdfimages` 原图；
   - 递归展开 `GroupShape`，用 `hasattr(sh, "image")` 捕获所有 Picture Placeholder 图片，保留真实扩展名并对 EMF/SVG 做安全光栅化回退，提取原生 Chart 摘要、去重合并单元格多表格以及段落 `level` + run 级 `bold`/`italic`/`baseline`（上下标）。
3. **`scripts/adapt_deck_to_template.py`**：真实母版迁移、整册一致性与 PDF 闭环审计引擎。
   - **真实母版继承与幽灵框清理**：白名单过滤 `BODY/OBJECT/PICTURE/TABLE/CHART/SUBTITLE` 占位符彻底排除 `DATE/FOOTER/SLIDE_NUMBER/HEADER`；移除模板示例页同步清理 `p14:sectionLst` 与 `p:custShowLst`；填充完毕删除未用空内容占位符；
   - **真实主题字体与 `<a:ea>` 双轨配对**：继承目标模板 `theme1.xml` 字体，调用 `fc-list` 输出 `font_substitution_plan`，通过 `set_run_fonts()` 同时写入 `<a:latin>` 与 `<a:ea>`；
   - **真实背景 WCAG 对比度自适应**：依据目标母版实际背景色计算 WCAG 2.1 AA 对比度，深色背景（亮度 `<0.35`）自动切换浅色文字与页脚，图片背景诚实标 `null`；
   - **防溢出与全要素零丢弃**：启用 `title_pt` 阶梯适配超长中文标题，按软换行 `\n`/`\x0b` 与 1.15 词折安全系数精确估算高度，超限时自动拆续页并生成承接备注；3–4 图自动 2×2 网格等比排布（畸变 `<1.0%`）；同页多表或图文表共存自动拆表至续页；中性页脚零机构名污染；
   - **严格磁盘复检 + 导出 PDF 闭环 + 离线审计**：重开磁盘校验母版 OOXML C14N SHA-256、尺寸、`placeholder_usage_ratio` 以及标题/要点计数/表格单元格数/图片数/备注守恒，输出全册 `evidence_map.json`；调用独立 Profile LibreOffice + `pdftoppm` 导出后，自动执行 `pdfinfo`/`pdffonts`/`pdfimages`/`pdftotext -bbox-layout` 回检（走 Pillow 回退则诚实置 `visual_render_verified=False`、`render_preview_parity=False`、`status="partial"`）；支持 `--audit-only <pptx>` 离线横向评估任意基线稿；通用 `output_contract` 与异常保留真实 `case_id`。
4. **`resources/adaptation_rules.json`、`templates/*.json`、`examples/minimal_example.md`、`scripts/self_test.py`**：规则库、中性配置模板、最小示例与 6 项全面对抗自检套件。

## 好效果

我们在本地独立 Python 3.14 环境（`python-pptx 1.0.2`、`lxml 6.2.1`、`Pillow 13.0.0`）运行 `python -B scripts/self_test.py`，**全部 6 项综合红队对抗测试 100% 通过**（均为本地合成实测，未编造平台官方评分）：

1. **中文双 `.pptx` 识别 + 全要素提取**：`会议母版.pptx`（16:9 深色背景 `#0F172A` + 位于左侧 `x=0.3"` 的 `DATE/FOOTER/SLIDE_NUMBER` 占位符）与 `初稿演示.pptx`（4:3）准确分离无自覆盖；`GroupShape` 文本、Picture Placeholder 图片与第 5 页双表格 100% 完整提取。
2. **`--manifest` 一键迁移 + 深色对比度自适应 + 上下标与多表零丢失**：正文未误入 `DATE` 框，深色底自动切换浅色文字实测通过真实 WCAG AA 对比度；`CO₂` 下标 `baseline="-25000"` XML 完整保留；软换行 12 条长要点自动续页拆分、第 5 页双表完整迁移（总页数由 5 扩展至 ≥7 页且 `zero_overflow=True`）；全册零 `"BUCT"` 页脚污染；目标母版 OOXML SHA-256 与图片/表格/要点/备注计数 100% 守恒；在无 LibreOffice 的本机环境下诚实报告 `visual_render_verified=False` 与 `status="partial"`。
3. **`--audit-only` 离线评估**：成功对输出 `.pptx` 运行独立离线审计并匹配全部页数与母版指标。
4. **纯 PDF/Markdown + `.potx` 模板分析**：无起始 `.pptx` 时安全打开 `.potx` 模板且 `selected_source_deck=None` 无崩溃。
5. **缺失模板负向测试与真实 `case_id` 保留**：准确返回退出码 `1`、`status="failed"` 并保留真实 `case_id`。
6. **Dict 映射 `output_contract` 诚实性测试**：缺自定义键时准确强制 `status="partial"`、`all_checks_passed=False`。

**已知限制**：本机 Windows 环境未安装 LibreOffice，本地自检按诚实规则置 `visual_render_verified=False` 与 `status="partial"`；在 Harbor 容器（预装 `office-renderer` 与 `pdf-render-tool`）中将自动启用完整 LibreOffice 导出与 `pdfinfo`/`pdffonts`/`pdfimages`/`pdftotext -bbox-layout` 实测回检闭环。
