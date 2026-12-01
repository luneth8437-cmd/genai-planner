"""命令行入口：

    python -I -B src/planner_core/cli.py demo
    python -I -B src/planner_core/cli.py run --mode auto --week 2026-11-30
    python -I -B src/planner_core/cli.py eval --out 运行/智能排程/评测

默认只打印摘要，不写任何个人数据；``--out`` 才会写 JSON 报告。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True
SRC = Path(__file__).resolve().parents[1]
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from planner_core.core.store import write_json
from planner_core.pipeline import PipelineConfig, PlannerPipeline


def _utf8_stdout():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except AttributeError:
        pass


def _print_summary(report: dict) -> None:
    mode = "演示数据" if report.get("mode") == "demo" else "真实 Planner 数据"
    print(f"== 智能排程（{mode}） ==")
    print(f"周：{report['week_start']} 起")
    summary = report.get("summary") or {}
    print(summary.get("headline") or "没有可显示的结果。")
    for warning in report.get("warnings") or []:
        print(f"注意：{warning}")

    plan = report.get("plan") or {}
    usage: dict[str, int] = {}
    for item in plan.get("items") or []:
        usage[item["weekday"]] = usage.get(item["weekday"], 0) + item["minutes"]
    if usage:
        print("按天：" + "，".join(f"{day} {minutes / 60:.1f}h" for day, minutes in usage.items()))

    for item in plan.get("items") or []:
        if item["chunk_index"] == 0:
            print(f"  {item['weekday']} {item['start']}–{item['end']}  {item['title']}")
    for dropped in plan.get("dropped") or []:
        print(f"  放弃：{dropped['title']}（{dropped['reason_code']}）")

    profile = report.get("profile") or {}
    for course in (profile.get("courses") or [])[:5]:
        weak = sorted(course.get("topics") or [], key=lambda row: row.get("mastery", 1))[:2]
        detail = "，".join(f"{topic['topic']} {topic['mastery']:.2f}" for topic in weak)
        print(f"  画像：{course.get('course') or course.get('course_key')} → {detail}")

    conflicts = report.get("conflicts") or {}
    for conflict in (conflicts.get("conflicts") or [])[:6]:
        print(f"  冲突[{conflict['severity']}] {conflict['rule']}：{conflict['title']}")
    for review in (conflicts.get("needs_review") or [])[:4]:
        print(f"  待确认：{review['title']}（{'；'.join(review['reasons'][:2])}）")


def _write(report: dict, target: str | None) -> None:
    if not target:
        return
    path = Path(target)
    if path.is_dir() or target.endswith(("\\", "/")):
        path = path / "报告.json"
    write_json(path, report)
    print(f"报告已写入：{path}")


def _pipeline(args) -> dict:
    config = PipelineConfig(engine=args.engine)
    pipeline = PlannerPipeline(getattr(args, "root", None),
                              planner_dir=getattr(args, "planner_dir", None), config=config)
    mode = "demo" if args.command == "demo" else args.mode
    return pipeline.run(week_start=args.week, mode=mode)


def main(argv=None) -> int:
    _utf8_stdout()
    parser = argparse.ArgumentParser(description="planner_core：归一化、冲突、画像、排程、评测")
    sub = parser.add_subparsers(dest="command", required=True)

    demo = sub.add_parser("demo", help="用演示场景跑一遍完整闭环")
    demo.add_argument("--week", help="周一日期 YYYY-MM-DD，默认本周")
    demo.add_argument("--out", help="把报告 JSON 写到这个目录/文件")
    demo.add_argument("--json", action="store_true", help="直接打印完整 JSON")
    demo.add_argument("--engine", choices=("auto", "cpsat", "heuristic"), default="auto")

    run = sub.add_parser("run", help="读真实 Planner 数据（没有就按设置回退）")
    run.add_argument("--root", help="学习根目录（含 课程对照表.md 和 Planner/）")
    run.add_argument("--planner-dir", dest="planner_dir", help="规划文件夹，默认 <root>/Planner")
    run.add_argument("--week", help="周一日期的 YYYY-MM-DD")
    run.add_argument("--mode", choices=("auto", "live", "demo"), default="auto")
    run.add_argument("--out", help="把报告 JSON 写到这个目录/文件")
    run.add_argument("--json", action="store_true")
    run.add_argument("--engine", choices=("auto", "cpsat", "heuristic"), default="auto")

    evaluate = sub.add_parser("eval", help="跑离线基准集并输出误差分类报告")
    evaluate.add_argument("--out", help="报告输出目录")
    evaluate.add_argument("--fail-on-errors", action="store_true",
                          help="有任一用例失败时返回非零")

    args = parser.parse_args(argv)
    try:
        if args.command == "eval":
            from planner_core.evaluation import run_all
            report = run_all()
            if args.out:
                path = Path(args.out)
                path.mkdir(parents=True, exist_ok=True)
                write_json(path / "report.json", report)
                print(f"评测报告已写入：{path / 'report.json'}")
            print(json.dumps({"suites": report["suites"], "totals": report["totals"]},
                             ensure_ascii=False, indent=2))
            return int(args.fail_on_errors and report["totals"]["failed"] > 0)
        report = _pipeline(args)
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
        else:
            _print_summary(report)
        _write(report, args.out)
        return 0
    except (ValueError, OSError, RuntimeError, ImportError) as exc:
        print(f"运行失败（{type(exc).__name__}）：{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
