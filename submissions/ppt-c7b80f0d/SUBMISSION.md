# SUBMISSION — 论文转学术 PPT（`scippt-paper-to-deck`）

## 好任务

把一篇连续叙述的学术论文转化为离散页级表达的学术汇报 PPT，本质是一次**叙事结构重写、真实母版继承与证据绑定**。基础 Agent 在真实论文与复杂会议/高校模板下存在六类高发失效：
1. **占位符错位写废**：在 `Picture with Caption`、`Comparison` 或含 `DATE/FOOTER/SLIDE_NUMBER` 的真实母版中，把正文塞进图片框、0.7" 小标题框或底部日期框；
2. **图表编号与数值错位**：遗漏子图（`Fig. 2a`）、补充图（`Fig. S1`）、罗马表号（`Table I`），或虚构不存在的图表编号、改写论文数值/单位、混淆示意图与实验数据；
3. **长 PDF 爆 Token 与扫描/加密断链**：把整篇 PDF 全文一次性塞进 JSON 撑爆 16k Token 预算，或遇权限锁/局部扫描页/内嵌原图时束手无策；
4. **备注复读或缺失**：演讲备注空缺或直接把页面要点复制一遍；
5. **同页图文表重叠与 `.potx`/`.svg` 崩溃**：同页放图与表直接相互覆盖，遇 `.potx` 模板或 `.svg` 插图直接抛异常；
6. **虚假审计状态**：无模板也谎称继承母版、`soffice` 报错却谎称未安装、缺题注时静默放行虚构引用。

本 Skill（`scippt-paper-to-deck`）聚焦“真实论文（PDF/Markdown/LaTeX）+ 真实母版模板（`.pptx`/`.potx`）→ 分页低 Token 抽取 → 主线重组与 `visual_type`/`attribution` 证据绑定 → 严格占位符分离与零碰撞排版 → 双向引用与数值真值接地 → 诚实 Office 渲染预览”全链路。明确不承担脱离原论文的科研推演或学术润色。

## 好作品

本 Skill 以 `/app/submission/SKILL.md` 为入口，全包纯 UTF-8 文本文件（所有 Python 脚本均设 `sys.dont_write_bytecode = True`），分工如下：

1. **`SKILL.md`**：采用 YAML 折叠块 frontmatter，规定 Harbor 四步流程、分页按需读论文防爆 Token 策略、`visual_type`/`attribution` 证据规范、CLI 参数表及诚实渲染/异常契约。
2. **`scripts/inspect_paper_and_template.py`**：一站式原论文与多母版模板探查器。
   - 按 `fitz -> pdftotext -layout -> pypdf`（正确检测 `decrypt("") == 0` 识别加密）提取 PDF，按页触发 `pdftoppm + tesseract` 扫描页 OCR，自动用 `pdfimages`/`fitz` 抽图至 `/app/work/figures/`，按页拆分全文至 `/app/work/paper_pages/` 严控单步 Token；
   - 排除 `README.md`/`rubric.md` 等非论文文件，同步索引题注 `captions` 与正文 `mentions`（兼容 `Fig. 2a`、`Fig. S1`、`Table I`、`图 2a`）；
   - 安全打开 `.pptx` 与 `.potx` 模板，枚举全部 `prs.slide_masters` 的版式与占位符类型/几何坐标。
3. **`scripts/build_paper_deck.py`**：基于严格占位符分离与双真值门禁的构建与审计引擎。
   - **严格占位符分离与安全混排**：`text_phs` 白名单过滤 `{BODY, OBJECT, SUBTITLE}` 且高 `>=1.2"`（绝不误抓 `PICTURE`/`DATE`/`FOOTER`/`SLIDE_NUMBER`/`Comparison` 小标题），`pic_phs` 独立匹配图框并移除底层空框；`.svg` 自动 300 DPI 光栅化；同页含图+表自动垂直/左右避让防重叠；按中英视觉宽度启用 `title_pt` 阶梯，保留模板英文字体并经 `fc-list` 写入 `<a:ea>` 中文字体，优先复用原生 `FOOTER` 占位符；`delete_all_slides` 同步清理 `<p14:sectionLst>`/`<p:custShowLst>`，支持 `--keep-slides` 起始稿模式；
   - **双向图表编号 + 数值真值接地 + 实质证据校验**：支持子图与父编号双向匹配、覆盖 `title+bullets+caption+notes+table_data`、题注为空时回退检索论文全文；对页面 `数值+单位` 与论文全文交叉核验（允许标注 `derived: true`）；校验每条 `evidence_refs` 非空且页码合法；将备注去重、要点条数、缺失图文件、几何碰撞审计（`IoU <= 0.03` & 越界检查）全部纳入 `structural_checks_passed`；`master_inherited` 实测判定并校验目标母版 OOXML C14N SHA-256；
   - **诚实渲染门禁与通用契约**：清空旧预览图、传独立 `-env:UserInstallation=`、捕获超时与 `stderr`、严格区分 `soffice_not_installed` vs `soffice_failed`、10+ 页自然排序重命名；Pillow 回退诚实置 `visual_render_verified=False`、`status="partial"`；通用解析多形态 `output_contract` 且异常块保留真实 `case_id`。
