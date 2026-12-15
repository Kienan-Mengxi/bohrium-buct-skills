# SUBMISSION — S06｜规范导出与文件检查（`scifig-compliant-exporter`）

## 好任务

科研论文投稿阶段，Matplotlib 作图脚本在屏幕上预览正常，但按目标期刊规范导出为 **TIFF / PDF / EPS** 时极易在交付环节出错：常见故障包括使用 `bbox_inches="tight"` 导致物理宽/高偏离期刊单双栏要求、仅指定单栏宽度 `width_mm` 时未等比缩放、`make_figure()` 内调用 `plt.rcdefaults()`/`plt.style.use()` 打回 Type 3 位图字体、中文或特殊科学符号缺字渲染成豆腐块（`□□`）、`Text.bbox` 或 `imshow(alpha<1)` 透明度压平遗漏导致 PDF 残留 `/ca` 透明状态、透明底 RGBA TIFF 边缘黑字裁切漏检、EPS 灰度漏转文字颜色或缺失 CMYK 转换、以及在无 `pypdf` 环境中预检失效或产生假阳性。

本 Skill（`scifig-compliant-exporter`）面向“从给定 `make_figure()` 作图脚本与技术要求 JSON 规范导出图稿并输出真实实测 `preflight.json`”这一高频、确定性强的科研交付任务。适用范围涵盖单/双栏及单维尺寸的 TIFF（RGB/CMYK/Grayscale + LZW/Deflate/PackBits/Raw）、矢量 PDF（TrueType 字体嵌入与矢量图元保留）与矢量 EPS（RGB/Grayscale/CMYK）导出与实测预检；明确不修改原始科学数据、不重设计图稿科学内容、不以插值放大冒充原生高 DPI，也不伪造未实际执行的商业桌面软件（Illustrator/Acrobat）兼容性结论。

## 好作品

本 Skill 以包根目录 `SKILL.md` 为入口，在根目录与 `scripts/` 双路径提供完全符合题面约定的 `export_artwork.py <要求.json> <作图脚本.py> <输出目录>`：

- `SKILL.md`：定义自动探测 `SKILL_DIR` 的 Harbor `/input -> /app/work -> /app/output` 三步执行流、预算控制、异常修复与诚实性约束。
- `scripts/inspect_case.py`：读取 `/input/case.json` 与 `task.md`，自动识别技术要求 JSON、含 `make_figure()` 的作图脚本及容器内可用 Python/CLI 工具，落盘 `/app/work/case_manifest.json` 与初始 `/app/output/result.json`。
- `export_artwork.py` & `scripts/export_artwork.py`：**核心规范导出引擎**。
  - **严格尺寸与闭环防裁切**：支持 2D（`width_mm × height_mm`）与 1D（仅 `width_mm`/`height_mm` 等比缩放及 `max_height_mm` 限制）；在固定物理画布内通过基于 `fig.bbox_inches` 与 `tight_bbox` 的闭环比例缩放调整子图位置（兼容 `constrained_layout`、`twinx` 与外置图例），彻底杜绝边缘裁切与尺寸漂移。
  - **字体、缺字形与色彩空间加固**：在 `make_figure()` **之后**再次强制锁定 `pdf.fonttype=42`、`ps.fonttype=42`、`axes.unicode_minus=False`（防 `plt.rcdefaults()` 回退 Type 3）；支持 Serif/Sans-Serif 与 CJK/Unicode 字体自动回退，并在 `draw()`/`savefig()` 期间捕获 `Glyph ... missing from font` 警告生成真实 `no_missing_glyphs` 实测项；启动前自动设置可写 `MPLCONFIGDIR`；完整压平 `Text.bbox`、`AxesImage(alpha<1)`（真实 Alpha 合成不失真）、`Patch`/`Collection`/`Line2D` 透明度，同时保护有色子图底纹与透明叠加层；完整转换所有元素为矢量灰度（`L`），并支持 Ghostscript PDF CMYK 与确定性 EPS `setcmykcolor` 转换；审计内嵌 `AxesImage` 有效 DPI；默认将预览图写入临时目录（或 `--preview-dir /app/work`），保持 `/app/output` 零污染。
