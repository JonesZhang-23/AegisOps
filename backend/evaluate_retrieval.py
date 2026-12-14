"""Compare BM25, BGE, adaptive RRF and local reranking on fixed suites."""
import argparse
import json

from app.services.retrieval_eval import BUSINESS, CASES, evaluate, save_run

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=["all", "ops", "business"], default="all")
    args = parser.parse_args()
    runs = [evaluate(path) for name, path in [("business", BUSINESS), ("ops", CASES)]
            if args.suite in ("all", name)]
    for run in runs:
        save_run(run)
        print(run["dataset"], json.dumps({mode: {k: v for k, v in scores.items() if k != "misses"}
                                         for mode, scores in run["summary"].items()}, indent=2))
