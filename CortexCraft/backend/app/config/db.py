import asyncio
import os
import time
import urllib.parse
import weakref
from typing import Optional
from dotenv import load_dotenv
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.errors import ConfigurationError, ServerSelectionTimeoutError

try:
    import certifi
except ImportError:
    certifi = None

try:
    import dns.resolver
except ImportError:
    dns = None

try:
    import requests
except ImportError:
    requests = None

DATABASE_NAME = "cortexcraft"
LOCAL_FALLBACK_URL = "mongodb://localhost:27017"
_DEFAULT_TIMEOUT_MS = 15000
_RETRY_COOLDOWN_SEC = 5.0

client = None
db = None
last_error: Optional[str] = None
last_error_type: Optional[str] = None
_config_source: str = "localhost_fallback"
_last_attempt_at: float = 0.0
_connect_locks: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


def _resolve_mongo_url() -> str:
    """Resolve MongoDB connection string from DATABASE_URL, MONGODB_URL, or MONGO_URL."""
    global _config_source
    if not (os.getenv("DATABASE_URL") or os.getenv("MONGODB_URL") or os.getenv("MONGO_URL")):
        app_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        load_dotenv(os.path.join(app_dir, ".env"))

    candidates = []
    for key in ("DATABASE_URL", "MONGODB_URL", "MONGO_URL"):
        val = (os.getenv(key) or "").strip().strip('"').strip("'")
        if val:
            candidates.append((key, val))

    for key, val in candidates:
        if val.startswith(("mongodb://", "mongodb+srv://")):
            _config_source = key
            return val

    if candidates:
        _config_source = candidates[0][0]
        return candidates[0][1]

    _config_source = "localhost_fallback"
    return LOCAL_FALLBACK_URL


# Keep module attribute for backwards compatibility; refreshed dynamically on connect.
MONGODB_URL = _resolve_mongo_url()


def _get_connect_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _connect_locks.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _connect_locks[loop] = lock
    return lock


def _is_srv_dns_error(err: Exception) -> bool:
    msg = str(err).lower()
    return isinstance(err, ConfigurationError) or any(
        token in msg
        for token in (
            "_mongodb._tcp",
            "dns query name does not exist",
            "nameservers failed",
            "resolution lifetime expired",
            "nxdomain",
        )
    )


def _resolve_srv_via_public_dns(hostname: str) -> tuple[list[str], str]:
    """Resolve MongoDB SRV and TXT records using public DNS (UDP then DoH)."""
    srv_name = f"_mongodb._tcp.{hostname}"

    if dns is not None:
        try:
            resolver = dns.resolver.Resolver(configure=False)
            resolver.nameservers = ["8.8.8.8", "1.1.1.1", "8.8.4.4"]
            resolver.lifetime = 5.0

            srv_answers = resolver.resolve(srv_name, "SRV")
            hosts = sorted(
                f"{str(rdata.target).rstrip('.')}:{rdata.port}"
                for rdata in srv_answers
            )
            txt_query = ""
            try:
                txt_answers = resolver.resolve(hostname, "TXT")
                txt_query = "&".join(
                    part.decode("utf-8") if isinstance(part, bytes) else str(part)
                    for rdata in txt_answers
                    for part in rdata.strings
                )
            except Exception:
                txt_query = ""
            if hosts:
                return hosts, txt_query
        except Exception:
            pass

    if requests is not None:
        srv_resp = requests.get(
            "https://dns.google/resolve",
            params={"name": srv_name, "type": "SRV"},
            timeout=5,
        )
        srv_resp.raise_for_status()
        hosts = []
        for ans in srv_resp.json().get("Answer", []):
            parts = str(ans.get("data", "")).split()
            if len(parts) >= 4:
                port = parts[2]
                target = parts[3].rstrip(".")
                hosts.append(f"{target}:{port}")
        hosts = sorted(set(hosts))

        txt_query = ""
        try:
            txt_resp = requests.get(
                "https://dns.google/resolve",
                params={"name": hostname, "type": "TXT"},
                timeout=5,
            )
            if txt_resp.ok:
                chunks = [
                    str(ans.get("data", "")).replace('" "', "").strip().strip('"')
                    for ans in txt_resp.json().get("Answer", [])
                    if ans.get("data")
                ]
                txt_query = "&".join(chunks)
        except Exception:
            txt_query = ""

        if hosts:
            return hosts, txt_query

    raise RuntimeError(f"Unable to resolve SRV records for {hostname}")


