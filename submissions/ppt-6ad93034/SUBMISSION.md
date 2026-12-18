# SUBMISSION — 学术 PPT 生成与编辑（`scippt-deck-editor`）

## 好任务

科研人员在组会汇报、中期答辩、审稿人回应与基金申请中，既常需要基于单位/会议母版模板（`.pptx`/`.potx`）生成全新学术演示稿，更频繁需要在**已有起始演示稿（starting deck）**上进行多轮外科手术式局部修订：按受众压缩/改写特定页、原地修正化学上下标或单位而不破坏原模板样式、插入与原始 CSV/TSV 数据表严格一致的原生表格或无损提取的论文实验原图、增删或重排页面。基础 Agent 在这一场景中集中暴露五类高发缺陷：
1. **改一页毁全册与损坏分节结构**：覆盖模板字体/页脚、误抓 Footer/页码占位符、同批次删页导致后续页码漂移、删除含 PowerPoint 分节（`p14:sectionLst`）的页面后打开报错修复；
2. **多轮迭代失控**：缺乏自动去重版本快照与逐行 diff，改坏后无法安全回退，且复核者看不到具体改动与论文证据来源；
3. **图文重叠、数字漂移与盲删图片**：插图覆盖正文文本框、`replace_existing` 顺手误删同页 Logo/子图、数据靠记忆取整；
4. **母版与未改页假守恒**：仅比对版式名或忽略 `GroupShape`/表格/图片二进制流；
5. **渲染核验造假**：无 LibreOffice 时用示意预览充当真实 Office 渲染通过。

本 Skill（`scippt-deck-editor`）聚焦“`.pptx`/`.potx` 真实母版生成 + 外科手术式局部编辑 + 全册页级证据与数值接地核验 + OOXML C14N 守恒与几何防碰撞门禁 + 版本快照 SHA-256 回退 + 诚实 Office 渲染预览”。明确不承担文献综述撰写、科研绘图算法研发或学术论文润色。

## 好作品

本 Skill 以 `/app/submission/SKILL.md` 为入口，全包纯 UTF-8 文本文件（所有 Python 脚本顶部均设 `sys.dont_write_bytecode = True` 杜绝 `.pyc` 污染），模块分工如下：

1. **`SKILL.md`**：采用 YAML 折叠块 frontmatter，完整给出全部 8 类编辑操作的必填/可选字段表、空白模板整稿生成与起始稿编辑双入口、PDF 无损抽图流程、CLI 参数表及诚实渲染/异常处置契约。
2. **`scripts/inspect_deck_case.py`**：全量起始稿与真实论文探查器。
   - 通过内存 `io.BytesIO` 安全打开 `.pptx` 与 `.potx` 模板，通过 `safe_box_emu` 解析继承式占位符坐标（杜绝 `None / float` 崩溃）；
   - 递归解析 `GroupShape` 与 `Table` 单元格，并对每页计算真实 OOXML C14N（`slide._element` + `notes_slide._element` + 媒体二进制）`SHA-256`；
   - 按 `PyMuPDF(fitz) -> pdfplumber -> pdftotext -> pypdf`（含空密码 `decrypt("")`）提取**无截断完整 PDF 全文**落盘 `/app/work/<stem>_full_text.txt` 与 `paper_index.json`，自动识别扫描版 PDF（`avg_chars < 30` 标记 `needs_ocr: true`），并纳管 `.csv`/`.tsv`/`.xlsx`/`.tex`。
