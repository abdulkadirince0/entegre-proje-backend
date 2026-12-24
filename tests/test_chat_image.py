import sys
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, patch

from PIL import Image
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.modules.chat.image_utils import ImageValidationError, validate_chat_image
from app.modules.chat.providers.base import ChatProvidersUnavailable, ProviderAPIError, ProviderResult
from app.modules.chat.providers.director import AIDirector
from app.modules.chat.schemas import AIExecutionMetrics, ChatMessageRequest, VisualAnalysis
from app.modules.chat.service import ChatService
from app.modules.chat.supabase_service import SupabaseService
from app.main import app
from app.modules.auth.router import require_user_id

TEST_USER = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"


class AuthenticatedChatTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(app.dependency_overrides.pop, require_user_id, None)
        app.dependency_overrides[require_user_id] = lambda: TEST_USER


def _png_bytes() -> bytes:
    stream = BytesIO()
    Image.new("RGB", (16, 16), "white").save(stream, format="PNG")
    return stream.getvalue()


class ImageValidationTests(AuthenticatedChatTests):
    def test_openapi_distinguishes_json_and_multipart_contracts(self):
        content = app.openapi()["paths"]["/api/v1/chat/message"]["post"]["requestBody"]["content"]
        json_schema = content["application/json"]["schema"]
        self.assertEqual(json_schema["required"], ["message"])
        self.assertTrue(json_schema["properties"]["image_base64"]["deprecated"])
        self.assertNotIn("image", json_schema["properties"])
        multipart_schema = content["multipart/form-data"]["schema"]
        self.assertEqual(multipart_schema["properties"]["image"]["format"], "binary")
        self.assertIn("conversation_id", multipart_schema["properties"])
        self.assertEqual([option["required"] for option in multipart_schema["anyOf"]], [["message"], ["image"]])

    def test_http_validation_uses_the_request_contracts(self):
        with TestClient(app) as client, patch.object(
            SupabaseService, "is_configured", return_value=False
        ):
            path = "/api/v1/chat/message"
            self.assertEqual(client.post(path, json={"message": "   "}).status_code, 400)
            self.assertEqual(client.post(path, files={"image": (None, "not-a-file")}).status_code, 400)
            response = client.post(
                path,
                data={"conversation_id": "not-a-uuid"},
                files={"image": ("hasar.png", _png_bytes(), "image/png")},
            )
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json()["detail"], "Geçersiz sohbet kimliği.")

    def test_real_format_is_detected(self):
        mime, extension = validate_chat_image(
            _png_bytes(), "image/png", max_bytes=1024 * 1024, max_pixels=1000
        )
        self.assertEqual((mime, extension), ("image/png", "png"))

    def test_mime_spoofing_is_rejected(self):
        with self.assertRaises(ImageValidationError):
            validate_chat_image(
                _png_bytes(), "image/jpeg", max_bytes=1024 * 1024, max_pixels=1000
            )

    def test_invalid_file_is_rejected(self):
        with self.assertRaises(ImageValidationError):
            validate_chat_image(
                b"not-an-image", "image/png", max_bytes=1024 * 1024, max_pixels=1000
            )

    def test_multipart_image_only_and_spoofed_upload(self):
        with TestClient(app) as client, patch.object(
            SupabaseService, "is_configured", return_value=False
        ):
            response = client.post(
                "/api/v1/chat/message",
                files={"image": ("hasar.png", _png_bytes(), "image/png")},
            )
            self.assertEqual(response.status_code, 503)
            response = client.post(
                "/api/v1/chat/message",
                files={"image": ("hasar.png", _png_bytes(), "image/jpeg")},
            )
            self.assertEqual(response.status_code, 415)


class VisionFlowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.addCleanup(app.dependency_overrides.pop, require_user_id, None)
        app.dependency_overrides[require_user_id] = lambda: TEST_USER

    async def test_provider_exhaustion_returns_503_with_metrics(self):
        director = AIDirector()
        director.key_pools["gemini"] = ["test-key"]
        director.vision_models = ["test-model"]
        failure = ProviderAPIError("Geçici hata", "gemini", "test-model", 503)
        with patch("app.modules.chat.providers.director.GeminiProvider.generate", new=AsyncMock(side_effect=failure)):
            with self.assertRaises(ChatProvidersUnavailable) as raised:
                await director.execute_chat(message="Görseli incele", image_bytes=_png_bytes())

        with TestClient(app) as client, patch.object(
            ChatService, "handle_message", new=AsyncMock(side_effect=raised.exception)
        ):
            response = client.post("/api/v1/chat/message", json={"message": "Test"})
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["metrics"]["attempts_count"], 1)
        self.assertEqual(response.json()["metrics"]["error_type"], "api_error_503")

    async def test_image_request_uses_gemini_vision_model(self):
        director = AIDirector()
        director.key_pools = {
            "gemini": ["gemini-key"],
            "groq": ["groq-key"],
            "openrouter": ["openrouter-key"],
        }
        director.vision_models = ["gemini-vision-test"]
        result = ProviderResult(
            response_text="Görsel analiz edildi.",
            model_summary="Görsel incelendi.",
            provider="gemini",
            model="gemini-vision-test",
        )

        with patch(
            "app.modules.chat.providers.director.GeminiProvider.generate",
            new=AsyncMock(return_value=result),
        ) as gemini_generate, patch(
            "app.modules.chat.providers.director.GroqProvider.generate",
            new=AsyncMock(),
        ) as groq_generate:
            _, metrics = await director.execute_chat(
                message="Hasarı incele",
                image_bytes=_png_bytes(),
                image_mime_type="image/png",
            )

        self.assertEqual(metrics.model, "gemini-vision-test")
        self.assertEqual(gemini_generate.await_args.kwargs["image_mime_type"], "image/png")
        groq_generate.assert_not_awaited()

    async def test_vision_falls_back_after_service_unavailable_or_timeout(self):
        for status in (503, 504):
            with self.subTest(status=status):
                director = AIDirector()
                director.key_pools["gemini"] = ["first-key", "second-key"]
                primary, fallback = "gemini-3.6-flash", "gemini-3.5-flash-lite"
                director.vision_models = [primary, fallback]
                result = ProviderResult(
                    response_text="Görsel analiz edildi.",
                    model_summary="Görsel incelendi.",
                    provider="gemini",
                    model=fallback,
                )
                generate = AsyncMock(side_effect=[
                    ProviderAPIError("Geçici hata", "gemini", primary, status),
                    result,
                ])
                with patch("app.modules.chat.providers.director.GeminiProvider.generate", new=generate):
                    _, metrics = await director.execute_chat(
                        message="Hasarı incele", image_bytes=_png_bytes(), image_mime_type="image/png"
                    )
                self.assertEqual([call.kwargs["model"] for call in generate.await_args_list], [primary, fallback])
                self.assertEqual(metrics.model, fallback)
                self.assertEqual(metrics.attempts_count, 2)

    async def test_image_is_persisted_and_returned(self):
        chat_id = "11111111-1111-1111-1111-111111111111"
        created_at = "2026-12-02T12:00:00+00:00"
        result = ProviderResult(
            response_text="Ekranın sağ üstünde çatlak görünüyor.",
            model_summary="Telefon ekranındaki çatlak incelendi.",
            provider="gemini",
            model="gemini-vision-test",
            visual_analysis=VisualAnalysis(
                description="Ekranda çatlak görünüyor.",
                detected_issues=[{"type": "çatlak", "location": "sağ üst", "severity": "orta"}],
                observations=["Çatlak ekranın sağ üstünde."],
                limitations=["Hasarın nedeni fotoğraftan belirlenemez."],
            ),
        )
        metrics = AIExecutionMetrics(
            provider="gemini",
            model="gemini-vision-test",
            latency_ms=10,
            status="success",
            attempts_count=1,
        )

        async def create_attachment(**kwargs):
            payload = dict(kwargs)
            payload["id"] = payload.pop("attachment_id")
            return {**payload, "created_at": created_at}

        async def create_analysis(attachment_id, model, result):
            return {
                "id": "33333333-3333-3333-3333-333333333333",
                "attachment_id": attachment_id,
                "model": model,
                "result": result,
                "created_at": created_at,
            }

        with patch.object(SupabaseService, "is_configured", return_value=True), patch.object(
            SupabaseService,
            "create_chat",
            new=AsyncMock(return_value={"id": chat_id}),
        ), patch.object(SupabaseService, "save_messages", new=AsyncMock(return_value=True)), patch.object(
            SupabaseService, "upload_chat_image", new=AsyncMock(return_value=True)
        ), patch.object(
            SupabaseService, "create_attachment", side_effect=create_attachment
        ), patch.object(
            SupabaseService, "create_attachment_analysis", side_effect=create_analysis
        ), patch.object(
            SupabaseService,
            "create_signed_image_url",
            new=AsyncMock(return_value="https://signed.example/image"),
        ), patch.object(
            SupabaseService, "update_chat_summary", new=AsyncMock(return_value=True)
        ), patch.object(
            SupabaseService, "log_ai_request", new=AsyncMock(return_value=True)
        ), patch(
            "app.modules.chat.service.director.execute_chat",
            new=AsyncMock(return_value=(result, metrics)),
        ):
            response = await ChatService.handle_message(
                ChatMessageRequest(message="Bu hasarı incele"),
                user_id=TEST_USER,
                image_bytes=_png_bytes(),
                image_mime_type="image/png",
                image_file_name="hasar.png",
            )

        self.assertEqual(response.chat_id, chat_id)
        self.assertEqual(len(response.attachments), 1)
        self.assertEqual(response.attachments[0].url, "https://signed.example/image")
        self.assertEqual(response.attachments[0].analysis.model, "gemini-vision-test")

        with TestClient(app) as client, patch.object(
            SupabaseService, "is_configured", return_value=True
        ), patch.object(
            SupabaseService, "get_chat", new=AsyncMock(return_value={"id": chat_id})
        ), patch.object(
            SupabaseService, "get_chat_image_context", new=AsyncMock(return_value=[])
        ), patch.object(
            SupabaseService, "upload_chat_image", new=AsyncMock(return_value=True)
        ), patch.object(
            SupabaseService, "save_messages", new=AsyncMock(return_value=True)
        ) as save, patch.object(
            SupabaseService, "create_attachment", new=AsyncMock(return_value=None)
        ), patch.object(
            SupabaseService, "delete_messages", new_callable=AsyncMock
        ) as rollback, patch.object(
            SupabaseService, "delete_chat_image", new_callable=AsyncMock
        ) as delete_image, patch(
            "app.modules.chat.service.director.execute_chat",
            new=AsyncMock(return_value=(result, metrics)),
        ):
            failed = client.post(
                "/api/v1/chat/message",
                data={"chat_id": chat_id, "message": "Bu hasarı incele"},
                files={"image": ("hasar.png", _png_bytes(), "image/png")},
            )

        self.assertEqual(failed.status_code, 500)
        self.assertFalse(failed.json()["success"])
        self.assertEqual(failed.json()["chat_id"], chat_id)
        self.assertEqual(failed.json()["metrics"]["error_type"], "chat_processing_failed")
        rollback.assert_awaited_once_with([row["id"] for row in save.await_args.args[1]])
        delete_image.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
