import asyncio
import json
import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from prisma.errors import RecordNotFoundError

import litellm
import litellm.proxy.proxy_server as ps
from litellm.proxy._types import KeyManagementSystem, LitellmUserRoles, UserAPIKeyAuth
from litellm.proxy.management_endpoints.config_override_endpoints import (
    HASHICORP_ENV_VAR_MAPPING,
    _apply_hashicorp_key_management_settings,
    _build_field_schema,
    _is_premium_gate_error,
    _reset_hashicorp_key_management_settings,
    _set_env_vars,
)
from litellm.secret_managers.hashicorp_secret_manager import (
    SecretManagerPremiumGateError,
)
from litellm.proxy.proxy_server import app
from litellm.types.proxy.management_endpoints.config_overrides import (
    HashicorpVaultConfig,
)
from litellm.types.secret_managers.main import KeyManagementSettings

VAULT_URL = "/config_overrides/hashicorp_vault"


@pytest.fixture
def client():
    return TestClient(app)


def _make_mock_db():
    mock = MagicMock()
    mock.find_unique = AsyncMock(return_value=None)
    mock.upsert = AsyncMock(return_value=None)
    mock.delete = AsyncMock(return_value=None)
    prisma = MagicMock()
    prisma.db.litellm_configoverrides = mock
    return prisma, mock


def _make_mock_proxy_config():
    cfg = MagicMock()
    cfg.initialize_secret_manager = MagicMock()
    cfg._last_hashicorp_vault_config = None
    cfg._encrypt_env_variables = MagicMock(
        side_effect=lambda d: {k: f"enc_{v}" for k, v in d.items()}
    )
    cfg._decrypt_db_variables = MagicMock(
        side_effect=lambda d: {
            k: v.replace("enc_", "") if isinstance(v, str) else v for k, v in d.items()
        }
    )
    return cfg


def _upserted_data(mock_db):
    return json.loads(mock_db.upsert.call_args.kwargs["data"]["create"]["config_value"])


def _db_record(data):
    rec = MagicMock()
    rec.config_value = json.dumps(data)
    return rec


def _cleanup():
    app.dependency_overrides.pop(ps.user_api_key_auth, None)
    for env_var in HASHICORP_ENV_VAR_MAPPING.values():
        os.environ.pop(env_var, None)


def _set_admin():
    app.dependency_overrides[ps.user_api_key_auth] = lambda: UserAPIKeyAuth(
        user_role=LitellmUserRoles.PROXY_ADMIN, user_id="admin_user"
    )


