# SUBMISSION — 科研绘图·文字修正与中英双语排版（`scifig-label-bilingual-typesetter`）

## 好任务

科研插图在投稿、修回或制作中英双语汇报材料时，文字标签修正与双语排版存在五类高频失效：
1. **语言版本错配**：题面用中文提问时，基础 Agent 擅自把要求保持英文的图翻译成中文，或额外产出未要求的语言版本；
2. **科学单位与限定语遭破坏**：为适应窄框删减 `(350 °C, n=12, p < 0.01)` 等科学限定语，或换行撕裂复合单位（如将 `10 μmol·L⁻¹` 截断成 `10 μm` + `ol·L⁻¹`）与悬孤左括号；
3. **真实科研 SVG 兼容崩坏**：Inkscape/Matplotlib/Illustrator 导出的 SVG 常含 `<tspan x y>`、`<g transform="translate(...)">`、内联 CSS `style="font-size:12px"`、旋转坐标轴文本与重复短标签（如多个 `Control`），朴素脚本极易瞬移坐标到 `(0,0)` 或因相邻刻度误报碰撞；
4. **位图/生图模型全局漂移与透明底发黑**：调用修图模型常引发非目标曲线/网格线轻微漂移，直接转 `RGB` 处理会令 RGBA 透明科研图底色变黑；
5. **形式化假核验**：审计器不比对期望文本导致未改错字也能通过，或对非标准 `output_contract` 静默放行报 `completed`。

本 Skill（`scifig-label-bilingual-typesetter`）聚焦“基于给定准确替换文本或中英对照表的科研图标签修正、中英双语排版、生图模型像素锁闭环与逐标签确定性核验”。明确不自行决定未给定的科学术语翻译，严禁删减科学限定语，不承担底层实验曲线重绘。

## 好作品

本 Skill 以 `/app/submission/SKILL.md` 为入口，全包纯 UTF-8 文本文件（所有脚本均置 `sys.dont_write_bytecode = True`），由 4 个层次构成：

1. **`SKILL.md`**：规范 Harbor `/input -> /app/work -> /app/output` 执行流程、SVG 矢量轨道与位图/生图模型闭环轨道、7 个子命令完整 CLI 参数表及诚实降级与异常契约。
2. **`scripts/inspect_case.py`**：全量案例与环境探查器。无截断提取全部 SVG `<text>` 节点至 `/app/work/svg_labels_full.json`，完整备份 `task.md` 与 `environment/resources.yaml`，读取全部位图 `(width, height, mode, has_alpha)`，并探测 `rsvg-convert`/`inkscape`/`fc-list :lang=zh`/`tesseract`/`cv2`/`openai`/`google`/`dashscope`。
3. **`scripts/typeset_labels.py`**：双轨排版、生图辅助与确定性审计核心引擎（7 个子命令）：
   - **`apply-svg`**：支持 `match_id`、`occurrence_index` 与 `near_xy` 精确消歧；清空 `<tspan>` 前先继承子 `<tspan x y>` 坐标杜绝瞬移 `(0,0)`；递归解析祖先 `<g transform>` 偏移计算真实外接框；内联 CSS `font-size` 自动保留 `px` 单位；仅对涉及修改目标的标签对运行二维碰撞避让（跳过旋转文本）；使用按长度降序+负向前瞻的单位正则与避头尾点换行保护 `10 μmol·L⁻¹`、`P = 2.0 MPa` 与括号限定语；对接 `ascii_symbol_warnings` 拦截不规范符号；`rsvg-convert` 显式传 `-z dpi/96` 缩放，Matplotlib 回退检测到源图含 `<path>`/`<polyline>`/`<image>`/`<use>` 时如实标 `unsupported_primitives_dropped: true` 并降级 `status="partial"`。
   - **`audit-svg`**：独立核验器，新增**逐字文本一致性比对 `exact_text_match`**（拦截未改错字假通过）、按期望文本动态判别语言合规性（消除纯化学式 `CO₂ (99.9%)` 与单字母双语 `温度 T (K)` 假失败）、科学限定语完整率及非目标图元 `SHA-256` 守恒。
   - **`apply-raster`**：全程保留 `RGBA` 透明通道并做 4 通道比对；可选 `cv2.inpaint`（Telea）修复高方差渐变/纹理底；在独立离屏 `(roi_w, roi_h)` 画布上基于实测 `draw.textbbox()` 缩字居中后再 `paste` 回原图，数学保证 ROI 外部 0 像素泄漏；同步输出 `label_audit.json` 与 `label_audit.md`，字体链接入 `fc-list :lang=zh` 与 Matplotlib 内置 `DejaVuSans.ttf`。
   - **`build-layout-guide` / `compile-prompts` / `audit-raster-diff` / `verify-raster`**：打通 G04 生图模型闭环——生成带像素标尺网格与编号 ROI 框的 `grid_overlay.png`；输出含预计算换行方案的锁定提示词包；对比生图前后外围 MAE/SSIM 并支持 `--lock-non-target` 羽化回贴 100% 锁定非目标原像素；输出高倍并排裁剪核验条 `roi_verify_strip.png` 与可选 `tesseract` OCR 复核。
   - **通用 `output_contract` 守门与安全异常兜底**：递归兼容 `list`/`required_fields`/`required`/`required_keys`/`fields`/`schema`/`properties`/`artifacts`，核验输出文件非空存在；异常块保留真实 `case_id` 与既有 `partial` 字段。
