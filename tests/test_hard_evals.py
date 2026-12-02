"""Strict scoring for the hard eval cases (evals/hard.py)."""

import json
import re

from evals.hard import HERE, load_cases, score_run

MIGRATION = "shop/orders/migrations/0003_order_shipping_country_required.py"


def finding(file, line, title, body=""):
    return {
        "file": file,
        "line": line,
        "title": title,
        "body": body,
        "suggestion": None,
        "severity": "major",
        "agent": "correctness",
        "category": "bug",
    }


def case(pr):
    return next(c for c in load_cases()["cases"] if c["pr"] == pr)


def test_every_key_explains_its_own_problem():
    holdout = json.loads((HERE / "holdout2.json").read_text())["cases"]
    for c in load_cases()["cases"] + holdout:
        for bug in c["bugs"]:
            assert re.search(bug["catch_regex"], bug["problem"], re.IGNORECASE), bug["id"]


def test_right_line_wrong_reason_is_a_miss_and_a_comment_to_mark():
    wrong = finding(MIGRATION, 13, "Existing orders silently become US", "Old rows get US.")
    s = score_run({"inline": [wrong], "raw_findings": [wrong]}, case(26))
    assert s["bugs"]["migration-not-null"] == {
        "outcome": "missed",
        "located": True,
        "stage": "agent flagged the line for another reason",
    }
    assert len(s["comments"]) == 1


def test_right_line_right_reason_is_a_catch():
    right = finding(
        MIGRATION, 12, "NOT NULL change locks orders", "SET NOT NULL scans under a lock."
    )
    s = score_run({"inline": [right]}, case(26))
    assert s["bugs"]["migration-not-null"]["outcome"] == "caught"
    assert s["comments"] == []


def test_general_warning_is_vague_not_caught():
    vague = finding(
        "shop/catalog/pricing.py", 1, "Breaking change", "This may break other callers."
    )
    s = score_run({"inline": [vague]}, case(19))
    assert s["bugs"]["caller-cents"]["outcome"] == "vague"
    assert s["comments"][0]["vague_for"] == ["caller-cents"]


def test_naming_the_consequence_is_a_catch():
    named = finding(
        "shop/catalog/pricing.py", 6, "Unit change", "Callers multiply by 100 again: 100x charges."
    )
    s = score_run({"inline": [named]}, case(19))
    assert s["bugs"]["caller-cents"]["outcome"] == "caught"


def test_comments_on_tests_are_neutral():
    code = finding("shop/catalog/pricing.py", 13, "Rounding", "int() truncates")
    test = finding("shop/catalog/tests/test_pricing.py", 20, "Weak test")
    s = score_run({"inline": [code, test]}, case(21))
    assert [c["file"] for c in s["comments"]] == ["shop/catalog/pricing.py"]


def test_judge_rejected_stage():
    f = finding(
        "services/fulfillment/fulfillment/worker.py",
        24,
        "Key renamed",
        "checkout still publishes shipping_address",
    )
    s = score_run({"inline": [], "possible_issues": [{**f, "reason": "no"}]}, case(23))
    assert s["bugs"]["field-reader"]["stage"] == "judge rejected (kept as possible issue)"


def test_holdout2_set_has_its_own_keys_and_files():
    from evals.hard import SETS, example

    keys = load_cases("holdout2")
    assert [c["pr"] for c in keys["cases"]] == list(range(28, 40))
    assert len({SETS["hard"][i] for i in range(5)} & {SETS["holdout2"][i] for i in range(5)}) == 0
    ex = example(keys["cases"][0], keys["repo"], SETS["holdout2"][4])
    assert ex["split"] == "hard_holdout" and ex["inputs"]["pr"] == 28


def test_each_config_has_its_own_results_file():
    from evals.hard import results_name
    from evals.run import settings_for

    assert results_name("holdout2") == "hard2-A"  # the saved baseline
    assert results_name("holdout2", "E") == "hard2-E"
    assert results_name("hard", "E") == "hard-E"
    assert "data" not in settings_for("A").reviewers()
    assert "data" in settings_for("E").reviewers()


def test_each_config_has_its_own_manual_verdicts():
    from evals.hard import manual_path

    assert manual_path("holdout2").name == "manual2.json"
    assert manual_path("holdout2", "E").name == "manual2-E.json"