@pytest.mark.asyncio
async def test_hashicorp_vault_crud_lifecycle(client, monkeypatch):
    """Create → read (masked) → partial update (merge from DB) → clear field →
    only-provided fields → delete → idempotent delete → env fallback →
    merge from env → helpers → encrypt/decrypt roundtrip."""
    mock_prisma, mock_db = _make_mock_db()
    mock_cfg = _make_mock_proxy_config()
    monkeypatch.setattr(ps, "prisma_client", mock_prisma)
    monkeypatch.setattr(ps, "proxy_config", mock_cfg)
    old_client, old_kms = litellm.secret_manager_client, litellm._key_management_system
    old_settings = litellm._key_management_settings
    _set_admin()

    try:
        # 1. POST: create
        r = client.post(
            VAULT_URL,
            json={
                "vault_addr": "https://vault.example.com",
                "vault_token": "my-secret-vault-token",
                "vault_namespace": "admin",
                "vault_mount_name": "secret",
                "store_virtual_keys": True,
                "prefix_for_stored_virtual_keys": "xhub/virtual-keys/",
            },
        )
        assert r.status_code == 200
        assert os.environ["HCP_VAULT_ADDR"] == "https://vault.example.com"
        data = _upserted_data(mock_db)
        assert data["vault_token"] == "enc_my-secret-vault-token"
        assert data["store_virtual_keys"] is True
        assert data["prefix_for_stored_virtual_keys"] == "enc_xhub/virtual-keys/"
        # access_mode stays a plaintext (unencrypted) field and defaults to
        # write_only, which keeps environment variables out of Vault lookups.
        assert data["access_mode"] == "write_only"
        assert litellm._key_management_settings.store_virtual_keys is True
        assert (
            litellm._key_management_settings.prefix_for_stored_virtual_keys
            == "xhub/virtual-keys/"
        )
        assert litellm._key_management_settings.access_mode == "write_only"
        mock_cfg.initialize_secret_manager.assert_called_with(
            key_management_system="hashicorp_vault"
        )
        assert mock_cfg._last_hashicorp_vault_config is not None

        # 2. GET: sensitive fields masked
        mock_db.find_unique = AsyncMock(return_value=_db_record(data))
        r = client.get(VAULT_URL)
        assert r.status_code == 200
        vals = r.json()["values"]
        assert vals["vault_addr"] == "https://vault.example.com"
        assert "*" in vals["vault_token"]
        assert vals["store_virtual_keys"] is True
        assert vals["prefix_for_stored_virtual_keys"] == "xhub/virtual-keys/"
        assert "store_virtual_keys" in r.json()["field_schema"]["properties"]

        # 3. POST partial: omitted fields merge from DB
        r = client.post(VAULT_URL, json={"vault_addr": "https://vault.new.com"})
        assert r.status_code == 200
        data = _upserted_data(mock_db)
        assert data["vault_addr"] == "enc_https://vault.new.com"
        assert data["vault_token"] == "enc_my-secret-vault-token"
        assert data["vault_namespace"] == "enc_admin"
        assert data["store_virtual_keys"] is True
        assert data["prefix_for_stored_virtual_keys"] == "enc_xhub/virtual-keys/"

        # 4. POST empty string: clears field, preserves others
        step3 = {
            **data,
            "approle_role_id": "enc_role",
            "approle_secret_id": "enc_secret",
        }
        mock_db.find_unique = AsyncMock(return_value=_db_record(step3))
        mock_db.upsert = AsyncMock(return_value=None)
        r = client.post(VAULT_URL, json={"vault_token": ""})
        assert r.status_code == 200
        data = _upserted_data(mock_db)
        assert "vault_token" not in data
        assert data["approle_role_id"] == "enc_role"

        # 5. POST only provided fields (clean slate)
        for v in HASHICORP_ENV_VAR_MAPPING.values():
            os.environ.pop(v, None)
        mock_db.find_unique = AsyncMock(return_value=None)
        mock_db.upsert = AsyncMock(return_value=None)
        r = client.post(
            VAULT_URL, json={"vault_addr": "https://v.com", "vault_token": "tok"}
        )
        assert r.status_code == 200
        assert _upserted_data(mock_db) == {
            "vault_addr": "enc_https://v.com",
            "vault_token": "enc_tok",
            "store_virtual_keys": True,
            "prefix_for_stored_virtual_keys": "enc_xhub/virtual-keys/",
            "access_mode": "write_only",
        }

        # 6. DELETE: clears everything
        litellm.secret_manager_client = MagicMock()
        litellm._key_management_system = KeyManagementSystem.HASHICORP_VAULT
        r = client.delete(VAULT_URL)
        assert r.status_code == 200
        assert os.environ.get("HCP_VAULT_ADDR") is None
        assert litellm.secret_manager_client is None
        assert litellm._key_management_settings.store_virtual_keys is False
        assert litellm._key_management_settings.prefix_for_stored_virtual_keys == "litellm/"
        assert litellm._key_management_settings.access_mode == "write_only"

        # 7. DELETE idempotent
        mock_db.delete = AsyncMock(
            side_effect=RecordNotFoundError(
                data={"clientVersion": "0.0.0"}, message="Not found"
            )
        )
        assert client.delete(VAULT_URL).status_code == 200

        # 8. GET: env var fallback
        mock_db.find_unique = AsyncMock(return_value=None)
        monkeypatch.setenv("HCP_VAULT_ADDR", "https://vault.env.com")
        monkeypatch.setenv("HCP_VAULT_NAMESPACE", "env-ns")
        r = client.get(VAULT_URL)
        assert r.json()["values"]["vault_addr"] == "https://vault.env.com"
        assert r.json()["values"]["store_virtual_keys"] is False
        assert r.json()["values"]["prefix_for_stored_virtual_keys"] == "litellm/"

        # 9. POST: merge from env vars
        monkeypatch.setenv("HCP_VAULT_TOKEN", "env-token")
        monkeypatch.setenv("HCP_VAULT_MOUNT_NAME", "env-mount")
        mock_cfg.initialize_secret_manager = MagicMock()
        mock_db.upsert = AsyncMock(return_value=None)
        r = client.post(VAULT_URL, json={"vault_addr": "https://vault.merged.com"})
        assert r.status_code == 200
        data = _upserted_data(mock_db)
        assert data["vault_token"] == "enc_env-token"
        assert data["vault_mount_name"] == "enc_env-mount"
        assert data["store_virtual_keys"] is False
        assert data["prefix_for_stored_virtual_keys"] == "enc_litellm/"

        # 10. _set_env_vars: empty string unsets
        monkeypatch.setenv("HCP_VAULT_TOKEN", "existing")
        _set_env_vars({"vault_token": "", "vault_addr": "https://v.com"})
        assert os.environ.get("HCP_VAULT_TOKEN") is None
        assert os.environ["HCP_VAULT_ADDR"] == "https://v.com"

        # 11. _build_field_schema
        schema = _build_field_schema(HashicorpVaultConfig)
        assert "vault_addr" in schema["properties"]
        assert len(schema["properties"]["vault_addr"]["description"]) > 0

        # 12. encrypt/decrypt roundtrip
        from litellm.proxy.proxy_server import ProxyConfig

        monkeypatch.setenv("LITELLM_SALT_KEY", "sk-test-salt-key")
        pc = ProxyConfig()
        orig = {"vault_addr": "https://v.com", "vault_token": "secret"}
        encrypted = pc._encrypt_env_variables(orig)
        assert all(encrypted[k] != orig[k] for k in orig)
        decrypted = pc._decrypt_db_variables(encrypted)
        assert all(decrypted[k] == orig[k] for k in orig)

    finally:
        litellm.secret_manager_client = old_client
        litellm._key_management_system = old_kms
        litellm._key_management_settings = old_settings
        _cleanup()


