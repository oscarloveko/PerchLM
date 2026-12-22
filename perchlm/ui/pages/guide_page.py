"""入门指南：小白快速上手 + 每个功能的详细说明（UI 骨架统一走 UI Kit）。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QTabWidget, QTextBrowser, QToolButton, QVBoxLayout, QWidget


QUICK_GUIDE_HTML = """
<h1>PerchLM 新手快速上手</h1>
<p>一句话：<b>先下载并启动模型 → 在对话页提问 → 按需要勾选联网、知识库、协作或项目模式。</b></p>
<h2>第一次用，只做这 4 步</h2>
<ol>
  <li><b>首页 · 模型市场</b>：下载一个 GGUF 模型。第一次下载后，本机可以离线用。</li>
  <li><b>本地模型库</b>：找到刚下载的模型，点启动。等状态变成“已就绪”。8GB 显卡建议先用 Qwen2.5-7B Q4_K_M 或 1.5B。</li>
  <li><b>对话与双模型对比</b>：在单模型对话输入问题，点发送。先确认能正常聊天。</li>
  <li><b>要查最新/外部信息</b>：勾选输入区上方的“联网搜索”，再提问。</li>
</ol>
<h2>我想做……去哪一页？</h2>
<table cellspacing="0" cellpadding="6" width="100%">
  <tr><th align="left">我想做什么</th><th align="left">用哪里</th></tr>
  <tr><td>下载 / 换模型</td><td>首页 · 模型市场；本地模型库</td></tr>
  <tr><td>正常聊天</td><td>对话与双模型对比 → 单模型对话</td></tr>
  <tr><td>问本地文档里的内容</td><td>扩展中心 → 知识库/RAG 导入；对话页勾“本地知识库”</td></tr>
  <tr><td>查最新天气/新闻/事实</td><td>对话页勾“联网搜索”（联网默认先搜）</td></tr>
  <tr><td>让另一个本地模型复核/分工</td><td>对话页勾“双模型协作”，选子模型和角色</td></tr>
  <tr><td>同一问题看两个模型怎么答</td><td>对话页切“双模型并排对比”</td></tr>
  <tr><td>让模型写 Word 报告 / PPT 文件</td><td>选择“文件输出”为 Word 或 PPT 后发送；或回答下面点“生成 Word / PPT / 文件”</td></tr>
  <tr><td>让模型写代码、跑测试、做项目</td><td>对话页勾“本地项目模式”，选工作区；可以和双模型协作同时开</td></tr>
  <tr><td>把模型变小</td><td>GGUF 量化转换</td></tr>
  <tr><td>看显存、速度、缓存命中</td><td>实时资源监控；对话页的推理统计</td></tr>
  <tr><td>装插件 / 连 MCP</td><td>扩展中心 → 插件 / MCP</td></tr>
  <tr><td>换端口、代理、API Key、字体</td><td>系统与代理设置</td></tr>
</table>
<h2>起步时最容易踩的 5 个坑</h2>
<ul>
  <li><b>模型没启动就聊天</b>：先去本地模型库启动，看到“模型已就绪”再回对话页。</li>
  <li><b>以为勾了“联网搜索”就一定有答案</b>：搜索是外部网站；搜不到相关结果时，回答会明确说没有可靠资料，不会瞎编。</li>
  <li><b>双模型协作没看到子模型</b>：回答下面如果显示“实际委派 0 次”，说明主模型没调用子模型。把任务写明确（“先让子模型查/复核，再回答”），或换更强的主模型。</li>
  <li><b>项目模式让模型写文件</b>：只会在你选的工作区里读写；重要文件夹先备份。默认工作区是 <code>~/.perchlm/projects/local_workspace</code>。</li>
  <li><b>7B/1.5B 能力有限</b>：会写小脚本和简单报告/PPT，但复杂项目不如云端大模型；不按要求调工具时看聊天里的工具记录。</li>
</ul>
"""


DETAILED_GUIDE_HTML = """
<h1>PerchLM 详细功能指南</h1>
<p>PerchLM（栖木）是本地离线优先的本地模型工作台：模型文件、对话、知识库都保存在本机；只有你主动使用联网搜索/下载等功能时才访问网络。</p>
<h2>一、首页 · 模型市场</h2>
<ul>
  <li>下载 GGUF 模型；首次下载需要联网，下载后可离线使用。</li>
  <li>显示硬件推荐（模型大小/量化等级）、下载队列、分片下载进度；支持 Hugging Face / 魔搭等来源和镜像测速。</li>
  <li>模型文件默认保存在 <code>~/.perchlm/models</code>。模型权重不在 exe 内。</li>
