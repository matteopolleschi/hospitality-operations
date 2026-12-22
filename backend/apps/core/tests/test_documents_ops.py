import hashlib
import json

from django.core.files.uploadedfile import SimpleUploadedFile

from apps.contracts.models import ContractAttachment
from apps.core.models import AuditEvent, Document


def upload(api, content=b"%PDF-1.4 hello", name="../../etc/Contratto firmato.pdf", ctype="application/pdf"):
    f = SimpleUploadedFile(name, content, content_type=ctype)
    return api.post("/api/v1/documents", {"file": f, "classification": "confidential"}, format="multipart")


def test_upload_and_download_roundtrip(world):
    api = world.api("admin")
    res = upload(api)
    assert res.status_code == 201, res.json()
    doc = res.json()
    assert doc["filename"] == "Contratto_firmato.pdf"
    assert doc["sha256"] == hashlib.sha256(b"%PDF-1.4 hello").hexdigest()
    stored = Document.objects.get(pk=doc["id"])
    assert stored.storage_key.startswith(f"org/{world.org.pk}/documents/") and ".." not in stored.storage_key

    res = api.get(f"/api/v1/documents/{doc['id']}/download")
    assert res.status_code == 200
    assert b"".join(res.streaming_content) == b"%PDF-1.4 hello"
    assert res["Cache-Control"] == "private, no-store"
    assert AuditEvent.objects.filter(event="document.downloaded", object_id=doc["id"]).exists()


def test_rejects_disallowed_type(world):
    res = upload(world.api("admin"), b"MZ...", name="x.exe", ctype="application/x-msdownload")
    assert res.status_code == 400 and "file" in res.json()["fields"]


def test_hotel_sees_only_documents_of_own_contracts(world):
    api = world.api("admin")
    own = upload(api).json()
    other = upload(api).json()
    ContractAttachment.objects.create(organization=world.org, contract_version=world.cv_a,
                                      document_id=own["id"], kind="signed_contract")
    ContractAttachment.objects.create(organization=world.org, contract_version=world.cv_b,
                                      document_id=other["id"], kind="signed_contract")
    hotel = world.api("hotel_a")
    ids = {d["id"] for d in hotel.get("/api/v1/documents").json()["results"]}
    assert own["id"] in ids and other["id"] not in ids
    assert hotel.get(f"/api/v1/documents/{other['id']}/download").status_code == 404
    assert hotel.get(f"/api/v1/documents/{own['id']}/download").status_code == 200
    assert upload(hotel).status_code == 403


def test_ops_endpoints_disabled_without_token(client, settings, db):
    settings.OPS_TOKEN = ""
    assert client.post("/ops/migrate").status_code == 404


def test_ops_bootstrap_requires_token_and_runs_once(client, settings, db):
    settings.OPS_TOKEN = "s3cret-token"
    body = {"organization": "Daphne Solutions", "username": "root", "password": "a-Long-and-unique-pass-42"}
    assert client.post("/ops/bootstrap", json.dumps(body), content_type="application/json").status_code == 403
    auth = {"HTTP_AUTHORIZATION": "Bearer s3cret-token"}
    res = client.post("/ops/bootstrap", json.dumps(body), content_type="application/json", **auth)
    assert res.status_code == 201, res.json()
    again = client.post("/ops/bootstrap", json.dumps(body), content_type="application/json", **auth)
    assert again.status_code == 409


def test_health(client):
    assert client.get("/health").json()["ok"] is True