@pytest.mark.asyncio
async def test_hashicorp_vault_access_mode_roundtrip(client, monkeypatch):
    """access_mode is a plaintext (unencrypted) Vault setting that round-trips
    through POST/GET, defaults to write_only, and is applied to the live
    KeyManagementSettings so plain env vars are not probed in Vault."""
    mock_prisma, mock_db = _make_mock_db()
    mock_cfg = _make_mock_proxy_config()
    monkeypatch.setattr(ps, "prisma_client", mock_prisma)
    monkeypatch.setattr(ps, "proxy_config", mock_cfg)
    old_client, old_kms = litellm.secret_manager_client, litellm._key_management_system
    old_settings = litellm._key_management_settings
    _set_admin()

    try:
        # 1. Explicit read_and_write is stored plaintext and applied live.
        r = client.post(
            VAULT_URL,
            json={
                "vault_addr": "https://vault.example.com",
                "vault_token": "tok",
                "access_mode": "read_and_write",
            },
        )
        assert r.status_code == 200
        data = _upserted_data(mock_db)
        assert data["access_mode"] == "read_and_write"
        assert litellm._key_management_settings.access_mode == "read_and_write"

        # 2. GET returns the stored access_mode and exposes it in field_schema.
        mock_db.find_unique = AsyncMock(return_value=_db_record(data))
        r = client.get(VAULT_URL)
        assert r.status_code == 200
        assert r.json()["values"]["access_mode"] == "read_and_write"
        assert "access_mode" in r.json()["field_schema"]["properties"]
        assert len(r.json()["field_schema"]["properties"]["access_mode"]["description"]) > 0

        # 3. Omitted access_mode falls back to the write_only default.
        litellm._key_management_settings = KeyManagementSettings()
        mock_db.find_unique = AsyncMock(return_value=None)
        mock_db.upsert = AsyncMock(return_value=None)
        r = client.post(
            VAULT_URL, json={"vault_addr": "https://v.com", "vault_token": "tok"}
        )
        assert r.status_code == 200
        assert _upserted_data(mock_db)["access_mode"] == "write_only"
        assert litellm._key_management_settings.access_mode == "write_only"

        # 4. Explicit write_only round-trips and stays plaintext.
        r = client.post(
            VAULT_URL,
            json={
                "vault_addr": "https://v.com",
                "vault_token": "tok",
                "access_mode": "write_only",
            },
        )
        assert r.status_code == 200
        assert _upserted_data(mock_db)["access_mode"] == "write_only"

        # 5. Legacy DB records without access_mode still render write_only.
        mock_db.find_unique = AsyncMock(
            return_value=_db_record(
                {
                    "vault_addr": "enc_https://vault.example.com",
                    "vault_token": "enc_tok",
                    "store_virtual_keys": True,
                    "prefix_for_stored_virtual_keys": "enc_litellm/",
                }
            )
        )
        r = client.get(VAULT_URL)
        assert r.status_code == 200
        assert r.json()["values"]["access_mode"] == "write_only"
    finally:
        litellm.secret_manager_client = old_client
        litellm._key_management_system = old_kms
        litellm._key_management_settings = old_settings
        _cleanup()


