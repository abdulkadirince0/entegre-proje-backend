from decimal import Decimal, ROUND_HALF_UP
from urllib.parse import quote, urlencode

from .schemas import ContactDraft, ContactRequest, DisputeDetails, DocumentDraft, DocumentRequest, RefundEstimate, RefundRequest


DOCUMENT_TITLES = {
    "refund_request": "İade talebi",
    "defect_notice": "Ayıplı mal bildirimi",
    "complaint": "Şikâyet dilekçesi",
    "application": "Tüketici Hakem Heyeti başvuru taslağı",
}


def _dispute_text(details: DisputeDetails) -> str:
    lines = [f"Satıcı: {details.merchant}", f"Ürün veya hizmet: {details.product}"]
    if details.purchase_date:
        lines.append(f"Satın alma tarihi: {details.purchase_date:%d.%m.%Y}")
    if details.paid_amount is not None:
        lines.append(f"Ödenen tutar: {details.paid_amount:.2f} TL")
    lines += ["", f"Olayın açıklaması: {details.issue}", f"Talebim: {details.requested_resolution}"]
    return "\n".join(lines)


def contact_form(request: ContactRequest) -> ContactDraft:
    subject = f"Tüketici talebi - {' '.join(request.product.split())}"
    body = f"Merhaba,\n\n{_dispute_text(request)}\n\nYanıtınızı rica ederim.\n\n[Ad soyad]"
    mailto_url = None
    if request.recipient_email:
        query = urlencode({"subject": subject, "body": body}, quote_via=quote)
        mailto_url = f"mailto:{quote(request.recipient_email, safe='@')}?{query}"
    return ContactDraft(subject=subject, body=body, mailto_url=mailto_url)


def generate_document(request: DocumentRequest) -> DocumentDraft:
    title = DOCUMENT_TITLES[request.kind]
    recipient = "[Yetkili Tüketici Hakem Heyeti Başkanlığına]" if request.kind == "application" else request.merchant
    missing = ["Ad soyad", "Tarih", "İmza"]
    if request.purchase_date is None:
        missing.append("Satın alma tarihi")
    if request.paid_amount is None:
        missing.append("Ödenen tutar")
    if request.kind == "application":
        missing += ["Başvuru sahibinin adresi", "Resmî formun istediği kimlik bilgileri", "Satıcının adresi", "Uyuşmazlık değeri (TL)"]
    lines = [title, f"Muhatap: {recipient}", "", _dispute_text(request)]
    if request.evidence:
        lines += ["", "Ekler:", *(f"- {item}" for item in request.evidence)]
    lines += ["", "Tamamlanacak alanlar:", *(f"[{field}]" for field in missing)]
    return DocumentDraft(title=title, text="\n".join(lines), missing_fields=missing)


def calculate_refund(request: RefundRequest) -> RefundEstimate:
    ratio = Decimal("1") if request.reduction_percent is None else request.reduction_percent / 100
    target = (request.paid_amount * ratio).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    remaining = max(target - request.already_refunded, Decimal("0")).quantize(Decimal("0.01"))
    return RefundEstimate(target_amount=target, remaining_amount=remaining)
