"""双本地模型协作的简单模式：自动拉起第二个 llama-server 的辅助层。

给“智能体（实验）”里的简单协作界面使用；高级手动 endpoint 配置仍然由
SubagentManager/agents.json 负责。本模块不启动第一个模型——主模型仍由
PerchLM 的本地模型库/对话页启动。
"""

from __future__ import annotations

import re
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

from perchlm.core.config import AppConfig, resolve_backend_path
from perchlm.core.inference import (
    BackendType,
    InferenceLaunchConfig,
    InferenceScheduler,
    ModelFormat,
)
from perchlm.core.search_plan import filter_search_results, plan_search
from perchlm.core.search_rules import analyze_search_need, clean_search_query
from perchlm.core.subagents import SubagentConfig
from perchlm.core.websearch import (
    WebSearchResult,
    build_compact_search_context,
    build_search_context,
    build_search_failure_context,
    dedupe_search_results,
    enrich_search_results,
    normalize_search_query,
    search_relevance_score,
    search_web,
)


SIMPLE_ROLE_PRESETS = {
    "researcher": {
        "label": "资料检索员（查本地知识库）",
        "name": "资料检索员",
        "system_prompt": (
            "你是资料检索员。先用 kb_search 检索本地知识库，只依据返回的原文回答，"
            "保留文件和页码等出处；没有资料时明确说没有找到，不得编造。"
        ),
        "tools": ["kb_search"],
        "max_steps": 3,
    },
    "reviewer": {
        "label": "复核员（检查主模型结论）",
        "name": "复核员",
        "system_prompt": (
            "你是复核员。检查主智能体给出的结论是否有本轮搜索资料/工具返回材料支持；"
            "必须先看给定资料或调用工具核对，找不到支持证据就明确说“无法确认”，不得只回“一致”；"
            "指出遗漏、矛盾和不确定性，证据不足时不要替它补造事实。"
        ),
        "tools": ["kb_search"],
        "max_steps": 2,
    },
    "assistant": {
        "label": "通用助手（执行子任务）",
        "name": "通用助手",
        "system_prompt": (
            "你是子智能体。独立完成主智能体委派的具体任务，只依据真实工具结果作答；"
            "需要外部事实时先用 web_search 核对给定资料或自行检索；"
            "无法完成或缺少资料时明确说明，不得编造；给出结论时附上依据。"
        ),
        "tools": [],
        "max_steps": 3,
    },
}


def make_simple_subagent(
    role_key: str,
    endpoint_url: str,
    api_key: str,
    *,
    include_web_search: bool = False,
    search_context: str = "",
) -> SubagentConfig:
    """根据简单界面里的角色预设，生成一个临时子智能体配置。"""
    preset = SIMPLE_ROLE_PRESETS.get(role_key) or SIMPLE_ROLE_PRESETS["researcher"]
    tools = list(preset["tools"])
    # 复核员/资料检索员有预置工具，补上 web_search；通用助手预设 tools=[]，
    # 表示继承全部父工具（已含 web_search、write_file、run_python_file 等），
    # 不能给它硬塞非空列表，否则会限制成只剩 web_search。
    if include_web_search and tools and "web_search" not in tools:
        tools.append("web_search")
    system_prompt = str(preset["system_prompt"])
    if search_context.strip():
        system_prompt += (
            "\n\n本轮主模型已经预先联网搜索，下面是可用的搜索资料。"
            "请直接使用这些资料完成你的任务并引用编号，不要重复搜索；"
            "没有写出的具体数字/事实不要编造。\n" + search_context.strip()[:1800]
        )
    return SubagentConfig(
        id=role_key if role_key in SIMPLE_ROLE_PRESETS else "researcher",
        name=str(preset["name"]),
        enabled=True,
        system_prompt=system_prompt,
        max_steps=int(preset["max_steps"]),
        timeout_seconds=90,
        endpoint_url=endpoint_url.rstrip("/"),
        api_key=api_key,
        model="",
        tools=tools,
    )


