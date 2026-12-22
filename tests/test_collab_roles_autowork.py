"""第六轮补充：任何协作角色都不需要用户手动“选对”；子模型说人话而不是 JSON；旧工作区可直接复用。"""

from __future__ import annotations

import unittest
from pathlib import Path

from perchlm.core.local_team import make_simple_subagent
from perchlm.core.tool_agent import AgentTool, LocalAgentModel

ROOT = Path(__file__).resolve().parents[1]


class TestCollabRolesAutowork(unittest.TestCase):
    def test_assistant_role_gets_web_search_when_enabled(self) -> None:
        agent = make_simple_subagent("assistant", "http://127.0.0.1:11436/v1", "key", include_web_search=True)
        # 通用助手预设 tools=[] 表示继承全部父工具（含 web_search / write_file / run_python_file）；
        # 不能塞成非空列表，否则会只剩 web_search、反而不能写项目文件。
        self.assertEqual(agent.tools, [])
        self.assertIn("web_search", agent.system_prompt)
        plain = make_simple_subagent("assistant", "http://127.0.0.1:11436/v1", "key", include_web_search=False)
        self.assertEqual(plain.tools, [])

    def test_all_roles_get_web_search_when_enabled(self) -> None:
        for role in ("researcher", "reviewer"):
            agent = make_simple_subagent(role, "http://127.0.0.1:11436/v1", "key", include_web_search=True)
            self.assertIn("web_search", agent.tools, role)
        # 通用助手 tools 为空 = 继承全部父工具（包含 web_search）。
        assistant = make_simple_subagent("assistant", "http://127.0.0.1:11436/v1", "key", include_web_search=True)
        self.assertEqual(assistant.tools, [])

    def test_researcher_without_web_keeps_kb_only(self) -> None:
        agent = make_simple_subagent("researcher", "http://127.0.0.1:11436/v1", "key")
        self.assertEqual(agent.tools, ["kb_search"])

    def test_non_strict_subagent_prompt_asks_for_natural_language(self) -> None:
        model = LocalAgentModel("http://127.0.0.1:11435/v1", "k", [], strict_json=False)
        system = model._build_model_messages([{"role": "user", "content": "复核一下"}])[0]["content"]
        self.assertIn("直接用自然语言回答", system)
        self.assertIn("不要输出 JSON", system)
        self.assertNotIn("现在只输出一个 JSON 对象", system)
        self.assertNotIn("只输出一个合法 JSON 对象，不要 Markdown", system)

    def test_strict_main_agent_keeps_json_protocol(self) -> None:
        model = LocalAgentModel("http://127.0.0.1:11435/v1", "k", [], strict_json=True)
        system = model._build_model_messages([{"role": "user", "content": "干活"}])[0]["content"]
        self.assertIn("请只输出一个合法 JSON 对象", system)
        self.assertIn("现在只输出一个 JSON 对象", system)

    def test_non_strict_with_tools_still_allows_json_tool_calls(self) -> None:
        tool = AgentTool("web_search", "搜索", {"type": "object"}, lambda _a: {"ok": True, "result": ""})
        model = LocalAgentModel("http://127.0.0.1:11435/v1", "k", [tool], strict_json=False)
        system = model._build_model_messages([{"role": "user", "content": "查一下"}])[0]["content"]
        self.assertIn("只有确实需要调用工具时，才输出一个 JSON 对象", system)
        self.assertIn("web_search", system)

    def test_non_strict_tool_prompt_without_tools(self) -> None:
        model = LocalAgentModel("http://127.0.0.1:11435/v1", "k", [], strict_json=False)
        self.assertIn("直接用自然语言回答", model._tool_prompt())
        strict = LocalAgentModel("http://127.0.0.1:11435/v1", "k", [], strict_json=True)
        self.assertIn("请直接输出 JSON", strict._tool_prompt())

    def test_subagent_failure_message_does_not_require_role_switch(self) -> None:
        text = (ROOT / "perchlm" / "core" / "subagents.py").read_text(encoding="utf-8")
        self.assertNotIn("改用“复核员 / 资料检索员”", text)
        self.assertIn("不要原样重复同一个委派", text)

    def test_project_prompt_reuses_existing_workspace_files(self) -> None:
        text = (ROOT / "perchlm" / "ui" / "pages" / "chat_page.py").read_text(encoding="utf-8")
        self.assertIn("工作区里可能已有用户正在用的旧文件", text)
        self.assertIn("程序会自动备份旧文件", text)


if __name__ == "__main__":
    unittest.main()
