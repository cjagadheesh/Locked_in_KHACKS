"""API contracts (plan §7, §11). contracts/ is generated from these models; unknown fields are rejected."""
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt

SCHEMA_VERSION = "1.2.0"
DecisionType = Literal["credit", "risk", "fraud", "recs"]
ContestType = Literal["record_dispute", "identity_claim", "tier_review"]
ContestStatus = Literal["Submitted", "UnderReview", "NeedsEvidence", "Rejected", "Accepted", "Redecided",
                        "Released", "Reviewed"]
Value = float | int | str | None


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", protected_namespaces=())


class Text(Strict):
    en: str
    ta: str | None = Field(None, description="Null until a native speaker has reviewed it. Never generated.")


class Input(Strict):
    name: str
    value: Value
    source_ids: list[str]


class Term(Strict):
    term: str
    logit_contribution: float
    points: float = Field(description="Positive means more risk. 20 points double the odds.")
    group: str
    source_ids: list[str]


class GroupDifference(Strict):
    group: str
    primary: float
    second: float


class SecondOpinion(Strict):
    model_id: str
    model_sha256: str
    probability: float | None = Field(None, description="Not sent to the person.")
    band: str
    robust: bool
    human_review: bool
    group_differences: list[GroupDifference] | None = None


class Risk(Strict):
    pd: float
    lgd: float
    ccf: float
    bill: float
    limit: float
    ead: float
    el: float
    el_rate: float
    tier: str
    tier_cuts: list[float]
    assumed: list[str]


class HypotheticalMonth(Strict):
    month: str
    status: int
    bill: float
    paid: float


class Action(Strict):
    id: str
    rank: int
    title: Text
    suitability: Text = Field(description="Why it is shown, with the person's own value.")
    estimated_points_change: float | None
    estimated_outcome_change: str | None
    estimate_label: str | None
    scenario: list[HypotheticalMonth] | None


class Recs(Strict):
    baseline_valid: bool
    actions: list[Action] = Field(description="Full ranking; the statement shows the first three not dismissed.")


class DecisionResult(Strict):
    decision_type: DecisionType
    kind: Literal["model", "human"]
    decision_core_version: str
    schema_version: str
    model_id: str
    model_sha256: str
    policy_version: str
    policy_sha256: str
    dependencies: dict[str, str] = Field(description="Versions and hashes of everything this decision depends on.")
    inputs: list[Input]
    start_points: float | None = None
    intercept_logit: float | None = None
    terms: list[Term] = []
    total_logit: float | None = None
    probability: float | None = None
    outcome: str
    rule_fired: str
    reason_ids: list[str] = []
    requires_human: bool = False
    human_review_reasons: list[str] = []
    second_opinion: SecondOpinion | None = None
    risk: Risk | None = None
    recs: Recs | None = None


class DecisionRequest(Strict):
    types: list[DecisionType] = Field(min_length=1)


class CaseSummary(Strict):
    case_id: str
    display_name: str
    persona_label: str
    dataset: Literal["credit", "fraud"]


Ref = Field(pattern=r"^[A-Za-z0-9_-]{3,40}$",
            description="The portal's own opaque reference. It is stored in signed records: no name, PAN, email or phone.")
Flag = Literal[0, 1]


class Attributes(Strict):
    """Used only for the bias check. Never a model input, never signed."""
    sex: Literal["female", "male", "non-binary", "not stated"] = "not stated"
    age: int | None = Field(None, ge=18, le=120)


