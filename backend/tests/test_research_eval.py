from app.services.research_eval_service import evaluate_recall


def test_recall_counts_unique_relevant_sources_within_cutoff():
    gold = ("wiki", "public")
    assert evaluate_recall(gold, ["wiki", "wiki", "public"], 1)["recall"] == 0.5
    assert evaluate_recall(gold, ["wiki", "wiki", "public"], 2)["recall"] == 1
    assert evaluate_recall(gold, [], 5)["recall"] == 0
    assert evaluate_recall((), ["irrelevant"], 5) is None