4. **`resources/academic_deck_rules.json`、`templates/*.json`、`examples/minimal_example.md`、`scripts/self_test.py`**：学术规范库、含 `visual_type`/`attribution` 的模板、带完整示意输入输出的最小示例及 9 项红队对抗自检套件。

## 好效果

### 1. 本地 9 项红队对抗回归实测

我们在本地独立 Python 3.14 环境（`python-pptx 1.0.2`、`lxml 6.2.1`、`pypdf 7.4.0`、`Pillow 13.0.0`）运行 `python -B scripts/self_test.py`，**全部 9 项端到端与负向对抗自检 100% 通过**（以下均为本地合成实测，不构成平台官方评分）：

1. **论文分页与 `.potx`/`.pptx` 双模板解析**：准确排除非论文 `README.md`，拆出 `paper_pages/paper_page_01.txt`，无错解析 `.pptx` 与 `.potx`。
2. **复杂真实母版 5 页全链路构建**：在含 `DATE/FOOTER/SLIDE_NUMBER`、`Comparison`、`Picture with Caption` 与 `Two Content`（同页图+表共存）的 `.potx` 模板上生成 5 页稿，实测 `Fig. 2a` 子图、`Fig. S1`、`Table I` 全部通过验证，`geometry_audit_passed=True`（零重叠越界），`master_sha256_preserved=True`，本机无 LibreOffice 时诚实输出 `visual_render_verified=False` 与 `status="partial"`。
3. **空题注下虚构 `Fig. 999` 负向拦截**：即使题注列表为空，写入备注中的虚构 `Fig. 999` 仍经全文回退精准拦截并返回退出码 `1`。
4. **备注 100% 复读要点（`Jaccard=1.0`）负向拦截**：准确返回退出码 `1` 与 `all_notes_non_redundant=False`。
5. **空证据对象 `evidence_refs: [{}]` 与缺失 `figure_path` 负向拦截**：两项均准确拦截返回退出码 `1`。
6. **无模板诚实性、Dict 映射 `output_contract` 与异常 `case_id` 保留**：不传 `--template` 时 `master_inherited` 诚实为 `False`；缺自定义契约字段降级 `partial`；异常块完整保留真实 `case_id`。

### 2. 本地合成规范性对照（Naive Prompt-Only Baseline vs `scippt-paper-to-deck`）

> 注：以下为基于本地合成测试集的确定性工程门禁对照（非平台官方评测分）。

| 核验维度 | 常见朴素基础脚本（无 Skill 约束） | `scippt-paper-to-deck`（本 Skill 实测） |
|---|---|---|
| 含 `DATE/FOOTER`/`Picture with Caption` 模板 | 易把正文塞入图片框或 0.35" 日期框 | 白名单分离文本/图框/装饰框 + 自动清幽灵空框，零重叠 |
| 子图 `Fig. 2a` / 虚构 `Fig. 999` 核验 | 无自动核验，易遗漏或编造引用 | 双向父/子编号 + 论文全文回退检索 + 数值接地审计 |
| 演讲备注复读检测 | 常将正文要点直接粘贴为备注 | 强制 Jaccard 重合度门禁（`<=0.65`），超限即拦截 |
| `.potx` 模板 & `.svg` 插图兼容 | `python-pptx` / `PIL` 直接抛异常崩溃 | 内存重写 `.potx` + 自动 300 DPI `.svg` 光栅化 |
| 渲染失败 / 无 LibreOffice 诚实性 | 常直接标 `completed` 掩盖渲染失败 | 严格区分 `soffice_not_installed` / `soffice_failed`，绝不假报通过 |

**已知限制**：本机 Windows 测试未安装 LibreOffice，故本地自检按诚实规则置 `visual_render_verified=False` 与 `status="partial"`；在 Harbor 官方容器（预装 `office-renderer` 与 `pdf-render-tool`）中将自动使用独立 Profile 运行 LibreOffice + `pdftoppm` 完成真实 Office 渲染与页数自然排序核验。
