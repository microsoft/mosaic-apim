"""Deterministic answer rules for approval policies (ADR 0035).

A rule only narrows what its policy may approve. It reads the request's own immutable snapshot,
never typed text, and anything it can't read cleanly stays with a person.
"""

from mosaic_api.approvals import (
    ApprovalAnswerCondition,
    ApprovalAnswerEvaluation,
    ApprovalAnswerProvenance,
    ApprovalAnswerResult,
    ApprovalAnswerRule,
    ApprovalAnswerStatus,
    ApprovalBlocker,
    ApprovalDecisionProvenance,
    ApprovalPolicy,
)
from mosaic_api.domain import (
    AccessRequest,
    RequestAnswerValue,
    RequestChoiceAnswer,
    RequestChoiceQuestion,
    RequestFormDefinition,
    RequestFormSnapshot,
    RequestQuestionView,
)
from mosaic_api.errors import ConflictError, ValidationError
from mosaic_api.request_forms import MANUAL_FORM_REVIEW

OPERATOR_KINDS = {
    "oneOf": "singleChoice",
    "onlyFrom": "multipleChoice",
    "acknowledged": "acknowledgment",
}
_NEXT_ACTION = "Review this request individually."
_MANUAL: dict[ApprovalAnswerStatus, tuple[str, str]] = {
    "writeIn": (
        "answerWriteIn",
        "The requester typed their own answer. A policy never reads typed text.",
    ),
    "notAnswered": (
        "answerEvidenceMissing",
        "A question this policy checks was not asked or not answered.",
    ),
    "invalid": ("answerEvidenceInvalid", "A recorded answer can't be read by this policy."),
}


def validate_answer_rule(rule: ApprovalAnswerRule, definition: RequestFormDefinition) -> None:
    """Refuse a rule that the exact form version it names could never satisfy as written."""

    questions = {item.id: item for item in definition.questions}
    for condition in rule.conditions:
        question = questions.get(condition.question_id)
        if question is None:
            message = "This question is not on the form version the policy reads."
        elif question.kind in {"shortText", "paragraph"}:
            message = "A policy can't read a typed answer. Choose another question."
        elif question.kind != OPERATOR_KINDS[condition.operator]:
            message = "This check does not fit the question's type."
        elif isinstance(question, RequestChoiceQuestion) and not {
            item.id for item in question.options
        }.issuperset(condition.option_ids):
            message = "Choose only options on the form version the policy reads."
        else:
            continue
        raise ValidationError(
            message,
            details={"reason": "invalidAnswerRule", "questionId": condition.question_id},
        )


def _status(
    condition: ApprovalAnswerCondition,
    question: RequestQuestionView | None,
    value: RequestAnswerValue | None,
) -> ApprovalAnswerStatus:
    if question is None or value is None:
        return "notAnswered"
    if question.kind != OPERATOR_KINDS[condition.operator] or question.answer_error(value):
        return "invalid"
    if condition.operator == "acknowledged":
        return "matched" if value is True else "notMatched"
    if isinstance(value, RequestChoiceAnswer):
        if value.custom_text is not None:
            return "writeIn"
        selected = set(value.option_ids)
    else:
        selected = {str(value)}
    return "matched" if selected and selected <= set(condition.option_ids) else "notMatched"


def _blocker(code: str, message: str) -> ApprovalBlocker:
    return ApprovalBlocker(code=code, message=message, next_action=_NEXT_ACTION)


def evaluate_answer_rule(
    rule: ApprovalAnswerRule, schema_hash: str | None, snapshot: RequestFormSnapshot | None
) -> tuple[ApprovalAnswerEvaluation, ApprovalBlocker | None]:
    """Judge recorded answers. A blocker means a person must decide, not that they failed."""

    evaluation = ApprovalAnswerEvaluation(
        form_revision=rule.form_revision,
        recorded_form_revision=snapshot.revision if snapshot else None,
    )
    if snapshot is None:
        return evaluation, _blocker(
            "answerEvidenceMissing", "This request has no recorded answers for the policy to check."
        )
    if snapshot.revision != rule.form_revision or snapshot.schema_hash != schema_hash:
        return evaluation, _blocker(
            "answerFormStale",
            "The answers were recorded on a different version of the request form.",
        )
    questions = {item.id: item for item in snapshot.questions}
    answers = {item.question_id: item.value for item in snapshot.answers}
    evaluation.conditions = [
        ApprovalAnswerResult(
            question_id=item.question_id,
            status=_status(
                item, questions.get(item.question_id), answers.get(item.question_id)
            ),
        )
        for item in rule.conditions
    ]
    for result in evaluation.conditions:
        if manual := _MANUAL.get(result.status):
            return evaluation, _blocker(*manual)
    return evaluation, None


def answers_match(evaluation: ApprovalAnswerEvaluation) -> bool:
    return bool(evaluation.conditions) and all(
        item.status == "matched" for item in evaluation.conditions
    )


def answer_provenance(policy: ApprovalPolicy) -> ApprovalAnswerProvenance | None:
    if policy.answer_rule is None or policy.answer_schema_hash is None:
        return None
    return ApprovalAnswerProvenance(
        form_revision=policy.answer_rule.form_revision,
        schema_hash=policy.answer_schema_hash,
        conditions=policy.answer_rule.conditions,
    )


def require_policy_answer_evidence(
    request: AccessRequest,
    provenance: ApprovalDecisionProvenance | None,
    policy: ApprovalPolicy | None = None,
) -> None:
    """The last check before a policy decision is written, independent of the evaluator."""

    if policy is None and (provenance is None or provenance.origin != "policy"):
        return
    evidence = provenance.answer_evidence if provenance else None
    if policy is not None and evidence != answer_provenance(policy):
        raise ConflictError(
            "The policy's answer checks changed. Evaluate the request again.",
            details={"reason": "answerRuleChanged"},
        )
    if evidence is None:
        if request.request_form is None and (policy is None or policy.answer_rule is None):
            return
        raise ConflictError(
            "This request has recorded answers that no policy checked. A person must review it.",
            details={"reason": MANUAL_FORM_REVIEW},
        )
    evaluation, blocker = evaluate_answer_rule(
        ApprovalAnswerRule(
            form_revision=evidence.form_revision, conditions=evidence.conditions
        ),
        evidence.schema_hash,
        request.request_form,
    )
    if blocker or not answers_match(evaluation):
        raise ConflictError(
            blocker.message if blocker else "The recorded answers don't match this policy.",
            details={"reason": blocker.code if blocker else "answersNotAccepted"},
        )


def audit_provenance(provenance: ApprovalDecisionProvenance) -> dict[str, object]:
    """Audit which questions were checked, not which options, which could reveal an answer."""

    recorded = provenance.model_dump(mode="json", by_alias=True)
    if evidence := provenance.answer_evidence:
        recorded["answerEvidence"] = {
            "formRevision": evidence.form_revision,
            "schemaHash": evidence.schema_hash,
            "questionIds": [item.question_id for item in evidence.conditions],
        }
    return recorded
