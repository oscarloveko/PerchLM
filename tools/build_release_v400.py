"""v4.0.0 发布脚本：版本号单一来源 + 自动测试计数 + 哈希 + 打包 + 文档联动。

用法：
  py -3.12 tools/build_release_v400.py --output <交付zip路径> [--with-exe]
不传 --with-exe 时只生成源码/文档/评测 zip（CI 可用）；传 --with-exe 时执行 PyInstaller 构建、
设置 Medium 完整性标签，并把 exe 纳入交付。
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional

SRC = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SRC))
from perchlm.core.config import APP_VERSION  # noqa: E402

VERSION = APP_VERSION


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def run(cmd: List[str], *, capture: bool = True) -> subprocess.CompletedProcess:
    print("[RUN]", " ".join(str(x) for x in cmd), flush=True)
    proc = subprocess.run(
        [str(x) for x in cmd], cwd=str(SRC),
        capture_output=capture, text=True, encoding="utf-8", errors="replace",
    )
    if capture:
        tail = (proc.stdout or "")[-1200:]
        print(tail, flush=True)
    return proc


def collect_test_counts() -> Dict[str, Any]:
    proc = run([sys.executable, "-m", "unittest", "discover", "-s", "tests"])
    # unittest 把汇总行输出到 stderr，必须合并 stdout+stderr 再解析
    combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
    match = re.search(r"Ran (\d+) tests", combined)
    ok = ("\nOK" in combined) and proc.returncode == 0
    return {"unit_tests": int(match.group(1)) if match else 0, "unit_tests_ok": ok,
            "unit_tests_exit_code": proc.returncode}


def extract_release_gate_summary(stdout: str) -> str:
    """只认发布门最后一行汇总；输出里 fake 网关还有自己的 13/13 SUMMARY。"""
    matches = re.findall(r"RELEASE GATE SUMMARY: (\d+)/(\d+) PASS", stdout or "")
    return f"{matches[-1][0]}/{matches[-1][1]} PASS" if matches else "unknown"


def collect_release_gate() -> Dict[str, Any]:
    fake = run([sys.executable, "tools/fake_gateway_acceptance.py"])
    fake_matches = re.findall(r"SUMMARY: (\d+)/(\d+) PASS", fake.stdout or "")
    fake_match = fake_matches[-1] if fake_matches else None
    gate = run([sys.executable, "tools/release_gate.py"])
    # 必须只取最后一行 RELEASE GATE SUMMARY；gate 输出里会包含 fake 网关自己的
    # “SUMMARY: 13/13 PASS”，用宽松的 (\d+)/(\d+) 会把它误当发布门计数。
    gate_summary = extract_release_gate_summary(gate.stdout or "")
    return {
        "fake_gateway": f"{fake_match[0]}/{fake_match[1]} PASS" if fake_match else "unknown",
        "fake_gateway_ok": fake.returncode == 0,
        "release_gate": gate_summary,
        "release_gate_ok": gate.returncode == 0,
    }


def build_exe() -> Optional[Path]:
    # 独立 dist/work 目录：不删除既有 dist/PerchLM.exe，避免误删与占用冲突
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    out_root = SRC.parent / f"pyinstaller_v{VERSION}_{stamp}"
    dist_dir = out_root / "dist"
    work_dir = out_root / "work"
    proc = run([
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
        "--distpath", str(dist_dir), "--workpath", str(work_dir), "PerchLM.spec",
    ], capture=False)
    if proc.returncode != 0:
        return None
    exe = dist_dir / "PerchLM.exe"
    if not exe.is_file():
        return None
    run(["icacls", str(exe), "/setintegritylevel", "M"])
    return exe


def generate_docs(out_dir: Path, counts: Dict[str, Any], eval_summary: Dict[str, Any],
                  exe_hash: str, git_log: str) -> None:
    stamp = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    unit = counts["unit_tests"]
    release_notes = f"""# PerchLM v{VERSION} 发布说明

> 由 `tools/build_release_v400.py` 自动生成；版本来源 `perchlm/core/config.py:APP_VERSION`。
> 生成时间：{stamp}

## v4.1.2 GPU 卸载层数（-ngl）修正

