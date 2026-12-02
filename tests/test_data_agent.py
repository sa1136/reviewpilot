"""The data agent: what it is shown, its schema and its lane. FakeModel only."""

import json

from reviewpilot.config import Settings
from reviewpilot.graph import build_graph, run_review
from reviewpilot.llm import FakeModel, fake_factory, schema_for
from reviewpilot.models import (
    AgentOutput,
    DataAgentOutput,
    DataFinding,
    Finding,
    FindingDecision,
    JudgeVerdict,
)
from tests.test_graph import FakeGitHub

VIEWS = "@@ -1,1 +1,3 @@\n import x\n+for o in Order.objects.all():\n+    print(o.user.name)"
FILES = [
    {"filename": "shop/views.py", "status": "modified", "patch": VIEWS},
    {"filename": "shop/text.py", "status": "modified", "patch": "@@ -1,0 +1,1 @@\n+GREETING = 1"},
]


def data_finding(category="n_plus_one"):
    return {
        "file": "shop/views.py",
        "line": 3,
        "severity": "minor",
        "category": category,
        "title": "Query per order",
        "body": "Loops over every order.",
        "evidence": "print(o.user.name)",
        "confidence": 0.9,
    }


def confirm_all(msgs):
    ids = [part.split()[0] for part in msgs[-1].content.split("id=")[1:]]
    return JudgeVerdict(decisions=[FindingDecision(finding_id=i, decision="confirm") for i in ids])


def run(data_output, files=FILES):
    others = ("correctness", "security", "quality")
    models = {name: FakeModel(lambda m: AgentOutput()) for name in others}
    models["data"] = FakeModel(lambda m: data_output)
    models["judge"] = FakeModel(confirm_all)
    graph = build_graph(Settings(), fake_factory(models), FakeGitHub(files))
    return run_review(graph, "o/r", 1), models


def test_data_agent_sees_only_data_files():
    result, models = run(DataAgentOutput())
    assert "data" in result["route"]
    system, human = models["data"].calls[0]
    assert "Role: data reviewer" in system.content[0]["text"]
    assert "=== shop/views.py" in human.content
    assert "shop/text.py" not in human.content
    # the other agents still see the whole PR
    assert "=== shop/text.py" in models["correctness"].calls[0][-1].content


def test_data_finding_is_stored_as_a_finding_with_no_severity_floor():
    result, _ = run(DataAgentOutput(findings=[DataFinding(**data_finding())]))
    (found,) = result["accepted"]
    assert type(found) is Finding  # not DataFinding, which checkpoints do not know
    assert (found.agent, found.category, found.severity) == ("data", "n_plus_one", "minor")


def test_data_agent_cannot_report_another_lane():
    result, _ = run(AgentOutput(findings=[Finding(**data_finding(category="bug"))]))
    assert result["accepted"] == []
    assert result["dropped"][0]["reason"].startswith("out_of_lane")


def test_data_agent_is_not_called_without_data_code():
    result, models = run(DataAgentOutput(), files=FILES[1:])
    assert "data" not in result["route"]
    assert models["data"].calls == []


def test_only_the_data_schema_lists_the_data_categories():
    others = json.dumps(AgentOutput.model_json_schema())
    assert "n_plus_one" not in others and "migration_lock" not in others
    properties = schema_for("data").model_json_schema()["$defs"]["DataFinding"]["properties"]
    assert properties["category"]["enum"] == ["n_plus_one", "migration_lock"]
    assert schema_for("correctness") is AgentOutput