</ul>
<h2>二、本地模型库</h2>
<ul>
  <li>扫描已下载模型，选择模型并启动本地推理服务（llama.cpp 的 llama-server 后端）。</li>
  <li>可查看/切换模型、启动/停止、查看服务状态与端口；对话页会使用这里的当前模型。</li>
  <li>启动完成后对话页模型状态变成“已就绪”，再发送提问。</li>
</ul>
<h2>三、对话与双模型对比</h2>
<h3>3.1 单模型对话</h3>
<ul>
  <li><b>对话</b>：选择模型后提问；支持流式输出、停止生成、多会话、导出 MD/TXT、备份/导入全部对话。</li>
  <li><b>场景提示词 / 系统提示词 / 采样参数</b>：右侧可以改场景模板、温度、Top-P、最大长度等；新手先保持默认。</li>
  <li><b>上传文件</b>：支持文本/代码/PDF 附件；图片需要视觉模型并配置 mmproj。</li>
  <li><b>联网搜索</b>：勾上后默认会先检索（本地豁免项除外：纯问候、代码、翻译、数学、写作、问本机时间等）；可点“联网判断优化”查看/评测检索判别。</li>
  <li><b>本地知识库</b>：把导入的文档检索结果作为来源附到问题里，需要先在扩展中心导入文档。</li>
  <li><b>深度思考</b>：普通模型先单独思考再回答；推理模型（QwQ、Qwen3 等）会显示原生思考。</li>
  <li><b>推理统计</b>：每条回答底部显示缓存命中、生成 token 和速度；输入区上方显示本轮统计。</li>
  <li><b>保存回答</b>：每条助手回答底部有“📄 生成 Word / PPT / 文件”，可以把这条回答生成 Word、PPT、Markdown、TXT。</li>
</ul>
<h3>3.2 双模型协作（对话内，实验）</h3>
<ul>
  <li>勾选输入区上方的“双模型协作”，在“子模型”里选另一个本地 GGUF 文本模型，在“角色”选通用助手/资料检索员/复核员，然后发送。</li>
  <li>子模型会自动在空闲端口启动（CPU、2048 上下文），任务结束自动关闭；主模型仍是当前对话模型。</li>
  <li>聊天回答里会完整显示：搜索判断、可用工具、主模型步骤、主模型→子模型任务、子模型步骤/返回、最终回答。</li>
  <li>如果主模型没有实际委派子模型，会显示警告和“实际委派 0 次”。主模型提示中会要求目标提到子模型时先调用 delegate_task，但不是每个本地模型都稳定遵守。</li>
  <li>可与“本地项目模式”同时勾选：主/子模型负责规划、复核，工作区工具负责实际写文件、运行、生成 PPT。</li>
</ul>
<h3>3.3 双模型并排对比</h3>
<ul>
  <li>左侧是当前对话模型；右侧从本地模型下拉框选另一个本地文本模型。点“双向并发对比”会自动启动右侧模型并并排流式回答。</li>
  <li>勾选“联网搜索”时只搜索一次，把同一份来源上下文交给两个模型，方便比较它们对同一问题的不同回答。</li>
  <li>“高级：手动接口”保留两个 OpenAI 兼容 endpoint 的旧方式。</li>
  <li>对比是“同一问题各自回答”，不是两个模型互相协作；互相协作请用上一条。</li>
</ul>
<h3>3.4 文件输出：Word 报告 / PPT 演示（v2.6.0）</h3>
<ul>
  <li>输入区上方“文件输出”下拉框：默认“自动识别（说 Word / PPT 就生成）”，也可以手动选“只显示文字” / Word 报告 (.docx) / PPT 演示 (.pptx)。看到“word/报告/总结/方案/文档”自动出 Word，看到“ppt/幻灯片/演示文稿”自动出 PPT。</li>
  <li>选择 Word/PPT 后，发送时会给模型附加对应格式要求；回答完成后本地排版并自动保存到 <code>~/.perchlm/exports</code>，弹窗可直接打开文件/文件夹。</li>
  <li>PPT 按 Markdown 标题分页；建议让模型按 <code># 标题 / ## 第1页：标题 / - 要点</code> 输出。无标题长段落也会自动拆页。</li>
  <li>模型写内容，PerchLM 负责 Office 排版；生成的是可编辑的 .docx/.pptx，不是 PowerPoint 动画模板。</li>
