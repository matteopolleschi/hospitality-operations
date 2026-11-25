from django.test import Client

from apps.core.models import AuditEvent


def test_json_login_is_csrf_protected_and_audited(world):
    c = Client(enforce_csrf_checks=True)
    assert c.post("/api/v1/auth/login", {"username": "coordinator", "password": "x" * 16},
                  content_type="application/json").status_code == 403  # no CSRF token
    c.get("/api/v1/auth/csrf")
    token = c.cookies["csrftoken"].value
    res = c.post("/api/v1/auth/login", {"username": "coordinator", "password": "wrong-password-1"},
                 content_type="application/json", HTTP_X_CSRFTOKEN=token)
    assert res.status_code == 401
    res = c.post("/api/v1/auth/login", {"username": "coordinator", "password": "x" * 16},
                 content_type="application/json", HTTP_X_CSRFTOKEN=token)
    assert res.status_code == 200 and res.json()["roles"] == ["coordinator"]
    assert c.get("/api/v1/auth/session").json()["username"] == "coordinator"
    assert AuditEvent.objects.filter(event="auth.login_failed").count() == 1
    assert AuditEvent.objects.filter(event="auth.login").count() == 1


def test_admin_creates_users_with_roles(world):
    api = world.api("admin")
    body = {"username": "mario.rossi", "password": "Una-Password-Lunga-2026", "memberships": [{"role": "worker"}]}
    res = api.post("/api/v1/users", body, format="json")
    assert res.status_code == 201, res.json()
    assert [m["role"] for m in res.json()["memberships"]] == ["worker"]
    listed = {u["username"] for u in api.get("/api/v1/users").json()["results"]}
    assert "mario.rossi" in listed and "hotel_a" in listed
    res = api.post("/api/v1/users", {**body, "username": "h", "memberships": [{"role": "hotel"}]}, format="json")
    assert res.status_code == 400 and "client" in str(res.json()["fields"])
    assert api.post("/api/v1/users", {**body, "username": "weak", "password": "123"}, format="json").status_code == 400
    for user in ("hr", "coordinator", "hotel_a"):
        assert world.api(user).post("/api/v1/users", body, format="json").status_code == 403
