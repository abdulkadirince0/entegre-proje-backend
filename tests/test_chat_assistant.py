import asyncio
import json
import sys
import httpx
from pathlib import Path
from unittest.mock import patch, AsyncMock

# Proje ana dizinini sys.path'e ekle
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.main import app
from app.modules.chat.supabase_service import SupabaseService

TEST_USER = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
from app.modules.chat.prompts import HAKKIM_VAR_SYSTEM_PROMPT, chat_system_prompt
from app.modules.chat.schemas import AIExecutionMetrics, ChatMessageRequest
from app.modules.chat.router import (
    send_chat_message,
    get_providers_status,
    list_chats,
    get_chat_messages,
    delete_chat,
)
from app.modules.chat.providers.base import (
    DRAFT_OFFERS,
    draft_requested,
    ChatProvidersUnavailable,
    extract_and_parse_json,
    QuotaExceededError,
    ProviderResult,
)
from app.modules.chat.providers.director import AIDirector


def test_system_prompt():
    """Hakkım Var sistem promptunun kuralları içerdiğini doğrula."""
    assert "Hakkım Var" in HAKKIM_VAR_SYSTEM_PROMPT
    assert "SUMMARY RULES" in HAKKIM_VAR_SYSTEM_PROMPT
    assert "Always return valid JSON" in HAKKIM_VAR_SYSTEM_PROMPT
    for index, action in enumerate(("input", "contact_form", "flowchart", "petition_draft", "case_strength"), start=1):
        assert f'{index}. "{action}"' in HAKKIM_VAR_SYSTEM_PROMPT
    assert '"actions": []' in HAKKIM_VAR_SYSTEM_PROMPT
    assert 'Include a top-level "title"' in chat_system_prompt(generate_title=True)
    assert 'Omit the top-level "title"' in chat_system_prompt(generate_title=False)
    assert 'zero, one, or two entries' in HAKKIM_VAR_SYSTEM_PROMPT
    assert "model_summary" in HAKKIM_VAR_SYSTEM_PROMPT
    assert "plain text without Markdown" in HAKKIM_VAR_SYSTEM_PROMPT
    assert "assistant_summary" not in HAKKIM_VAR_SYSTEM_PROMPT
    assert "user_summary" in HAKKIM_VAR_SYSTEM_PROMPT
    assert not draft_requested("Telefonum bozuldu, ne yapmalıyım?", "petition_draft", "")
    assert not draft_requested("Dilekçe nasıl yazılır?", "petition_draft", "")
    assert draft_requested("E-posta taslağı yaz.", "contact_form", "")
    pending = "Bekleyen soru: " + DRAFT_OFFERS["petition_draft"]
    assert draft_requested("Evet, hazırla.", "petition_draft", pending)
    assert not draft_requested("Evet", "contact_form", pending)
    assert not draft_requested("Hayır, dilekçe istemiyorum.", "petition_draft", pending)
    assert extract_and_parse_json("Düz yanıt", "Özet\nGörsel kanıt bağlamı:\n[]")["model_summary"] == "Özet"
    print("✓ test_system_prompt başarılı.")


def test_summary_timeline():
    from app.modules.chat.service import extend_user_summary, parse_user_summary, serialize_user_summary
    from app.modules.chat.schemas import ContactFormAction, UserSummary

    contact = ContactFormAction(
        company="Örnek", domain=None, email=None, subject="İade", body="Merhaba",
    )
    generated = {
        "summary": "### Genel Değerlendirme\nAyıplı ürün nedeniyle bedel iadesi talebi inceleniyor.",
        "process": (
            "- Satıcıya e-posta taslağı oluşturuldu.\n"
            "- İade önerildi.\n"
            "- Kullanıcı yanıt vermedi.\n"
            "- Tekrar soruldu.\n"
            "- Bu cümle on iki kelimeden oldukça uzun olduğu için otomatik olarak kısaltılmalı ve tek satırda kalmalıdır."
        ),
    }
    us = extend_user_summary("", generated, [contact], "Taslağınız hazır.")
    assert isinstance(us, UserSummary)
    assert us.summary.startswith("### Genel Değerlendirme\n")
    assert us.process.startswith("### Süreç ve Çıktılar\n")
    assert "önerildi" not in us.process.lower()
    assert "yanıt vermedi" not in us.process.lower()
    assert "tekrar soruldu" not in us.process.lower()
    assert us.process.count("E-posta taslağı oluşturuldu") == 1
    for line in us.process.splitlines()[1:]:
        assert len(line.lstrip("- ").split()) <= 12

    # Aynı kategori tekrar geldiğinde tekilleştirme
    sent = {"summary": "", "process": "- Kullanıcıdan fatura bilgisi bekleniyor."}
    continued = extend_user_summary(us, sent, [], "Bilgiyi aldım.")
    assert continued.summary == us.summary
    assert "- Kullanıcıdan fatura bilgisi bekleniyor." in continued.process
    assert serialize_user_summary(continued).startswith("{")
    assert parse_user_summary(serialize_user_summary(continued)) == continued

    # Teklif aşamasında "onay istendi" sohbet günlüğü ifadesi eklenmez
    offer = extend_user_summary("", {"summary": "", "process": ""}, [], DRAFT_OFFERS["petition_draft"])
    assert "onay istendi" not in offer.process.lower()

    prior = "Kullanıcı ürün bedelini bildirdi."
    for raw in ("", "Düz metin", '{"response":"Yanıt","model_summary":null,"user_summary":{}}'):
        result = extract_and_parse_json(raw, default_model_summary=prior)
        assert result["model_summary"] == prior
        assert result["user_summary"] == {"summary": "", "process": ""}
    broken = extract_and_parse_json('{"response":"Yanıt", "model_summary":"Gizli bilgi')
    assert "Gizli bilgi" not in broken["response"]


