"""Encrypted at-rest storage for social account credentials."""

import base64
import hashlib
import json
import os
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from app.database import get_db

try:
    from cryptography.fernet import Fernet, InvalidToken
except ImportError:  # pragma: no cover - surfaced as a clear runtime error
    Fernet = None
    InvalidToken = Exception


class CredentialError(RuntimeError):
    """Raised when credentials cannot be encrypted or decrypted."""


def _key_material() -> str:
    material = os.getenv("CREDENTIALS_KEY") or os.getenv("SECRET_KEY")
    if not material:
        raise CredentialError(
            "Credential encryption is not configured. Set CREDENTIALS_KEY or SECRET_KEY."
        )
    return material


def _fernet() -> "Fernet":
    if Fernet is None:
        raise CredentialError(
            "The 'cryptography' package is required for credential storage. "
            "Install dependencies from requirements.txt."
        )
    key = base64.urlsafe_b64encode(hashlib.sha256(_key_material().encode("utf-8")).digest())
    return Fernet(key)


def encrypt_secret(value: str) -> str:
    """Encrypt a UTF-8 string and return an opaque Fernet token."""
    return _fernet().encrypt(value.encode("utf-8")).decode("ascii")


def decrypt_secret(token: str) -> str:
    """Decrypt a Fernet token created by encrypt_secret."""
    try:
        return _fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise CredentialError("Stored credential could not be decrypted with the configured key.") from exc


def store_credentials(account_id: str, credential_type: str, payload: Dict[str, Any]) -> str:
    """Encrypt and upsert a credential payload for an account."""
    encrypted = encrypt_secret(json.dumps(payload, separators=(",", ":")))
    now = datetime.now(timezone.utc).isoformat()
    with get_db() as conn:
        existing = conn.execute(
            "SELECT id FROM encrypted_credentials WHERE account_id = ? AND credential_type = ?",
            (account_id, credential_type),
        ).fetchone()
        if existing:
            conn.execute(
                "UPDATE encrypted_credentials SET encrypted_value = ?, updated_at = ? WHERE id = ?",
                (encrypted, now, existing["id"]),
            )
            return existing["id"]
        credential_id = str(uuid.uuid4())
        conn.execute(
            """INSERT INTO encrypted_credentials (id, account_id, credential_type, encrypted_value, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (credential_id, account_id, credential_type, encrypted, now, now),
        )
        return credential_id


def load_credentials(account_id: str, credential_type: str = "oauth_token") -> Optional[Dict[str, Any]]:
    """Load and decrypt a credential payload, or None when absent."""
    with get_db() as conn:
        row = conn.execute(
            "SELECT encrypted_value FROM encrypted_credentials WHERE account_id = ? AND credential_type = ?",
            (account_id, credential_type),
        ).fetchone()
    if not row:
        return None
    return json.loads(decrypt_secret(row["encrypted_value"]))


def delete_credentials(account_id: str) -> int:
    """Delete every credential stored for an account."""
    with get_db() as conn:
        result = conn.execute("DELETE FROM encrypted_credentials WHERE account_id = ?", (account_id,))
    return result.rowcount


def has_credentials(account_id: str) -> bool:
    with get_db() as conn:
        row = conn.execute(
            "SELECT 1 FROM encrypted_credentials WHERE account_id = ? LIMIT 1", (account_id,)
        ).fetchone()
    return row is not None