_SEARCH_FILLER_RE = re.compile(r"(本赛季|赛季|年度|今年|目前|最新)")
_MULTISPACE_RE = re.compile(r"\s+")
_YEAR_PREFIX_RE = re.compile(r"^(?:19|20)\d{2}\s*年\s*")


def expanded_search_queries(query: str) -> List[str]:
    """原查询 + 去掉“赛季 / 年度 / 目前”等修饰词后的降级查询。

    实测“2026年F1赛季车手总冠军”搜不到冠军新闻，去掉“赛季”后能搜到
    “安东内利加冕最年轻世界冠军”；搜索引擎对词形很敏感，所以多搜一次合并去重。
    """
    base = str(query or "").strip()
    if not base:
        return []
    queries = [base]
    alt = _MULTISPACE_RE.sub(" ", _SEARCH_FILLER_RE.sub("", base)).strip(" ，。,:：")
    if alt and alt not in queries:
        queries.append(alt)
    # 年份前缀也会让搜索源只按“2026年”泛匹配；去掉年份再搜一次（如“美网男单冠军”）。
    yearless = _MULTISPACE_RE.sub(" ", _YEAR_PREFIX_RE.sub("", alt)).strip(" ，。,:：")
    if yearless and yearless not in queries:
        queries.append(yearless)
    return queries


def search_web_expanded(query: str, config: AppConfig, *, max_results: int = 5) -> List[WebSearchResult]:
    """用“原查询 + 去修饰词查询”各搜一次，合并去重；任一成功即可，全部失败才抛错。"""
    queries = expanded_search_queries(query)
    if not queries:
        return []
    kwargs = {
        "max_results": max_results,
        "api_url": getattr(config, "search_api_url", ""),
        "api_key": getattr(config, "search_api_key", ""),
        "ttl_seconds": float(getattr(config, "search_cache_ttl_minutes", 30) or 0) * 60.0,
        "allowed_domains": list(getattr(config, "search_allowed_domains", []) or []),
        "blocked_domains": list(getattr(config, "search_blocked_domains", []) or []),
    }
    merged: List[WebSearchResult] = []
    errors: List[str] = []
    for item in queries:
        try:
            batch = search_web(item, **kwargs)
        except Exception as exc:  # noqa: BLE001
            errors.append(str(exc))
            continue
        merged.extend(batch or [])
    if not merged and errors:
        raise OSError(errors[0])
    return dedupe_search_results(merged)


def make_web_search_handler(config: AppConfig, *, max_results: int = 5):
    """返回供主/子智能体调用的 web_search 工具处理函数。"""

    def _handler(arguments: Dict[str, Any]) -> Dict[str, Any]:
        query = normalize_search_query(str(arguments.get("query") or "")).strip()
        if not query:
            return {"ok": False, "error": "搜索关键词不能为空"}
        try:
            results = search_web_expanded(query, config, max_results=max_results)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"联网搜索失败：{exc}"}
        if not results:
            return {"ok": False, "error": "联网搜索没有找到结果"}
        enrich_search_results(
            results,
            proxy_url=(
                config.global_proxy_url
                if (config.global_proxy_enabled and config.global_proxy_url)
                else None
            ),
        )
        return {
            "ok": True,
            "result": build_compact_search_context(query, results, max_results=3, max_snippet=280),
        }

    return _handler


def _extract_weather_query(goal: str) -> str:
    match = re.search(r"([\u4e00-\u9fffA-Za-z0-9]{2,24})天气", goal or "")
    if not match:
        return ""
    place = match.group(1)
    place = re.sub(
        r"^(?:请|让|帮我|帮忙|麻烦|先让)?(?:子模型|子智能体|主模型|主智能体)?"
        r"(?:查一下|查询|查|搜索|搜一下|搜|看看|看一下|获取|找)?",
        "",
        place,
    ).strip()
    return f"{place} 天气" if place else ""