- `scripts/preflight_check.py`：**零假阳性、纯标准库可用的真实文件预检器**。
  - **纯 Python stdlib（`zlib` + 正则）PDF 解析器**：即便容器未安装 `pypdf`，依然完整解压 `/FlateDecode` 流实测 MediaBox、字体嵌入与 Type 3、`/ExtGState`（`/ca`/`/CA`/`/SMask`）、矢量算子、色彩空间、磁盘线宽与内嵌图像 XObject（安装 `pypdf` 时自动交叉核验）。
  - **透明底感知的边缘裁切检测**：对透明底 RGBA 图像直接检测边缘 Alpha 通道（`alpha > 10`），彻底修复透明底黑字裁切致盲问题。
  - 兼容带单位配置字符串（`"300 dpi"`）与嵌套字段，每项检查显式标注 `measurement_source`，严格遵循 JSON Schema `output_contract`（`required`/`properties`/`enum`）。
- `resources/journal_export_profiles.json`、`templates/result_template.json`、`examples/minimal_example.md`、`scripts/self_test.py`：期刊规范表、契约模板、示例与 9 场景回归自检套件。

## 好效果

> 说明：官方正式案例的“基础 Agent vs 加载 Skill”评测由平台 Harbor 统一执行；以下为本地 Python 3.14 科学计算环境运行 `python -B scripts/self_test.py` 的 **9 场景端到端与对抗回归实测结果（全部 PASS）**：

1. **Case 1 — 根目录 `export_artwork.py` + CMYK LZW TIFF + `"300 dpi"` + 清洁输出目录**：实测尺寸、DPI、像素数、CMYK、LZW、零透明、线宽/字号与零裁切全通（`all_pass=True`），输出目录无多余 `*_preview.png`。
2. **Case 2 — 禁用 `pypdf` 的纯标准库 PDF 预检**：在 `sys.modules["pypdf"] = None` 条件下，纯 stdlib `zlib` 解析器准确检出 MediaBox、TrueType 嵌入字体、矢量算子、RGB 色彩空间与零透明（`all_pass=True`）。
3. **Case 3 — 复杂 PDF 对抗（`plt.rcdefaults()` + `Text.bbox(alpha=0.35)` + `imshow(alpha=0.4)`）**：成功防 Type 3 回退、PDF 零残余 `/ca`、并准确记录内嵌 `AxesImage` 有效 DPI（`all_pass=True`）。
4. **Case 4 — 单维宽度约束（仅 `width_mm: 89.0`）**：自动按纵横比缩放，实测 `width_mm = 89.0 mm` 通过。
5. **Case 5 — 矢量灰度 EPS（含彩色轴标签）+ CMYK EPS**：灰度 EPS 零 `setrgbcolor` 残留；CMYK EPS 经确定性转换实测 `color_mode` 含 `CMYK` 且无 `RGB`（`all_pass=True`）。
6. **Case 6 — `constrained_layout` + 外置图例（`bbox_to_anchor=(1.05, 1)`）**：闭环位置缩放实现固定画布内零裁切（`all_pass=True`）。
7. **Case 7 — 透明底 RGBA TIFF 边缘黑字裁切负向测试**：Alpha 通道感知算法精准捕获 `clipped_edges=['top']`（`pass=False`）。
8. **Case 8 — 缺字形检测门禁**：`no_missing_glyphs` 实测生效，自动切换覆盖完整科学符号的 TrueType 字体。
9. **Case 9 — 负向诚实性测试（1 KB 不可能大小上限）**：如实报告 `all_pass=False` 与 `failed=['max_file_size_bytes']`。

**已知限制**：当容器未安装 Ghostscript（`gs`）时，矢量 PDF 的 `CMYK` 转换与 EPS 的外部光栅渲染无法执行，预检器会如实报告实际色彩空间并在 `honesty_notes` 中声明缺失工具；若作图脚本指定了系统未安装的商业字体，将自动回退至已安装的 TrueType 字体并记录在 `change_records`。
