"""从 ~/.perchlm/diagnostics/runs.jsonl 汇总评估指标（P1-5）。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from perchlm.core.diagnostics import RunRecorder, compute_metrics, format_metrics_summary


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="PerchLM 运行指标汇总")
    parser.add_argument("--runs", default="", help="runs.jsonl 路径（默认 ~/.perchlm/diagnostics/runs.jsonl）")
    parser.add_argument("--limit", type=int, default=5000)
    parser.add_argument("--json", action="store_true", help="只输出 JSON")
    args = parser.parse_args(argv)

    recorder = RunRecorder(Path(args.runs)) if args.runs else RunRecorder()
    events = recorder.load_recent(limit=args.limit)
    metrics = compute_metrics(events)
    if args.json:
        print(json.dumps(metrics, ensure_ascii=False, indent=2))
    else:
        print(format_metrics_summary(metrics))
        print(json.dumps(metrics, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