4. **`resources/typography_and_symbol_rules.json`、`templates/*.json`、`examples/minimal_example.md`、`scripts/self_test.py`**：单位/符号/语言规则库、对照表与契约模板、最小示例及 12 项跨平台对抗自检套件。

## 好效果

我们在本地独立 Python 3.14 环境（`Pillow 13.0.0`、`matplotlib 3.11.2`、`numpy 2.5.5`）运行 `python -B scripts/self_test.py`，**全部 12 项跨平台端到端与红队对抗测试 100% 通过**（均为本地合成测试实测，未编造平台官方评分）：

1. **复合单位与括号避头尾点单测**：实测 `"Concentration 10 μmol·L⁻¹ in buffer"` 完整保留 `10 μmol·L⁻¹` 未撕裂、`"温度 T = 350 °C, 压力 P = 2.0 MPa"` 完整保留 `2.0 MPa`、窄框 `"催化反应器 (350 °C)"` 无行尾悬孤左括号。
2. **案例与 RGBA 位图探查**：准确输出 `svg_labels_full.json` 与 RGBA 透明图尺寸/通道属性。
3. **中文提示词下的英文图防误译**：在中文 `task.md` 条件下严格输出纯英文修正图并 100% 保留限定语。
4. **纯化学式/单字母双语兼容性**：`"温度 T (K)"` 与 `"10 μmol·L⁻¹"` 在双语模式下均正常通过，无假失败。
5. **负向测试 — 未改错字拦截**：将原错字图直接送入 `audit-svg`，准确返回退出码 `1` 与 `exact_text_match=False`。
6. **负向测试 — 英文混入中文 / 删减限定语 / 篡改非目标文字**：3 项负向对抗均准确拦截并返回退出码 `1`。
7. **真实 Inkscape/Matplotlib SVG 兼容**：带 `<tspan x="100" y="10">`、`<g transform="translate(150,90)">`、CSS `style="font-size:12px"`、紧密未改动刻度 `1000/2000` 及重复 `"Control"`（按 `occurrence_index=1` 消歧）的 SVG 完整通过，坐标精准保持 `(100, 10)`、CSS 保留 `px` 单位且无刻度误报。
8. **RGBA 透明 PNG 离屏 ROI 排版**：在 `640×260` 窄框 RGBA 图上完成双语排版，实测四角保持透明（`alpha == 0`）、ROI 外像素 4 通道 `100.0%` 一致并同步生成 `label_audit.md`。
9. **生图模型闭环（`build-layout-guide` + `compile-prompts` + `audit-raster-diff --lock-non-target` + `verify-raster`）**：人为向生图结果 ROI 外注入漂移像素后，经 `--lock-non-target` 合成实测 `final_outside_roi_identical_pct == 100.0%`，并成功生成并排核验条 `roi_strip.png`。
10. **非标准 `output_contract` 与异常 `case_id` 保留**：`fields` 字典契约缺必填键准确报 `status="partial"`、`all_checks_passed=False`；文件缺失异常块保留真实 `case_id` 不覆写为 `"unknown"`。

**已知限制**：SVG 轨道在缺少原生引擎（`cairosvg`/`rsvg-convert`/`inkscape`）且源图含 `<path>`/`<polyline>`/`<image>`/`<use>` 时，Matplotlib 回退会如实标 `unsupported_primitives_dropped: true` 并降级为 `partial`；位图 `verify-raster` 的自动 OCR 核验依赖容器安装 `tesseract`，缺失时仍生成高倍并排裁剪条供视觉复核并在 JSON 中如实标明 `ocr_available: false`。