def test_json_extractor():
    """Modelden dönen farklı metin/JSON formatlarının doğru ayrıştırıldığını test et."""
    # 1. Temiz JSON
    raw1 = '{"response": "Tüketici Kanunu m.11 kapsamındadır.", "summary": "Ayıplı mal bildirildi."}'
    p1 = extract_and_parse_json(raw1)
    assert p1["response"] == "Tüketici Kanunu m.11 kapsamındadır."
    assert p1["model_summary"] == "Ayıplı mal bildirildi."

    # 2. Markdown bloklu JSON (```json ... ```)
    raw2 = '```json\n{"response": "İade hakkınız var.", "summary": "İade talep edildi."}\n```'
    p2 = extract_and_parse_json(raw2)
    assert p2["response"] == "İade hakkınız var."
    assert p2["model_summary"] == "İade talep edildi."

    # 3. Metin içinde JSON
    raw3 = 'İşte yanıtım:\n{"response": "THH başvurusu yapabilirsiniz.", "summary": "THH bilgisi verildi."}\nİyi günler.'
    p3 = extract_and_parse_json(raw3)
    assert p3["response"] == "THH başvurusu yapabilirsiniz."
    assert p3["model_summary"] == "THH bilgisi verildi."

    # 4. JSON olmayan düz metin
    raw4 = "Sadece düz metin cevap"
    p4 = extract_and_parse_json(raw4, default_model_summary="Eski özet")
    assert p4["response"] == "Sadece düz metin cevap"
    assert p4["model_summary"] == "Eski özet"
    assert p4["actions"] == []

    # 5. Şirket iletişim aksiyonu
    raw5 = '{"response": "Şirketle iletişime geçebilirsiniz.", "summary": "İletişim e-postası hazırlandı.", "action": {"type": "contact_form", "company": "Örnek A.Ş.", "domain": "example.com", "email": "destek@example.com", "subject": "Ayıplı ürün şikayeti", "body": "Merhaba,", "contacts": {"web": "https://example.com", "phone": null, "whatsapp": null, "email": "destek@example.com"}}}'
    p5 = extract_and_parse_json(raw5)
    assert p5["actions"][0]["type"] == "contact_form"
    assert p5["actions"][0]["company"] == "Örnek A.Ş."
    assert p5["actions"][0]["domain"] == "example.com"

    # 6. Kullanıcıdan ek bilgi isteyen input aksiyonu
    raw6 = '{"response": "İletişim metnini hazırlamam için birkaç bilgi gerekli.", "summary": "Kullanıcıdan satın alma tarihi ve fatura durumu istendi.", "action": {"type": "input", "fields": [{"name": "purchase_date", "label": "Satın alma tarihi", "placeholder": "Örn. 15 Kasım 2026"}, {"name": "has_invoice", "label": "Faturanız var mı?", "placeholder": "Evet veya hayır"}]}}'
    p6 = extract_and_parse_json(raw6)
    assert p6["actions"][0]["type"] == "input"
    assert p6["actions"][0]["fields"][0]["name"] == "purchase_date"
    assert p6["actions"][0]["fields"][1]["label"] == "Faturanız var mı?"

    raw7 = '{"response": "İzlemeniz gereken adımlar şöyle.", "summary": "Başvuru süreci açıklandı.", "action": {"type": "flowchart", "title": "Başvuru süreci", "steps": [{"title": "Belgeleri hazırlayın", "description": "Satın alma belgesini bulun."}, {"title": "Başvurun", "description": "Talebinizi ilgili kuruma iletin."}]}}'
    p7 = extract_and_parse_json(raw7)
    assert p7["actions"][0]["type"] == "flowchart"
    assert p7["actions"][0]["title"] == "Başvuru süreci"
    assert len(p7["actions"][0]["steps"]) == 2
    assert [step["step"] for step in p7["actions"][0]["steps"]] == [1, 2]

    contact = json.loads(raw5)
    contact["action"].update(domain=None, email=None, contacts=dict.fromkeys(["web", "phone", "whatsapp", "email"]))
    assert extract_and_parse_json(json.dumps(contact))["actions"][0]["email"] is None

    petition = {
        "response": "Taslağı aşağıda bulabilirsiniz.",
        "summary": "Hakem heyeti taslağı hazırlandı.",
        "action": {
            "type": "petition_draft",
            "authority_title": "Tüketici Hakem Heyeti Başkanlığına",
            "subject": "Bedel iadesi talebi",
            "petition_body": "**Başvuran:** [AD SOYAD]\n**Talep:** Bedel iadesi.",
            "placeholders": ["[AD SOYAD]"],
            "portal_url": "https://www.turkiye.gov.tr/tuketici-sikayeti-uygulamasi",
        },
    }
    parsed = extract_and_parse_json(json.dumps(petition))
    normalized_draft = parsed["actions"][0]
    assert normalized_draft["petition_body"] == "**Başvuran:** [name] [surname]\n**Talep:** Bedel iadesi."
    assert normalized_draft["placeholders"] == [{"key": "name", "label": "Ad"}, {"key": "surname", "label": "Soyad"}]
    body = petition["action"]["petition_body"]
    assert parsed["response"] == petition["response"]
    with_body = {**petition, "response": f'{petition["response"]}\n\n{body}'}
    assert extract_and_parse_json(json.dumps(with_body))["response"] == petition["response"]
    assert extract_and_parse_json(json.dumps({**petition, "response": "Taslak hazır.\n" + body}))["response"] == "Taslak hazır."
    assert extract_and_parse_json(json.dumps({**petition, "response": body}))["response"] == "Dilekçe taslağınız hazır."
    assert extract_and_parse_json('{"title":"  Telefon   iadesi  "} ')["title"] == "Telefon iadesi"
    petition["action"]["portal_url"] = "https://www.turkiye.gov.tr.example.com/"
    assert extract_and_parse_json(json.dumps(petition))["actions"][0]["portal_url"] is None
    petition["action"].pop("petition_body")
    parsed = extract_and_parse_json(json.dumps(petition))
    assert parsed["actions"] == [] and parsed["response"] == petition["response"]

    flow = json.loads(raw7)
    del flow["action"]["title"]
    flow["action"]["steps"][0]["step"] = 3
    parsed = extract_and_parse_json(json.dumps(flow))
    assert parsed["actions"][0]["title"] == "İzlenecek adımlar"
    assert [step["step"] for step in parsed["actions"][0]["steps"]] == [1, 2]

    form = json.loads(raw6)["action"]
    flowchart = parsed["actions"][0]
    draft = {**petition["action"], "petition_body": body}
    legacy = {**draft, "petition_body": "{{name}} [[surname]] [T.C. KİMLİK NO] [name]"}
    normalized = extract_and_parse_json(json.dumps({"action": legacy}))["actions"][0]
    assert normalized["petition_body"] == "[name] [surname] [identity_number] [name]"
    assert [item["key"] for item in normalized["placeholders"]] == ["name", "surname", "identity_number"]
    unknown = {**draft, "petition_body": "[unknown_field]"}
    assert extract_and_parse_json(json.dumps({"action": unknown}))["actions"] == []
    raw_image_id = "fa44d457-1b5f-4c23-921a-3b31c0d4d6c7"
    from app.modules.chat.providers.base import image_reference_formatter
    format_references = image_reference_formatter([{"attachment_id": raw_image_id}])
    assert format_references({"description": raw_image_id, "reference": raw_image_id}) == {
        "description": "Görsel - c0d4d6c7", "reference": raw_image_id,
    }
    for ready, consent, allowed in (
        (False, "petition_draft", False), (True, None, False), (True, "contact_form", False),
        (True, "petition_draft", True),
    ):
        payload = {
            "response": "Taslak", "case_ready": ready, "draft_consent": consent, "actions": [draft],
            "model_summary": "Ayrıntılı hafıza", "user_summary": "- Ürün bilgileri alındı.",
        }
        output = extract_and_parse_json(json.dumps(payload), enforce_case_rules=True)
        assert bool(output["actions"]) == allowed
        if allowed:
            assert output["model_summary"] == "Ayrıntılı hafıza"
            assert output["user_summary"] == {"summary": "", "process": "- Ürün bilgileri alındı."}
        else:
            assert output["response"].endswith("?")
    company = contact["action"]
    case_strength = {
        "type": "case_strength",
        "rate": 72,
        "explanation": "Fatura ve tarih bilgileri davayı destekliyor.",
        "positives": [{
            "description": "Faturada satın alma tarihi ve tutar açık.",
            "reference": "11111111-1111-1111-1111-111111111111",
        }],
        "negatives": [{
            "description": "Üründeki ayıbın nedeni henüz belgelendirilmemiş.",
            "reference": None,
        }],
        "recommendations": "Teknik inceleme belgesi ve satış fişi temin edin.",
    }
    parsed = extract_and_parse_json(json.dumps({
        "response": "Dava güçlü yönleri ve eksikleriyle değerlendirildi.",
        "summary": "Davada güç ve zayıflıklar değerlendirildi.",
        "action": case_strength,
    }))
    assert parsed["actions"][0] == case_strength
    parsed = extract_and_parse_json(json.dumps({
        "response": "Değerlendirme",
        "actions": [case_strength, flowchart],
    }))
    assert [item["type"] for item in parsed["actions"]] == ["case_strength", "flowchart"]
    mixed = {"response": "Yanıt", "actions": [None, draft, draft, company, flowchart]}
    result = extract_and_parse_json(json.dumps(mixed))
    assert [item["type"] for item in result["actions"]] == ["petition_draft", "flowchart"]
    assert result["response"] == mixed["response"]
    mixed["actions"].append(form)
    result = extract_and_parse_json(json.dumps(mixed))
    assert result["actions"] == [form]
    assert result["response"] == mixed["response"]
    assert extract_and_parse_json(json.dumps({**contact, "actions": []}))["actions"] == []

    response_schema = app.openapi()["components"]["schemas"]["ChatMessageResponse"]
    assert "action" not in response_schema["properties"]
    assert "actions" in response_schema["required"]
    actions_schema = response_schema["properties"]["actions"]
    assert actions_schema["type"] == "array"
    assert actions_schema["maxItems"] == 2
    assert set(actions_schema["items"]["discriminator"]["mapping"]) == {
        "input", "contact_form", "flowchart", "petition_draft", "case_strength",
    }
    try:
        ProviderResult(response_text="Yanıt", model_summary="", provider="gemini", model="test",
                       actions=[draft, flowchart, company])
    except ValueError as exc:
        assert exc.errors()[0]["type"] == "too_long"
    else:
        raise AssertionError("Üç aksiyon şema doğrulamasından geçmemeli.")
    print("✓ test_json_extractor başarılı.")