3. **`scripts/edit_deck.py`**：核心外科手术式编辑、证据接地、几何审计与回退引擎，包含 3 个子命令：
   - **`apply-ops`**：
     - **全批次不变 `slide_id` 预绑定**：执行前把所有初始 1-based `slide_index` 绑定至不变 `slide_id`（亦支持直传 `target_slide_id`），彻底消除同批次删页+修改的页码漂移；删页时同步清理 `p14:sectionLst` 与 `notesSlide` 关系防文件损坏；
     - **8 类精准操作**：`update_slide_text`（白名单过滤 `BODY/OBJECT/SUBTITLE` 占位符严禁误抓 `FOOTER/DATE/SLIDE_NUMBER`，保留模板原英文字体/色值，动态调用 `fc-list` 匹配容器 CJK 字体，未知 `shape_id` 立刻报错）、`replace_text_preserving_style`（Run 级原地替换保留原有字体/字色/加粗/缩进）、`update_notes`、`insert_or_replace_image`（支持 `target_shape_id` 防盲删 Logo、`.svg` 300 DPI 光栅化、`ImageOps.exif_transpose` 朝向校正、`<1.0%` 纵横比锁与 `auto_reflow_body` 自动缩窄重叠正文框）、`insert_table`（自动识别 CSV/TSV、按最大列数补齐零截断、清旧占位符防重影、设 CJK 字体与底边防溢出）、`add_slide`（支持单步复合 title/subtitle/bullets/image/table 与空白模板 `strip_existing_slides` 整稿生成）、`delete_slide`、`reorder_slides`；
     - **五大确定性门禁**：① 母版/版式/主题 OOXML C14N `SHA-256` 守恒；② 未改页全要素（含 `GroupShape`/表格/图片 blob）`SHA-256` 守恒；③ 全页形状碰撞（`IoU > 0.02`）与画布越界几何审计；④ 全册 `evidence_map.json` + 数值/单位/图表号接地审计 `grounding_audit.json` + 演讲时长/备注重叠度评估；⑤ 自动去重版本快照（`rev_1` → `rev_1__2`）与逐行 `unified_diff`（`slide_diff.json`/`slide_diff.md`）；
     - **诚实渲染与通用契约**：清空旧预览图并传独立 `-env:UserInstallation` 运行 LibreOffice + `pdftoppm`，严格区分 `structural_checks_passed` 与 `visual_render_verified`——走 Pillow 结构回退时如实置 `visual_render_verified=False`、`status="partial"`；通用解析 list / dict / nested JSON Schema `output_contract`，异常分支保留真实 `case_id` 与既有 `partial` 字段。
   - **`rollback`**：校验 `version_history.json` 中快照 `SHA-256` 后安全回退。
   - **`extract-pdf-figures`**：封装 `pdfimages -png` 与 `pdftoppm` 裁剪提取论文无损原图。
4. **`resources/edit_rules.json`、`templates/*.json`、`examples/minimal_example.md`、`scripts/self_test.py`**：策略配置、完整模板、最小示例及 9 项对抗回归测试套件。

## 好效果

我们在本地独立 Python 3.14 环境（`python-pptx 1.0.2`、`lxml 6.2.1`、`Pillow 13.0.0`）运行 `python -B scripts/self_test.py`，**全部 9 项端到端与红队对抗测试 100% 通过**（均为本地合成实测，未编造平台官方评分）：

1. **`.pptx` + `.potx` 双格式与 `GroupShape` 盘点**：成功解析标准 `.pptx` 与 `.potx` 模板，递归展开封面 `GroupShape` 并输出 `slide_id`。
2. **全链路外科手术式编辑 + 自动图文避让 + TSV 绑表 + 数值接地**：完成第 2 页改写、`replace_text_preserving_style` 原地将 `CH3OH` 改为 `CH₃OH`、TEM 原图自动左栏避让插图（`geometry_audit_passed=True`，零重叠）、第 3 页 TSV 表格绑定与新增第 4 页；磁盘重开实测 `master_preserved=True`、`untouched_slides_preserved=True`（含 `GroupShape` 的第 1 页 `status="unchanged"`）、数值接地核验命中 ≥4 处关键指标；在无 LibreOffice 的本机环境下诚实报告 `visual_render_verified=False` 与 `status="partial"`。
3. **重复 `iteration_id` 自动去重**：连续两次提交 `iteration_id="rev_1"` 自动递增为 `rev_1__2`，历史快照零覆写。
4. **双版本 SHA-256 校验回退**：成功从 `version_history.json` 分别回退至 `v0_baseline` 与 `rev_1` 且哈希全通。
5. **同批次删页+修改页码防漂移与 `p14:sectionLst` 清理**：同一批次执行 `delete_slide(2)` + `update_slide_text(4)`，精准修改原第 4 页无偏移，且 XML 中 `p14:sectionLst` 的 `sldId` 同步由 4 个清理为 3 个。
6. **`.potx` 空白模板整稿生成**：通过 `strip_existing_slides=true` + 复合 `add_slide` 直接从 `.potx` 生成 2 页新稿。
7. **非法 `shape_id` 负向拦截与 `case_id` 保留**：显式传入不存在的 `shape_id=999999` 准确报错退出码 `1`，并在 `result.json` 中保留真实 `case_id`。
8. **多图页防盲删拦截**：页面含 2 张图片时执行 `replace_existing=True` 且未指定 `target_shape_id`，准确拒绝盲删并返回退出码 `1`。
9. **Dict 映射形态 `output_contract` 诚实性测试**：缺少自定义必填字段 `custom_peer_signoff` 时强制标记 `status="partial"`、`all_checks_passed=False` 并在 `uncertainty` 披露缺失键。

**已知限制**：本机 Windows 测试未安装 LibreOffice，故本地自检按诚实规则输出 `visual_render_verified=False` 与 `status="partial"`；在 Harbor 官方评测容器（预装 `office-renderer` 与 `pdf-render-tool`）中将自动使用独立 Profile 运行 LibreOffice 导出真实 PDF 与逐页 PNG 并完成视觉页数一致性校验。