- -ngl 与硬件判定同源：按 GGUF 实际层数 + 总显存区间估算，全量优先，装不下按比例留余量；空闲显存只提示。
- 全量加载失败/OOM 自动按 100%→75%→50%→CPU 降层重试并人话提示；高级模式手动 -ngl 不被覆盖。
- 双模型合并预算：主模型全量优先，子模型走 CPU。
- 实测签名加入 -ngl/卸载后端/总层数；部分卸载实测不再代表全量结论。
- 共享内存档最高“可以运行，速度较慢（使用共享内存）”，实测 ≥8 tok/s 才绿色；KV 系数按实测校准。

## v4.1.1 硬件推荐口径修正

- 推荐等级按总显存/总内存区间估算（权重实际大小 + KV + 1GB 余量）；空闲显存仅提示当前状态，重新检测刷新。
- 四档：推荐 · 流畅运行 / 可以运行，上下文开大时速度会变慢（中性色）/ 可以运行，速度较慢 / 不推荐，内存可能不足；依据进卡片 tooltip。
- 顶部硬件一句、市场卡片、引擎范围同源；核显按共享内存口径并标注；双模型合并判定。
- llama.cpp 真机加载后日志真实内存/速度本地回写，硬件或模型文件/上下文/后端变化后失效回退估算；新增 `tests/test_hardware_fit_v411.py` 与 `tools/hardware_fit_validation.py`。

## v4.1.0 对话页信息层级改版

- **默认简洁视图**：高级模式默认关闭（持久化）；默认隐藏硬件参数、接口 URL、右侧采样/系统提示词栏、本轮约束串、工具轮日志与指标。
- **人话运行摘要**：用户/助手消息块、时间弱化、思考默认折叠；运行过程映射为查资料/列提纲（已跳过）/写正文/生成文件步骤，原始日志收进可展开/可复制的“运行详情”。
- **结果卡片**：成功生成文件显示文件名/类型/大小/时间 + 打开文件/打开所在文件夹；失败显示人话原因、状态徽标、“简化任务重试”（关闭双模型与深度思考并保留原问题重跑）与“原样重试”。
- **输入区**：新增模式选择（日常问答/联网查资料/生成文件/自定义），与高级开关双向同步；单项开关/执行方式/文件输出/项目工作区/双模型收进高级模式；模型下拉显示“模型名 · 参数量”，量化细节放 tooltip。
- **会话栏**：重命名/删除/导出 MD/TXT/备份/导入收进“更多”与右键菜单；删除二次确认。
- **硬件提示**：默认一句“你的电脑可以流畅运行 … 模型 · 硬件正常”；硬件详情/重新检测硬件仅在高级模式显示。
- **来源**：消息内直接列出可点击来源标题+域名（最多 6 条）。
- 单测 + UI 截图/行为检查见 `PerchLM_v4.0.3基线_…` 与用户验收报告；新增 `tests/test_chat_modes_ui_v410.py`。

## v4.0.3 修正（真实用户长文提纲 HTTP400 与打开所在位置）

- 长文阶段机：默认“通用助手”不再强制参与短报告提纲（仅复核员、资料检索员或明确 ≥1200 字长文才用子模型提纲）；
  子模型提纲失败仍自动跳过、不阻断主模型写作；UI 明示“非必需步骤已跳过”。
- 生成文件消息气泡新增“📂 打开文件所在位置”链接；点击打开该 `【已生成文件】` 路径的所在文件夹，路径不存在会明确提示。
- 新增 L03 真机定向题：开启双模型协作/通用助手、请求“梅西跟C罗谁更强 给我个报告”，验证 0 次强制委派且报告 completed。

## v4.0.2 修正（真实用户长文报告）

- 长文阶段机返回 error 时外层不再因 no_unintended_changes 通过而改写成 completed，
  不再误提交/误发“契约检查全部通过”；状态为 incomplete，正式工作区零修改。
- 报告请求清洗不再残留量词“个”（“梅西跟c罗谁更强 给我个报告”→主题“梅西跟c罗谁更强”）；
  主题锚点把“跟”作为比较连接词，正文写“梅西和C罗谁更强”可通过。
- 长文成功后自动生成的带时间戳 Word/PPT/MD 由阶段机登记并纳入本轮契约产物，
  不再被 no_unintended_changes 误判为额外文件。
