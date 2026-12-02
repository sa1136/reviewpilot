"""Pydantic models shared across the graph."""

import hashlib
from typing import Annotated, Literal, get_args

from pydantic import BaseModel, Field, WithJsonSchema, field_validator
from pydantic.json_schema import SkipJsonSchema

Severity = Literal["critical", "major", "minor", "nit"]
SEVERITY_ORDER: tuple[Severity, ...] = ("critical", "major", "minor", "nit")

# Each agent may only use the categories of its own lane (enforced in validate.py).
LANE_CATEGORIES: dict[str, tuple[str, ...]] = {
    "correctness": (
        "bug",
        "logic",
        "off_by_one",
        "edge_case",
        "null_or_empty",
        "range_check",
        "race_condition",
        "exception",
    ),
    "security": (
        "injection",
        "secret_exposure",
        "auth",
        "unsafe_input",
        "deserialization",
        "crypto",
    ),
    "quality": (
        "readability",
        "naming",
        "duplication",
        "dead_code",
        "error_handling",
        "missing_test",
        "weak_test",
        "maintainability",
    ),
    "data": ("n_plus_one", "migration_lock"),  # no severity floor
}
# Minimum severity by category, applied in code after the judge. The judge may raise a severity
# but never lower it below this floor. Every correctness category is a crash or a wrong result.
SEVERITY_FLOOR: dict[str, Severity] = {
    "injection": "critical",
    "secret_exposure": "critical",  # hardcoded secrets and secrets written to logs
    **{category: "major" for category in LANE_CATEGORIES["correctness"]},
}


def apply_floor(severity: Severity, category: str) -> Severity:
    floor = SEVERITY_FLOOR.get(category)
    if floor is None:
        return severity
    return min(severity, floor, key=SEVERITY_ORDER.index)


Category = Literal[
    "bug",
    "logic",
    "off_by_one",
    "edge_case",
    "null_or_empty",
    "range_check",
    "race_condition",
    "exception",
    "injection",
    "secret_exposure",
    "auth",
    "unsafe_input",
    "deserialization",
    "crypto",
    "readability",
    "naming",
    "duplication",
    "dead_code",
    "error_handling",
    "missing_test",
    "weak_test",
    "maintainability",
]
# The data agent's categories. Kept apart so the other agents' output schema does not list them.
DataCategory = Literal["n_plus_one", "migration_lock"]
AnyCategory = Annotated[
    Category | DataCategory,
    WithJsonSchema({"type": "string", "enum": list(get_args(Category))}),
]


class FileDiff(BaseModel):
    path: str
    status: str  # added | modified | renamed | ...
    patch: str
    numbered_patch: str
    valid_lines: set[int]  # new side lines in the diff (added + context)
    added_lines: set[int]  # new side lines added by this PR; only these get inline comments
    added_code: dict[int, str] = Field(default_factory=dict)  # added line -> code (evidence)
    previous_path: str | None = None
    truncated: bool = False


class SkippedFile(BaseModel):
    path: str
    reason: str


class Finding(BaseModel):
    file: str = Field(description="Path of the file in the PR")
    line: int = Field(description="New side line number taken from the numbered diff")
    severity: Severity
    category: AnyCategory = Field(description="One of the categories allowed for your role")
    title: str = Field(description="One line summary")
    body: str = Field(description="Why it matters, 1 to 3 sentences")
    suggestion: str | None = Field(default=None, description="Optional fix")
    evidence: str = Field(description="Exact code quoted from the diff")
    confidence: float = Field(description="0 to 1")
    # Set by our code after the model answers, so they are hidden from the model's schema.
    agent: SkipJsonSchema[str] = ""
    round: SkipJsonSchema[int] = 0

    @field_validator("confidence")
    @classmethod
    def _clamp_confidence(cls, value: float) -> float:
        # The API cannot enforce min/max in the schema, so clamp instead of dropping the output.
        return min(max(value, 0.0), 1.0)

    @property
    def id(self) -> str:
        """Stable id from agent, file, line and title (round is not part of it)."""
        key = f"{self.agent}|{self.file}|{self.line}|{self.title}"
        return hashlib.sha1(key.encode()).hexdigest()[:12]


class AgentOutput(BaseModel):
    findings: list[Finding] = Field(default_factory=list)
    notes: str = ""


class DataFinding(Finding):
    """What the data agent's model is asked for; stored as a plain Finding."""

    category: DataCategory = Field(description="One of the categories allowed for your role")


class DataAgentOutput(BaseModel):
    findings: list[DataFinding] = Field(default_factory=list)
    notes: str = ""


class FindingDecision(BaseModel):
    finding_id: str
    decision: Literal["confirm", "reject", "downgrade"]
    final_severity: Severity | None = Field(
        default=None, description="Severity from the rubric, for confirm and downgrade"
    )
    reason: str = ""


class AgentFeedback(BaseModel):
    agent: str
    feedback: str
    clear_miss: bool = Field(
        default=False, description="True if the agent clearly missed an obvious issue"
    )


class JudgeVerdict(BaseModel):
    decisions: list[FindingDecision] = Field(default_factory=list)
    retry_agents: list[str] = Field(default_factory=list)
    # A list, not a dict: the API's structured output cannot express free-form object keys.
    feedback: list[AgentFeedback] = Field(default_factory=list)

    def feedback_for(self, agent: str) -> str:
        return "\n".join(f.feedback for f in self.feedback if f.agent == agent)
