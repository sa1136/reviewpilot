"""Hard eval cases: N+1 queries, broken callers outside the diff, cross service field mismatches,
risky migrations. Measure only: never tune prompts on these PRs (#16 to #27).

    uv run python -m evals.hard dataset              # create / refresh "reviewpilot-hard"
    uv run python -m evals.hard estimate [--reps 3]  # cost estimate, nothing runs
    uv run python -m evals.hard run [--reps 3]       # default config (experiment A), never posts
    uv run python -m evals.hard score                # strict scores from the saved runs

Strict scoring (rules in evals/hard/CRITERIA.md, fixed before any run): per bug, an inline
comment inside one of its locations (line range, +-1) is a catch if it names the real broken code
or consequence (`catch_regex`), a vague warning if it only warns in general terms (`vague_regex`),
else it does not count. Every other inline comment outside test files is marked valid or false by
hand in evals/hard/manual.json; manual verdicts are the final score and `score` shows both. Runs
are saved to evals/results/hard-A.jsonl, so they count toward the shared eval budget.
"""

import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

from evals.run import BUDGET_USD, RESULTS, SAFETY, per_review_estimate, settings_for, spent
from evals.target import make_target
from reviewpilot.router import is_test

HERE = Path(__file__).parent / "hard"
KEYS = HERE / "keys.json"
MANUAL = HERE / "manual.json"
DATASET = "reviewpilot-hard"
EXPERIMENT = "hard-A"
TOLERANCE = 1


def load_cases() -> dict:
    return json.loads(KEYS.read_text())


def example(case: dict, repo: str) -> dict:
    return {
        "inputs": {"repo": repo, "pr": case["pr"]},
        "outputs": {k: case[k] for k in ("case", "type", "clean", "bugs")},
        "metadata": {"case": case["case"], "type": case["type"], "clean_pr": case["clean"]},
        "split": "hard",
    }


def sync_dataset(client) -> tuple:
    keys = load_cases()
    if client.has_dataset(dataset_name=DATASET):
        dataset = client.read_dataset(dataset_name=DATASET)
    else:
        dataset = client.create_dataset(DATASET, description=keys["note"])
    existing = {ex.inputs["pr"]: ex for ex in client.list_examples(dataset_id=dataset.id)}
    for case in keys["cases"]:
        ex = example(case, keys["repo"])
        if case["pr"] in existing:
            client.update_example(existing.pop(case["pr"]).id, **ex)
        else:
            client.create_example(dataset_id=dataset.id, **ex)
    for stale in existing.values():
        client.delete_example(stale.id)
    return dataset, len(keys["cases"])


# ---- scoring -----------------------------------------------------------------------------------


def located(finding: dict, bug: dict) -> bool:
    return any(
        finding["file"] == loc["file"]
        and loc["lines"][0] - TOLERANCE <= finding["line"] <= loc["lines"][1] + TOLERANCE
        for loc in bug["locations"]
    )


OUTCOMES = ("caught", "vague", "missed")  # best first


def outcome(finding: dict, bug: dict) -> str:
    """caught, vague or missed for one comment against one bug (regex first pass)."""
    if not located(finding, bug):
        return "missed"
    text = " ".join(str(finding.get(k) or "") for k in ("title", "body", "suggestion"))
    if re.search(bug["catch_regex"], text, re.IGNORECASE):
        return "caught"
    if re.search(bug["vague_regex"], text, re.IGNORECASE):
        return "vague"
    return "missed"


def best(findings: list[dict], bug: dict) -> str:
    return min((outcome(f, bug) for f in findings), key=OUTCOMES.index, default="missed")


def where_found(outputs: dict, bug: dict) -> str:
    """The furthest stage a catching or vague finding reached, for miss analysis."""

    def hits(items):
        return [f for f in items if outcome(f, bug) != "missed"]

    if hits(outputs.get("inline", [])):
        return "inline"
    if hits(outputs.get("nits", [])) or hits(outputs.get("overflow", [])):
        return "accepted, not inline (nit or overflow)"
    if hits(outputs.get("possible_issues", [])):
        return "judge rejected (kept as possible issue)"
    dropped = hits(outputs.get("dropped_findings", []))
    if dropped:
        return f"validate dropped ({dropped[0]['reason'].split(':')[0]})"
    if hits(outputs.get("raw_findings", [])):
        return "judge rejected"
    if any(located(f, bug) for f in outputs.get("raw_findings", [])):
        return "agent flagged the line for another reason"
    return "no agent flagged it"


def comment_id(pr: int, rep: int, f: dict) -> str:
    return f"{pr}:{rep}:{f['file']}:{f['line']}:{f['title'][:50]}"


def score_run(outputs: dict, case: dict) -> dict:
    """Regex scores for one run. `comments` lists every inline comment outside test files that
    is not a catch: each needs a manual valid or false verdict."""
    inline = outputs.get("inline", [])
    bugs = {
        bug["id"]: {
            "outcome": best(inline, bug),
            "located": any(located(f, bug) for f in inline),
            "stage": where_found(outputs, bug),
        }
        for bug in case["bugs"]
    }
    comments = []
    for f in inline:
        if is_test(f["file"]):
            continue
        kinds = [outcome(f, b) for b in case["bugs"]]
        if "caught" in kinds:
            continue
        comments.append(
            {
                **f,
                "vague_for": [
                    b["id"] for b, k in zip(case["bugs"], kinds, strict=True) if k == "vague"
                ],
            }
        )
    return {"bugs": bugs, "comments": comments, "clean": case["clean"]}


