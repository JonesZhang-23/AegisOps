import asyncio

from app.services import ops_eval_service


def test_ops_eval_reports_selection_completion_and_usage(monkeypatch):
    count = 0

    def invoke(question, *, history=None):
        nonlocal count
        count += 1
        calls = []
        answer = "Acknowledged"
        if count <= len(ops_eval_service.CASES):
            _, _, tool, field = ops_eval_service.CASES[count - 1]
            calls = [{"tool_name": tool, "success": True, "result": {"data": {field: True}}}]
        if history:
            answer = "OPS-EVAL-MARKER-24"
        return {"tool_calls": calls, "answer": answer, "metrics": {"input_tokens": 100, "output_tokens": 20}}

    monkeypatch.setattr(ops_eval_service, "run_agent_langchain", invoke)
    monkeypatch.delenv("EVAL_INPUT_USD_PER_MTOK", raising=False)
    monkeypatch.delenv("EVAL_OUTPUT_USD_PER_MTOK", raising=False)
    result = asyncio.run(ops_eval_service.evaluate_ops())
    assert result["correct_tool_selections"] == result["expected_data_cases"] == 3
    assert result["successful_tool_calls"] == result["tool_calls"] == 3
    assert result["multiturn_completed"] == 1
    assert result["input_tokens"] == 500
    assert result["output_tokens"] == 100
    assert result["estimated_cost_usd"] is None


def test_ops_cost_is_explicit_estimate(monkeypatch):
    monkeypatch.setenv("EVAL_INPUT_USD_PER_MTOK", "2")
    monkeypatch.setenv("EVAL_OUTPUT_USD_PER_MTOK", "4")
    assert ops_eval_service._estimate_cost(500_000, 250_000) == 2.0
    assert ops_eval_service._estimate_cost(None, 250_000) is None
