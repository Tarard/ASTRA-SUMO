from __future__ import annotations

from typing import Any


from .enums import (
    FindingSeverity,
)
from .evidence import Finding
from .ids import require_stable_id, stable_id


def build_finding(
    *,
    category: str,
    severity: FindingSeverity,
    subject_id: str,
    witness: dict[str, Any],
    confidence: float,
    evidence_refs: tuple[str, ...] = (),
) -> Finding:
    require_stable_id(subject_id)
    witness_signature = stable_id(
        "signature",
        {
            "category": category,
            "subject_id": subject_id,
            "witness": witness,
        },
    )
    return Finding(
        finding_id=stable_id(
            "finding",
            {
                "category": category,
                "subject_id": subject_id,
                "witness_signature": witness_signature,
            },
        ),
        category=category,
        severity=severity,
        subject_id=subject_id,
        witness=witness,
        witness_signature=witness_signature,
        confidence=confidence,
        evidence_refs=evidence_refs,
    )
