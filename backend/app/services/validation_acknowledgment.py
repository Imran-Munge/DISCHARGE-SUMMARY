from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import DoctorReview, ValidationIssue, ValidationResult


ACKNOWLEDGMENT_MARKER = "[clinical-findings-acknowledged]"


def validation_findings(db: Session, validation: ValidationResult) -> list[dict]:
    """Return the persisted clinical findings associated with a validation result."""
    issue_rows = db.scalars(
        select(ValidationIssue)
        .where(ValidationIssue.validation_result_id == validation.id)
        .order_by(ValidationIssue.created_at, ValidationIssue.id)
    ).all()
    if issue_rows:
        return [
            {
                "severity": issue.severity,
                "field": issue.field,
                "description": issue.description,
                "source_references": list(issue.source_references or []),
                "section": issue.section,
            }
            for issue in issue_rows
        ]
    return [
        issue for issue in (validation.issues or [])
        if isinstance(issue, dict)
    ]


def approval_comments(findings: list[dict], comments: str | None) -> str | None:
    if not findings:
        return comments
    snapshot = [
        ACKNOWLEDGMENT_MARKER,
        f"Doctor acknowledged {len(findings)} unresolved clinical finding(s):",
    ]
    for issue in findings:
        line = (
            f"- [{issue.get('severity', 'unknown')}] "
            f"{issue.get('field', 'clinical field')}: "
            f"{issue.get('description', 'Finding details unavailable.')}"
        )
        references = issue.get("source_references")
        if references:
            line += f" (sources: {', '.join(str(item) for item in references)})"
        snapshot.append(line)
    if comments and comments.strip():
        snapshot.extend(("", "Doctor comments:", comments.strip()))
    return "\n".join(snapshot)


def blocking_validation_findings(findings: list[dict]) -> list[dict]:
    """Return only error/critical findings; INFO and WARNING never block approval or PDF."""
    return [
        issue for issue in findings
        if str(issue.get("severity", "")).lower() in {"error", "critical"}
    ]


def acknowledged_findings(review: DoctorReview) -> bool:
    return bool(review.comments and review.comments.startswith(ACKNOWLEDGMENT_MARKER))
