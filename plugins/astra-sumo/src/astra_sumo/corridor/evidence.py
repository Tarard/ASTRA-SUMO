from __future__ import annotations

from typing import Any

from pydantic import Field, model_validator

from .base import ContractModel, StableToken
from .enums import (
    FindingSeverity,
)
from .ids import require_stable_id


class Finding(ContractModel):
    finding_id: StableToken
    category: str
    severity: FindingSeverity
    subject_id: StableToken
    witness: dict[str, Any]
    witness_signature: StableToken
    confidence: float = Field(ge=0.0, le=1.0)
    evidence_refs: tuple[StableToken, ...] = ()

    @model_validator(mode="after")
    def validate_finding(self) -> Finding:
        require_stable_id(self.finding_id, kind="finding")
        require_stable_id(self.subject_id)
        require_stable_id(self.witness_signature, kind="signature")
        for evidence_ref in self.evidence_refs:
            require_stable_id(evidence_ref, kind="evidence")
        if not self.witness:
            raise ValueError("Findings require a machine-readable witness.")
        return self
