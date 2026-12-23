# PerchLM v4.2.4 变更说明：四问题修复（实机验收版）

日期：2026-12-23。基线 v4.2.2。本版只改 UI/接线与数据标记写回，不改后端执行、验收、推理语义；未改硬件判定、-ngl、下载逻辑。

## 1. 失败卡三按钮无响应
- 根因：Kit 卡片发出的 `QUrl("retry_same:1")` 没有 `//`，Qt 解析为 `scheme()==""`、`path()=="retry_same:1"`、`toString()==""`，`_on_chat_anchor_clicked` 的所有分支静默落空；文件卡 `openfile:/openfolder:` 同病。
- 修复：入口从 `path()` 中 `partition(":")` 还原 scheme/path（chat_page.py `_on_chat_anchor_clicked`）。
- 行为：「查看运行详情」展开 + `scrollToAnchor("rundetails-{idx}")`；「原样重试」取上一轮 user 原文走 `_on_send`；「简化重试」`_simplify_retry_prompt()` 缩短篇幅（200 字以内）、改成文字稿、不生成文件/不调工具，并沿用关闭双模型/深度思考，新用户气泡与状态栏明示；执行中 `_build_kit_cards` 将失败卡 `setEnabled(False)`；只给最后一条助手消息建卡，重建前 `_clear_kit_cards`。

## 2. 运行详情暴露内部信息 / 不渲染 Markdown
- `render_run_details_html()`：`sanitize_visible_text`（去结束原因/暂存路径行、绝对路径→文件名）→ 英文状态词按 `STATUS_LABELS` 换中文 → `markdown_lite.to_html`。
- 失败卡 reason 与高级模式消息区 `warning_html` 统一走 `humanize_visible_text()`（原实现高级模式不做中文化）。
- 「复制运行详情」仍复制原始 `content`（未清洗）。

## 3. 高级抽屉温度数值框被裁
- 显示抽屉后 `QTimer.singleShot(0, _reset_drawer_scroll)`：抽屉内 `QScrollArea` 滚回 0，并清掉温度/Top-P 焦点。不改 Kit 布局与数值。

## 4. 文件交付缺少用户交互
- 数据通路：`_AgentWorker` 完成后从 `orch.manifest["commit"]["committed"]` + `workspace_dir` 得到正式路径写 `result.committed_files`；`_on_collab_done` 在 `completed` 时用 `attach_committed_files()` 补/改 `【已生成文件】` 标记（长文暂存路径按文件名换为正式路径）。
- 自动导出：`_auto_export_message` 生成 docx 成功后把 `【已生成文件】<真实路径>` 写回消息、保存会话并重绘。
- Kit 文件卡扩展 `FileResultCardEx`（不改 components.py）：主体左键/「打开文件」→ 系统默认应用；「打开所在文件夹」/下拉「打开文件位置」→ `reveal_in_explorer()`（`explorer /select`）；下拉「选择应用打开…」→ `open_with_dialog()`（`rundll32 shell32.dll,OpenAs_RunDLL`）。
- `_build_kit_cards`：去掉 `[:2]` 截断（多文件各一张卡）；失败/未提交轮次不出文件卡；简洁模式照常显示。
- 文件缺失：点击提示「文件已不在原位置」。

## 5. 抽屉「文件输出」映射与持久化
- `_on_kit_param("file_output")` 原按 index 1/0 映射，实际 `auto_file_cb` 顺序是 0=自动识别(auto)、1=只显示文字("")、2=docx、3=pptx → “自动生成 Word/PPT/报告”落到只显示文字。改为按 itemData 逐项匹配，并把选择写回当前会话 `_apply_ui_to_session` + 保存。
- `_sync_ui_from_session` 的 `findData("")` 改为逐项匹配（Qt 的 findData("") 会误中第 0 项）。

## 6. 测试
- 新增 `tests/test_v422_fix_regressions.py`（URL scheme 7 条、详情清洗+复制源+高级警告 3 条、文件卡数据通路/多文件/失败不出卡/执行中置灰/标记补齐等 7 条、抽屉滚动 1 条、抽屉文件输出映射 2 条，共 20 条）。
- `QT_QPA_PLATFORM=offscreen py -3.12 -m unittest discover -s tests` → **Ran 312 tests … OK**（v4.2.2 为 292）。

## 7. 实机验证口径（如实）
- 已实机：Qwen2.5-7B-Instruct 单轮对话回复「好。」（36.2 tok/s）；失败卡查看详情/原样重试真重跑/简化重试真重跑；模型选择器展开+键盘切换 1.5B/7B；简洁模式无高级控件泄漏；自动生成 Word 真实落盘 + Kit 文件卡显示 + 重开后文件卡仍在 + 点打开文件真实启动 WINWORD。
- 未逐项复测：联网问答、知识库问答、双模型协作、双模型并排、会话导出/导入、最小模型下载、量化、插件启停、断网/删文件异常路径（沿用 v4.2.2 验收口径）；高级抽屉 1280/1920 两档宽度截图未补拍；下拉「打开文件位置」「选择应用打开…」未取到最终动作截图；「打开所在文件夹」实机开到了 `Documents` 选中旧示例文件（待查缺陷）。
