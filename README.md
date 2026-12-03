# dac-sharpen

一个面向 Codex 的图片超分与清晰还原 skill。它帮助处理低分辨率图片、模糊文字与 Logo，并提供颜色、透明边缘、局部修复、检查和交付辅助工具。

> **使用前请了解：**本仓库提供工作流程和脚本，不包含超分模型、图像生成服务、字体或图片素材。AI 重绘可能改变文字、标识与纹理；需要与可信原稿逐项核对，不能把推测细节视为原始事实。

## 能做什么

- 对照片和设备图进行超分与细节增强，尽量保留原有内容。
- 对模糊文字、Logo、院徽等进行清晰重绘，并检查字形、颜色、构图和透明边缘。
- 生成原图与处理结果的全图及局部对照、指定色区采样报告，协助人工验收。
- 比较候选字体；在明确选择确定性合成时，使用对齐贴片和蒙版修复指定局部。
- 按像素或毫米及 DPI 导出 PNG/JPEG，批量超分或导出；适合的扁平标志可生成近似 SVG。

清晰度、颜色、字形和图形准确性均需根据参考图核对。字体样张和图像生成不保证复刻官方字标；SVG 是近似描摹，不是官方矢量原稿，也不是可编辑文字。

## 环境与依赖

| 功能 | 需要 |
| --- | --- |
| 在 Codex 中使用 skill | 支持发现并使用本地 skill 的 Codex 环境 |
| 检查、合成、颜色和导出脚本 | Python 3.9+、Pillow |
| 像素边界 SVG | NumPy |
| 轮廓 SVG（可选） | OpenCV（`opencv-python-headless`） |
| 字体对比（可选） | 系统或用户提供的字体；Fontconfig 的 `fc-query` 可辅助检查字符覆盖 |
| Real-ESRGAN AI 超分与批处理（可选） | 另行安装兼容本机的 Real-ESRGAN NCNN 可执行程序、模型权重和可用的 GPU 后端 |
| AI 图像重绘与生成式纹理增强（可选） | 当前 Codex 会话中可用的内置图像生成和编辑工具 |

仓库不自动下载 Real-ESRGAN、权重或字体。请从 [Real-ESRGAN 官方仓库](https://github.com/xinntao/Real-ESRGAN)查阅对应平台的程序、模型和许可。GPU、驱动、系统和沙箱设置都可能影响能否运行。现有完整测试在 macOS、Python 3.9.6 上进行；Windows/Linux 尚未完成全面实测，部分测试使用 POSIX 可执行脚本。

脚本为避免静默损失画质，会拒绝高位深 PNG/TIFF、非 8 位或无法验证位深的 JPEG、无法确认位深的部分格式、多帧图像，以及无法安全用于 RGB 输出的色彩配置。需要处理这些源文件时请使用支持保留位深和色彩管理的工作流。

## 安装 skill

仓库中的 `dac-sharpen/` 目录包含 `SKILL.md`、`agents/`、`scripts/` 和 `references/`：

```bash
git clone https://github.com/MarkCeci/dac-sharpen.git dac-sharpen-repo
mkdir -p "${CODEX_HOME:-$HOME/.codex}/skills"
cp -R dac-sharpen-repo/dac-sharpen "${CODEX_HOME:-$HOME/.codex}/skills/dac-sharpen"
```

如果目标文件夹已经存在，请先确认并备份原有版本，避免产生嵌套目录或覆盖自己的修改。安装后重新打开 Codex，在新对话中使用 `$dac-sharpen`。也可以在支持 skill-installer 的 Codex 环境中提供仓库地址和 `dac-sharpen` 目录，请它从 GitHub 安装。

### 安装脚本依赖

在克隆仓库目录下建立隔离的 Python 环境：

```bash
cd dac-sharpen-repo
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

上面的命令适用于 macOS/Linux；Windows 可以使用 `.venv\Scripts\python.exe`。若需要轮廓 SVG，再安装可选依赖：

```bash
.venv/bin/python -m pip install opencv-python-headless
```

运行脚本时使用安装了依赖的 Python 解释器。虚拟环境本身不会自动成为 Codex 的运行环境，需要确保执行脚本时能够访问相应依赖。

### 配置 Real-ESRGAN（可选）

准备可执行文件及其 `models` 目录后，可以通过 `--exe` 和 `--models` 指定路径，或设置 `DAC_SHARPEN_REALESRGAN` 与 `DAC_SHARPEN_MODELS` 环境变量。后端检查也会尝试 PATH 和 `~/.local/share/dac-sharpen/realesrgan/`。例如：

```bash
.venv/bin/python dac-sharpen/scripts/check_backend.py \
  --exe /path/to/realesrgan-ncnn-vulkan --models /path/to/models \
  --model realesrgan-x4plus --scale 4 --smoke
```

检查脚本区分“找到文件”和“小图推理通过”；即使小图通过，也需要目视检查实际图片。模型和倍率必须匹配：`realesrgan-x4plus` 使用 4×；`realesr-animevideov3` 可使用对应的 2×、3×或 4× 权重。不要强行使用不匹配倍率。

## 使用

在支持 skill 的 Codex 会话中附上图片，例如：

```text
使用 $dac-sharpen 放大这张图并恢复细节，尽量保留文字、Logo 和原色。
```

```text
使用 $dac-sharpen 清晰重绘这个模糊院徽，逐字核对繁体字和英文，并提供原图与结果的局部对照。
```

说明使用场景、目标尺寸，以及对文字、标志、颜色和透明背景的要求，有助于选择合适的处理方式。需要完全锁定非目标区域时，应明确说明，并提供可用的原稿、已对齐贴片或字体参考。

各脚本支持 `--help`，主要工具包括：

- `inspect_restore.py`：全图、局部、浅深底对照和人工选定色区采样。
- `compare_fonts.py`：展示候选字体样张；不自动确定原始字体。
- `region_repair.py`：将已对齐贴片应用于指定区域；不自动生成贴片或识别文字。
- `color_edge.py`：局部颜色匹配及保守的孤立低透明碎点清理；不能保证修好所有彩边。
- `check_backend.py` / `batch_superres.py`：检测本地 AI 超分后端，并在代表性样张通过视觉检查后批处理。
- `export_assets.py` / `vectorize_logo.py`：按用途导出图片，或对简单扁平素材生成近似 SVG。

例如，仅生成检查材料，不修改两张输入图片：

```bash
.venv/bin/python dac-sharpen/scripts/inspect_restore.py \
  --original original.png --restored restored.png --output-dir ./inspection
```

脚本输出不能代替对内容的逐字核对。局部合成需要事先准备并对齐贴片；处理输出和报告不会覆盖已有文件。导出中的 Lanczos 缩放属于插值，不会凭空恢复真实细节。完整流程与限制见 [`dac-sharpen/SKILL.md`](dac-sharpen/SKILL.md) 和 [`precision-workflow.md`](dac-sharpen/references/precision-workflow.md)。

## 验证

```bash
.venv/bin/python -m unittest discover -s dac-sharpen/tests -v
```

测试使用合成图片和模拟后端，不需要用户图片。可选依赖或系统字体缺失时，相关测试可能跳过；Windows 下部分 POSIX 后端测试尚未验证。测试通过也不代表本机 GPU 一定可用，AI 超分还需运行上面的 `--smoke`。实际生成的文字和标志仍需人工检查。

## 许可证

本仓库以 [MIT 许可证](LICENSE)分享。外部模型、字体、图像生成服务和第三方素材不包含在本仓库中，使用时应遵循它们各自的许可和条件。