async def test_summary_provider_contracts():
    from app.modules.chat.providers.gemini import GeminiProvider
    from app.modules.chat.providers.groq import GroqProvider
    from app.modules.chat.providers.openrouter import OpenRouterProvider

    memory = "Fatura incelendi. E-posta taslağı hazırlandı. Gönderim teyidi bekleniyor."
    event = {"summary": "### Genel Değerlendirme\nİade süreci devam ediyor.", "process": "### Süreç ve Çıktılar\n- Satıcıya e-posta gönderildi."}
    answer = json.dumps({
        "response": "Satıcıdan yanıt aldınız mı?",
        "model_summary": "Kullanıcı gönderimi bildirdi, satıcı yanıtı soruldu.",
        "user_summary": event,
        "actions": [],
    })

    def handle(request):
        payload = json.loads(request.content)
        if "contents" in payload:
            prompt = payload["system_instruction"]["parts"][0]["text"]
            content = payload["contents"][0]["parts"][-1]["text"]
            data = {"candidates": [{"content": {"parts": [{"text": answer}]}}]}
        else:
            prompt, content = (item["content"] for item in payload["messages"])
            data = {"choices": [{"message": {"content": answer}}]}
        assert "model_summary" in prompt and "user_summary" in prompt
        assert content == f"model_summary: {memory}\nmessage: E-postayı gönderdim."
        return httpx.Response(200, json=data)

    make_client = httpx.AsyncClient
    with patch("httpx.AsyncClient", side_effect=lambda **kwargs: make_client(
        transport=httpx.MockTransport(handle), **kwargs
    )):
        for provider in (GeminiProvider, GroqProvider, OpenRouterProvider):
            result = await provider.generate(
                api_key="mock", model="mock", message="E-postayı gönderdim.", model_summary=memory,
            )
            assert result.model_summary == "Kullanıcı gönderimi bildirdi, satıcı yanıtı soruldu."
            assert result.user_summary == event


