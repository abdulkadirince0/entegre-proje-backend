import sys
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.main import app
from app.modules.consumer_actions import store


BASE = "/api/v1/consumer-actions"
DISPUTE = {
    "merchant": "Örnek Mağaza", "product": "Kulaklık",
    "issue": "Sağ kulaklık çalışmıyor.", "requested_resolution": "Bedel iadesi",
}


class ConsumerActionTests(unittest.TestCase):
    def test_drafts_and_refund(self):
        with TestClient(app) as client:
            draft = client.post(f"{BASE}/contact-form", json={**DISPUTE, "recipient_email": "iade@example.com"})
            self.assertEqual(draft.status_code, 200)
            mailto = urlsplit(draft.json()["mailto_url"])
            self.assertEqual(mailto.path, "iade@example.com")
            self.assertIn("Bedel iadesi", parse_qs(mailto.query)["body"][0])
            draft = client.post(f"{BASE}/generate-document", json={
                **DISPUTE, "kind": "application", "evidence": ["Fatura"],
            }).json()
            self.assertIn("- Fatura", draft["text"])
            self.assertIn("Uyuşmazlık değeri (TL)", draft["missing_fields"])
            refund = client.post(f"{BASE}/calculate-refund", json={
                "paid_amount": "19.99", "reduction_percent": "50", "already_refunded": "3.00",
            }).json()
            self.assertEqual(refund["target_amount"], "10.00")
            self.assertEqual(refund["remaining_amount"], "7.00")

    def test_private_case_and_evidence_workflow(self):
        case_id = str(uuid4())
        now = "2026-12-06T12:00:00Z"
        case = {"id": case_id, "title": "Örnek dosya", "status": "draft", "created_at": now, "updated_at": now}
        saved = {}
        image = BytesIO()
        Image.new("RGB", (4, 4), "white").save(image, format="PNG")
        contents = image.getvalue()

        async def storage(method, path, **kwargs):
            if path == "/rest/v1/consumer_cases":
                if method == "POST":
                    saved["digest"] = kwargs["json"]["access_token_hash"]
                elif method == "GET" and kwargs["params"]["access_token_hash"] != f"eq.{saved['digest']}":
                    return httpx.Response(200, json=[])
                elif method == "PATCH":
                    case.update(kwargs["json"])
                return httpx.Response(200, json=[case])
            if method == "HEAD":
                return httpx.Response(200, headers={"Content-Range": "0-0/1"})
            if method == "POST" and path.startswith("/storage/"):
                saved["image"] = kwargs["content"]
                return httpx.Response(200)
            if method == "POST":
                saved["record"] = {**kwargs["json"], "created_at": now}
                return httpx.Response(201, json=[saved["record"]])
            if path.startswith("/storage/"):
                return httpx.Response(200, content=saved["image"])
            return httpx.Response(200, json=[saved["record"]])

        with TestClient(app) as client, patch.object(store, "request", new=AsyncMock(side_effect=storage)):
            created = client.post(f"{BASE}/cases", json={"title": case["title"]})
            self.assertEqual(created.status_code, 201)
            token = created.json()["access_token"]
            self.assertEqual(saved["digest"], store.token_digest(token))
            headers = {"Authorization": f"Bearer {token}"}
            path = f"{BASE}/cases/{case_id}"
            self.assertEqual(client.get(path).status_code, 401)
            self.assertEqual(client.get(path, headers={"Authorization": "Bearer invalid"}).status_code, 404)
            self.assertNotIn("access_token", client.get(path, headers=headers).json())
            updated = client.patch(path, headers=headers, json={"status": "submitted", "submitted_on": "2026-12-06"})
            self.assertEqual(updated.json()["status"], "submitted")
            evidence_url = f"{path}/evidence"
            upload = client.post(
                evidence_url, headers={**headers, "Content-Type": "image/png"},
                params={"kind": "photo", "filename": "ürün.png"}, content=contents,
            )
            self.assertEqual(upload.status_code, 201, upload.text)
            self.assertEqual(len(client.get(evidence_url, headers=headers).json()), 1)
            item = client.get(f"{evidence_url}/{upload.json()['id']}", headers=headers)
            self.assertEqual(item.content, contents)
            self.assertEqual(item.headers["Cache-Control"], "no-store")
            self.assertEqual(client.get(f"{path}/start-application", headers=headers).json()["evidence_count"], 1)


if __name__ == "__main__":
    unittest.main()
