from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints, model_validator


ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
Details = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
Money = Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=2)]
CaseStatus = Literal["draft", "ready", "submitted", "in_review", "resolved", "closed"]
EvidenceKind = Literal["invoice", "receipt", "photo", "correspondence", "other"]


class DisputeDetails(BaseModel):
    merchant: ShortText
    product: ShortText
    issue: Details
    requested_resolution: ShortText
    purchase_date: date | None = None
    paid_amount: Money | None = None


class ContactRequest(DisputeDetails):
    recipient_email: Annotated[
        str, Field(max_length=254, pattern=r"^[A-Za-z0-9._+\-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$")
    ] | None = None


class ContactDraft(BaseModel):
    subject: str
    body: str
    mailto_url: str | None = None


class DocumentRequest(DisputeDetails):
    kind: Literal["refund_request", "defect_notice", "complaint", "application"]
    evidence: list[ShortText] = Field(default_factory=list, max_length=20)


class DocumentDraft(BaseModel):
    title: str
    text: str
    missing_fields: list[str]


class RefundRequest(BaseModel):
    paid_amount: Money
    already_refunded: Money = Decimal("0")
    reduction_percent: Annotated[Decimal, Field(gt=0, le=100, decimal_places=2)] | None = None

    @model_validator(mode="after")
    def validate_previous_refund(self):
        if self.already_refunded > self.paid_amount:
            raise ValueError("Önceki iade, ödenen tutarı aşamaz.")
        return self


class RefundEstimate(BaseModel):
    currency: Literal["TRY"] = "TRY"
    target_amount: Decimal
    remaining_amount: Decimal


class CaseCreate(BaseModel):
    title: ShortText


class CaseUpdate(BaseModel):
    status: CaseStatus | None = None
    reference_number: ShortText | None = None
    submitted_on: date | None = None
    next_step: ShortText | None = None
    follow_up_on: date | None = None

    @model_validator(mode="after")
    def validate_patch(self):
        if not self.model_fields_set or ("status" in self.model_fields_set and self.status is None):
            raise ValueError("En az bir geçerli takip alanı gönderin.")
        return self


class ConsumerCase(CaseCreate):
    id: UUID
    status: CaseStatus
    reference_number: str | None = None
    submitted_on: date | None = None
    next_step: str | None = None
    follow_up_on: date | None = None
    created_at: datetime
    updated_at: datetime


class CreatedCase(ConsumerCase):
    access_token: str = Field(description="Yalnızca oluştururken dönen dosya erişim anahtarı")


class EvidenceItem(BaseModel):
    id: UUID
    kind: EvidenceKind
    filename: str
    media_type: str
    size_bytes: int
    created_at: datetime


class ApplicationPreparation(BaseModel):
    case_id: UUID
    checklist: list[str]
    evidence_count: int
    official_url: str
    guide_url: str