async def test_director_key_rotation():
    """Gemini'de ilk key kota hatası (429) verdiğinde ikinci key'e geçildiğini test et."""
    director = AIDirector()
    director.key_pools["gemini"] = ["gemini_key_1", "gemini_key_2"]
    director.active_indices["gemini"] = 0

    call_count = 0

    async def mock_gemini_generate(api_key, model, **kwargs):
        nonlocal call_count
        call_count += 1
        if api_key == "gemini_key_1":
            raise QuotaExceededError("Key 1 kotası doldu", provider="gemini", model=model)
        return ProviderResult(
            response_text="Key 2 ile başarıyla yanıt üretildi.",
            model_summary="Özet güncellendi.",
            provider="gemini",
            model=model,
            input_tokens=100,
            output_tokens=50,
            total_tokens=150,
        )

    with patch("app.modules.chat.providers.director.GeminiProvider.generate", side_effect=mock_gemini_generate):
        result, metrics = await director.execute_chat(message="Telefonum bozuldu")
        assert result.response_text == "Key 2 ile başarıyla yanıt üretildi."
        assert metrics.provider == "gemini"
        assert metrics.attempts_count == 2
        assert director.active_indices["gemini"] == 1
    print("✓ test_director_key_rotation başarılı (Kota aşılınca 2. key'e başarıyla geçildi).")


async def test_director_provider_fallback():
    """Tüm Gemini keyleri tükendiğinde Groq sağlayıcısına geçildiğini test et."""
    director = AIDirector()
    director.key_pools["gemini"] = ["gemini_exhausted_key"]
    director.key_pools["groq"] = ["groq_working_key"]

    async def mock_gemini_fail(**kwargs):
        raise QuotaExceededError("Tüm Gemini modelleri ve keyleri tükendi", provider="gemini", model="gemini-flash")

    async def mock_gemini_empty(model, **kwargs):
        return ProviderResult(response_text="  ", model_summary="", provider="gemini", model=model)

    async def mock_groq_success(api_key, model, **kwargs):
        return ProviderResult(
            response_text="Groq sağlayıcısı devreye girdi ve cevap verdi.",
            model_summary="Groq özeti.",
            provider="groq",
            model=model,
            input_tokens=80,
            output_tokens=40,
            total_tokens=120,
        )

    for unavailable_gemini in (mock_gemini_fail, mock_gemini_empty):
        with patch("app.modules.chat.providers.director.GeminiProvider.generate", side_effect=unavailable_gemini), \
             patch("app.modules.chat.providers.director.GroqProvider.generate", side_effect=mock_groq_success):
            result, metrics = await director.execute_chat(message="Sözleşmeden dönebilir miyim?")
            assert result.provider == "groq"
            assert result.response_text == "Groq sağlayıcısı devreye girdi ve cevap verdi."
            assert metrics.provider == "groq"
            assert metrics.status == "success"
    print("✓ test_director_provider_fallback başarılı (Gemini kota hatasında veya boş yanıtta Groq devreye girdi).")


async def test_chat_message_endpoint():
    """POST /api/v1/chat/message endpoint'inin doğruluğunu test et."""
    req = ChatMessageRequest(
        message="Kıyafet aldım 2 gün sonra dikişleri attı, fişim var.",
        summary="Kullanıcı yeni kıyafet almış."
    )
    with patch.object(SupabaseService, "is_configured", return_value=True), \
         patch.object(SupabaseService, "create_chat", new=AsyncMock(return_value={"id": TEST_USER})), \
         patch.object(SupabaseService, "save_messages", new=AsyncMock(return_value=True)), \
         patch.object(SupabaseService, "get_chat_image_context", new=AsyncMock(return_value=[])), \
         patch.object(SupabaseService, "update_chat_summary", new=AsyncMock(return_value=True)), \
         patch.object(SupabaseService, "log_ai_request", new=AsyncMock(return_value=True)):
        res = await send_chat_message(req, TEST_USER)
    assert res.success is True
    assert res.actions == []
    assert len(res.response) > 0
    assert res.user_summary.summary.startswith("### Genel Değerlendirme")
    assert res.user_summary.process.startswith("### Süreç ve Çıktılar")
    assert res.metrics is not None
    assert res.metrics.status == "success"
    print("✓ test_chat_message_endpoint başarılı.")


def test_providers_status_endpoint():
    """GET /api/v1/chat/providers endpoint'ini test et."""
    status_resp = get_providers_status()
    assert len(status_resp.providers) == 3
    provider_names = [p.provider for p in status_resp.providers]
    assert "gemini" in provider_names
    assert "groq" in provider_names
    assert "openrouter" in provider_names
    print("✓ test_providers_status_endpoint başarılı.")