def test_hashicorp_legacy_access_mode_defaults_to_write_only():
    """Existing Vault configs saved before access_mode existed must not fall
    back to LiteLLM's read_only default on pod reload / DELETE cleanup."""
    old_settings = litellm._key_management_settings
    try:
        litellm._key_management_settings = KeyManagementSettings(access_mode="read_only")
        _apply_hashicorp_key_management_settings(
            {
                "store_virtual_keys": True,
                "prefix_for_stored_virtual_keys": "litellm/",
            }
        )
        assert litellm._key_management_settings.access_mode == "write_only"
        assert litellm._key_management_settings.store_virtual_keys is True

        litellm._key_management_settings = KeyManagementSettings(
            store_virtual_keys=True,
            access_mode="read_and_write",
        )
        _reset_hashicorp_key_management_settings()
        assert litellm._key_management_settings.store_virtual_keys is False
        assert litellm._key_management_settings.access_mode == "write_only"
    finally:
        litellm._key_management_settings = old_settings


@pytest.mark.asyncio
async def test_hashicorp_vault_validation_errors_and_access_control(
    client, monkeypatch
):
    """Validation (missing fields, init failure rollback), DELETE preserves
    non-Vault secret managers, non-admin 403 on all endpoints."""
    mock_prisma, mock_db = _make_mock_db()
    mock_cfg = MagicMock()
    mock_cfg._last_hashicorp_vault_config = {"vault_addr": "old"}
    monkeypatch.setattr(ps, "prisma_client", mock_prisma)
    monkeypatch.setattr(ps, "proxy_config", mock_cfg)
    old_client, old_kms = litellm.secret_manager_client, litellm._key_management_system
    old_settings = litellm._key_management_settings
    _set_admin()

    try:
        # 1. Missing vault_addr → 400
        r = client.post(VAULT_URL, json={"vault_token": "tok"})
        assert r.status_code == 400
        assert "Vault Address" in r.json()["detail"]

        # 2. Missing auth → 400
        r = client.post(VAULT_URL, json={"vault_addr": "https://v.com"})
        assert r.status_code == 400
        assert "authentication" in r.json()["detail"].lower()

        # 3. Init failure → 500, env vars restored
        original_secret_manager = MagicMock()
        original_settings = KeyManagementSettings(
            store_virtual_keys=False,
            prefix_for_stored_virtual_keys="existing/",
        )
        litellm.secret_manager_client = original_secret_manager
        litellm._key_management_system = KeyManagementSystem.AWS_SECRET_MANAGER
        litellm._key_management_settings = original_settings
        mock_cfg.initialize_secret_manager = MagicMock(side_effect=Exception("fail"))
        monkeypatch.setenv("HCP_VAULT_ADDR", "https://vault.old.com")
        monkeypatch.setenv("HCP_VAULT_TOKEN", "old-token")
        r = client.post(
            VAULT_URL,
            json={
                "vault_addr": "https://bad.com",
                "vault_token": "bad",
                "store_virtual_keys": True,
                "prefix_for_stored_virtual_keys": "new/",
            },
        )
        assert r.status_code == 500
        assert os.environ["HCP_VAULT_ADDR"] == "https://vault.old.com"
        assert litellm.secret_manager_client is original_secret_manager
        assert litellm._key_management_system == KeyManagementSystem.AWS_SECRET_MANAGER
        assert litellm._key_management_settings is original_settings
        assert mock_cfg._last_hashicorp_vault_config == {"vault_addr": "old"}
        mock_db.upsert.assert_not_awaited()

        # 4. DELETE preserves non-Vault secret manager
        aws = MagicMock()
        litellm.secret_manager_client = aws
        litellm._key_management_system = KeyManagementSystem.AWS_SECRET_MANAGER
        assert client.delete(VAULT_URL).status_code == 200
        assert litellm.secret_manager_client is aws
        assert litellm._key_management_system == KeyManagementSystem.AWS_SECRET_MANAGER

        # 5. Non-admin → 403
        app.dependency_overrides[ps.user_api_key_auth] = lambda: UserAPIKeyAuth(
            user_role=LitellmUserRoles.INTERNAL_USER, user_id="user"
        )
        assert client.get(VAULT_URL).status_code == 403
        assert (
            client.post(VAULT_URL, json={"vault_addr": "https://v.com"}).status_code
            == 403
        )
        assert client.delete(VAULT_URL).status_code == 403

    finally:
        litellm.secret_manager_client = old_client
        litellm._key_management_system = old_kms
        litellm._key_management_settings = old_settings
        _cleanup()


