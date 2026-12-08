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


if __name__ == "__main__":
    unittest.main()