async def test_supabase_automatic_sync():
    """Backend'in cevap dönmeden önce Supabase ile mesaj, summary ve logları senkronize ettiğini test et."""
    from app.modules.chat.service import ChatService
    from app.modules.chat.supabase_service import SupabaseService

    saved_messages = []
    updated_summaries = {}
    logged_metrics = []

    async def mock_get_chat(chat_id, *, user_id):
        assert user_id == TEST_USER
        return {
            "id": chat_id, "summary": "Eski özet", "model_summary": "Ayrıntılı hafıza",
            "user_summary": json.dumps({"summary": "### Genel Değerlendirme\nEski durum.", "process": "### Süreç ve Çıktılar\n- Ürün bilgisi bekleniyor."}, ensure_ascii=False),
        }

    async def mock_save_messages(chat_id, messages):
        saved_messages.extend(messages)
        return True

    async def mock_update_summary(chat_id, model_summary, user_summary):
        updated_summaries[chat_id] = (model_summary, user_summary)
        return True

    async def mock_log_ai(chat_id, metrics):
        logged_metrics.append({"chat_id": chat_id, "provider": metrics.provider})
        return True

    with patch.object(SupabaseService, "is_configured", return_value=True), \
         patch.object(SupabaseService, "get_chat", side_effect=mock_get_chat), \
         patch.object(SupabaseService, "get_chat_image_context", new=AsyncMock(return_value=[])), \
         patch.object(SupabaseService, "save_messages", side_effect=mock_save_messages), \
         patch.object(SupabaseService, "update_chat_summary", side_effect=mock_update_summary), \
         patch.object(SupabaseService, "log_ai_request", side_effect=mock_log_ai), \
         patch("app.modules.chat.service.director.execute_chat", new=AsyncMock()) as execute:
        execute.return_value = (
            ProviderResult(
                response_text="Yanıt", model_summary="Özel bağlam", provider="gemini", model="test",
                user_summary={"summary": "### Genel Değerlendirme\nHasarlı kargo teslimi inceleniyor.", "process": "- Kargo hasarı bildirildi."},
            ),
            AIExecutionMetrics(provider="gemini", model="test", status="success", latency_ms=1),
        )

        req = ChatMessageRequest(
            message="Kargom hasarlı geldi",
            summary="",  # Boş gönderildi, Supabase'den otomatik çekilmeli!
            chat_id="chat-uuid-123"
        )
        res = await ChatService.handle_message(req, user_id=TEST_USER)

        assert res.success is True
        assert res.chat_id == "chat-uuid-123"
        assert res.title is None
        # 1. Kullanıcı ve Asistan mesajlarının ikisi de Supabase'e kaydedildi mi?
        assert len(saved_messages) == 2
        assert saved_messages[0]["role"] == "user"
        assert saved_messages[0]["content"] == "Kargom hasarlı geldi"
        assert saved_messages[1]["role"] == "assistant"
        assert saved_messages[1]["type"] == "message"
        # 2. Güncellenmiş summary Supabase'e JSON metni olarak yazıldı mı?
        from app.modules.chat.service import format_user_summary_markdown, serialize_user_summary
        expected_us = res.user_summary
        assert expected_us.summary == "### Genel Değerlendirme\nHasarlı kargo teslimi inceleniyor."
        assert expected_us.process == "### Süreç ve Çıktılar\n- Ürün bilgisi bekleniyor.\n- Kargo hasarı bildirildi."
        assert updated_summaries["chat-uuid-123"] == ("Özel bağlam", serialize_user_summary(expected_us))
        assert execute.await_args.kwargs["model_summary"] == "Ayrıntılı hafıza"
        assert "user_summary" not in execute.await_args.kwargs
        assert execute.await_args.kwargs["generate_title"] is False
        assert res.model_dump()["summary"] == format_user_summary_markdown(expected_us)
        assert "Özel bağlam" not in res.model_dump_json()
        # 3. AI istek telemetrisi loglandı mı?
        assert len(logged_metrics) == 1
        assert logged_metrics[0]["chat_id"] == "chat-uuid-123"

    print("✓ test_supabase_automatic_sync başarılı (Otomatik summary çekme, mesaj kaydı ve loglama doğrulandı).")


async def test_draft_confirmation_and_chronological_memory():
    """Önce teklif, sonra taslak, son olarak kullanıcının gönderim bildirimi kaydedilir."""
    from app.modules.chat.schemas import ContactFormAction
    from app.modules.chat.service import ChatService

    chat_id = "11111111-1111-4111-8111-111111111111"
    row = {"id": chat_id, "model_summary": "Özel bağlam", "user_summary": ""}
    form = ContactFormAction(company="Firma", subject="İade", body="Taslak metni")
    metrics = AIExecutionMetrics(provider="gemini", model="test", status="success", latency_ms=1)

    async def update(chat_id, model_summary, user_summary):
        row.update(model_summary=model_summary, user_summary=user_summary)
        return True

    async def generate(**kwargs):
        assert kwargs["model_summary"] == row["model_summary"]
        assert "user_summary" not in kwargs
        sent = kwargs["message"] == "Gönderdim."
        return ProviderResult(
            response_text="Yanıt bekleniyor." if sent else "Taslak hazır.",
            provider="gemini", model="test",
            model_summary="Gönderim bildirildi." if sent else "Taslak hazırlandı.",
            user_summary={
                "summary": "### Genel Değerlendirme\nİade talebi için e-posta gönderildi." if sent else "### Genel Değerlendirme\nİade talebi değerlendiriliyor.",
                "process": "- E-posta satıcıya gönderildi." if sent else "- E-posta taslağı oluşturuldu.",
            },
            actions=[] if sent else [form],
        ), metrics

    with patch.object(SupabaseService, "is_configured", return_value=True), \
         patch.object(SupabaseService, "get_chat", new=AsyncMock(return_value=row)), \
         patch.object(SupabaseService, "get_chat_image_context", new=AsyncMock(return_value=[])), \
         patch.object(SupabaseService, "save_messages", new=AsyncMock(return_value=True)), \
         patch.object(SupabaseService, "update_chat_summary", side_effect=update), \
         patch.object(SupabaseService, "log_ai_request", new=AsyncMock(return_value=True)), \
         patch("app.modules.chat.service.director.execute_chat", side_effect=generate):
        for message in ("İade istiyorum.", "Evet, hazırla.", "Gönderdim."):
            response = await ChatService.handle_message(
                ChatMessageRequest(chat_id=chat_id, message=message, summary="İstemciden eski metin"),
                user_id=TEST_USER,
            )
            assert response.user_summary.model_dump() == json.loads(row["user_summary"])
            assert row["model_summary"] not in response.model_dump_json()
            if message == "İade istiyorum.":
                assert not response.actions and "onay istendi" not in response.user_summary.process
            if message == "Evet, hazırla.":
                assert response.actions == [form] and "gönderildi" not in response.user_summary.process
    assert json.loads(row["user_summary"])["process"].splitlines() == [
        "### Süreç ve Çıktılar",
        "- E-posta satıcıya gönderildi.",
    ]


