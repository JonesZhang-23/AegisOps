import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

from filelock import FileLock

EVAL_PATH = Path(__file__).resolve().parents[2] / "chroma_db" / "research_eval.json"
HISTORY_PATH = EVAL_PATH.with_name("evaluation_history.json")
HISTORY_LIMIT = 20


def evaluate_recall(gold: tuple[str, ...], retrieved: list[str], k: int) -> dict | None:
    if not gold:
        return None
    expected = set(gold)
    matched = expected.intersection(list(dict.fromkeys(retrieved))[:k])
    return {"matched": len(matched), "relevant": len(expected), "recall": len(matched) / len(expected)}


def write_evaluation(report: dict) -> None:
    HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
    snapshot = {**report, "id": str(uuid4())}
    with FileLock(HISTORY_PATH.with_suffix(".lock"), timeout=10):
        history = [snapshot, *read_history()][:HISTORY_LIMIT]
        with NamedTemporaryFile(dir=HISTORY_PATH.parent, mode="w", encoding="utf-8", delete=False) as output:
            json.dump(history, output, ensure_ascii=False)
        Path(output.name).replace(HISTORY_PATH)


def read_history() -> list[dict]:
    try:
        return json.loads(HISTORY_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []


def read_evaluation() -> dict | None:
    for snapshot in read_history():
        if snapshot["mode"] == "live":
            return snapshot
    try:
        return json.loads(EVAL_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


def summarize_evaluation(report: dict) -> dict:
    def rate(numerator, denominator):
        return numerator / denominator if denominator else None

    total = report["total"]
    metrics = {
        "pass_rate": rate(report["passed"], total),
        "recall_at_1": report.get("recall_at_1"),
        "recall_at_5": report.get("recall_at_5"),
        "evidence_accuracy": rate(report.get("evidence_correct", 0), total) if "evidence_correct" in report else None,
        "answer_accuracy": rate(report.get("answer_correct", 0), total) if "answer_correct" in report else None,
        "mean_duration_ms": report.get("average_duration_ms"),
        "input_tokens": report.get("input_tokens"),
        "output_tokens": report.get("output_tokens"),
        "estimated_cost_usd": report.get("estimated_cost_usd"),
    }
    if ops := report.get("ops"):
        metrics.update(
            tool_selection_accuracy=rate(ops["correct_tool_selections"], ops["selection_total"]),
            tool_success_rate=rate(ops["successful_tool_calls"], ops["tool_calls"]),
            multiturn_accuracy=rate(ops["multiturn_completed"], ops["multiturn_total"]),
            ops_input_tokens=ops["input_tokens"],
            ops_output_tokens=ops["output_tokens"],
            ops_estimated_cost_usd=ops["estimated_cost_usd"],
            ops_mean_duration_ms=ops["average_duration_ms"],
        )
    return {
        **{key: report[key] for key in ("id", "mode", "version", "dataset", "model", "evaluated_at", "passed", "total")},
        "metrics": {key: value for key, value in metrics.items() if value is not None},
        "cases": [
            {"case": case["case"], "passed": case["passed"], "failures": case.get("failures", [])}
            for case in report["cases"]
        ],
    }
