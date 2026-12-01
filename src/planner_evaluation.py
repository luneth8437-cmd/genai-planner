"""Offline evaluation of the project's real normalization and conflict APIs.

    python -I -B src/planner_evaluation.py --suite all --out 运行/评测

Only synthetic fixtures are read by default. No credentials, account access,
Planner state, publication, synchronization, or web/MCP registrations are used.
"""
from __future__ import annotations

import argparse
from collections import Counter
from copy import deepcopy
import csv
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
import time

sys.dont_write_bytecode = True
SRC = Path(__file__).resolve().parent
PROJECT = SRC.parent
sys.path.insert(0, str(SRC))

FIELDS = ("course_key", "task_type", "task_number", "title_key", "due_at",
          "due_date", "due_precision", "requires_review", "issues")
IDENTITY = ("course_key", "task_type", "task_number", "title_key")
FIELD_ERRORS = {"course_key": "COURSE_ALIGNMENT", "task_type": "TASK_TYPE",
                "task_number": "TASK_NUMBER", "title_key": "ENTITY_KEY",
                "due_at": "WRONG_DEADLINE", "due_date": "DATE_PRECISION",
                "due_precision": "DATE_PRECISION", "requires_review": "REVIEW_ROUTING",
                "issues": "UNCERTAINTY_GUARD"}


def rate(a, b):
    return a / b if b else None


def prf(tp, fp, fn):
    return {"tp": tp, "fp": fp, "fn": fn, "precision": rate(tp, tp+fp),
            "recall": rate(tp, tp+fn), "f1": rate(2*tp, 2*tp+fp+fn)}


def instant(value):
    if not isinstance(value, str):
        raise ValueError("ISO datetime required")
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("timestamp must include an offset")
    return result.astimezone(timezone.utc)


def equal(field, a, b):
    if field == "due_at" and a is not None and b is not None:
        try:
            return instant(a) == instant(b)
        except (TypeError, ValueError):
            return False
    # Avoid accepting True as the integer 1.
    return type(a) is type(b) and a == b


def validate_cases(cases):
    if not isinstance(cases, list) or not cases:
        raise ValueError("a non-empty cases list is required")
    ids = set()
    for row in cases:
        if not isinstance(row, dict) or not isinstance(row.get("case_id"), str) or not row["case_id"]:
            raise ValueError("every case needs a non-empty case_id")
        if row["case_id"] in ids:
            raise ValueError("duplicate case_id")
        ids.add(row["case_id"])
        if not isinstance(row.get("input"), dict) or not isinstance(row.get("expected"), dict):
            raise ValueError("case input and expected must be objects")


def flatten_normalized(row):
    """Keep the repository's date precision instead of inventing midnight/23:59."""
    due = row["times"]["due"]
    return {**{field: row.get(field) for field in FIELDS if not field.startswith("due_")},
            "due_at": row.get("due_at"), "due_date": due["date"], "due_precision": due["precision"]}


def has_linked_deadline(row):
    return row.get("due_at") is not None and isinstance(row.get("course_key"), str) and bool(row["course_key"])


def finish(name, metrics, errors, cases):
    counts = Counter()
    for error in errors:
        counts[error["code"]] += error.get("count", 1)
    return {"suite": name, "metrics": metrics,
            "error_counts": dict(sorted(counts.items())),
            "errors": errors, "cases": cases}