async def test_failed_chat_reply_and_retry_persist_only_success():
    """Sağlayıcı hatasında geçmiş boş kalır ve tekrar denemede tek mesaj çifti yazılır."""
    chat_id = "11111111-1111-1111-1111-111111111111"
    failed = AIExecutionMetrics(provider="none", model="none", latency_ms=10, status="failed")
    success = AIExecutionMetrics(provider="gemini", model="test-model", latency_ms=10, status="success")
    result = ProviderResult(
        response_text="Yanıt geldi.",
        model_summary="Güncel özet",
        provider="gemini",
        model="test-model",
    )
    request = ChatMessageRequest(chat_id=chat_id, message="Kargom hasarlı geldi.")
    empty = result.model_copy(update={"response_text": " "})

    with patch.object(SupabaseService, "is_configured", return_value=True), \
         patch.object(SupabaseService, "get_chat", new=AsyncMock(return_value={"id": chat_id})), \
         patch.object(SupabaseService, "get_chat_image_context", new=AsyncMock(return_value=[])), \
         patch.object(SupabaseService, "create_chat", new_callable=AsyncMock) as create_chat, \
         patch.object(SupabaseService, "save_messages", new=AsyncMock(return_value=True)) as save, \
         patch.object(SupabaseService, "update_chat_summary", new_callable=AsyncMock) as update_summary, \
         patch.object(SupabaseService, "log_ai_request", new_callable=AsyncMock) as log, \
         patch("app.modules.chat.service.director.execute_chat", new=AsyncMock(
             side_effect=[ChatProvidersUnavailable(failed), (empty, success), (result, success)]
         )):
        for failed_request in (ChatMessageRequest(message=request.message), request):
            response = await send_chat_message(failed_request, TEST_USER)
            assert response.status_code == 503
            assert json.loads(response.body)["success"] is False
            assert json.loads(response.body)["actions"] == []
        create_chat.assert_not_awaited()
        save.assert_not_awaited()
        update_summary.assert_not_awaited()
        log.assert_not_awaited()

        response = await send_chat_message(request, TEST_USER)

    assert response.success is True
    save.assert_awaited_once()
    saved_chat, rows = save.await_args.args
    assert saved_chat == chat_id
    assert [(row["role"], row["content"]) for row in rows] == [
        ("user", request.message), ("assistant", result.response_text),
    ]
    update_summary.assert_awaited_once()
    log.assert_awaited_once()


async def test_multiple_actions_persistence():
    """Supabase geçmişinde iki aksiyonun aynı sırayla ayrı kayıtlar olduğunu doğrula."""
    from app.modules.chat.providers.base import ProviderResult
    from app.modules.chat.schemas import FlowchartAction, PetitionDraftAction
    from app.modules.chat.service import ChatService

    chat_id = "11111111-1111-1111-1111-111111111111"
    saved_messages = []
    result = ProviderResult(
        response_text="Süreci bu adımlarla takip edebilirsiniz.",
        model_summary="Başvuru süreci adım adım açıklandı.",
        provider="gemini",
        model="test-model",
        actions=[
            FlowchartAction(
                title="Başvuru süreci",
                steps=[{"title": "Başvurun", "description": "Talebinizi ilgili kuruma iletin."}],
            ),
            PetitionDraftAction(
                authority_title="Tüketici Hakem Heyeti Başkanlığına",
                subject="İade talebi",
                petition_body="**Sonuç ve Talep:** Bedel iadesini talep ederim.",
                placeholders=[],
            ),
        ],
    )
    metrics = AIExecutionMetrics(
        provider="gemini",
        model="test-model",
        latency_ms=10,
        status="success",
    )

    async def mock_save_messages(chat_id, messages):
        saved_messages.extend(messages)
        return True

    with patch.object(SupabaseService, "is_configured", return_value=True), \
         patch.object(SupabaseService, "create_chat", new=AsyncMock(return_value={"id": chat_id})) as create_chat, \
         patch.object(SupabaseService, "save_messages", side_effect=mock_save_messages), \
         patch.object(SupabaseService, "get_chat_image_context", new=AsyncMock(return_value=[])), \
         patch.object(SupabaseService, "update_chat_summary", new=AsyncMock(return_value=True)), \
         patch.object(SupabaseService, "log_ai_request", new=AsyncMock(return_value=True)), \
         patch("app.modules.chat.service.director.execute_chat", new=AsyncMock(return_value=(result, metrics))) as execute:
        result.title = "İade başvurusu"
        response = await ChatService.handle_message(
            ChatMessageRequest(message="Başvuru nasıl yapılır ve dilekçe metnini yazar mısın?"),
            user_id=TEST_USER,
        )

    assert execute.await_args.kwargs["generate_title"] is True
    create_chat.assert_awaited_once_with(title="İade başvurusu", user_id=TEST_USER)
    assert response.title == "İade başvurusu"
    payload = response.model_dump(mode="json")
    assert "action" not in payload
    assert [action["type"] for action in payload["actions"]] == ["flowchart", "petition_draft"]
    assert [message["type"] for message in saved_messages] == ["message", "message", "action", "action"]
    action_rows = saved_messages[2:]
    assert all(row["role"] == "assistant" for row in action_rows)
    assert [json.loads(row["content"]) for row in action_rows] == payload["actions"]