def _srv_to_standard_uri(srv_uri: str) -> Optional[str]:
    """Convert a mongodb+srv:// URI into a standard mongodb:// URI via public DNS."""
    parsed = urllib.parse.urlsplit(srv_uri)
    if parsed.scheme.lower() != "mongodb+srv" or not parsed.hostname:
        return None

    hosts, txt_query = _resolve_srv_via_public_dns(parsed.hostname)
    txt_params = dict(urllib.parse.parse_qsl(txt_query, keep_blank_values=True))
    orig_params = dict(urllib.parse.parse_qsl(parsed.query, keep_blank_values=True))
    merged = {**txt_params, **orig_params}
    if not any(k.lower() in ("tls", "ssl") for k in merged):
        merged["tls"] = "true"

    userinfo = parsed.netloc.rsplit("@", 1)[0] if "@" in parsed.netloc else ""
    new_netloc = f"{userinfo}@{','.join(hosts)}" if userinfo else ",".join(hosts)
    path = parsed.path or "/"
    query = urllib.parse.urlencode(merged)
    return urllib.parse.urlunsplit(("mongodb", new_netloc, path, query, ""))


def _build_client(uri: str, timeout_ms: int) -> AsyncIOMotorClient:
    kwargs: dict = {
        "serverSelectionTimeoutMS": timeout_ms,
        "connectTimeoutMS": timeout_ms,
    }
    lowered = uri.lower()
    if certifi is not None and (
        lowered.startswith("mongodb+srv://") or "tls=true" in lowered or "ssl=true" in lowered
    ):
        kwargs["tlsCAFile"] = certifi.where()
    return AsyncIOMotorClient(uri, **kwargs)


async def _connect_with_uri(uri: str, timeout_ms: int):
    global client, db
    candidate_client = _build_client(uri, timeout_ms=timeout_ms)
    candidate_db = candidate_client[DATABASE_NAME]
    await candidate_client.admin.command("ping")
    if client is not None and client is not candidate_client:
        client.close()
    client = candidate_client
    db = candidate_db
    return candidate_db


async def connect_to_mongo():
    global client, db, MONGODB_URL, last_error, last_error_type, _last_attempt_at
    MONGODB_URL = _resolve_mongo_url()
    _last_attempt_at = time.monotonic()
    last_error = None
    last_error_type = None

    try:
        connected_db = await _connect_with_uri(MONGODB_URL, timeout_ms=_DEFAULT_TIMEOUT_MS)
        print(f"[DB] Successfully connected to MongoDB: {DATABASE_NAME}")
        return connected_db
    except ServerSelectionTimeoutError as e:
        last_error = str(e)
        last_error_type = type(e).__name__
        print(f"[DB] ERROR: Could not connect to MongoDB: {e}")
        print("Possible reasons:")
        print("   1. Your current IP (or Render outbound IP) might not be whitelisted on MongoDB Atlas (0.0.0.0/0).")
        print("   2. Network connection issue or Firewall blocking port 27017.")
        print("   3. DATABASE_URL / MONGODB_URL is incorrect.")

        # Fallback to local only if primary URL wasn't already localhost
        if "mongodb+srv" in MONGODB_URL or not MONGODB_URL.startswith(LOCAL_FALLBACK_URL):
            print("[DB] Attempting to fallback to Local MongoDB (localhost:27017)...")
            try:
                connected_db = await _connect_with_uri(LOCAL_FALLBACK_URL, timeout_ms=2000)
                last_error = None
                last_error_type = None
                print("[DB] Fallback successful! Connected to Local MongoDB.")
                return connected_db
            except Exception as fallback_err:
                last_error = f"{e} | local fallback failed: {fallback_err}"
                print("[DB] Local MongoDB also unavailable.")
        db = None
    except Exception as e:
        if MONGODB_URL.lower().startswith("mongodb+srv://") and _is_srv_dns_error(e):
            print(f"[DB] SRV DNS lookup failed ({e}); retrying via public DNS fallback...")
            try:
                std_uri = await asyncio.to_thread(_srv_to_standard_uri, MONGODB_URL)
                if std_uri:
                    connected_db = await _connect_with_uri(std_uri, timeout_ms=_DEFAULT_TIMEOUT_MS)
                    last_error = None
                    last_error_type = None
                    print(f"[DB] Successfully connected to MongoDB via DNS fallback: {DATABASE_NAME}")
                    return connected_db
            except Exception as fallback_err:
                e = fallback_err

        last_error = str(e)
        last_error_type = type(e).__name__
        print(f"[DB] Unexpected error connecting to MongoDB: {e}")
        db = None

    return None


async def ensure_database():
    """Return active database handle, attempting lazy reconnect if currently disconnected."""
    if db is not None:
        return db

    async with _get_connect_lock():
        if db is not None:
            return db
        if _last_attempt_at and (time.monotonic() - _last_attempt_at) < _RETRY_COOLDOWN_SEC:
            return None
        return await connect_to_mongo()


async def close_mongo_connection():
    global client, db, last_error, last_error_type, _last_attempt_at
    if client is not None:
        client.close()
        print("[DB] Closed MongoDB connection")
    client = None
    db = None
    last_error = None
    last_error_type = None
    _last_attempt_at = 0.0


def get_database():
    return db


def get_last_db_error() -> Optional[str]:
    return last_error


def get_connection_meta() -> dict:
    return {
        "config_source": _config_source,
        "error_type": last_error_type,
    }