- 真实评测运行器自动选择空闲主/子模型端口，不打断用户正在运行的 PerchLM 和 llama-server。
- 白名单内数据脚本允许相对路径 open 读写暂存区；更严格状态门暴露并修复了 CSV 汇总脚本
  实际被误拦、旧验收却误判通过的 D01 用例。eval/exec/动态导入/子进程仍禁止。

## v4.0.1 修正（相对 v4.0.0 交付）

- `build_release_v400.py` 发布门计数改为只解析最后一行 `RELEASE GATE SUMMARY`；
  不再误读 fake 网关的 `13/13`。报告写实际默认发布门计数（3/3）。
- 真实评测报告归档到可复核路径 `eval_reports/v{VERSION}_release/` 与源码内
  `eval_results/v{VERSION}_release/`，并随包带每次运行的 run_manifest（含脱敏版）。
- 真实评测必须绑定最终可执行文件哈希；构建脚本校验评测摘要中的 exe_sha256 与本次
  exe 一致，不一致拒绝发布。run_manifest 默认持久化到 `app_home/runs/<run_id>`。
- 移除 Guided 内遗留的题面关键词验收/骨架硬编码；“来源数量/冠军”只存在于数据驱动
  的 contract_lexicon 别名表与测试题面，策略/recipe/验收器不再含这些词。
- 源码包不再带每次会变化的 ui_shots 截图；SHA256SUMS 在全部文件定稿后生成并自检。
- 交接包附 `git_history.bundle`（含 v3.1.0 基线及最终 tag/history）。

## 本次升级（v4.0.0，相对 v3.1.0）

- **可验证交付 v1**：Contract v1（6 种受控检查 + source_span）、Artifact Ledger（脚本写入也记账）、
  Staging 暂存提交（incomplete 工作区零修改）、run_manifest（含脱敏版）、定向修复（已通过产物不重写）。
  验收器无题材/事实关键词特判。
- **执行架构三层**：ExecutionPolicy / TaskRecipe / Contract；`research_report`、`edit_existing`、
  `data_summary` 三种 recipe 注册化；长文阶段机编排搬入 core；实测能力画像 + 历史成功率 + 任务风险路由。
- **安全**：import 白名单 AST 检查、Job Object 容器、本地 API Host/Origin + 强制鉴权、短生命周期 token、
  DPAPI 配置加密、MCP 命令哈希与信任标注；AppContainer 未实现并有 ADR 如实说明。
- **真实评测闭环**：27 题分层题集 + 运行器 + 故障注入；false_completed 作为发布门。
- **模型库全链路**：model_root 单一事实源、磁盘推荐/空间预检、断点续传/镜像/哈希校验、导入/扫描/迁移/删除、
  原子写与备份保留。
- **搜索可信**：SourceRecord 注册表、URL 规范化/去重、引用解析、BYO/SearXNG、时间敏感 TTL。
- **UI/工程**：run_manifest 检查证据窗口、服务层、生成文件可打开所在位置；git 基线 tag v3.1.0 与最终 tag v{VERSION}；
  测试数/哈希由脚本生成。

## 验证计数（脚本生成，不手写）

- 单元测试：{unit} 项，{'通过' if counts['unit_tests_ok'] else '未通过'}
- fake 网关：{counts['fake_gateway']}
- 发布门：{counts['release_gate']}
- 真实评测：{eval_summary.get('runs', 0)} 次运行；硬通过 {eval_summary.get('hard_pass_count', 0)}；
  **false_completed = {eval_summary.get('false_completed_count', 0)}（发布门要求 0）**；
  正确 incomplete {eval_summary.get('correct_incomplete_count', 0)}；
  意外文件变更 {eval_summary.get('unintended_file_changes_count', 0)}；
  模式 {eval_summary.get('mode')}；模型 {eval_summary.get('main_model', {}).get('path')}；
  报告绑定 EXE SHA256：{eval_summary.get('exe_sha256') or '未提供'}。
- EXE SHA256：{exe_hash or '未构建（本次交付为源码/文档/评测包）'}

## 已知风险

- llama-server 的 `--api-key` 仍出现在进程命令行；短生命周期 token 缩短窗口但不能替代本地代理包装层。
- 暂存区不是操作系统级文件系统沙箱；绝对路径写入需依赖 import 白名单与用户确认。
- AppContainer 未实现（见 `docs/developer/security_boundaries_v400.md`）。
- 其他模型家族（Llama/Gemma 等）与 3–4B 下限模型未跑，结果未伪造；见评测报告。

