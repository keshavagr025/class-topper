import asyncio
import os
import time
import weakref
from typing import Optional
from dotenv import load_dotenv
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.errors import ServerSelectionTimeoutError

try:
    import certifi
except ImportError:
    certifi = None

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


async def connect_to_mongo():
    global client, db, MONGODB_URL, last_error, last_error_type, _last_attempt_at
    MONGODB_URL = _resolve_mongo_url()
    _last_attempt_at = time.monotonic()
    last_error = None
    last_error_type = None

    try:
        candidate_client = _build_client(MONGODB_URL, timeout_ms=_DEFAULT_TIMEOUT_MS)
        candidate_db = candidate_client[DATABASE_NAME]

        # Trigger a simple command to verify connectivity
        await candidate_client.admin.command("ping")
        if client is not None and client is not candidate_client:
            client.close()
        client = candidate_client
        db = candidate_db
        print(f"[DB] Successfully connected to MongoDB: {DATABASE_NAME}")
        return db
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
                fallback_client = _build_client(LOCAL_FALLBACK_URL, timeout_ms=2000)
                fallback_db = fallback_client[DATABASE_NAME]
                await fallback_client.admin.command("ping")
                if client is not None:
                    client.close()
                client = fallback_client
                db = fallback_db
                last_error = None
                last_error_type = None
                print("[DB] Fallback successful! Connected to Local MongoDB.")
                return db
            except Exception as fallback_err:
                last_error = f"{e} | local fallback failed: {fallback_err}"
                print("[DB] Local MongoDB also unavailable.")
        db = None
    except Exception as e:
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