</ul>
<h3>3.5 本地项目模式（实验，v2.7.0）</h3>
<ul>
  <li>勾选“本地项目模式（实验）”，选择工作区（默认 <code>~/.perchlm/projects/local_workspace</code>），然后描述任务。</li>
  <li>模型可用工具：<code>list_workspace</code>、<code>read_file</code>、<code>write_file</code>（覆盖前备份）、<code>run_python_file</code>（运行工作区 .py 并读退出码/输出）、<code>make_presentation</code>（直接生成 .pptx）、<code>make_document</code>（.docx/.md/.txt）。</li>
  <li>例：“在工作区创建 hello.py，运行测试，然后做一份介绍它的 PPT。”聊天里会显示真实工具调用与文件结果，工作区会出现真实文件。</li>
  <li>文件访问只允许工作区内（拒绝 ../ 逃逸）；只允许运行工作区里的 .py，不执行任意 shell 命令。覆盖前自动备份到 <code>.perchlm_backups</code>。</li>
  <li>安全提醒：这不是完整沙箱，模型脚本使用当前 Windows 用户权限；只在可信/已备份文件夹使用。</li>
  <li><code>run_python_file</code> 需要本机 PATH 里有 Python（python/python3/py）。没有 Python 的电脑仍可写文件、生成 PPT/Word，但无法运行 .py 测试。</li>
</ul>
<h3>3.6 联网搜索的实现与限制</h3>
<ul>
  <li>联网搜索是“让模型看网页结果并总结”，不是模型拥有联网记忆。搜索会返回结果标题、链接、摘要，并抓取前两条网页摘录做上下文。</li>
  <li>搜索源：SearXNG（可选）→ 头条搜索 → 360 网页 → 百度 → Bing RSS（可在设置里填 SearXNG JSON 接口作为首选）。程序会按关键词给各源结果打分，优先使用相关结果；结果受搜索引擎反爬、网络和索引质量影响。</li>
  <li>会先用检索相关性过滤；如果没有命中，现在会回退到前 3 条排名靠前的结果并标注“相关性可能较低”，让模型谨慎使用，而不是直接报“联网失败”。</li>
  <li>回答如果仍说没有可靠信息，通常是真的没有找到足够资料，不是程序死机；不要逼它编数字。</li>
</ul>
<h2>四、GGUF 量化转换</h2>
<ul>
  <li>把已有的 GGUF 模型转换成更小的量化格式（更省显存/内存，精度可能下降）。</li>
  <li>使用 llama.cpp 量化工具；需要等待，转换结果会回到本地模型库。新手如果已有 Q4_K_M 模型可不做。</li>
</ul>
<h2>五、实时资源监控</h2>
<ul>
  <li>显示 CPU、内存、GPU/显存等实时占用，以及推理速度、最近一轮缓存命中等。</li>
  <li>模型加载前后可以在这里看显存够不够；8GB 显存不建议同时开两个 7B。</li>
</ul>
<h2>六、扩展中心</h2>
<ul>
  <li><b>知识库 / RAG</b>：导入 TXT/PDF/DOCX/HTML 等文档，切块并检索；对话页勾“本地知识库”会附带命中片段和来源。可重建索引。</li>
  <li><b>插件</b>：启用本地插件工具；计算器等内置插件；插件异常会被隔离，可在页面查看错误。</li>
  <li><b>MCP</b>：连接本地/远程 MCP server；智能体只会自动调用只读工具，写操作/命令执行类需要到 MCP 页手动确认。</li>
  <li><b>双模型协作（实验）</b>：旧的独立智能体页面，提供更细的子智能体配置、工具白名单、步数/时限、手动 endpoint；普通用户直接用对话页的“双模型协作”即可。</li>
  <li><b>更新与平台</b>：检查更新、下载验证、平台信息、文档/许可证/数据目录；当前不会自动替换正在运行的 exe。</li>
</ul>
<h2>七、系统与代理设置</h2>
<ul>
  <li>下载保存目录、下载并发、全局 HTTP/HTTPS 代理、Hugging Face / 魔搭独立代理。</li>
  <li>可选 SearXNG 联网搜索 JSON 接口和 API Key。</li>
  <li>推理后端路径、默认端口、自定义 API Key、临时强模型分类兜底（默认关闭）、界面字体大小。</li>
  <li>数据目录默认 <code>~/.perchlm</code>（模型、会话、知识库、插件、配置、导出文件）。</li>