def evaluate_normalization(cases, predict):
    """predict receives input only; returns a flattened normalized observation."""
    validate_cases(cases)
    for case in cases:
        expected = case["expected"]
        if set(expected) != set(FIELDS):
            raise ValueError("normalization gold must specify every field in FIELDS")
        if expected["due_at"] is not None:
            instant(expected["due_at"])
    counters = {field: [0, 0] for field in FIELDS}
    errors, results = [], []
    tp = gold_positive = pred_positive = 0
    for case in cases:
        cid, expected = case["case_id"], case["expected"]
        start = len(errors)
        gold_positive += int(has_linked_deadline(expected))
        actual = None
        try:
            actual = predict(deepcopy(case["input"]))
            if not isinstance(actual, dict) or set(actual) != set(FIELDS):
                raise ValueError("adapter returned an incomplete normalized observation")
        except Exception as exc:
            errors.append({"case_id": cid, "code": "TARGET_EXCEPTION", "detail": type(exc).__name__})
        if actual is not None and isinstance(actual, dict) and set(actual) == set(FIELDS):
            pred_positive += int(has_linked_deadline(actual))
            identity_ok = all(equal(f, expected[f], actual[f]) for f in IDENTITY)
            tp += int(has_linked_deadline(expected) and identity_ok and equal("due_at", expected["due_at"], actual["due_at"]))
        else:
            actual = {}
        for field in FIELDS:
            ok = field in actual and equal(field, expected[field], actual[field])
            counters[field][0] += int(ok)
            counters[field][1] += 1
            if not ok:
                errors.append({"case_id": cid, "code": FIELD_ERRORS[field], "field": field,
                               "expected": expected[field], "actual": actual.get(field)})
        results.append({"case_id": cid, "passed": len(errors) == start,
                        "policy_assumption": case.get("policy_assumption"), "actual": actual})
    return finish("normalization", {
        "case_count": len(cases), "exact_case_rate": rate(sum(c["passed"] for c in results), len(cases)),
        "per_field": {f: {"correct": n, "total": d, "accuracy": rate(n, d)} for f, (n, d) in counters.items()},
        "linked_deadline": prf(tp, pred_positive-tp, gold_positive-tp),
    }, errors, results)


def conflict_key(row):
    """Match semantic events, not volatile generated_at or content-hash IDs."""
    required = ("rule", "severity", "change_id", "date", "affected")
    if not isinstance(row, dict) or any(k not in row for k in required):
        raise ValueError("conflict is missing required fields")
    if not all(isinstance(row[k], str) for k in required[:-1]):
        raise ValueError("conflict labels must be strings")
    if not isinstance(row["affected"], list) or not all(isinstance(x, str) for x in row["affected"]):
        raise ValueError("affected must be a list of IDs")
    interval = row.get("interval")
    if interval is not None and (not isinstance(interval, list) or len(interval) != 2 or
                                 not all(type(v) is int for v in interval)):
        raise ValueError("interval must be null or two integer minutes")
    return (*[row[k] for k in required[:-1]], tuple(sorted(row["affected"])),
            tuple(interval) if interval is not None else None)


def event_json(key):
    return dict(zip(("rule", "severity", "change_id", "date", "affected", "interval"), key))


def evaluate_conflicts(cases, predict):
    validate_cases(cases)
    for case in cases:
        expected = case["expected"]
        if set(expected) != {"conflicts", "needs_review"} or not all(isinstance(expected[k], list) for k in expected):
            raise ValueError("conflict gold needs conflicts and needs_review lists")
        for row in expected["conflicts"]:
            conflict_key(row)
        if not all(isinstance(x, str) for x in expected["needs_review"]):
            raise ValueError("gold needs_review must contain change IDs")
    errors, results = [], []
    totals = {"conflicts": [0, 0, 0], "needs_review": [0, 0, 0]}
    for case in cases:
        cid, expected, start = case["case_id"], case["expected"], len(errors)
        gold = {"conflicts": Counter(conflict_key(r) for r in expected["conflicts"]),
                "needs_review": Counter(expected["needs_review"])}
        predicted = {"conflicts": Counter(), "needs_review": Counter()}
        try:
            raw = predict(deepcopy(case["input"]))
            if not isinstance(raw, dict) or not all(isinstance(raw.get(k), list) for k in predicted):
                raise ValueError("invalid conflict report")
            predicted["conflicts"] = Counter(conflict_key(r) for r in raw["conflicts"])
            ids = [r["change_id"] for r in raw["needs_review"]]
            if not all(isinstance(x, str) for x in ids):
                raise ValueError("invalid review IDs")
            predicted["needs_review"] = Counter(ids)
        except Exception as exc:
            errors.append({"case_id": cid, "code": "TARGET_EXCEPTION", "detail": type(exc).__name__})
            predicted = {"conflicts": Counter(), "needs_review": Counter()}
        for category in totals:
            g, p = gold[category], predicted[category]
            tp, fp, fn = sum((g & p).values()), sum((p-g).values()), sum((g-p).values())
            for i, count in enumerate((tp, fp, fn)):
                totals[category][i] += count
            for direction, delta in (("SPURIOUS", p-g), ("MISSED", g-p)):
                for key, count in delta.items():
                    errors.append({"case_id": cid, "code": f"{direction}_{category.upper()}",
                                   "count": count, "actual" if direction == "SPURIOUS" else "expected":
                                       event_json(key) if category == "conflicts" else key})
        results.append({"case_id": cid, "passed": len(errors) == start,
                        "policy_assumption": case.get("policy_assumption"),
                        "conflicts": [event_json(k) for k in predicted["conflicts"].elements()],
                        "needs_review": list(predicted["needs_review"].elements())})
    return finish("conflicts", {"case_count": len(cases),
                               "exact_case_rate": rate(sum(c["passed"] for c in results), len(cases)),
                               **{k: prf(*v) for k, v in totals.items()}}, errors, results)