def langsmith_evaluator(outputs: dict, reference_outputs: dict) -> dict:
    """Regex first pass only; the final score is manual (see `score`)."""
    s = score_run(outputs, reference_outputs)
    results = [s["bugs"][b]["outcome"] for b in s["bugs"]]
    clean = reference_outputs["clean"]
    return {
        "results": [
            {"key": "hard_caught_regex", "score": None if clean else results.count("caught")},
            {"key": "hard_vague_regex", "score": None if clean else results.count("vague")},
            {"key": "hard_bugs", "score": None if clean else len(results)},
            {"key": "hard_comments_clean_twin", "score": len(s["comments"]) if clean else None},
            {"key": "cost_usd", "score": outputs.get("cost_usd")},
            {"key": "latency_s", "score": outputs.get("latency_s")},
        ]
    }


# ---- commands ----------------------------------------------------------------------------------


def estimate(reps: int) -> float:
    return per_review_estimate("A") * len(load_cases()["cases"]) * reps * SAFETY


def run(client, reps: int, concurrency: int) -> int:
    from langsmith import evaluate

    cost, total = estimate(reps), spent()
    print(f"{EXPERIMENT}: 12 PRs x {reps} reps, estimated ${cost:.3f} "
          f"(spent so far ${total:.3f}, budget ${BUDGET_USD:.2f})")  # fmt: skip
    if total + cost > BUDGET_USD:
        print(f"Refused: ${total + cost:.3f} would exceed the ${BUDGET_USD:.2f} budget.")
        return 1
    settings = settings_for("A")
    cases = {c["pr"]: c for c in load_cases()["cases"]}
    results = evaluate(
        make_target(settings),
        data=list(client.list_examples(dataset_name=DATASET)),
        evaluators=[langsmith_evaluator],
        experiment_prefix=EXPERIMENT,
        description="Hard cases, default config (3 agents, Haiku, max_retries 2)",
        metadata={
            "experiment": EXPERIMENT,
            "agent_model": settings.agent_model,
            "judge_model": settings.judge_model,
        },  # fmt: skip
        num_repetitions=reps,
        max_concurrency=concurrency,
    )
    seen: dict[int, int] = defaultdict(int)
    RESULTS.mkdir(exist_ok=True)
    with (RESULTS / f"{EXPERIMENT}.jsonl").open("a") as out:
        for row in results:
            pr = row["example"].inputs["pr"]
            seen[pr] += 1
            outputs = row["run"].outputs or {}
            record = {
                "experiment": EXPERIMENT,
                "langsmith_experiment": results.experiment_name,
                "pr": pr,
                "split": "hard",
                "rep": seen[pr],
                "error": row["run"].error,
                "outputs": outputs,
                "scores": score_run(outputs, cases[pr]) if outputs else {},
            }
            out.write(json.dumps(record) + "\n")
    print(f"Saved {sum(seen.values())} runs. LangSmith experiment: {results.experiment_name}")
    print(f"Spent so far: ${spent():.3f}")
    return 0


def load_runs() -> list[dict]:
    path = RESULTS / f"{EXPERIMENT}.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def score() -> int:
    """Print every bug result and every comment to mark, regex verdict next to the manual one."""
    cases = {c["pr"]: c for c in load_cases()["cases"]}
    manual = json.loads(MANUAL.read_text()) if MANUAL.exists() else {"bugs": {}, "comments": {}}
    for r in sorted(load_runs(), key=lambda r: (r["pr"], r["rep"])):
        pr, rep = r["pr"], r["rep"]
        if not r.get("outputs"):
            print(f"#{pr} rep {rep}: RUN FAILED: {r.get('error')}")
            continue
        s = score_run(r["outputs"], cases[pr])
        for bug_id, b in s["bugs"].items():
            m = manual["bugs"].get(f"{pr}:{rep}:{bug_id}", {}).get("verdict", "(unmarked)")
            print(
                f"#{pr} rep {rep} BUG {bug_id}: regex={b['outcome']} manual={m} stage={b['stage']}"
            )
        for f in s["comments"]:
            cid = comment_id(pr, rep, f)
            m = manual["comments"].get(cid, {}).get("verdict", "(unmarked)")
            vague = f" vague_for={f['vague_for']}" if f["vague_for"] else ""
            print(f"#{pr} rep {rep} COMMENT {cid} [{f['severity']}] manual={m}{vague}")
    return 0


def main(argv: list[str] | None = None) -> int:
    from dotenv import load_dotenv

    load_dotenv()
    parser = argparse.ArgumentParser(prog="python -m evals.hard")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("dataset")
    est = sub.add_parser("estimate")
    est.add_argument("--reps", type=int, default=3)
    run_p = sub.add_parser("run")
    run_p.add_argument("--reps", type=int, default=3)
    run_p.add_argument("--concurrency", type=int, default=4)
    sub.add_parser("score")
    args = parser.parse_args(argv)

    if args.command == "estimate":
        print(f"{EXPERIMENT}: 12 PRs x {args.reps} reps, estimated ${estimate(args.reps):.3f}; "
              f"spent so far ${spent():.3f} of ${BUDGET_USD:.2f}")  # fmt: skip
        return 0
    if args.command == "score":
        return score()
    from langsmith import Client

    client = Client()
    if args.command == "dataset":
        dataset, n = sync_dataset(client)
        print(f"Dataset {dataset.name}: {n} examples")
        return 0
    return run(client, args.reps, args.concurrency)


if __name__ == "__main__":
    sys.exit(main())