</ul>
<h2>八、常见问题与已知限制</h2>
<ul>
  <li><b>离线能用吗？</b> 模型下载完成后，对话、知识库、插件、本地 MCP 都可离线；更新/搜索/下载需要联网。</li>
  <li><b>8GB 显存怎么选？</b> 主模型 7B Q4_K_M + 子模型 1.5B；不要同时开两个 7B。</li>
  <li><b>模型不按 JSON/工具协议？</b> 7B/1.5B 不一定稳定；看聊天里的“实际委派 0 次”或工具调用记录。项目模式复杂多文件建议 14B/32B 以上。</li>
  <li><b>生成 PPT 不好看/不分页？</b> 在问题里要求按幻灯片大纲；生成后在 PowerPoint/WPS 里继续改主题/动画。</li>
  <li><b>许可证/风险？</b> 本地模型权重由模型发布方授权；项目模式代码有执行风险；请看发布说明和许可证目录。</li>
</ul>
<p>本指南随 PerchLM v3.1.0 更新。更完整的用户手册见 docs/user/README.md。</p>
"""


class GuidePage(QWidget):
    """左侧“入门指南”页面。"""

    STEPS = (
        ("download", "下载模型", "到「模型市场」挑一个能跑的 GGUF 模型下载到本地。", 0),
        ("hardware", "硬件体检", "首页顶部会给出本机推荐范围；模型库可看显存与 -ngl 计划。", 1),
        ("chat", "第一次对话", "在「对话」里选模型、输入问题；慢就往小模型或更短上下文退。", 2),
        ("file", "生成文件并验收", "让它写报告/表格，结果卡能直接打开文件与所在文件夹。", 2),
    )
    FAQ = (
        ("SmartScreen 拦截怎么办？", "点「更多信息 → 仍要运行」。exe 未做代码签名；只从本仓库 Releases 下载并核对 SHA256SUMS。"),
        ("显存不足怎么办？", "先降上下文、换更小的量化档或小模型；启动失败时程序会按 100%→75%→50%→CPU 自动降层并提示。"),
        ("下载失败怎么办？", "检查代理与磁盘空间；在下载队列里点重试或暂停后续传，失败原因会给中文提示。"),
        ("模型跑得慢怎么办？", "看「实时资源监控」的显存与生成速度；优先全量卸载、减少并发程序，必要时换更小模型。"),
    )

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        from perchlm.ui import kit_ui as components
        from perchlm.ui.components import GuideSteps
        from perchlm.ui.theme import T

        self._status_provider = None
        self._nav_callback = None
        # Kit qss 没覆盖 QTabWidget / QToolButton / QTextBrowser 的页内样式，这里按 token 补。
        self.setStyleSheet(self._page_qss())

        layout = QVBoxLayout(self)
        layout.setContentsMargins(*components.page_margins())
        layout.setSpacing(14)
        layout.addWidget(components.PageHeader(
            "入门指南",
            "先看简明版快速跑通，再看详细版了解每个功能；对照左侧导航即可开始。",
        ))

        # 四步上手：Kit GuideSteps（主窗口会用真实状态推进到第几步）
        steps_card = components.Card("四步上手", "按顺序做完就能跑通；进度会按主窗口的真实状态自动推进。")
        self.guide_steps = GuideSteps([
            ("下载模型", "到「模型市场」下载一个能跑的 GGUF 模型"),
            ("硬件体检", "看首页推荐范围与模型库的显存 / -ngl 计划"),
            ("第一次对话", "在「对话」选模型、提问；慢就换小模型或短上下文"),
            ("生成文件并验收", "让它写报告，结果卡可直接打开文件"),
        ])
        steps_card.add(self.guide_steps)
        layout.addWidget(steps_card)

        # 简明版 / 详细版：两个 QTextBrowser 共用一套 Kit 富文本样式
        self.tabs = QTabWidget()
        self.quick_browser = self._make_browser(QUICK_GUIDE_HTML)
        self.detailed_browser = self._make_browser(DETAILED_GUIDE_HTML)
        self.tabs.addTab(self.quick_browser, "简明版：小白快速上手")
        self.tabs.addTab(self.detailed_browser, "详细版：每个功能的作用")
        # 小窗口时保证正文至少有一屏可读；再放不下就由页面整体滚动。
        self.tabs.setMinimumHeight(220)
        layout.addWidget(self.tabs, stretch=1)

        # 常见问题：折叠条目放在一张 Card 里，标题/正文走 Kit 文字层级
        faq_card = components.Card("常见问题", "点开问题看答案；已知限制在「详细版」最后一节。")
        for question, answer in self.FAQ:
            toggle = QToolButton()
            toggle.setText(question)
            toggle.setCheckable(True)
            toggle.setObjectName("FaqToggle")
            toggle.setCursor(Qt.CursorShape.PointingHandCursor)
            toggle.setStyleSheet(
                f"QToolButton#FaqToggle{{background:transparent;border:none;color:{T.text};"
                f"padding:6px 2px;font-size:13px;font-weight:600;text-align:left;}}"
                f"QToolButton#FaqToggle:hover{{color:{T.accent};}}"
                f"QToolButton#FaqToggle:checked{{color:{T.accent};}}"
            )
            answer_lbl = components.label(answer, kind="Hint", wrap=True)
            answer_lbl.setContentsMargins(14, 0, 0, 6)
            answer_lbl.setVisible(False)
            toggle.toggled.connect(answer_lbl.setVisible)
            faq_card.add(toggle)
            faq_card.add(answer_lbl)
        layout.addWidget(faq_card)

    # ------------------------------------------------------------ Kit 骨架零件
    def _page_qss(self) -> str:
        """补 Kit qss 缺的控件：页签（Segmented 观感）与富文本页（GuideView）。"""
        from perchlm.ui.theme import T

        return f"""
