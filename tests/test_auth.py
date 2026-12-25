import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.config import settings
from app.main import app

AUTH = "/api/v1/auth"
CHAT = "/api/v1/chat"
USER = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
OTHER = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
CHAT_ID = "11111111-1111-4111-8111-111111111111"
PASSWORD = "example-password"
USER_RECORD = {
    "id": USER, "email": "example@example.org",
    "user_metadata": {"full_name": "Örnek Kullanıcı", "age": 17, "gender": "belirtmek istemiyorum"},
}


class AuthTests(unittest.TestCase):
    def setUp(self):
        self.client = self.enterContext(TestClient(app))
        self.enterContext(patch.object(settings, "SUPABASE_URL", "https://example.supabase.co"))
        self.enterContext(patch.object(settings, "SUPABASE_AUTH_PUBLIC_KEY", "public-mock"))
        self.enterContext(patch.object(settings, "SUPABASE_KEY", "service-mock"))

    def mock_supabase(self, handle):
        make_client = httpx.AsyncClient
        transport = httpx.MockTransport(handle)
        self.enterContext(patch("httpx.AsyncClient", side_effect=lambda **kwargs: make_client(transport=transport, **kwargs)))

    def test_signup_login_and_confirmation(self):
        def handle(request):
            self.assertEqual(request.headers["apikey"], "public-mock")
            self.assertNotIn("authorization", request.headers)
            data = json.loads(request.content)
            self.assertEqual(data["password"], PASSWORD)
            if request.url.path == "/auth/v1/signup":
                self.assertEqual(data["data"], USER_RECORD["user_metadata"])
                return httpx.Response(200, json=USER_RECORD)
            self.assertEqual(request.url.path, "/auth/v1/token")
            self.assertEqual(request.url.params["grant_type"], "password")
            return httpx.Response(200, json={
                "access_token": "mock-access", "refresh_token": "mock-refresh",
                "expires_in": 3600, "user": USER_RECORD,
            })

        self.mock_supabase(handle)
        credentials = {"email": USER_RECORD["email"], "password": PASSWORD}
        signup = self.client.post(f"{AUTH}/register", json={**credentials, **USER_RECORD["user_metadata"]})
        self.assertEqual(signup.status_code, 201)
        self.assertTrue(signup.json()["email_confirmation_required"])
        self.assertIsNone(signup.json()["session"])
        login = self.client.post(f"{AUTH}/login", json=credentials)
        self.assertEqual(login.status_code, 200)
        self.assertEqual(login.headers["cache-control"], "no-store")
        self.assertEqual(login.json()["user"]["id"], USER)
        self.assertEqual(login.json()["access_token"], "mock-access")

    def test_auth_validation_does_not_echo_password(self):
        response = self.client.post(f"{AUTH}/register", json={"email": "invalid", "password": PASSWORD})
        self.assertEqual(response.status_code, 422)
        self.assertNotIn(PASSWORD, response.text)

    def test_refresh_replaces_expired_access_and_rotates_refresh_token(self):
        def handle(request):
            if request.url.path == "/auth/v1/token":
                self.assertEqual(request.method, "POST")
                self.assertEqual(request.url.params["grant_type"], "refresh_token")
                self.assertEqual(request.headers["apikey"], "public-mock")
                self.assertNotIn("authorization", request.headers)
                self.assertEqual(json.loads(request.content), {"refresh_token": "current-refresh"})
                return httpx.Response(200, json={
                    "access_token": "renewed-access", "refresh_token": "renewed-refresh",
                    "expires_in": 3600, "token_type": "bearer", "user": USER_RECORD,
                })
            if request.url.path == "/auth/v1/user":
                if request.headers["authorization"] == "Bearer renewed-access":
                    return httpx.Response(200, json={"id": USER})
                return httpx.Response(401, json={"error_code": "bad_jwt"})
            self.assertEqual(request.url.path, "/rest/v1/chats")
            self.assertEqual(request.url.params["user_id"], f"eq.{USER}")
            return httpx.Response(200, json=[])

        self.mock_supabase(handle)
        expired = {"Authorization": "Bearer expired-access"}
        self.assertEqual(self.client.get(f"{CHAT}/chats", headers=expired).status_code, 401)
        refreshed = self.client.post(f"{AUTH}/refresh", json={"refresh_token": "current-refresh"})
        self.assertEqual(refreshed.status_code, 200)
        self.assertEqual(refreshed.headers["cache-control"], "no-store")
        session = refreshed.json()
        self.assertEqual(session["expires_in"], 3600)
        self.assertEqual(session["refresh_token"], "renewed-refresh")
        self.assertEqual(session["user"]["id"], USER)
        self.assertEqual(session["token_type"], "bearer")
        headers = {"Authorization": f"Bearer {session['access_token']}"}
        self.assertEqual(self.client.get(f"{CHAT}/chats", headers=headers).status_code, 200)

    def test_refresh_validation_does_not_echo_credentials(self):
        sentinel = "unexpected-private-input"
        for body in ({}, {"refresh_token": "  "}, {"refresh_token": {"secret": sentinel}}):
            with self.subTest(body=body):
                response = self.client.post(f"{AUTH}/refresh", json=body)
                self.assertEqual(response.status_code, 422)
                self.assertEqual(response.headers["cache-control"], "no-store")
                self.assertNotIn(sentinel, response.text)

    def test_refresh_errors_distinguish_reauthentication_from_retry(self):
        current = {}
        self.mock_supabase(lambda _request: httpx.Response(current["status"], json={
            "error_code": current["code"], "message": "private-upstream-details",
        }))
        cases = [
            (400, "refresh_token_not_found", 401),
            (400, "refresh_token_already_used", 401),
            (404, "session_not_found", 401),
            (403, "session_expired", 401),
            (409, "conflict", 409),
            (429, "over_request_rate_limit", 429),
            (504, "request_timeout", 503),
            (200, None, 502),
        ]
        for status_code, error_code, expected in cases:
            with self.subTest(error_code=error_code):
                current.update(status=status_code, code=error_code)
                response = self.client.post(f"{AUTH}/refresh", json={"refresh_token": "private-refresh-token"})
                self.assertEqual(response.status_code, expected)
                self.assertEqual(response.headers["cache-control"], "no-store")
                self.assertNotIn("private-", response.text)
                if expected == 401:
                    self.assertEqual(response.headers["www-authenticate"], "Bearer")
                    self.assertIn("Tekrar giriş", response.json()["detail"])

    def test_chat_uses_verified_owner_for_all_operations(self):
        def handle(request):
            if request.url.path == "/auth/v1/user":
                if request.headers["authorization"] != "Bearer good-token":
                    return httpx.Response(401, json={"error": "invalid"})
                return httpx.Response(200, json={"id": USER})
            self.assertEqual(request.url.path, "/rest/v1/chats")
            self.assertEqual(request.url.params["user_id"], f"eq.{USER}")
            return httpx.Response(200, json=[])

        self.mock_supabase(handle)
        self.assertEqual(self.client.get(f"{CHAT}/chats").status_code, 401)
        self.assertEqual(self.client.get(f"{CHAT}/chats", headers={"Authorization": "Bearer bad-token"}).status_code, 401)
        headers = {"Authorization": "Bearer good-token"}
        listing = self.client.get(f"{CHAT}/chats", headers=headers, params={"user_id": OTHER})
        self.assertEqual(listing.json()["count"], 0)
        self.assertEqual(self.client.get(f"{CHAT}/chats/{CHAT_ID}/messages", headers=headers).status_code, 404)
        self.assertEqual(self.client.delete(f"{CHAT}/chats/{CHAT_ID}", headers=headers).status_code, 404)
        sent = self.client.post(f"{CHAT}/message", headers=headers, json={"message": "Test", "chat_id": CHAT_ID})
        self.assertEqual(sent.status_code, 404)

    def test_signup_maps_supabase_error_codes(self):
        cases = [
            ("user_already_exists", 409, "Bu e-posta adresi zaten kayıtlı."),
            ("email_address_invalid", 400, "Geçersiz veya kabul edilmeyen e-posta adresi."),
            ("weak_password", 400, "Şifre güvenlik gereksinimlerini karşılamıyor."),
            ("signup_disabled", 403, "Yeni kullanıcı kaydı şu anda kapalı."),
        ]
        active_code = {"value": ""}
        self.mock_supabase(lambda _req: httpx.Response(422, json={"error_code": active_code["value"]}))
        for error_code, expected_status, expected_detail in cases:
            active_code["value"] = error_code
            res = self.client.post(
                f"{AUTH}/register",
                json={"email": USER_RECORD["email"], "password": PASSWORD, **USER_RECORD["user_metadata"]},
            )
            self.assertEqual(res.status_code, expected_status)
            self.assertEqual(res.json()["detail"], expected_detail)

    def test_chat_attachments_require_owner_and_standardize_visual_analysis(self):
        attachment_id = "22222222-2222-4222-8222-2222c0d4d6c7"
        created_at = "2026-12-20T00:00:00Z"
        analysis = {
            "description": "Ekranda çizik görünüyor.",
            "detected_issues": [{"type": "çizik", "location": "ekran", "severity": "düşük"}],
            "observations": ["Ekrandaki iz görünür."],
            "limitations": ["Nedeni fotoğraftan belirlenemez."],
        }
        signed_paths = []

        def handle(request):
            path = request.url.path
            if path == "/auth/v1/user":
                user_id = USER if request.headers["authorization"] == "Bearer owner" else OTHER
                return httpx.Response(200, json={"id": user_id})
            if path == "/rest/v1/chats":
                owned = request.url.params["user_id"] == f"eq.{USER}"
                return httpx.Response(200, json=[{"id": CHAT_ID}] if owned else [])
            if path == "/rest/v1/attachments":
                self.assertEqual(request.url.params["chat_id"], f"eq.{CHAT_ID}")
                return httpx.Response(200, json=[{
                    "id": attachment_id, "message_id": CHAT_ID, "created_at": created_at,
                    "file_name": "telefon.png", "mime_type": "image/png", "file_size": 16,
                    "storage_path": f"chats/{CHAT_ID}/telefon.png",
                    "attachment_analyses": [{
                        "id": "analysis-id", "model": "gemini", "created_at": created_at,
                        "result": json.dumps(analysis),
                    }],
                }])
            self.assertIn("/storage/v1/object/sign/", path)
            self.assertTrue(path.endswith(f"/chats/{CHAT_ID}/telefon.png"))
            signed_paths.append(path)
            return httpx.Response(200, json={"signedURL": "/object/sign/chat-images/telefon.png?token=mock"})

        self.mock_supabase(handle)
        endpoint = f"{CHAT}/chats/{CHAT_ID}/attachments"
        self.assertEqual(self.client.get(endpoint).status_code, 401)
        self.assertEqual(self.client.get(endpoint, headers={"Authorization": "Bearer other"}).status_code, 404)
        self.assertEqual(signed_paths, [])
        response = self.client.get(endpoint, headers={"Authorization": "Bearer owner"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "private, no-store")
        self.assertEqual(response.json()["count"], 1)
        item = response.json()["attachments"][0]
        self.assertEqual(item["name"], "Görsel - c0d4d6c7")
        self.assertEqual(item["analysis"]["result"], analysis)
        self.assertTrue(item["url"].startswith("https://example.supabase.co/storage/v1/object/sign/"))
        self.assertNotIn("storage_path", item)
        self.assertEqual(len(signed_paths), 1)

    def test_chat_memory_uses_only_the_two_summary_columns(self):
        import asyncio
        from app.modules.chat.supabase_service import SupabaseService

        memory = {"model_summary": "Özel bağlam", "user_summary": "- Bilgi istendi."}

        def handle(request):
            if request.method == "PATCH":
                self.assertEqual(json.loads(request.content), memory)
                return httpx.Response(204)
            if request.method == "POST":
                data = json.loads(request.content)
                self.assertEqual(data, {"title": "Deneme", "user_id": USER, "model_summary": "", "user_summary": ""})
                return httpx.Response(201, json=[{"id": CHAT_ID}])
            if request.url.path == "/auth/v1/user":
                return httpx.Response(200, json={"id": USER})
            if "order" in request.url.params:
                columns = request.url.params["select"].split(",")
                self.assertNotIn("model_summary", columns)
                self.assertNotIn("summary", columns)
            return httpx.Response(200, json=[{
                "id": CHAT_ID, "title": "Deneme", "created_at": "2026-12-24", "updated_at": "2026-12-24",
                **memory,
            }])

        self.mock_supabase(handle)
        self.assertEqual(asyncio.run(SupabaseService.create_chat(user_id=USER, title="Deneme"))["id"], CHAT_ID)
        self.assertTrue(asyncio.run(SupabaseService.update_chat_summary(CHAT_ID, **memory)))
        row = asyncio.run(SupabaseService.get_chat(CHAT_ID, user_id=USER))
        self.assertEqual(row["model_summary"], "Özel bağlam")
        listing = self.client.get(f"{CHAT}/chats", headers={"Authorization": "Bearer owner"})
        item = listing.json()["chats"][0]
        self.assertEqual(item["user_summary"], {"summary": "", "process": memory["user_summary"]})
        self.assertEqual(item["summary"], memory["user_summary"])
        self.assertNotIn("model_summary", item)
        self.assertNotIn("Özel bağlam", listing.text)


    def test_chat_summary_rollout_keeps_old_schema_usable(self):
        import asyncio
        from app.modules.chat.supabase_service import SupabaseService

        row = {"id": CHAT_ID, "title": "Test", "created_at": "2026-12-24", "updated_at": "2026-12-24"}
        columns = {"summary"}

        def handle(request):
            if request.url.path == "/auth/v1/user":
                return httpx.Response(200, json={"id": USER})
            data = json.loads(request.content) if request.content else {}
            fields = set(data) | set(request.url.params.get("select", "").split(","))
            if (fields & {"model_summary", "assistant_summary", "user_summary"}) - columns:
                return httpx.Response(400, json={"code": "PGRST204"})
            if request.method == "PATCH":
                row.update(data)
                return httpx.Response(204)
            return httpx.Response(201 if request.method == "POST" else 200, json=[row])

        self.mock_supabase(handle)
        self.assertTrue(asyncio.run(SupabaseService.create_chat(user_id=USER)))
        for extra in (set(), {"assistant_summary", "user_summary"}, {"model_summary"}):
            columns.update(extra)
            self.assertTrue(asyncio.run(SupabaseService.update_chat_summary(CHAT_ID, "Özel", "- Bilgi alındı.")))
            chat = asyncio.run(SupabaseService.get_chat(CHAT_ID, user_id=USER))
            self.assertEqual(chat["model_summary"], "Özel")
            self.assertEqual(chat["user_summary"], "- Bilgi alındı.")
            response = self.client.get(f"{CHAT}/chats", headers={"Authorization": "Bearer owner"})
            self.assertEqual(response.json()["chats"][0]["user_summary"], {"summary": "", "process": "- Bilgi alındı."})
            self.assertNotIn("Özel", response.text)


if __name__ == "__main__":
    unittest.main()