def clean_agent_search_query(text: str) -> str:
    """从任务指令里提取搜索关键词（规则库见 search_rules.py）。"""
    return clean_search_query(text)

def plan_agent_search(goal: str) -> tuple[str, Any]:
    """沿用聊天页的检索判别：默认搜，明确本地豁免才跳过。"""
    plan = plan_search(goal)
    writing_needs_research = bool(
        plan.local_only
        and plan.intent == "writing"
        and re.search(r"文章|作文|论文|报告|综述|调研|观点|议题|论证|资料|证据|不少于|至少", goal or "")
    )
    if plan.local_only and not writing_needs_research:
        return "", plan
    if writing_needs_research:
        # 长文写作如果用到了事实议题/观点，不能当成纯本地写作跳过联网；
        # 优先用清理后的主题词，避免拿“写一篇文章不少于2000字”整句去搜索。
        query = clean_agent_search_query(goal)
        if not query:
            return "", plan
    else:
        query = (plan.search_query or normalize_search_query(goal) or goal).strip()
        if plan.intent == "weather":
            query = _extract_weather_query(goal) or query
        else:
            cleaned = clean_agent_search_query(goal)
            if cleaned and len(cleaned) < len(query):
                query = cleaned
    query = query[:160]
    filter_plan = plan_search(query)
    return query, filter_plan


def run_agent_presearch(goal: str, config: AppConfig) -> Dict[str, Any]:
    """在智能体启动前按检索计划自动搜一次；结果差会重试并换词再搜。"""
    query, plan = plan_agent_search(goal)
    if not query:
        return {"skipped": True, "query": "", "results": [], "context": "", "error": ""}
    proxy_url = (
        config.global_proxy_url
        if (config.global_proxy_enabled and config.global_proxy_url)
        else None
    )
    search_errors: List[str] = []

    def _attempt(candidate: str) -> Optional[Dict[str, Any]]:
        try:
            raw = search_web_expanded(candidate, config, max_results=5)
        except Exception as exc:  # noqa: BLE001
            search_errors.append(str(exc))
            return None
        if not raw:
            return None
        # 先抓网页正文再过滤：很多首页/百科的搜索结果摘要很短，
        # 正文里才有“校长”等关键词，提前过滤会把可用结果全部删掉。
        enrich_search_results(raw, proxy_url=proxy_url)
        local_plan = plan if candidate == query else plan_search(candidate)
        filtered = filter_search_results(local_plan, raw) if raw else []
        fallback = not filtered
        chosen = filtered or raw[:3]
        relevance = search_relevance_score(candidate, chosen) if chosen else 0.0
        quality = (
            0 if fallback else 1,
            min(len(filtered), 5),
            round(float(relevance), 2),
            len(chosen),
        )
        return {
            "query": candidate,
            "results": chosen,
            "fallback": fallback,
            "relevance": float(relevance),
            "quality": quality,
        }

    attempts: List[Dict[str, Any]] = []
    first = _attempt(query)
    if first is not None:
        attempts.append(first)
    best = max(attempts, key=lambda item: item["quality"]) if attempts else None
    poor = (
        best is None
        or bool(best["fallback"])
        or len(best["results"]) < 2
        or float(best["relevance"]) < 0.34
    )
    if poor:
        # 搜索源偶尔抽风（例如只返回“2026年节假日安排 / 2026年百度百科”这类泛结果）：
        # 等一下重试一次，取两次里质量更好的那组；不再把明显不相关的结果硬塞给模型。
        time.sleep(0.6)
        second = _attempt(query)
        if second is not None:
            attempts.append(second)
        best = max(attempts, key=lambda item: item["quality"]) if attempts else None
    if best is None:
        message = search_errors[0] if search_errors else "联网搜索没有返回任何结果"
        return {
            "skipped": False,
            "query": query,
            "results": [],
            "context": build_search_failure_context(message),
            "error": message,
        }
    chosen = list(best["results"])
    fallback = bool(
        best["fallback"] or len(chosen) < 2 or float(best["relevance"]) < 0.34
    )
    context = build_compact_search_context(
        goal,
        chosen,
        # 预搜索给 4 条：前 3 条常是百科/半决赛等铺垫，第 4 条才是“3:1 夺冠”这类关键结果。
        max_results=4,
        max_snippet=280,
        low_relevance=fallback,
    )
    return {
        "skipped": False,
        "query": query,
        "results": chosen,
        "context": context,
        "error": "",
        "fallback": fallback,
        "attempts": len(attempts),
        "searched_query": str(best.get("query") or query),
    }


