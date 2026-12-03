"""Hard eval cases: N+1 queries, broken callers outside the diff, cross service field mismatches,
risky migrations. Measure only: never tune prompts on these PRs (#16 to #27).

    uv run python -m evals.hard dataset              # create / refresh "reviewpilot-hard"
    uv run python -m evals.hard estimate [--reps 3]  # cost estimate, nothing runs
    uv run python -m evals.hard run [--reps 3]       # default config (experiment A), never posts
    uv run python -m evals.hard score                # strict scores from the saved runs

`--config E` (4 agents, with the data agent) writes to its own results file, e.g. hard2-E.jsonl,
with verdicts in manual2-E.json. `--config F` adds the context step (hard2-F.jsonl); each saved
run keeps its references blocks, to check later whether retrieval had the broken code.

Every command takes `--set holdout2` for hard holdout set 2 (PRs #28 to #39, `holdout2.json`,
frozen before any fix): dataset "reviewpilot-hard2", runs in evals/results/hard2-A.jsonl,
manual verdicts in evals/hard/manual2.json. Never tune on it either.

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

from evals.run import (
    BUDGET_USD,
    EXPERIMENTS,
    RESULTS,
    SAFETY,
    per_review_estimate,
    settings_for,
    spent,
)
from evals.target import make_target
from reviewpilot.router import is_test

HERE = Path(__file__).parent / "hard"
TOLERANCE = 1

# name: (answer keys, manual verdicts, LangSmith dataset, experiment and results file, split)
SETS = {
    "hard": ("keys.json", "manual.json", "reviewpilot-hard", "hard-A", "hard"),
    "holdout2": ("holdout2.json", "manual2.json", "reviewpilot-hard2", "hard2-A", "hard_holdout"),
}


def load_cases(name: str = "hard") -> dict:
    return json.loads((HERE / SETS[name][0]).read_text())


def example(case: dict, repo: str, split: str = "hard") -> dict:
    return {
        "inputs": {"repo": repo, "pr": case["pr"]},
        "outputs": {k: case[k] for k in ("case", "type", "clean", "bugs")},
        "metadata": {"case": case["case"], "type": case["type"], "clean_pr": case["clean"]},
        "split": split,
    }


def sync_dataset(client, name: str = "hard") -> tuple:
    keys = load_cases(name)
    _, _, dataset_name, _, split = SETS[name]
    if client.has_dataset(dataset_name=dataset_name):
        dataset = client.read_dataset(dataset_name=dataset_name)
    else:
        dataset = client.create_dataset(dataset_name, description=keys["note"])
    existing = {ex.inputs["pr"]: ex for ex in client.list_examples(dataset_id=dataset.id)}
    for case in keys["cases"]:
        ex = example(case, keys["repo"], split)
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


def results_name(name: str, config: str = "A") -> str:
    """Results file and experiment name. Each config gets its own, so a baseline is never mixed
    with later runs."""
    experiment = SETS[name][3]
    return experiment if config == "A" else f"{experiment.removesuffix('-A')}-{config}"


def estimate(reps: int, name: str = "hard", config: str = "A") -> float:
    return per_review_estimate(config) * len(load_cases(name)["cases"]) * reps * SAFETY


def run(client, reps: int, concurrency: int, name: str = "hard", config: str = "A") -> int:
    from langsmith import evaluate

    _, _, dataset_name, _, split = SETS[name]
    experiment = results_name(name, config)
    n = len(load_cases(name)["cases"])
    cost, total = estimate(reps, name, config), spent()
    print(f"{experiment}: {n} PRs x {reps} reps, estimated ${cost:.3f} "
          f"(spent so far ${total:.3f}, budget ${BUDGET_USD:.2f})")  # fmt: skip
    if total + cost > BUDGET_USD:
        print(f"Refused: ${total + cost:.3f} would exceed the ${BUDGET_USD:.2f} budget.")
        return 1
    settings = settings_for(config)
    cases = {c["pr"]: c for c in load_cases(name)["cases"]}
    results = evaluate(
        make_target(settings),
        data=list(client.list_examples(dataset_name=dataset_name)),
        evaluators=[langsmith_evaluator],
        experiment_prefix=experiment,
        description=f"Hard cases ({name}), {EXPERIMENTS[config][0]}",
        metadata={
            "experiment": experiment,
            "agent_model": settings.agent_model,
            "judge_model": settings.judge_model,
        },  # fmt: skip
        num_repetitions=reps,
        max_concurrency=concurrency,
    )
    seen: dict[int, int] = defaultdict(int)
    RESULTS.mkdir(exist_ok=True)
    with (RESULTS / f"{experiment}.jsonl").open("a") as out:
        for row in results:
            pr = row["example"].inputs["pr"]
            seen[pr] += 1
            outputs = row["run"].outputs or {}
            record = {
                "experiment": experiment,
                "langsmith_experiment": results.experiment_name,
                "pr": pr,
                "split": split,
                "rep": seen[pr],
                "error": row["run"].error,
                "outputs": outputs,
                "scores": score_run(outputs, cases[pr]) if outputs else {},
            }
            out.write(json.dumps(record) + "\n")
    print(f"Saved {sum(seen.values())} runs. LangSmith experiment: {results.experiment_name}")
    print(f"Spent so far: ${spent():.3f}")
    return 0


def load_runs(name: str = "hard", config: str = "A") -> list[dict]:
    path = RESULTS / f"{results_name(name, config)}.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def manual_path(name: str, config: str = "A") -> Path:
    """Verdicts are per config: comment ids repeat across runs of the same PRs."""
    path = HERE / SETS[name][1]
    return path if config == "A" else path.with_stem(f"{path.stem}-{config}")


def load_manual(name: str = "hard", config: str = "A") -> dict:
    path = manual_path(name, config)
    return json.loads(path.read_text()) if path.exists() else {"bugs": {}, "comments": {}}


def score(name: str = "hard", config: str = "A") -> int:
    """Print every bug result and every comment to mark, regex verdict next to the manual one."""
    cases = {c["pr"]: c for c in load_cases(name)["cases"]}
    manual = load_manual(name, config)
    for r in sorted(load_runs(name, config), key=lambda r: (r["pr"], r["rep"])):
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
    parser.add_argument("--set", dest="name", choices=SETS, default="hard")
    parser.add_argument("--config", choices=sorted(EXPERIMENTS), default="A")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("dataset")
    est = sub.add_parser("estimate")
    est.add_argument("--reps", type=int, default=3)
    run_p = sub.add_parser("run")
    run_p.add_argument("--reps", type=int, default=3)
    run_p.add_argument("--concurrency", type=int, default=4)
    sub.add_parser("score")
    args = parser.parse_args(argv)

    name = args.name
    if args.command == "estimate":
        n = len(load_cases(name)["cases"])
        print(f"{results_name(name, args.config)}: {n} PRs x {args.reps} reps, "
              f"estimated ${estimate(args.reps, name, args.config):.3f}; "
              f"spent so far ${spent():.3f} of ${BUDGET_USD:.2f}")  # fmt: skip
        return 0
    if args.command == "score":
        return score(name, args.config)
    from langsmith import Client

    client = Client()
    if args.command == "dataset":
        dataset, n = sync_dataset(client, name)
        print(f"Dataset {dataset.name}: {n} examples")
        return 0
    return run(client, args.reps, args.concurrency, name, args.config)


if __name__ == "__main__":
    sys.exit(main())