class ImportMonth(Strict):
    month: str = Field(pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$")
    status: int = Field(ge=-2, le=8)
    bill: float = Field(allow_inf_nan=False)
    paid: float = Field(ge=0, allow_inf_nan=False)
    version: int = Field(1, ge=1)


class ImportCredit(Strict):
    account_id: str = Ref
    credit_limit: float = Field(gt=0, allow_inf_nan=False)
    records: list[ImportMonth] = Field(min_length=6, max_length=6, description="Six consecutive months.")


class FraudFields(Strict):
    """The model's inputs and nothing else: income, age and employment are refused. Codes are the dataset's own.
    Null means not captured; without an essential field the decision is Verify (rule X0)."""
    name_email_similarity: float | None = Field(None, ge=0, le=1)
    email_is_free: Flag | None = None
    phone_home_valid: Flag | None = None
    phone_mobile_valid: Flag | None = None
    date_of_birth_distinct_emails_4w: int | None = Field(None, ge=0)
    prev_address_months_count: int | None = Field(None, ge=-1)
    current_address_months_count: int | None = Field(None, ge=-1)
    housing_status: Literal["BA", "BB", "BC", "BD", "BE", "BF", "BG"] | None = None
    velocity_6h: float | None = Field(None, allow_inf_nan=False)
    velocity_24h: float | None = Field(None, allow_inf_nan=False)
    velocity_4w: float | None = Field(None, allow_inf_nan=False)
    zip_count_4w: int | None = Field(None, ge=0)
    bank_branch_count_8w: int | None = Field(None, ge=0)
    days_since_request: float | None = Field(None, ge=0, allow_inf_nan=False)
    device_os: Literal["linux", "macintosh", "other", "windows", "x11"] | None = None
    keep_alive_session: Flag | None = None
    session_length_in_minutes: float | None = Field(None, ge=-1, allow_inf_nan=False)
    device_distinct_emails_8w: int | None = Field(None, ge=-1)
    foreign_request: Flag | None = None
    source: Literal["INTERNET", "TELEAPP"] | None = None
    payment_type: Literal["AA", "AB", "AC", "AD", "AE"] | None = None
    has_other_cards: Flag | None = None
    bank_months_count: int | None = Field(None, ge=-1)
    proposed_credit_limit: float | None = Field(None, gt=0, allow_inf_nan=False)
    intended_balcon_amount: float | None = Field(None, allow_inf_nan=False)


class ImportFraud(Strict):
    application_id: str = Ref
    fields: FraudFields


class CaseImport(Strict):
    """Exactly one of credit and fraud."""
    attributes: Attributes = Attributes()
    credit: ImportCredit | None = None
    fraud: ImportFraud | None = None


class CaseImported(Strict):
    case_id: str = Field(description="Random. The portal keeps the link to its customer.")
    dataset: Literal["credit", "fraud"]
    created: bool = Field(description="False when this Idempotency-Key was already used for the same request.")


class CurrentRecord(Strict):
    record_id: str
    month: str
    status: int
    bill: float
    paid: float
    version: int


class CaseRecords(Strict):
    case_id: str
    dataset: Literal["credit", "fraud"]
    credit_limit: float | None
    records: list[CurrentRecord] = Field(description="Current versions, oldest first. Empty for a fraud case.")


class HumanAction(Strict):
    decision_id: str
    outcome: str
    verify_code: str
    issued_at: str


class Header(Strict):
    decision_id: str
    case_id: str
    decision_type: DecisionType
    kind: Literal["model", "human"]
    outcome: str = Field(description="What this signed decision says. It never changes.")
    effective_outcome: str = Field(description="Show this one: the person's action if there is one, else outcome.")
    human_action: HumanAction | None = Field(description="The latest human decision that applies to this one.")
    pending_human: bool
    rule_fired: str
    policy_version: str
    model_sha256: str
    verify_code: str
    signature_valid: bool
    issued_at: str
    current: bool
    flags: list[str]


class Reason(Strict):
    reason_id: str
    group: str
    direction: Literal["raises", "lowers"]
    text: Text
    source_ids: list[str]


class Bar(Strict):
    group: str
    points: float


class Marker(Strict):
    label: str
    points: float


class Why(Strict):
    policy_line: Text
    reasons: list[Reason]
    start_points: float | None = None
    bars: list[Bar] = []
    total_points: float | None = None
    thresholds: list[Marker] = []
    risk: Risk | None = None
    actions: list[Action] = []
    disclaimer: Text


class RecordRow(Strict):
    record_id: str
    month: str
    status: int
    bill: float
    paid: float
    version: int
    used_by: list[DecisionType]
    flags: list[str]


class FieldRow(Strict):
    field: str
    label: str
    group: str
    value: Value
    captured: bool
    used_by: list[DecisionType]


class YourData(Strict):
    note: Text | None = Field(None, description="Lineage only: why a value is missing.")
    credit_limit: float | None = None
    records: list[RecordRow] = []
    fields: list[FieldRow] = []


class BiasRow(Strict):
    group: str
    n: int
    rate: float | None
    ci95: list[float] | None
    sufficient: bool


class BiasCheck(Strict):
    attribute: str
    your_group: str
    measure: str
    data_label: str
    rows: list[BiasRow]
    note: str


class Candidate(Strict):
    rule: str
    record_id: str
    message: Text


class ModelCard(Strict):
    model: str
    data: str
    licence: str
    metrics: dict[str, float]
    limits: list[str]


class Checks(Strict):
    bias: list[BiasCheck]
    candidates: list[Candidate]
    model_card: ModelCard
    second_opinion: SecondOpinion | None = None


class ContestPath(Strict):
    type: ContestType
    label: Text
    target_ids: list[str]
    fields: list[str]


class ContestSummary(Strict):
    contest_id: str
    type: ContestType
    status: ContestStatus
    version: int
    day: int


class ContestTab(Strict):
    paths: list[ContestPath]
    contests: list[ContestSummary]


class Statement(Strict):
    header: Header
    why: Why
    your_data: YourData
    checks: Checks
    contest: ContestTab


class ModelComputation(Strict):
    decision_id: str
    recorded_at: str
    inputs: dict[str, Any]
    result: DecisionResult
    verification: dict[str, Any]


class Effect(Strict):
    decision_type: DecisionType
    old_outcome: str
    new_outcome: str
    points_change: float | None = None
    old_actions: list[str] | None = None
    new_actions: list[str] | None = None


class Alert(Strict):
    alert_id: str
    case_id: str
    rule: str
    record_id: str
    record_version: int
    month: str
    hypothesis: dict[str, int] | None
    effects: list[Effect]
    alert_class: Literal["material", "minor", "no_estimate"]
    status: Literal["open", "disputed", "resolved", "dismissed"]
    title: Text
    message: Text
    created_at: str


class Inbox(Strict):
    case: CaseSummary
    alerts: list[Alert]
    decisions: list[Header]


class Claim(Strict):
    field: Literal["status", "bill", "paid", "identity"]
    value: StrictFloat | StrictInt | str


class ContestCreate(Strict):
    decision_id: str
    type: ContestType
    target_id: str
    target_version: int
    claim: Claim | None = None
    evidence_refs: list[str] = []
    from_alert_id: str | None = None


class Contest(Strict):
    contest_id: str
    case_id: str
    decision_id: str
    type: ContestType
    target_id: str
    target_version: int
    claim: Claim | None
    status: ContestStatus
    version: int
    day: int
    evidence_refs: list[str]
    rationale: str | None = None
    from_alert_id: str | None = None


class EvidenceAdd(Strict):
    reference: str = Field(min_length=3, max_length=80)


class QueueItem(Strict):
    contest_id: str
    type: ContestType
    status: ContestStatus
    version: int
    day: int


class Verification(Strict):
    """Facts only. No score, points, reasons, outcome, tier, alert or impact."""
    contest_id: str
    type: ContestType
    status: ContestStatus
    version: int
    day: int
    target_id: str
    field: str | None
    recorded_value: Value
    claimed_value: Value
    evidence_refs: list[str]
    facts: dict[str, Value]


class VerdictRequest(Strict):
    verdict: Literal["accept", "reject", "request_evidence"]
    rationale: str = Field(min_length=3, max_length=500)
    confirmation_ref: str | None = None


class TermChange(Strict):
    term: str
    group: str
    old_points: float
    new_points: float
    delta: float


class CreditChange(Strict):
    terms: list[TermChange]
    old_total_points: float
    new_total_points: float
    old_outcome: str
    new_outcome: str


class RiskChange(Strict):
    old: Risk
    new: Risk


class RecsChange(Strict):
    old: list[str]
    new: list[str]


class Proof(Strict):
    """Correction Impact Proof. Built from stored or previewed results, never written ahead."""
    sentence: Text
    credit: CreditChange
    risk: RiskChange
    recs: RecsChange


class Impact(Strict):
    contest_id: str
    type: ContestType
    proof: Proof | None = None
    release: dict[str, str] | None = None


class CommitResult(Strict):
    contest_id: str
    status: ContestStatus
    version: int
    new_decision_ids: list[str]


class OfficerAction(Strict):
    action: Literal["confirm", "override", "tier_review"]
    reason: str = Field(min_length=3, max_length=500)
    outcome: str | None = None


class OfficerQueueItem(Strict):
    decision_id: str
    case_id: str
    decision_type: DecisionType
    outcome: str
    reasons: list[str]
    flags: list[str]


class Feedback(Strict):
    reason_code: Literal["not_affordable", "already_doing", "not_relevant", "other"]


class CDR(Strict):
    body: dict[str, Any]
    body_canonical: str = Field(description="The exact UTF-8 bytes that were signed.")
    signature: str
    issuer_key_fp: str


class VerifyLine(Strict):
    ok: bool | None
    detail: str


class VerifyResult(Strict):
    decision_id: str
    decision_type: DecisionType
    kind: Literal["model", "human"]
    outcome: str
    signature: VerifyLine
    chain: VerifyLine
    replay: VerifyLine
    human_record: VerifyLine | None = None
    cdr: CDR


class Event(Strict):
    type: str
    at: str
    actor: str
    detail: dict[str, Any]
    signature: str


class Signed(Strict):
    body: dict[str, Any]
    body_canonical: str = Field(description="The exact UTF-8 bytes that were signed.")
    signature: str
    issuer_key_fp: str


class Packet(Strict):
    contest: Contest
    submitted_at: str
    original_value: Value
    alert: Alert | None
    receipt: Signed | None
    cdrs: list[CDR]
    events: list[Event]
    clock: dict[str, Any]
    letter: Text
    issuer_key_fp: str
    packet_canonical: str = Field(description="The exact UTF-8 bytes that were signed.")
    packet_signature: str


class IssuerKey(Strict):
    issuer_id: str
    algorithm: str
    public_key_b64: str
    fingerprint: str


class Compare(Strict):
    old_decision_id: str
    new_decision_id: str
    proof: Proof
    receipt: Signed | None = Field(None, description="Signed Correction Impact Proof. Null for reviewers.")


class Health(Strict):
    decision_core_version: str
    models: dict[str, str]
    policies: dict[str, str]


ToolName = Literal["explain_decision", "show_records", "check_errors", "my_alerts", "bias_check", "policy_info",
                   "how_to_contest", "suggest_actions"]


class ToolArgs(Strict):
    month: str | None = None
    field: Literal["status", "bill", "paid"] | None = None


class Chip(Strict):
    label: Text
    tool: ToolName
    decision_type: DecisionType
    args: ToolArgs


class ChipCall(Strict):
    tool: ToolName
    decision_type: DecisionType
    args: ToolArgs = ToolArgs()


class AskRequest(Strict):
    question: str | None = Field(None, max_length=300)
    chip: ChipCall | None = None
    plant_error: bool = Field(False, description="The labelled test button: corrupts one value to show the block.")


class Sentence(Strict):
    template_id: str
    text: Text


class Drawer(Strict):
    question: str | None
    tool_call: dict[str, Any] | None
    facts: list[dict[str, Any]]
    template_ids: list[str]
    fill_check: VerifyLine
    note: str
    tier: int


class Answer(Strict):
    tier: int = Field(description="1 language model chose a read-only tool; 3 buttons and templates.")
    heading: Text | None
    sentences: list[Sentence]
    chips: list[Chip]
    drawer: Drawer


class AssistantHealth(Strict):
    provider: Literal['groq', 'ollama']
    configured: bool
    reachable: bool
    model: str
    last_latency_ms: int | None


class LoanAssessmentRequest(Strict):
    request_id: str = Field(min_length=8, max_length=80)


class LoanAssessment(Strict):
    outcome: Literal['approved', 'rejected', 'review']
    reason: str
    decision_id: str
    case_id: str
    policy_version: str
    ebm_outcome: str
    xgb_outcome: str | None


class FairnessRow(Strict):
    group: str
    non_defaulting_n: int
    false_declines: int | None
    rate: float | None
    ci95: list[float] | None
    sufficient: bool


class FairnessTable(Strict):
    attribute: str
    rows: list[FairnessRow]
    max_gap: float | None


class FairnessReport(Strict):
    data_label: str
    n: int
    measure: str
    definition: str
    tables: list[FairnessTable]
    heldout: dict[str, Any] | None
    metrics: dict[str, float]
    dependencies: dict[str, str]
    limitations: list[str]
    missing: list[str]


class CorrectionStory(Strict):
    original_decision: dict[str, Any]
    contest_id: str
    type: ContestType
    status: ContestStatus
    source_record: dict[str, Any] | None
    claim: dict[str, Any] | None
    evidence_count: int
    events: list[dict[str, str]]
    rationale: str | None
    receipt: Signed | None
    packet_signature_valid: bool
    receipt_signature_valid: bool | None
    recomputed_decisions: list[dict[str, Any]]
    issuer_key_fp: str
    note: str


class SourceTerm(Strict):
    term: str
    group: str
    source_ids: list[str]
    value: Value


class SourceGraph(Strict):
    decision_id: str
    terms: list[SourceTerm]
    application_version: int | None