## git 提交

{git_log}
"""
    (out_dir / f"RELEASE_NOTES_v{VERSION}.md").write_text(release_notes, encoding="utf-8")
    changelog = f"""# CHANGES v{VERSION}

自动生成于 {stamp}。详细条目见 `RELEASE_NOTES_v{VERSION}.md`。
- 新增/修改核心模块见 `git log v3.1.0..HEAD`。
- 测试数 {unit}；真实评测 false_completed={eval_summary.get('false_completed_count', 0)}；
  意外文件变更={eval_summary.get('unintended_file_changes_count', 0)}。
"""
    (out_dir / f"CHANGES_v{VERSION}.md").write_text(changelog, encoding="utf-8")
    progress = f"""# HANDOFF_PROGRESS（v{VERSION}）

- [x] Phase 0 基线验证：229 tests / fake 13/13 / release gate 2/2；git tag v3.1.0
- [x] Phase 1 Contract v1 / Ledger / Staging / manifest / 定向修复
- [x] Phase 2 评测闭环：27 题题集 + 运行器 + 脚本化故障注入；真实评测结果见 eval_results/
- [x] Phase 3 Policy/Recipe/Contract 三层 + 路由校准 + 长文阶段机在 core
- [x] Phase 4 安全：import 白名单 / Job Object / Host-Origin+鉴权 / 短时 token / DPAPI / MCP 哈希
- [x] Phase 5 模型库全链路 + 搜索 SourceRegistry + 原子写备份
- [x] Phase 6 UI 服务化/manifest 窗口 + 文档/发版脚本 + git tag
- [!] AppContainer 未实现（ADR 已记录，兼容性风险高）
- [!] llama-server 命令行 key 需本地代理包装层才能彻底解决（残留风险）
- [!] 其他模型家族/3-4B 模型未跑（无本地文件，未伪造结果）

## 真实评测（本机 7B 主 + 1.5B 子，发布子集 13 题 × 3 次）
- 运行 {eval_summary.get('runs', 0)} 次；硬通过 {eval_summary.get('hard_pass_count', 0)}；
  false_completed = {eval_summary.get('false_completed_count', 0)}；
  正确 incomplete = {eval_summary.get('correct_incomplete_count', 0)}；
  意外文件变更 = {eval_summary.get('unintended_file_changes_count', 0)}；
  模式 = {eval_summary.get('mode')}；EXE SHA256 = {eval_summary.get('exe_sha256') or '未提供'}。
  证据：`eval_reports/v{VERSION}_release/eval_summary.json`、`eval_results/v{VERSION}_release/eval_summary.json`、
  `eval_reports/v{VERSION}_release/runs/` 下逐次 run_manifest。

生成时间：{stamp}
"""
    (out_dir / "HANDOFF_PROGRESS.md").write_text(progress, encoding="utf-8")
    readme = f"""# PerchLM（栖木）v{VERSION}

本地模型工作台：llama.cpp 运行时、模型库、对话、项目 Agent、知识库/MCP/插件扩展。

## 快速开始
```bash
pip install -r requirements.txt
python run.py
```
首次启动请在“模型库”选择根目录（默认推荐剩余空间最大的非系统固定盘）。

## 可靠的交付
项目 Agent 使用 Contract v1 / Artifact Ledger / Staging：任务开始前确定性提取契约，
脚本在暂存区运行，验收通过才提交契约内产物；未完成（incomplete）时正式工作区零修改。
“查看运行验收报告”可逐条查看检查证据与用户原话片段。

## 测试与评测
```bash
python -m unittest discover -s tests    # {unit} 项
python tools/fake_gateway_acceptance.py # {counts['fake_gateway']}
python tools/release_gate.py            # {counts['release_gate']}
python tools/real_model_eval.py --fake  # 无 GPU 故障注入
python tools/real_model_eval.py --subset release --repeats 3
python tools/release_gate.py --with-ui --real-eval-dir eval_results/v{VERSION}_release
```
真实评测结果与逐次 run_manifest 见 `eval_results/v{VERSION}_release/`（交接包顶层另有
`eval_reports/v{VERSION}_release/`）；发布门以 false_completed=0 为准，单测只是内部回归指标。