# ── Audit-log emission for /config_overrides/hashicorp_vault ─────────────────


class TestHashicorpVaultAuditLog:
    """The KMS config endpoint controls every secret retrieval on the proxy.
    A mutation (create/update/delete) must emit an audit-log row when
    ``litellm.store_audit_logs`` is True, with credential values redacted
    so the audit table can't itself be a credential-harvest sink."""

    @pytest.mark.asyncio
    async def test_post_emits_audit_log_with_redacted_values(self, client, monkeypatch):
        monkeypatch.setattr(litellm, "store_audit_logs", True)
        mock_prisma, mock_db = _make_mock_db()
        mock_cfg = _make_mock_proxy_config()
        monkeypatch.setattr(ps, "prisma_client", mock_prisma)
        monkeypatch.setattr(ps, "proxy_config", mock_cfg)
        _set_admin()

        audit_calls = []

        async def capture(request_data):
            audit_calls.append(request_data)

        try:
            with patch(
                "litellm.proxy.management_helpers.audit_logs.create_audit_log_for_update",
                new=capture,
            ):
                r = client.post(
                    VAULT_URL,
                    json={
                        "vault_addr": "https://vault.example.com",
                        "vault_token": "my-very-secret-token",
                    },
                )
                assert r.status_code == 200
                for _ in range(3):
                    await asyncio.sleep(0)

            assert len(audit_calls) == 1
            log = audit_calls[0]
            assert log.action == "created"
            assert log.object_id == "hashicorp_vault"
            # Plaintext credentials must NOT appear anywhere in the row.
            assert "my-very-secret-token" not in log.updated_values
            assert "vault.example.com" not in log.updated_values
            # Field names are kept so the auditor can see what changed.
            after = json.loads(log.updated_values)
            assert "vault_token" in after["config"]
            assert "vault_addr" in after["config"]
        finally:
            _cleanup()

    @pytest.mark.asyncio
    async def test_post_action_is_updated_when_row_exists_with_null_config_value(
        self, client, monkeypatch
    ):
        """A row can exist in ``litellm_configoverrides`` with a NULL
        ``config_value`` (e.g. an earlier failed write left a stub).
        Re-POSTing must label the audit row as ``updated`` — the row
        already exists — not ``created``."""
        monkeypatch.setattr(litellm, "store_audit_logs", True)
        mock_prisma, mock_db = _make_mock_db()
        mock_cfg = _make_mock_proxy_config()
        monkeypatch.setattr(ps, "prisma_client", mock_prisma)
        monkeypatch.setattr(ps, "proxy_config", mock_cfg)
        _set_admin()

        # Row exists but ``config_value`` is NULL.
        null_record = MagicMock()
        null_record.config_value = None
        mock_db.find_unique = AsyncMock(return_value=null_record)

        audit_calls = []

        async def capture(request_data):
            audit_calls.append(request_data)

        try:
            with patch(
                "litellm.proxy.management_helpers.audit_logs.create_audit_log_for_update",
                new=capture,
            ):
                r = client.post(
                    VAULT_URL,
                    json={
                        "vault_addr": "https://vault.example.com",
                        "vault_token": "tok",
                    },
                )
                assert r.status_code == 200
                for _ in range(3):
                    await asyncio.sleep(0)

            assert len(audit_calls) == 1
            assert audit_calls[0].action == "updated"
        finally:
            _cleanup()

    @pytest.mark.asyncio
    async def test_delete_emits_audit_log_only_when_row_existed(
        self, client, monkeypatch
    ):
        monkeypatch.setattr(litellm, "store_audit_logs", True)
        mock_prisma, mock_db = _make_mock_db()
        mock_cfg = _make_mock_proxy_config()
        monkeypatch.setattr(ps, "prisma_client", mock_prisma)
        monkeypatch.setattr(ps, "proxy_config", mock_cfg)
        _set_admin()

        audit_calls = []

        async def capture(request_data):
            audit_calls.append(request_data)

        try:
            with patch(
                "litellm.proxy.management_helpers.audit_logs.create_audit_log_for_update",
                new=capture,
            ):
                # Idempotent delete on an empty table → no row, no audit log.
                mock_db.find_unique = AsyncMock(return_value=None)
                mock_db.delete = AsyncMock(side_effect=RecordNotFoundError(MagicMock()))
                r = client.delete(VAULT_URL)
                assert r.status_code == 200
                for _ in range(3):
                    await asyncio.sleep(0)
                assert audit_calls == []

                # Delete a real row → audit log fires with action="deleted".
                mock_db.find_unique = AsyncMock(
                    return_value=_db_record(
                        {
                            "vault_addr": "enc_https://v.example.com",
                            "vault_token": "enc_t",
                        }
                    )
                )
                mock_db.delete = AsyncMock(return_value=None)
                r = client.delete(VAULT_URL)
                assert r.status_code == 200
                for _ in range(3):
                    await asyncio.sleep(0)

            assert len(audit_calls) == 1
            log = audit_calls[0]
            assert log.action == "deleted"
            # The before-snapshot must redact the token before logging.
            assert "enc_t" not in log.before_value
            assert "v.example.com" not in log.before_value
        finally:
            _cleanup()

    @pytest.mark.asyncio
    async def test_no_audit_when_store_audit_logs_is_off(self, client, monkeypatch):
        monkeypatch.setattr(litellm, "store_audit_logs", False)
        mock_prisma, mock_db = _make_mock_db()
        mock_cfg = _make_mock_proxy_config()
        monkeypatch.setattr(ps, "prisma_client", mock_prisma)
        monkeypatch.setattr(ps, "proxy_config", mock_cfg)
        _set_admin()

        audit_calls = []

        async def capture(request_data):
            audit_calls.append(request_data)

        try:
            with patch(
                "litellm.proxy.management_helpers.audit_logs.create_audit_log_for_update",
                new=capture,
            ):
                r = client.post(
                    VAULT_URL,
                    json={
                        "vault_addr": "https://vault.example.com",
                        "vault_token": "tok",
                    },
                )
                assert r.status_code == 200

            assert audit_calls == []
        finally:
            _cleanup()


