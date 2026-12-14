"""Run the release acceptance cases against the deployed research services."""

import argparse
import asyncio
import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from statistics import mean
from time import monotonic

from app.services.wiki_research_service import run_wiki_research
from app.services.research_eval_service import evaluate_recall, write_evaluation
from app.core.telemetry import estimate_model_cost

WIKI_REDIS = "http://127.0.0.1:3000/en/home"
SO_START_REDIS = "https://stackoverflow.com/a/42858651"


@dataclass(frozen=True)
class Case:
    name: str
    question: str
    public_query: str | None = None
    expected_answer: str | None = None
    expected_quote: str | None = None
    relevant_sources: tuple[str, ...] = ()
    extra_answer: str | None = None


CASES = (
    Case(
        "wiki-citation",
        "What does Redis respond to PING, according to the sample page?",
        expected_answer="PONG",
        expected_quote="PONG",
        relevant_sources=(WIKI_REDIS,),
    ),
    Case(
        "wiki-and-public-evidence",
        "What does Redis respond to PING, and what command starts a local Redis server when it is not running?",
        public_query="Redis PING",
        expected_answer="PONG",
        expected_quote="PONG",
        relevant_sources=(WIKI_REDIS, SO_START_REDIS),
        extra_answer="redis-server",
    ),
    Case(
        "insufficient-evidence",
        "According to the evidence, what is the Redis project's exact initial funding amount?",
    ),
)


def evaluate_result(case: Case, result: dict) -> list[str]:
    evidence = result["evidence"]
    report = result["report"]
    citations = report["citations"]
    failures = []
    for citation in citations:
        if not any(
            citation["source_url"] == item["source_url"] and citation["quote"] in item["content"]
            for item in evidence
        ):
            failures.append("citation does not match retrieved evidence")
    if case.expected_answer is None:
        if citations or "证据不足" not in report["answer"]:
            failures.append("unsupported question did not produce an evidence-insufficiency response")
    elif case.expected_answer not in report["answer"] or not any(
        case.expected_quote in citation["quote"] for citation in citations
    ):
        failures.append("expected answer and supporting quote were not both present")
    if case.extra_answer and case.extra_answer not in report["answer"]:
        failures.append("public evidence answer was missing")
    if case.public_query and (
        result.get("public_search") != "found"
        or not any(item.get("source_type") == "stack_overflow" for item in evidence)
        or not any(item.get("source_type", "wiki") == "wiki" for item in evidence)
    ):
        failures.append("both Wiki and public evidence were not retrieved")
    return failures


def collect_metrics(case: Case, result: dict) -> dict:
    evidence = result.get("evidence", [])
    sources = list(dict.fromkeys(item["source_url"] for item in evidence))
    citations = result.get("report", {}).get("citations", [])
    answer = result.get("report", {}).get("answer", "")
    if case.expected_answer is None:
        answer_correct = not citations and ("证据不足" in answer or "未检索到可用的证据" in answer)
    else:
        answer_correct = case.expected_answer in answer and (
            case.extra_answer is None or case.extra_answer in answer
        )
    valid = sum(
        any(citation["source_url"] == item["source_url"] and citation["quote"] in item["content"]
            for item in evidence)
        for citation in citations
    )
    return {
        "relevant_sources": case.relevant_sources,
        "retrieved_sources": sources,
        "recall_at_1": evaluate_recall(case.relevant_sources, sources, 1),
        "recall_at_5": evaluate_recall(case.relevant_sources, sources, 5),
        "valid_citations": valid,
        "citation_count": len(citations),
        "answer_correct": answer_correct,
    }


async def main(with_ops: bool = False, version: str = "2.0") -> int:
    rows = []
    usage = []
    for case in CASES:
        started = monotonic()
        result = {}
        try:
            result = await run_wiki_research(
                case.question, [], 2, True, public_query=case.public_query,
            )
            failures = evaluate_result(case, result)
        except Exception as error:
            failures = [f"research pipeline failed ({type(error).__name__})"]
        usage += list(result.get("metrics", {}).values())
        row = {
            "case": case.name, "question": case.question, "passed": not failures,
            "duration_ms": round((monotonic() - started) * 1000), "failures": failures,
            "expected_abstention": case.expected_answer is None,
            "evidence_judgment_correct": result.get("evidence_sufficient") == (case.expected_answer is not None),
            **collect_metrics(case, result),
        }
        rows.append(row)
        print(json.dumps(row))
    total = sum(row["passed"] for row in rows)
    complete_usage = len(usage) == len(rows) * 2 and all(
        "input_tokens" in stage and "output_tokens" in stage for stage in usage
    )
    input_tokens = sum(stage["input_tokens"] for stage in usage) if complete_usage else None
    output_tokens = sum(stage["output_tokens"] for stage in usage) if complete_usage else None
    snapshot = {
        "mode": "live", "version": version, "dataset": "agent-live-v1" if with_ops else "research-live-v1",
        "model": os.getenv("LLM_MODEL"),
        "evaluated_at": datetime.now(timezone.utc).isoformat(),
        "passed": total, "total": len(rows),
        "labeled_cases": sum(bool(row["relevant_sources"]) for row in rows),
        "recall_at_1": mean(row["recall_at_1"]["recall"] for row in rows if row["recall_at_1"] is not None),
        "recall_at_5": mean(row["recall_at_5"]["recall"] for row in rows if row["recall_at_5"] is not None),
        "valid_citations": sum(row["valid_citations"] for row in rows),
        "citation_count": sum(row["citation_count"] for row in rows),
        "abstention_passed": sum(row["expected_abstention"] and row["passed"] for row in rows),
        "abstention_total": sum(row["expected_abstention"] for row in rows),
        "cases": rows,
        "evidence_correct": sum(row["evidence_judgment_correct"] for row in rows),
        "answer_correct": sum(row["answer_correct"] for row in rows),
        "average_duration_ms": round(mean(row["duration_ms"] for row in rows)),
        "input_tokens": input_tokens, "output_tokens": output_tokens,
        "estimated_cost_usd": estimate_model_cost(input_tokens, output_tokens),
    }
    if with_ops:
        from app.services.ops_eval_service import evaluate_ops

        snapshot["ops"] = await evaluate_ops()
        print(json.dumps({"ops": snapshot["ops"]}))
    write_evaluation(snapshot)
    print(f"{total}/{len(CASES)} acceptance cases passed")
    ops = snapshot.get("ops")
    ops_ok = ops is None or (
        ops["correct_tool_selections"] == ops["selection_total"]
        and ops["expected_data_cases"] == ops["selection_total"]
        and ops["multiturn_completed"] == ops["multiturn_total"]
    )
    return int(total != len(CASES) or not ops_ok)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--with-ops", action="store_true", help="Also evaluate real Redis tool selection and chat")
    parser.add_argument("--version", default="2.0", help="Release label used in comparisons")
    parser.add_argument("--regression", action="store_true", help="Run the offline failure and recovery cases")
    args = parser.parse_args()
    if args.regression:
        from app.services.regression_eval_service import evaluate_regressions

        raise SystemExit(asyncio.run(evaluate_regressions(args.version)))
    raise SystemExit(asyncio.run(main(args.with_ops, args.version)))