## 安全边界
脚本以当前 Windows 账户权限运行，暂存区不是操作系统级沙箱；自动执行仅允许 import 白名单脚本。
详细 ADR：`docs/developer/security_boundaries_v400.md`。
"""
    (out_dir / "README.md").write_text(readme, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True)
    parser.add_argument("--with-exe", action="store_true")
    parser.add_argument("--exe-path", default="", help="复用已构建的 exe（仅当源码未变时使用）")
    parser.add_argument("--eval-dir", default="")
    parser.add_argument("--git-exe", default="", help="git 可执行文件路径（不在 PATH 时）")
    args = parser.parse_args()
    output = Path(args.output).expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    # 使用独立时间戳 staging，避免批量删除旧目录（既保留可追溯性又避免误删）
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    staging = SRC.parent / f"release_staging_v{VERSION}_{stamp}"
    staging.mkdir(parents=True, exist_ok=False)

    counts = collect_test_counts()
    counts.update(collect_release_gate())
    fake_eval = run([sys.executable, "tools/real_model_eval.py", "--fake", "--version", VERSION,
                     "--out-dir", f"eval_results/v{VERSION}_fake"])
    eval_dirs = [Path(args.eval_dir)] if args.eval_dir else []
    if not eval_dirs:
        candidates = sorted((SRC / "eval_results").glob(f"v{VERSION}*"))
        # 默认优先真实模型发布评测，不把 fake/故障注入/单机冒烟冒充真实基线
        real = [p for p in candidates
                if "release" in p.name and "smoke" not in p.name
                and (p / "eval_summary.json").is_file()]
        others = [p for p in candidates
                  if p not in real and "fake" not in p.name and "fault" not in p.name
                  and "gate" not in p.name and (p / "eval_summary.json").is_file()]
        eval_dirs = real + others
    eval_summary: Dict[str, Any] = {"runs": 0, "hard_pass_count": 0, "false_completed_count": 0,
                                    "correct_incomplete_count": 0, "unintended_file_changes_count": 0,
                                    "mode": "未运行", "main_model": {"path": "未跑"}}
    if eval_dirs and (eval_dirs[0] / "eval_summary.json").is_file():
        eval_summary = json.loads((eval_dirs[0] / "eval_summary.json").read_text(encoding="utf-8"))
    eval_summary["scripted_fault_injection_ok"] = fake_eval.returncode == 0

    exe_hash = ""
    exe = None
    if args.with_exe:
        if args.exe_path:
            candidate = Path(args.exe_path).expanduser().resolve()
            exe = candidate if candidate.is_file() else None
        else:
            exe = build_exe()
        if exe:
            exe_hash = sha256(exe)

    git_exe = args.git_exe or os.environ.get("PERCHLM_GIT") or shutil.which("git") or ""
    git_log = ""
    try:
        git_log = subprocess.run([git_exe, "log", "--oneline", "v3.1.0..HEAD"], cwd=str(SRC),
                                 capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
    except Exception:
        pass

    # 真实评测必须与本次交付的 exe 绑定；仅版本号相同不够。
    eval_binding_ok = True
    if args.with_exe:
        bound_hash = str(eval_summary.get("exe_sha256") or "").strip().lower()
        eval_binding_ok = bool(
            exe_hash
            and bound_hash == exe_hash.lower()
            and int(eval_summary.get("runs", 0) or 0) > 0
            and int(eval_summary.get("false_completed_count", -1)) == 0
            and int(eval_summary.get("unintended_file_changes_count", -1)) == 0
        )
        counts["eval_binding_ok"] = eval_binding_ok
        if not eval_binding_ok:
            print("[WARN] 真实评测未绑定最终 exe 或 false_completed/意外变更不为 0："
                  f" eval_exe={bound_hash or 'empty'} exe={exe_hash or 'empty'}", flush=True)

    generate_docs(staging, counts, eval_summary, exe_hash, git_log)
    # 源码根目录若有详细 HANDOFF_PROGRESS.md，优先随包交付（含真实评测证据与风险）
    if (SRC / "HANDOFF_PROGRESS.md").is_file():
        shutil.copy2(SRC / "HANDOFF_PROGRESS.md", staging / "HANDOFF_PROGRESS.md")

    # 复制源码（排除构建产物与临时评测运行目录）
    source_root = staging / f"PerchLM_v{VERSION}_source"
    source_root.mkdir(parents=True)
    for path in SRC.rglob("*"):
        if path.is_dir():
            continue
        rel = path.relative_to(SRC)
        parts = set(rel.parts)
        if parts & {".git", "__pycache__", "build", "dist", "eval_results", "release_staging", "ui_shots"}:
            continue
        if path.suffix in {".pyc", ".part", ".log"}:
            continue
        target = source_root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
    # 用生成后的 README 覆盖源码包里的旧 README，避免测试数/版本口径漂移。
    shutil.copy2(staging / "README.md", source_root / "README.md")
    # 评测证据：规范化目录命名 + 带逐次 run_manifest（含脱敏版），便于
    # 从源码根执行 `release_gate.py --real-eval-dir eval_results/<name>` 复核。
    report_dir = staging / "eval_reports"
    report_dir.mkdir(exist_ok=True)
    for eval_dir in eval_dirs:
        if not (eval_dir / "eval_summary.json").is_file():
            continue
        eval_name = eval_dir.name
        for filename in ("eval_summary.json", "eval_summary.md", "eval_results.jsonl"):
            src_file = eval_dir / filename
            if not src_file.is_file():
                continue
            for dst_root in (report_dir / eval_name, source_root / "eval_results" / eval_name):
                dst_root.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_file, dst_root / filename)
        for manifest in eval_dir.rglob("run_manifest*.json"):
            rel = manifest.relative_to(eval_dir)
            for dst_root in (report_dir / eval_name, source_root / "eval_results" / eval_name):
                target = dst_root / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(manifest, target)
    # 保留无 GPU 故障注入/fake 的汇总，便于离线复核；不把它们伪装成真实模型结果。
    for p in (SRC / "eval_results").rglob("eval_summary.json"):
        if "v" + VERSION in p.parent.parts:
            continue
        rel_parent = p.parent.relative_to(SRC / "eval_results")
        if any(part.startswith("v") for part in rel_parent.parts):
            continue
        target = report_dir / "_scripts" / rel_parent / "eval_summary.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, target)
        for filename in ("eval_results.jsonl", "eval_summary.md"):
            extra = p.parent / filename
            if extra.is_file():
                shutil.copy2(extra, target.parent / filename)
    if exe is not None:
        shutil.copy2(exe, staging / f"PerchLM.exe")

    # 附 git bundle（不是工作树 .git），接收方可 git clone/fetch 并检查基线/tag/提交。
    if git_exe:
        bundle = staging / "git_history.bundle"
        proc = subprocess.run([git_exe, "bundle", "create", str(bundle), "--all"], cwd=str(SRC),
                              capture_output=True, text=True, encoding="utf-8", errors="replace")
        if proc.returncode != 0 or not bundle.is_file():
            print("[WARN] git bundle 生成失败：", (proc.stderr or proc.stdout or "")[:300], flush=True)

    sums: List[str] = []
    for path in sorted(staging.rglob("*")):
        if path.is_file():
            sums.append(f"{sha256(path)}  {path.relative_to(staging).as_posix()}\n")
    (staging / "SHA256SUMS.txt").write_text("".join(sums), encoding="utf-8")
    # 定稿后自检；发现任何文件在哈希后被改动/写错都直接失败。
    bad_sums = [line.split("  ", 1)[1].strip() for line in sums
                if sha256(staging / line.split("  ", 1)[1].strip()) != line.split("  ", 1)[0]]
    if bad_sums:
        print("[ERROR] SHA256SUMS 生成后自检失败：", bad_sums[:5], flush=True)
        return 1

    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for path in sorted(staging.rglob("*")):
            if path.is_file():
                zf.write(path, path.relative_to(staging).as_posix())
    print("RELEASE_ZIP", output, output.stat().st_size, "bytes")
    print("RELEASE_SHA256", sha256(output))
    return 0 if (
        counts["unit_tests_ok"]
        and counts["fake_gateway_ok"]
        and counts["release_gate_ok"]
        and eval_binding_ok
    ) else 1


if __name__ == "__main__":
    raise SystemExit(main())