QTabWidget::pane {{ border:none; background:transparent; }}
QTabBar {{ background:transparent; }}
QTabBar::tab {{ background:transparent; color:{T.text2}; border:1px solid transparent;
  border-radius:{T.radius_sm}px; padding:5px 14px; margin:0 4px 8px 0; min-height:28px; }}
QTabBar::tab:hover {{ color:{T.text}; background:{T.raised}; }}
QTabBar::tab:selected {{ background:{T.raised2}; color:{T.text}; }}
QTextBrowser#GuideView {{ background:{T.panel}; border:1px solid {T.border_soft};
  border-radius:{T.radius}px; color:{T.text2}; }}
"""

    def _rich_text_qss(self) -> str:
        """QTextBrowser 内部文档的样式表：Qt 只认元素选择器，颜色全部取 token。

        注意 Qt 富文本的 `font-size` 只接受 pt（px 会被忽略），所以字号按 token 的 px 折算成 pt。
        """
        from perchlm.ui.theme import T

        return f"""
h1 {{ color:{T.text}; font-size:15pt; font-weight:600; }}
h2 {{ color:{T.text}; font-size:11pt; font-weight:600; }}
h3 {{ color:{T.accent}; font-size:10pt; font-weight:600; }}
p {{ color:{T.text2}; margin-top:6px; margin-bottom:6px; }}
li {{ color:{T.text2}; }}
b, strong {{ color:{T.text}; }}
code {{ color:{T.accent}; }}
a {{ color:{T.accent}; }}
table {{ border:1px solid {T.border}; }}
th {{ color:{T.text}; border:1px solid {T.border}; }}
td {{ color:{T.text2}; border:1px solid {T.border}; }}
"""

    def _make_browser(self, html_text: str) -> QTextBrowser:
        """深色主题下的富文本页：文档样式表 + 内边距都走 Kit token。"""
        browser = QTextBrowser()
        browser.setObjectName("GuideView")
        browser.setOpenExternalLinks(False)
        document = browser.document()
        document.setDefaultStyleSheet(self._rich_text_qss())
        document.setDocumentMargin(16)
        browser.setHtml(html_text)
        return browser

    def set_status_provider(self, provider) -> None:
        """主窗口注入真实状态：{models, hardware, sessions, files}。"""
        self._status_provider = provider
        self.refresh_steps()

    def set_nav_callback(self, callback) -> None:
        self._nav_callback = callback

    def _goto(self, page_index: int) -> None:
        if callable(self._nav_callback):
            self._nav_callback(page_index)

    def refresh_steps(self) -> None:
        provider = self._status_provider
        if callable(provider) and hasattr(self, "guide_steps"):
            try:
                status = provider() or {}
                done = [
                    int(status.get("models") or 0) > 0,
                    bool(status.get("hardware")),
                    int(status.get("sessions") or 0) > 0,
                    int(status.get("files") or 0) > 0,
                ]
                current = done.index(False) if False in done else len(done) - 1
                self.guide_steps.set_current(max(0, min(3, current)))
            except Exception:
                pass
            return

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self.refresh_steps()