def read_suite(path):
    path = Path(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("version") != 1:
        raise ValueError("unsupported benchmark version")
    import planner
    planner.assert_safe_data(data)
    validate_cases(data.get("cases"))
    return data


def run_suite(name, path=None):
    path = Path(path or PROJECT / "tests" / "fixtures" / "evaluation" / f"{name}.json")
    data = read_suite(path)
    started = time.perf_counter()
    if name == "normalization":
        from course_map import load_course_map
        from task_normalization import TaskNormalizer
        course_map = PROJECT / data["course_map"]
        rules = data.get("rules", {})
        normalizer = TaskNormalizer(load_course_map(course_map), **rules)
        result = evaluate_normalization(data["cases"], lambda record: flatten_normalized(normalizer.normalize(record)))
        files = [SRC / "task_normalization.py", course_map]
    elif name == "conflicts":
        from conflict_engine import detect
        result = evaluate_conflicts(data["cases"], lambda record: detect(**record))
        files = [SRC / "conflict_engine.py", SRC / "commute.py"]
    else:
        raise ValueError("unknown suite")
    result.update(dataset_id=data.get("dataset_id"), synthetic=data.get("synthetic"),
                  fixture_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                  target_sha256={f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in files},
                  local_evaluation_elapsed_ms=round((time.perf_counter()-started)*1000, 3))
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description="离线评测真实归一化与冲突接口，不读取个人学习记录")
    parser.add_argument("--suite", choices=("all", "normalization", "conflicts"), default="all")
    parser.add_argument("--cases", help="自定义基准文件，仅与单一 suite 一起使用")
    parser.add_argument("--out", help="明确指定后才写入 JSON/CSV 报告")
    parser.add_argument("--fail-on-errors", action="store_true")
    args = parser.parse_args(argv)
    if args.cases and args.suite == "all":
        parser.error("--cases requires a single suite")
    try:
        names = ("normalization", "conflicts") if args.suite == "all" else (args.suite,)
        results = [run_suite(name, args.cases) for name in names]
        output = {"version": 1, "suites": results,
                  "not_evaluated": ["raw_text_genai_extraction", "time_slot_scheduling", "quiz_probability_calibration"]}
        if args.out:
            import planner
            planner.assert_safe_data(output)
            out = Path(args.out)
            out.mkdir(parents=True, exist_ok=True)
            (out / "report.json").write_text(json.dumps(output, ensure_ascii=False, indent=2, allow_nan=False)+"\n", encoding="utf-8")
            with (out / "errors.csv").open("w", encoding="utf-8-sig", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=("suite", "case_id", "code", "field", "count", "expected", "actual", "detail"))
                writer.writeheader()
                for result in results:
                    for row in result["errors"]:
                        values = {key: json.dumps(val, ensure_ascii=False) if isinstance(val, (dict, list, tuple)) else val
                                  for key, val in {"suite": result["suite"], **row}.items()}
                        writer.writerow(values)
        print(json.dumps({"suites": [{k: r[k] for k in ("suite", "dataset_id", "synthetic", "metrics", "error_counts")} for r in results],
                          "not_evaluated": output["not_evaluated"]}, ensure_ascii=False, indent=2, allow_nan=False))
        return int(args.fail_on_errors and any(r["errors"] for r in results))
    except (OSError, ValueError, TypeError, KeyError) as exc:
        # Exception messages may contain external input; don't echo them.
        print(f"评测输入或输出失败（{type(exc).__name__}），请核对基准格式与输出目录。", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
