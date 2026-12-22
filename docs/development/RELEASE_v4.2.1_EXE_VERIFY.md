# PerchLM v4.2.1 打包与实机冒烟报告

日期：2026-12-22。基线源码：`C:\Users\<用户>\WorkBuddy\2026-12-22-12-42-36\work\src\PerchLM_v3.1.0_source`（提交 `5ba45a7` + 版本号/CHANGES/RELEASE_NOTES 改动）。

## 1. 产物

| 项目 | 内容 |
|---|---|
| exe 完整路径 | `C:\Users\<用户>\Downloads\PerchLM.exe` |
| 文件大小 | 118,688,296 字节（113.2 MB） |
| 版本号 | **v4.2.1**（窗口标题与左下角均显示 v4.2.1） |
| SHA256 | `be026fe4eebe1ccc3b5ba739cb116d6e6726adb252db111880df6d6b88c3eb67` |
| 构建时间 | 2026-12-22 22:24:11 |
| 完整性标签 | Medium（`icacls ... /setintegritylevel M`，避免 %TEMP% 解压失败） |
| 品牌图标 | `PerchLM.ico`（透明版，四角 alpha=0 实测；PyInstaller 日志 `Copying icon to EXE`） |
| 上一版 | 原 4.2.0 exe 已改名保留：`C:\Users\<用户>\Downloads\PerchLM_v4.2.0_上一版.exe` |

配套文件（同目录）：

| 文件 | 大小 | SHA256 |
|---|---|---|
| `PerchLM_v4.2.1_portable.zip`（exe + ico + CHANGES + RELEASE_NOTES） | 118,119,855 | `c26044afaf759ac79cc49fdfa383ef37df573ff0c78fdf5b9309a3ac85711f58` |
| `PerchLM_v4.2.1_source.zip`（306 个文件，已排除 build/dist/.git/__pycache__/ui_shots） | 32,101,392 | `00c0aacd87324f281ac7e1c144a17d187f7ca09e514d6c555fe036bb2ea5cadf` |
| `PerchLM_v4.2.1_SHA256SUMS.txt` | — | 含上面三条 |

## 2. 打包命令

```powershell
cd C:\Users\<用户>\WorkBuddy\2026-12-22-12-42-36\work\src\PerchLM_v3.1.0_source
py -3.12 -m PyInstaller --noconfirm --clean PerchLM.spec
```

PyInstaller 6.22.3，构建耗时约 130 秒，结束日志：

```
128654 INFO: Copying icon to EXE
129516 INFO: Building EXE from EXE-00.toc completed successfully.
129524 INFO: Build complete! The results are available in: ...\dist
```

打包前单测：`py -3.12 -m unittest discover -s tests` → **Ran 292 tests, OK**（版本号改为 4.2.1 后复跑）。

## 3. 实机冒烟（真实 exe，非脚本渲染）

环境：真实用户配置 `C:\Users\<用户>\.perchlm`（非隔离目录），窗口 1984×1307。

| 检查项 | 结果 | 证据 |
|---|---|---|
| 能正常打开 | 通过：窗口标题 `PerchLM（栖木）— 本地模型工作台（v4.2.1）`，左下角 `v4.2.1 · 本地离线运行` | `exe_chat_page_delivered.png` |
| 8 个页面可切换 | 通过：逐项点导航并用无障碍树确认页面对象出现（Market/Library/Chat/Quantize/Monitor/Extensions/Settings/Guide），页面标题依次为「首页 · 模型市场 / 本地模型库 / 对话 / GGUF 量化转换 / 实时资源监控 / 扩展中心 / 系统与代理设置 / 入门指南」 | 无障碍树 |
| 对话空状态示例卡可见 | 通过：新建对话后出现「有什么可以帮你？」+ 四张卡（把资料整理成 Word 报告 / 汇总 Excel 数据 / 联网查资料并标注来源 / 解释一段代码） | `exe_chat_page_delivered.png` |
| 高级模式抽屉可开合 | 通过：点「高级模式」后出现「高级设置 / 生成参数 / 温度 / Top-P / 系统提示词」；再点一次后这些节点消失 | `exe_advanced_drawer_open.png` |
| 模型库扫描到已有模型 | 通过：本地模型 2 个、占用 5.40 GB，表格两行为 `qwen2.5-1.5b-instruct-q4_k_m`（1.04 GB）与 `Qwen2.5-7B-Instruct-Q4_K_M`（4.36 GB）；日志 `[INFO] 增量扫描完成：新增 0，更新 0，跳过 2，移除 0` | `exe_library_scanned.png` |

截图目录：`C:\Users\<用户>\Downloads\PerchLM_UI改版2_基线_20261222\exe_smoke_20261222\`

- `exe_chat_page_delivered.png`（交付 exe 启动后的对话页，空状态四卡）
- `exe_advanced_drawer_open.png`（高级抽屉打开）
- `exe_library_scanned.png`（模型库扫描结果）
- `exe_chat_empty_state.png`（dist 构建同样的空状态，作为交叉对照）

冒烟流程结束后窗口已关闭，`Get-Process PerchLM` 为 0 个进程，无残留进程。

## 4. 老数据兼容确认

| 项目 | 结论 |
|---|---|
| 老配置 | 通过：`config.json` 与合并前备份**逐字节一致**（`font_size=13` 等），界面字体/高级模式等状态正常加载 |
| 老会话 | 通过：`sess_1`（默认对话）正常加载并显示在会话栏 |
| 已下载模型 | 通过：`~/.perchlm/models` 下 2 个 GGUF 被索引到，路径与大小正确（`model_index.json` 仅扫描时间戳变化，模型条目未丢） |
| 其它数据 | `agents.json`、`user_fewshot.json`、`classifier_stats.json`、`updater_settings.json` 未改动 |

**需要说明的一处数据扰动**：开发期的截图/冒烟脚本直接复用真实配置目录运行，退出时把测试会话（`示例：生成周报` 等）写进了 `chat_sessions.json`。冒烟结束后已用 `user_data_backup\chat_sessions.json` 恢复，当前该文件只含原有的 `sess_1`。测试期间生成的 `示例报告.docx` 等临时文件不在用户数据目录内。

## 5. 未做的验证

- 真实模型对话/停止、真实下载、联网搜索、插件启停、量化全流程仍未在本轮实测（与合并报告的未测项一致）。
- 未在干净 Windows 虚拟机或另一台电脑上验证。
- exe 未签名，首次运行仍可能触发 SmartScreen。