class LocalSubagentServer:
    """为子智能体启动一个本地 llama-server，并在任务完成后停止它。

    第二个模型固定在 CPU（gpu_layers=0）上运行，避免和主模型抢显存；上下文
    默认 2048。当前只支持 llama.cpp 的 GGUF 文本模型，不自动加载 mmproj。
    """

    def __init__(
        self,
        config: AppConfig,
        model_path: str,
        *,
        context_size: int = 2048,
        threads: int = 4,
    ) -> None:
        self.config = config
        self.model_path = Path(model_path)
        self.context_size = context_size
        self.threads = threads
        self.scheduler = InferenceScheduler()
        self.endpoint_url = ""
        self.api_key = str(config.api_key or "")
        self.host = str(config.default_host or "127.0.0.1")
        self.port = 0
        self.last_error = ""

    @property
    def is_running(self) -> bool:
        return self.scheduler.is_running()

    def start(
        self,
        timeout: float = 90.0,
        cancel_event: Optional[threading.Event] = None,
    ) -> tuple[bool, str]:
        if cancel_event is not None and cancel_event.is_set():
            self.last_error = "已取消启动子模型。"
            return False, self.last_error
        if not self.model_path.is_file() or self.model_path.suffix.lower() != ".gguf":
            message = f"子模型不存在或不是 GGUF 文件：{self.model_path}"
            self.last_error = message
            return False, message

        try:
            port = InferenceScheduler.find_available_port(
                self.host, max(int(self.config.default_port) + 1, 11436)
            )
        except Exception as exc:
            self.last_error = f"找不到可用的本地端口：{exc}"
            return False, self.last_error

        cfg = InferenceLaunchConfig(
            backend=BackendType.LLAMA_CPP,
            backend_executable=resolve_backend_path(self.config.llama_server_path),
            model_path=self.model_path,
            model_format=ModelFormat.GGUF,
            host=self.host,
            port=port,
            api_key=self.api_key,
            context_size=self.context_size,
            gpu_layers=0,
            threads=self.threads,
        )
        errors = self.scheduler.start(cfg)
        if errors:
            self.last_error = "；".join(errors)
            return False, self.last_error

        self.port = port
        self.endpoint_url = f"http://{self.host}:{port}/v1"
        deadline = time.monotonic() + max(5.0, float(timeout))
        health_url = f"http://{self.host}:{port}/health"
        while time.monotonic() < deadline:
            if cancel_event is not None and cancel_event.is_set():
                self.stop()
                self.last_error = "已取消启动子模型。"
                return False, self.last_error
            if not self.scheduler.is_running():
                self.scheduler.stop()
                self.endpoint_url = ""
                self.last_error = "子模型服务启动后立即退出，请检查模型文件是否可用。"
                return False, self.last_error
            try:
                headers = {}
                if self.api_key:
                    headers["Authorization"] = f"Bearer {self.api_key}"
                req = urllib.request.Request(health_url, headers=headers)
                with urllib.request.urlopen(req, timeout=2.0) as response:
                    if int(getattr(response, "status", 200)) == 200:
                        return True, ""
            except Exception:
                time.sleep(0.4)
        self.stop()
        self.last_error = "子模型服务等待启动超时（模型加载可能太慢）。"
        return False, self.last_error

    def stop(self) -> None:
        try:
            self.scheduler.stop()
        finally:
            self.endpoint_url = ""
