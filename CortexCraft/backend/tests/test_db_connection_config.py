import os
import sys
import pytest
from starlette.testclient import TestClient

app_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app")
if app_dir not in sys.path:
    sys.path.insert(0, app_dir)

import config.db as db_config
import main


class _FakeAdmin:
    def __init__(self, should_fail=False):
        self.should_fail = should_fail
        self.ping_calls = 0

    async def command(self, name):
        self.ping_calls += 1
        if self.should_fail:
            raise db_config.ServerSelectionTimeoutError("simulated timeout")
        return {"ok": 1}


class _FakeCollection:
    async def find_one(self, query):
        return None


class _FakeDatabase:
    def __init__(self, client):
        self.client = client

    def __getitem__(self, name):
        return _FakeCollection()


class _FakeMotorClient:
    def __init__(self, uri, should_fail=False, **kwargs):
        self.uri = uri
        self.kwargs = kwargs
        self.admin = _FakeAdmin(should_fail=should_fail)
        self.closed = False

    def __getitem__(self, name):
        return _FakeDatabase(self)

    def close(self):
        self.closed = True


@pytest.fixture(autouse=True)
def reset_db_state(monkeypatch):
    db_config.client = None
    db_config.db = None
    db_config.last_error = None
    db_config.last_error_type = None
    db_config._config_source = "localhost_fallback"
    db_config._last_attempt_at = 0.0
    yield
    db_config.client = None
    db_config.db = None
    db_config.last_error = None
    db_config.last_error_type = None
    db_config._config_source = "localhost_fallback"
    db_config._last_attempt_at = 0.0


def test_resolve_mongo_url_supports_mongodb_url_when_database_url_missing(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("MONGODB_URL", '  "mongodb+srv://user:pass@cluster.example.net/?appName=test"  ')
    monkeypatch.delenv("MONGO_URL", raising=False)

    assert db_config._resolve_mongo_url() == "mongodb+srv://user:pass@cluster.example.net/?appName=test"


def test_resolve_mongo_url_prefers_mongo_scheme_over_non_mongo_database_url(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost/cortexcraft")
    monkeypatch.setenv("MONGODB_URL", "mongodb+srv://user:pass@cluster.example.net/?appName=test")

    assert db_config._resolve_mongo_url() == "mongodb+srv://user:pass@cluster.example.net/?appName=test"


def test_build_client_uses_certifi_for_srv(monkeypatch):
    captured = {}

    def fake_client(uri, **kwargs):
        captured["uri"] = uri
        captured["kwargs"] = kwargs
        return object()

    monkeypatch.setattr(db_config, "AsyncIOMotorClient", fake_client)
    db_config._build_client("mongodb+srv://user:pass@cluster.example.net/", timeout_ms=15000)

    assert captured["uri"] == "mongodb+srv://user:pass@cluster.example.net/"
    assert captured["kwargs"]["serverSelectionTimeoutMS"] == 15000
    assert captured["kwargs"]["connectTimeoutMS"] == 15000
    if db_config.certifi is not None:
        assert captured["kwargs"]["tlsCAFile"] == db_config.certifi.where()


@pytest.mark.asyncio
async def test_ensure_database_recovers_after_failed_startup(monkeypatch):
    monkeypatch.setenv("MONGODB_URL", "mongodb+srv://user:pass@cluster.example.net/")
    monkeypatch.delenv("DATABASE_URL", raising=False)

    attempts = {"count": 0}

    def fake_client(uri, **kwargs):
        attempts["count"] += 1
        # Fail first Atlas attempt and local fallback, succeed on later retry
        should_fail = attempts["count"] <= 2
        return _FakeMotorClient(uri, should_fail=should_fail, **kwargs)

    monkeypatch.setattr(db_config, "AsyncIOMotorClient", fake_client)

    assert await db_config.connect_to_mongo() is None
    assert db_config.get_database() is None
    assert db_config.get_last_db_error() is not None

    # Immediate call within cooldown returns None without hammering
    assert await db_config.ensure_database() is None
    assert attempts["count"] == 2

    # Once cooldown has elapsed, ensure_database reconnects cleanly
    db_config._last_attempt_at -= db_config._RETRY_COOLDOWN_SEC + 1.0
    recovered = await db_config.ensure_database()
    assert recovered is not None
    assert db_config.get_database() is recovered
    assert db_config.get_last_db_error() is None

    await db_config.close_mongo_connection()
    assert db_config.get_database() is None
    assert db_config.client is None


def test_auth_and_health_lazily_connect_without_lifespan(monkeypatch):
    monkeypatch.setenv("MONGODB_URL", "mongodb+srv://user:pass@cluster.example.net/")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(
        db_config,
        "AsyncIOMotorClient",
        lambda uri, **kwargs: _FakeMotorClient(uri, should_fail=False, **kwargs),
    )

    # Deliberately avoid `with TestClient(...)` so lifespan startup does not run.
    client = TestClient(main.combined_app)
    health_res = client.get("/api/health")
    assert health_res.status_code == 200
    assert health_res.json() == {
        "status": "ok",
        "database": "connected",
        "config_source": "MONGODB_URL",
    }

    login_res = client.post(
        "/api/auth/login",
        json={"email": "nobody@example.com", "password": "secret"},
    )
    assert login_res.status_code == 401
    assert login_res.json()["detail"] == "Invalid email or password"


def test_srv_to_standard_uri_preserves_credentials_and_merges_txt_options(monkeypatch):
    monkeypatch.setattr(
        db_config,
        "_resolve_srv_via_public_dns",
        lambda host: (
            ["shard-00-00.example.net:27017", "shard-00-01.example.net:27017"],
            "authSource=admin&replicaSet=atlas-test-shard-0",
        ),
    )

    std_uri = db_config._srv_to_standard_uri(
        "mongodb+srv://user1:pass%21@cluster.example.net/?appName=cortexcraft"
    )
    assert std_uri is not None
    assert std_uri.startswith("mongodb://user1:pass%21@shard-00-00.example.net:27017,shard-00-01.example.net:27017/")
    assert "authSource=admin" in std_uri
    assert "replicaSet=atlas-test-shard-0" in std_uri
    assert "appName=cortexcraft" in std_uri
    assert "tls=true" in std_uri


@pytest.mark.asyncio
async def test_connect_to_mongo_falls_back_when_srv_dns_fails(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "mongodb+srv://user1:pass1@cluster.example.net/?appName=cortexcraft")
    monkeypatch.setattr(
        db_config,
        "_resolve_srv_via_public_dns",
        lambda host: (
            ["shard-00-00.example.net:27017"],
            "authSource=admin&replicaSet=atlas-test-shard-0",
        ),
    )

    seen_uris = []

    def fake_client(uri, **kwargs):
        seen_uris.append(uri)
        if uri.startswith("mongodb+srv://"):
            raise db_config.ConfigurationError(
                "The DNS query name does not exist: _mongodb._tcp.cluster.example.net."
            )
        return _FakeMotorClient(uri, should_fail=False, **kwargs)

    monkeypatch.setattr(db_config, "AsyncIOMotorClient", fake_client)

    connected = await db_config.connect_to_mongo()
    assert connected is not None
    assert len(seen_uris) == 2
    assert seen_uris[0].startswith("mongodb+srv://")
    assert seen_uris[1].startswith("mongodb://user1:pass1@shard-00-00.example.net:27017/")
    assert db_config.get_last_db_error() is None