async def test_per_chat_sequence_generation():
    """Her sohbet için sequence değerinin ayrı ayrı 1'den başladığını doğrula."""
    from app.modules.chat.supabase_service import SupabaseService

    posted_payloads = []
    chat_store = {}

    class MockResp:
        def __init__(self, status_code, data):
            self.status_code = status_code
            self._data = data
            self.text = json.dumps(data)

        def json(self):
            return self._data

    class MockClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def get(self, url, headers=None):
            chat_id = url.split("chat_id=eq.")[1].split("&")[0]
            seq_list = chat_store.get(chat_id, [])
            if seq_list:
                return MockResp(200, [{"sequence": max(seq_list)}])
            return MockResp(200, [])

        async def post(self, url, json=None, headers=None):
            posted_payloads.append(json)
            chat_id = json[0]["chat_id"]
            chat_store.setdefault(chat_id, []).extend(row["sequence"] for row in json)
            return MockResp(201, json)

    with patch("app.modules.chat.supabase_service.settings.SUPABASE_URL", "https://example.supabase.co"), \
         patch("app.modules.chat.supabase_service.settings.SUPABASE_KEY", "test-key"), \
         patch("app.modules.chat.supabase_service.httpx.AsyncClient", MockClient):
        assert await SupabaseService.save_messages("chat-a", [
            {"role": "user", "content": "İlk mesaj", "type": "message"},
            {"role": "assistant", "content": "İlk yanıt", "type": "message"},
        ])
        assert await SupabaseService.save_messages("chat-b", [
            {"role": "user", "content": "Farklı sohbet mesajı", "type": "message"},
        ])
        assert await SupabaseService.save_messages("chat-b", [
            {"role": "assistant", "content": '{"type":"flowchart"}', "type": "action"},
        ])

    assert [len(batch) for batch in posted_payloads] == [2, 1, 1]
    rows = [row for batch in posted_payloads for row in batch]
    assert [row["sequence"] for row in rows] == [1, 2, 1, 2]
    assert [row["type"] for row in rows] == ["message", "message", "message", "action"]
    assert rows[-1]["content"] == '{"type":"flowchart"}'
    print("✓ test_per_chat_sequence_generation başarılı (Her chat için sequence 1'den başladı).")


async def test_supabase_action_history_decoding():
    """Supabase'deki action JSON içeriğinin sohbet geçmişinde nesne olarak döndüğünü doğrula."""
    from app.modules.chat.supabase_service import SupabaseService
    from app.modules.chat.schemas import ChatMessageItem

    action = {
        "type": "flowchart",
        "title": "Başvuru süreci",
        "steps": [
            {"title": "Belgeleri hazırlayın", "description": "Satın alma belgesini bulun."},
            {"title": "Başvurun", "description": "Talebinizi iletin."},
        ],
    }

    petition = {
        "type": "petition_draft",
        "petition_body": "**Sonuç ve Talep:** Bedel iadesini talep ediyorum.",
    }

    class MockResp:
        status_code = 200
        text = ""

        def json(self):
            row = {
                "id": "22222222-2222-2222-2222-222222222222",
                "chat_id": "11111111-1111-1111-1111-111111111111",
                "role": "assistant",
                "type": "action",
                "content": json.dumps(action, ensure_ascii=False),
                "created_at": "2026-12-01T10:00:00+00:00",
                "sequence": 2,
            }
            return [
                row,
                {**row, "id": "old-message", "sequence": 3, "type": "message",
                 "content": f'Taslak hazır.\n\n{petition["petition_body"]}'},
                {**row, "id": "old-action", "sequence": 4, "content": json.dumps(petition)},
            ]

    class MockClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def get(self, url, headers=None):
            return MockResp()

    with patch("app.modules.chat.supabase_service.settings.SUPABASE_URL", "https://example.supabase.co"), \
         patch("app.modules.chat.supabase_service.settings.SUPABASE_KEY", "test-key"), \
         patch("app.modules.chat.supabase_service.httpx.AsyncClient", MockClient), \
         patch.object(SupabaseService, "get_chat_attachments", new=AsyncMock(return_value=[])):
        messages = await SupabaseService.get_chat_messages("11111111-1111-1111-1111-111111111111")

    assert messages[0]["type"] == "action"
    assert messages[0]["content"] == action
    item = ChatMessageItem(**messages[0])
    assert item.type == "action"
    assert item.content == action
    assert messages[1]["content"] == "Taslak hazır."
    assert messages[2]["content"] == petition


