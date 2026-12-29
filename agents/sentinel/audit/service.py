"""Durable SQLite-backed audit collector service for local Docker deployment."""

import hashlib
import os
import sqlite3
import uuid
from datetime import UTC, datetime
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

from sentinel.audit.collector import AuditCheckpoint


class CollectorStore:
    def __init__(self, database: str) -> None:
        self.database = database
        Path(database).parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(database) as connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS audit_enrollment "
                "(tenant_id TEXT PRIMARY KEY, stream_id TEXT NOT NULL)"
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS audit_checkpoint "
                "(tenant_id TEXT NOT NULL, stream_id TEXT NOT NULL, "
                "sequence INTEGER NOT NULL, digest TEXT NOT NULL, "
                "previous_digest TEXT NOT NULL, checkpoint_json TEXT NOT NULL, "
                "PRIMARY KEY (tenant_id, stream_id, sequence))"
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS audit_credentials "
                "(credential_hash TEXT PRIMARY KEY, active INTEGER NOT NULL, "
                "created_at TEXT NOT NULL)"
            )

    @staticmethod
    def _credential_hash(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def seed_credential(self, token: str) -> None:
        digest = self._credential_hash(token)
        with sqlite3.connect(self.database) as connection:
            connection.execute(
                "INSERT OR IGNORE INTO audit_credentials "
                "(credential_hash, active, created_at) VALUES (?, 1, ?)",
                (digest, "1970-01-01T00:00:00Z"),
            )

    def credential_is_active(self, token: str) -> bool:
        digest = self._credential_hash(token)
        with sqlite3.connect(self.database) as connection:
            row = connection.execute(
                "SELECT active FROM audit_credentials WHERE credential_hash = ?",
                (digest,),
            ).fetchone()
        return row is not None and row[0] == 1

    def rotate_credential(self, old_token: str, new_token: str) -> None:
        if len(new_token) < 32:
            raise ValueError("new collector credential must be at least 32 characters")
        if old_token == new_token:
            raise ValueError("collector credential must change")
        old_hash = self._credential_hash(old_token)
        new_hash = self._credential_hash(new_token)
        with sqlite3.connect(self.database) as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT active FROM audit_credentials WHERE credential_hash = ?",
                (old_hash,),
            ).fetchone()
            if row is None or row[0] != 1:
                raise PermissionError("current collector credential is not active")
            connection.execute(
                "UPDATE audit_credentials SET active = 0 WHERE credential_hash = ?",
                (old_hash,),
            )
            connection.execute(
                "INSERT OR REPLACE INTO audit_credentials "
                "(credential_hash, active, created_at) VALUES (?, 1, ?)",
                (new_hash, datetime.now(UTC).isoformat()),
            )

    def enroll(self, tenant_id: uuid.UUID, stream_id: uuid.UUID) -> None:
        with sqlite3.connect(self.database) as connection:
            existing = connection.execute(
                "SELECT stream_id FROM audit_enrollment WHERE tenant_id = ?",
                (str(tenant_id),),
            ).fetchone()
            if existing is not None:
                if existing[0] != str(stream_id):
                    raise ValueError("tenant is enrolled to a different stream")
                return
            connection.execute(
                "INSERT INTO audit_enrollment (tenant_id, stream_id) VALUES (?, ?)",
                (str(tenant_id), str(stream_id)),
            )

    def enrolled_stream(self, tenant_id: uuid.UUID) -> uuid.UUID | None:
        with sqlite3.connect(self.database) as connection:
            row = connection.execute(
                "SELECT stream_id FROM audit_enrollment WHERE tenant_id = ?",
                (str(tenant_id),),
            ).fetchone()
        return uuid.UUID(row[0]) if row is not None else None

    def accept(self, item: AuditCheckpoint) -> bool:
        with sqlite3.connect(self.database) as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT stream_id FROM audit_enrollment WHERE tenant_id = ?",
                (str(item.tenant_id),),
            ).fetchone()
            if row is None:
                raise LookupError("tenant is not enrolled")
            if row[0] != str(item.stream_id):
                raise ValueError("tenant is enrolled to a different stream")
            existing = connection.execute(
                "SELECT checkpoint_json FROM audit_checkpoint "
                "WHERE tenant_id = ? AND stream_id = ? AND sequence = ?",
                (str(item.tenant_id), str(item.stream_id), item.sequence),
            ).fetchone()
            if existing is not None:
                if existing[0] != item.model_dump_json():
                    raise ValueError("conflicting checkpoint replay")
                return True
            head = connection.execute(
                "SELECT digest, sequence FROM audit_checkpoint "
                "WHERE tenant_id = ? AND stream_id = ? "
                "ORDER BY sequence DESC LIMIT 1",
                (str(item.tenant_id), str(item.stream_id)),
            ).fetchone()
            expected_sequence = 1 if head is None else head[1] + 1
            expected_previous = "0" * 64 if head is None else head[0]
            if item.sequence != expected_sequence or item.previous_digest != expected_previous:
                raise ValueError("checkpoint gap, fork or conflict")
            connection.execute(
                "INSERT INTO audit_checkpoint "
                "(tenant_id, stream_id, sequence, digest, previous_digest, checkpoint_json) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    str(item.tenant_id),
                    str(item.stream_id),
                    item.sequence,
                    item.digest,
                    item.previous_digest,
                    item.model_dump_json(),
                ),
            )
            return True

    def head(self, tenant_id: uuid.UUID, stream_id: uuid.UUID) -> AuditCheckpoint | None:
        enrolled = self.enrolled_stream(tenant_id)
        if enrolled is None:
            raise LookupError("tenant is not enrolled")
        if enrolled != stream_id:
            raise ValueError("tenant is enrolled to a different stream")
        with sqlite3.connect(self.database) as connection:
            row = connection.execute(
                "SELECT checkpoint_json FROM audit_checkpoint "
                "WHERE tenant_id = ? AND stream_id = ? "
                "ORDER BY sequence DESC LIMIT 1",
                (str(tenant_id), str(stream_id)),
            ).fetchone()
        return AuditCheckpoint.model_validate_json(row[0]) if row is not None else None