# ── Enterprise license gate on the Vault secret manager ─────────────────────


_PREMIUM_ERROR = (
    "Hashicorp secret manager is only available for premium users. "
    "You must be a LiteLLM Enterprise user to use this feature."
)


def _secret_manager_premium_error():
    from litellm.secret_managers.hashicorp_secret_manager import (
        SecretManagerPremiumGateError,
    )

    return SecretManagerPremiumGateError(_PREMIUM_ERROR)


class TestVaultPremiumGate:
    """XHub self-hosted deployments do not always carry a LiteLLM Enterprise
    license. The premium gate is disabled by default on XHub; operators can
    restore it explicitly with `XHUB_ALLOW_COMMUNITY_SECRET_MANAGERS=false`.

    If explicitly disabled, `POST /config_overrides/hashicorp_vault` fails during
    `initialize_secret_manager()` and no Vault config is ever persisted.
    """

    @staticmethod
    def _init_manager():
        from litellm.secret_managers.hashicorp_secret_manager import (
            HashicorpSecretManager,
        )

        return HashicorpSecretManager()

    def test_manager_blocked_without_explicit_opt_in(self, monkeypatch):
        monkeypatch.delenv("XHUB_ALLOW_COMMUNITY_SECRET_MANAGERS", raising=False)
        monkeypatch.setenv("HCP_VAULT_ADDR", "https://vault.example.com")
        monkeypatch.setenv("HCP_VAULT_TOKEN", "vault-token")
        monkeypatch.setattr(ps, "premium_user", False)

        with pytest.raises(SecretManagerPremiumGateError):
            self._init_manager()
        assert _is_premium_gate_error(ValueError(_PREMIUM_ERROR))

    def test_manager_blocked_with_explicit_opt_out(self, monkeypatch):
        monkeypatch.setenv("XHUB_ALLOW_COMMUNITY_SECRET_MANAGERS", "false")
        monkeypatch.setenv("HCP_VAULT_ADDR", "https://vault.example.com")
        monkeypatch.setenv("HCP_VAULT_TOKEN", "vault-token")
        monkeypatch.setattr(ps, "premium_user", False)

        with pytest.raises(SecretManagerPremiumGateError):
            self._init_manager()
        assert _is_premium_gate_error(ValueError(_PREMIUM_ERROR))

    def test_manager_allowed_with_xhub_opt_in(self, monkeypatch):
        monkeypatch.setenv("XHUB_ALLOW_COMMUNITY_SECRET_MANAGERS", "true")
        monkeypatch.setenv("HCP_VAULT_ADDR", "https://vault.example.com")
        monkeypatch.setenv("HCP_VAULT_TOKEN", "vault-token")
        monkeypatch.setattr(ps, "premium_user", False)
        old_client, old_kms = litellm.secret_manager_client, litellm._key_management_system

        try:
            manager = self._init_manager()
            assert litellm.secret_manager_client is manager
            assert litellm._key_management_system == KeyManagementSystem.HASHICORP_VAULT
        finally:
            litellm.secret_manager_client = old_client
            litellm._key_management_system = old_kms

    def test_manager_allowed_for_premium_user(self, monkeypatch):
        monkeypatch.delenv("XHUB_ALLOW_COMMUNITY_SECRET_MANAGERS", raising=False)
        monkeypatch.setenv("HCP_VAULT_ADDR", "https://vault.example.com")
        monkeypatch.setenv("HCP_VAULT_TOKEN", "vault-token")
        monkeypatch.setattr(ps, "premium_user", True)
        old_client, old_kms = litellm.secret_manager_client, litellm._key_management_system

        try:
            self._init_manager()
            assert litellm._key_management_system == KeyManagementSystem.HASHICORP_VAULT
        finally:
            litellm.secret_manager_client = old_client
            litellm._key_management_system = old_kms

    @pytest.mark.asyncio
    async def test_save_returns_actionable_403_on_license_gate(
        self, client, monkeypatch
    ):
        """A missing license must surface as 403 with remediation steps, not a
        500 echoing upstream's enterprise marketing copy."""
        mock_prisma, mock_db = _make_mock_db()
        mock_cfg = _make_mock_proxy_config()
        mock_cfg.initialize_secret_manager = MagicMock(
            side_effect=_secret_manager_premium_error()
        )
        monkeypatch.setattr(ps, "prisma_client", mock_prisma)
        monkeypatch.setattr(ps, "proxy_config", mock_cfg)
        old_client, old_kms = litellm.secret_manager_client, litellm._key_management_system
        old_settings = litellm._key_management_settings
        _set_admin()

        try:
            r = client.post(
                VAULT_URL,
                json={
                    "vault_addr": "https://vault.example.com",
                    "vault_token": "tok",
                },
            )
            assert r.status_code == 403
            detail = r.json()["detail"]
            assert "XHUB_ALLOW_COMMUNITY_SECRET_MANAGERS" in detail
            assert "LITELLM_LICENSE" in detail
            # Failure must stay atomic: nothing persisted.
            mock_db.upsert.assert_not_awaited()
        finally:
            litellm.secret_manager_client = old_client
            litellm._key_management_system = old_kms
            litellm._key_management_settings = old_settings
            _cleanup()

    @pytest.mark.asyncio
    async def test_non_license_init_failure_still_returns_500(
        self, client, monkeypatch
    ):
        mock_prisma, mock_db = _make_mock_db()
        mock_cfg = _make_mock_proxy_config()
        mock_cfg.initialize_secret_manager = MagicMock(
            side_effect=ValueError("connection refused")
        )
        monkeypatch.setattr(ps, "prisma_client", mock_prisma)
        monkeypatch.setattr(ps, "proxy_config", mock_cfg)
        old_client, old_kms = litellm.secret_manager_client, litellm._key_management_system
        old_settings = litellm._key_management_settings
        _set_admin()

        try:
            r = client.post(
                VAULT_URL,
                json={
                    "vault_addr": "https://vault.example.com",
                    "vault_token": "tok",
                },
            )
            assert r.status_code == 500
            assert "connection refused" in r.json()["detail"]
        finally:
            litellm.secret_manager_client = old_client
            litellm._key_management_system = old_kms
            litellm._key_management_settings = old_settings
            _cleanup()