async def test_director_dynamic_gemini_discovery():
    """Sabit Gemini modelleri 404 verirse dinamik model keşfinin devreye girdiğini doğrula."""
    from app.modules.chat.providers.base import ProviderAPIError

    director = AIDirector()
    director.key_pools["gemini"] = ["AQ.test_key"]
    director.models_map["gemini"] = ["retired-model"]

    async def mock_generate(api_key, model, **kwargs):
        if model == "retired-model":
            raise ProviderAPIError("Model not found", provider="gemini", model=model, status_code=404)
        return ProviderResult(
            response_text="Keşfedilen model yanıt verdi.",
            model_summary="Özet.",
            provider="gemini",
            model=model,
        )

    with patch("app.modules.chat.providers.director.GeminiProvider.generate", side_effect=mock_generate), \
         patch("app.modules.chat.providers.director.GeminiProvider.discover_models", new=AsyncMock(return_value=["gemini-2.5-flash"])):
        result, metrics = await director.execute_chat(message="Test")
        assert result.model == "gemini-2.5-flash"
        assert metrics.status == "success"
    print("✓ test_director_dynamic_gemini_discovery başarılı (404 sonrası aktif model keşfedildi).")


async def test_chat_management_endpoints():
    """GET /chats, GET /chats/{chat_id}/messages ve DELETE /chats/{chat_id} endpointlerini test et."""
    from app.modules.chat.supabase_service import SupabaseService

    sample_chat_id = "11111111-1111-1111-1111-111111111111"
    sample_chats = [
        {
            "id": sample_chat_id,
            "user_id": None,
            "title": "Kulaklık İadesi",
            "user_summary": "- Kulaklık 3 günde arızalandı.",
            "created_at": "2026-12-01T10:00:00+00:00",
            "updated_at": "2026-12-01T10:05:00+00:00",
        }
    ]
    sample_messages = [
        {
            "id": "22222222-2222-2222-2222-222222222222",
            "chat_id": sample_chat_id,
            "role": "user",
            "content": "Kulaklığım bozuldu.",
            "created_at": "2026-12-01T10:00:00+00:00",
            "sequence": 1,
        },
        {
            "id": "33333333-3333-3333-3333-333333333333",
            "chat_id": sample_chat_id,
            "role": "assistant",
            "content": "6502 sayılı kanun kapsamında seçimlik haklarınız vardır.",
            "created_at": "2026-12-01T10:00:02+00:00",
            "sequence": 2,
        },
    ]

    with patch.object(SupabaseService, "is_configured", return_value=True), \
         patch.object(SupabaseService, "list_chats", new=AsyncMock(return_value=sample_chats)), \
         patch.object(SupabaseService, "get_chat", new=AsyncMock(return_value=sample_chats[0])), \
         patch.object(SupabaseService, "get_chat_messages", new=AsyncMock(return_value=sample_messages)), \
         patch.object(SupabaseService, "delete_chat", new=AsyncMock(return_value=True)):

        # 1. Chat listesi
        chats_res = await list_chats(user_id=TEST_USER, limit=50, offset=0)
        assert chats_res.success is True
        assert chats_res.count == 1
        assert chats_res.chats[0].id == sample_chat_id

        # 2. Chat mesajları
        msgs_res = await get_chat_messages(sample_chat_id, TEST_USER)
        assert msgs_res.success is True
        assert msgs_res.count == 2
        assert [m.sequence for m in msgs_res.messages] == [1, 2]

        # 3. Chat silme
        del_res = await delete_chat(sample_chat_id, TEST_USER)
        assert del_res.success is True
        assert del_res.chat_id == sample_chat_id

        # 4. Geçersiz UUID -> 400
        bad_msgs = await get_chat_messages("not-a-uuid", TEST_USER)
        assert bad_msgs.status_code == 400

    # 5. Bulunamayan chat -> 404
    with patch.object(SupabaseService, "is_configured", return_value=True), \
         patch.object(SupabaseService, "get_chat", new=AsyncMock(return_value=None)), \
         patch.object(SupabaseService, "delete_chat", new=AsyncMock(return_value=False)):
        not_found_msgs = await get_chat_messages(sample_chat_id, TEST_USER)
        assert not_found_msgs.status_code == 404
        not_found_del = await delete_chat(sample_chat_id, TEST_USER)
        assert not_found_del.status_code == 404

    # 6. Supabase kapalıyken -> 503
    with patch.object(SupabaseService, "is_configured", return_value=False):
        unconf_res = await list_chats(user_id=TEST_USER, limit=50, offset=0)
        assert unconf_res.status_code == 503

    # 7. OpenAPI şemasında 3 yeni yolun varlığı
    paths = app.openapi().get("paths", {})
    assert "/api/v1/chat/chats" in paths
    assert "/api/v1/chat/chats/{chat_id}/messages" in paths
    assert "/api/v1/chat/chats/{chat_id}" in paths
    assert "delete" in paths["/api/v1/chat/chats/{chat_id}"]

    print("✓ test_chat_management_endpoints başarılı (Liste, mesajlar, silme, 400/404/503 ve Swagger şeması doğrulandı).")


async def run_all_chat_tests():
    print("=" * 55)
    print("HAKKIM VAR AI ASİSTANI VE ÇOKLU SAĞLAYICI TESTLERİ")
    print("=" * 55)
    test_system_prompt()
    test_summary_timeline()
    await test_summary_provider_contracts()
    test_json_extractor()
    await test_director_key_rotation()
    await test_director_provider_fallback()
    await test_chat_message_endpoint()
    test_providers_status_endpoint()
    await test_supabase_automatic_sync()
    await test_draft_confirmation_and_chronological_memory()
    await test_failed_chat_reply_and_retry_persist_only_success()
    await test_multiple_actions_persistence()
    await test_per_chat_sequence_generation()
    await test_supabase_action_history_decoding()
    await test_director_dynamic_gemini_discovery()
    await test_chat_management_endpoints()
    print("=" * 55)
    print("🎉 TÜM CHAT, YÖNETMEN VE SUPABASE TESTLERİ BAŞARIYLA GEÇTİ!")
    print("=" * 55)


if __name__ == "__main__":
    asyncio.run(run_all_chat_tests())