def create_collector_app(database: str, token: str) -> FastAPI:
    if len(token) < 32:
        raise ValueError("collector token must be at least 32 characters")
    store = CollectorStore(database)
    store.seed_credential(token)
    app = FastAPI(title="Sentinel Audit Collector")

    def authorize(authorization: str | None) -> None:
        if authorization is None or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="invalid collector credential")
        credential = authorization.removeprefix("Bearer ").strip()
        if not store.credential_is_active(credential):
            raise HTTPException(status_code=401, detail="invalid collector credential")

    class CredentialRotation(BaseModel):
        new_token: str

    @app.post("/v1/audit/credentials/rotate")
    def rotate(
        rotation: CredentialRotation,
        authorization: str | None = Header(default=None),
    ) -> dict[str, str]:
        authorize(authorization)
        if authorization is None:
            raise HTTPException(status_code=401, detail="invalid collector credential")
        old_token = authorization.removeprefix("Bearer ").strip()
        try:
            store.rotate_credential(old_token, rotation.new_token)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        return {"status": "rotated"}

    @app.post("/v1/audit/enrollments")
    def enroll(
        tenant_id: uuid.UUID,
        stream_id: uuid.UUID,
        authorization: str | None = Header(default=None),
    ) -> dict[str, str]:
        authorize(authorization)
        try:
            store.enroll(tenant_id, stream_id)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"tenant_id": str(tenant_id), "stream_id": str(stream_id)}

    @app.post("/v1/audit/checkpoints")
    def checkpoint(
        item: AuditCheckpoint,
        authorization: str | None = Header(default=None),
    ) -> dict[str, AuditCheckpoint]:
        authorize(authorization)
        try:
            store.accept(item)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"accepted": item}

    @app.get("/v1/audit/checkpoints")
    def head(
        tenant_id: uuid.UUID,
        stream_id: uuid.UUID,
        nonce: str = "",
        authorization: str | None = Header(default=None),
        x_sentinel_audit_nonce: str | None = Header(default=None),
    ) -> dict[str, object]:
        authorize(authorization)
        nonce = x_sentinel_audit_nonce or nonce
        if len(nonce) != 32 or any(char not in "0123456789abcdef" for char in nonce):
            raise HTTPException(status_code=400, detail="invalid audit nonce")
        try:
            head_item = store.head(tenant_id, stream_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {
            "version": 1,
            "tenant_id": tenant_id,
            "stream_id": stream_id,
            "nonce": nonce,
            "head": head_item,
        }

    @app.get("/healthz")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    app.state.collector_store = store
    return app


app = create_collector_app(
    os.getenv("AUDIT_COLLECTOR_DATABASE", "/tmp/sentinel-audit-collector.sqlite3"),
    os.getenv("AUDIT_COLLECTOR_TOKEN", "local-only-audit-collector-token"),
)
