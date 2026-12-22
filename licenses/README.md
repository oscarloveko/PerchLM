# PerchLM 第三方组件与许可证声明

本目录随 PerchLM 发布包/EXE 一起分发。`PerchLM.exe` 中包含以下第三方软件（版本为本次构建版本）：

| 组件 | 版本 | 许可证 | 本地文件 |
| :--- | :--- | :--- | :--- |
| Python | 3.12.10 | PSF-2.0 | `Python-LICENSE.txt` |
| PyInstaller | 6.22.3 | GPL-2.0-or-later，含允许打包非自由程序的 bootloader 例外 | `PyInstaller-COPYING.txt` |
| PySide6 / shiboken6 / Qt | 6.12.1 | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only OR commercial | `LGPL-3.0.txt`、`GPL-3.0.txt` |
| pypdf | 6.21.2 | BSD-3-Clause | `pypdf-LICENSE.txt` |
| psutil | 7.2.2 | BSD-3-Clause | `psutil-LICENSE.txt` |
| llama.cpp（llama-server / llama-quantize 等） | build 13435，commit 0c93da0d7 | MIT | `llama.cpp-LICENSE.txt` |
| LLVM OpenMP runtime | vendor 自带 | 见 vendor LICENSE | `LLVM-OpenMP-LICENSE.txt` |

## PySide6 / Qt 的 LGPL 提示

PySide6、shiboken6 与 Qt 库的许可证元数据为 `LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only OR commercial`。本发布依赖 LGPL-3.0 路径，因此除随包附带 `LGPL-3.0.txt` 与 `GPL-3.0.txt` 外，还应注意 LGPL 对“允许替换/重新链接库”的要求：

- 发布者应在发布页或发布包中提供 **PerchLM 的应用源码、构建脚本以及所用 PySide6/Qt 版本**，以便用户替换 Qt 库后重新构建；只分发一个单文件 exe 而不提供源码/可重链接材料，可能不符合 LGPL-3.0。本次发布对应源码包为 `PerchLM_v3.0.1_source.zip`（应与便携包一起上传；若改名/上传到 GitHub，保持该源码地址可访问并在本文件或发布页补充链接）。
- 如果无法或不愿公开应用源码，应评估购买 Qt 商业授权，或改用其他许可更宽松的 UI 依赖。
- 本地自用、EPQ 演示且不对外分发 exe 时，通常不触发这些分发义务；把二进制公开上传（GitHub Releases、个人网站）则属于分发。
- Qt 源码与许可：https://code.qt.io/cgit/qt/qtbase.git/ 、https://code.qt.io/cgit/pyside/pyside-setup.git/
- Qt 官方开源许可说明：https://www.qt.io/licensing/open-source-lgpl-obligations

**尚未收全的部分（发布前请补）**：Qt 自带第三方组件（例如 libpng、freetype、zlib、PCRE 等随库分发的组件）的逐项版权声明没有在本目录中逐条复制。它们通常位于 Qt 源码树的 `LICENSES/`、各模块 `src/3rdparty/` 的许可证文件以及 `qt_attribution.json` 中。发布前请从所用 Qt 版本的源码/安装目录收集并合并到本目录；或者直接在 Qt 商业授权下发布。

## 其他说明

- `PerchLM.exe` 中包含的 Microsoft Visual C++ 运行库（若存在）由 Microsoft 按其 Visual Studio 许可条款分发，本目录未重复收录。
- 模型权重（GGUF）**没有**打进本 exe；用户从模型来源自行下载。每个模型的许可证与使用限制由模型提供方决定，发布者应在模型介绍/下载页保留来源链接和许可证说明。
- PerchLM 应用代码本身的许可证由作者决定；在作者明确附加其他许可证之前，默认保留所有权利。第三方组件各自的许可证不因本文件而改变。
- 如发现本目录遗漏或版本不一致，请以各上游项目的正式许可证文本为准；本目录会随着依赖版本更新而更新。
