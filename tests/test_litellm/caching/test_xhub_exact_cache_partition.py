from types import SimpleNamespace

import pytest
from starlette.requests import Request

from litellm.constants import EXACT_CACHE_PARTITION_METADATA_KEY as STAMP, UI_SESSION_TOKEN_TEAM_ID
from litellm.proxy._types import UserAPIKeyAuth
from litellm.proxy.litellm_pre_call_utils import LiteLLMProxyRequestSetup, add_litellm_data_to_request
from litellm.types.caching import ExactCacheScope

from litellm.caching.caching import Cache
from litellm.types.caching import LiteLLMCacheType


def _cache():
    return Cache(type=LiteLLMCacheType.LOCAL)


def _auth(team_id: str | None, api_key: str = "a" * 64):
    return SimpleNamespace(
        via_virtual_key=True,
        api_key=api_key,
        team_id=team_id,
        org_id=None,
    )


def _key(cache: Cache, team_id: str | None, api_key: str = "a" * 64):
    return cache.get_cache_key(
        model="shared-model",
        messages=[{"role": "user", "content": "same prompt"}],
        litellm_metadata={"user_api_key_auth": _auth(team_id, api_key)},
    )


def test_exact_cache_is_partitioned_between_teams():
    cache = _cache()
    assert _key(cache, "team-a") != _key(cache, "team-b")


def test_exact_cache_is_partitioned_between_keys_in_same_team():
    cache = _cache()
    assert _key(cache, "team-a", "a" * 64) != _key(cache, "team-a", "b" * 64)


def test_client_metadata_cannot_choose_exact_cache_partition():
    cache = _cache()
    base = cache.get_cache_key(
        model="shared-model",
        messages=[{"role": "user", "content": "same prompt"}],
        metadata={"user_api_key_team_id": "team-a", "user_api_key": "forged"},
    )
    forged_other = cache.get_cache_key(
        model="shared-model",
        messages=[{"role": "user", "content": "same prompt"}],
        metadata={"user_api_key_team_id": "team-b", "user_api_key": "forged"},
    )
    assert base == forged_other


def test_untrusted_or_library_calls_keep_legacy_exact_cache_key():
    cache = _cache()
    key = cache.get_cache_key(
        model="shared-model",
        messages=[{"role": "user", "content": "same prompt"}],
    )
    assert ":caller:" not in key


def test_preset_exact_cache_key_is_also_partitioned():
    cache = _cache()
    kwargs = {
        "model": "shared-model",
        "messages": [{"role": "user", "content": "same prompt"}],
        "litellm_params": {
            "preset_cache_key": "preset-key",
            "metadata": {"user_api_key_auth": _auth("team-a")},
        },
    }
    assert ":caller:" in cache.get_cache_key(**kwargs)


def test_explicit_cache_key_is_scoped_for_reads_and_writes():
    cache = _cache()
    metadata = {
        "user_api_key_exact_cache_partition": "partition-a",
    }
    kwargs = {"cache_key": "explicit-key", "litellm_metadata": metadata}
    assert cache._resolve_cache_key(kwargs) == "explicit-key:caller:partition-a"


def test_unidentified_proxy_request_withholds_exact_cache():
    cache = _cache()
    kwargs = {
        "cache_key": "shared-key",
        "litellm_metadata": {
            "user_api_key_exact_cache_partition": "",
        },
    }
    assert cache.should_use_cache(**kwargs) is False
    assert cache._resolve_cache_key(kwargs) is None


def test_partition_is_stable_for_same_authenticated_caller():
    cache = _cache()
    assert _key(cache, "team-a") == _key(cache, "team-a")


def test_sync_cache_read_write_uses_same_partitioned_explicit_key():
    cache = _cache()
    kwargs = {
        "cache_key": "explicit-key",
        "litellm_metadata": {
            "user_api_key_exact_cache_partition": "partition-a",
        },
    }
    cache.add_cache("{'response': 'a'}", **kwargs)
    assert cache.get_cache(**kwargs) == {"response": "a"}
    other_kwargs = {
        "cache_key": "explicit-key",
        "litellm_metadata": {
            "user_api_key_exact_cache_partition": "partition-b",
        },
    }
    assert cache.get_cache(**other_kwargs) is None


def test_scope_policy():
    partition = LiteLLMProxyRequestSetup.get_exact_cache_partition
    a = UserAPIKeyAuth(team_id="t", user_id="a", org_id="o")
    b = UserAPIKeyAuth(team_id="t", user_id="b", org_id="o")
    assert partition(a, ExactCacheScope.KEY) != partition(b, ExactCacheScope.KEY)
    assert partition(a, ExactCacheScope.TEAM) == partition(b, ExactCacheScope.TEAM)
    b.org_id = "other"
    assert partition(a, ExactCacheScope.TEAM) != partition(b, ExactCacheScope.TEAM)
    b.org_id = "o"
    a.team_id = b.team_id = UI_SESSION_TOKEN_TEAM_ID
    assert partition(a, ExactCacheScope.TEAM) != partition(b, ExactCacheScope.TEAM)
    assert partition(UserAPIKeyAuth(), ExactCacheScope.KEY) == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/v1/chat/completions", "/v1/responses", "/v1/batches"])
async def test_proxy_stamps_before_cache_lookup(path):
    auth = UserAPIKeyAuth(user_id="alice", team_id="one")
    request = Request({"type": "http", "method": "POST", "path": path, "headers": [], "query_string": b""})
    data = {"model": "model", "metadata": {STAMP: "client"}, "litellm_metadata": {STAMP: "client"}}
    from litellm.proxy.proxy_server import ProxyConfig

    await add_litellm_data_to_request(data, request, auth, ProxyConfig(), {})
    partition = LiteLLMProxyRequestSetup.get_exact_cache_partition(auth, ExactCacheScope.KEY)
    assert partition and partition != "client"
    assert any(data.get(name, {}).get(STAMP) == partition for name in ("metadata", "litellm_metadata"))
    cache = _cache()
    assert cache.get_cache_key(**data).endswith(":caller:" + partition)


@pytest.mark.asyncio
@pytest.mark.parametrize("extra", [{}, {"cache_key": "custom"}, {"stream": True}])
async def test_async_roundtrip_with_stamp_only(extra):
    cache = _cache()
    kwargs = dict(extra, model="test", metadata={STAMP: "one"})
    await cache.async_add_cache({"ok": True}, **kwargs)
    key = cache._resolve_cache_key(kwargs)
    assert key.endswith(":caller:one")
    assert cache._resolve_cache_key(dict(kwargs, cache_key=key)) == key
    assert await cache.async_get_cache(**kwargs) == {"ok": True}
    assert await cache.async_get_cache(**dict(kwargs, metadata={STAMP: "two"})) is None
    assert await cache.async_get_cache(**dict(kwargs, metadata={STAMP: ""})) is None


def test_nested_stamp_and_missing_identity():
    cache = _cache()
    assert cache.get_cache_key(litellm_params={"metadata": {STAMP: "one"}, "preset_cache_key": "p"}) == "p:caller:one"
    assert not cache.should_use_cache(proxy_server_request={})
    assert not cache.should_use_cache(litellm_params={"metadata": {STAMP: ""}})
    assert not cache.should_use_cache(metadata={STAMP: "one"}, litellm_metadata={STAMP: "two"})
    assert cache.should_use_cache(model="sdk")


@pytest.mark.asyncio
async def test_embedding_pipeline_isolates_items_and_callers():
    from litellm import EmbeddingResponse

    cache = _cache()
    params = {"metadata": {STAMP: "one"}, "preset_cache_key": "batch"}
    kwargs = {"input": ["a", "b"], "model": "test", "litellm_params": params}
    result = EmbeddingResponse(model="test", data=[
        {"object": "embedding", "embedding": [float(i)], "index": i} for i in range(2)
    ])
    await cache.async_add_cache_pipeline(result, **kwargs)
    for index, item in enumerate(kwargs["input"]):
        key = cache.embedding_item_cache_key(kwargs, item)
        assert (await cache.async_get_cache(cache_key=key, metadata={STAMP: "one"}))["embedding"] == [float(index)]
        assert await cache.async_get_cache(cache_key=key, metadata={STAMP: "two"}) is None
    assert params["preset_cache_key"] == "batch"


@pytest.mark.asyncio
async def test_withheld_requests_never_reach_backend():
    from unittest.mock import MagicMock

    cache = _cache()
    backend = cache.cache = MagicMock()
    kwargs = {"cache_key": "same", "metadata": {STAMP: ""}}
    cache.add_cache({}, **kwargs)
    assert cache.get_cache(**kwargs) is None
    await cache.async_add_cache({}, **kwargs)
    await cache.async_add_cache_pipeline({}, **kwargs)
    await cache.batch_cache_write({}, **kwargs)
    assert await cache.async_get_cache(**kwargs) is None
    assert not backend.mock_calls


def test_scope_stays_in_proxy(monkeypatch):
    from unittest.mock import patch
    import litellm
    from litellm.proxy import proxy_server

    config = proxy_server.ProxyConfig()
    monkeypatch.setattr(litellm, "cache", None)
    monkeypatch.setattr(proxy_server, "redis_usage_cache", None)
    monkeypatch.setattr(proxy_server, "_build_redis_usage_cache_from_environment", lambda: None)
    params = {"type": "local", "exact_cache_scope": "team"}
    with patch("litellm.Cache", wraps=Cache) as constructor:
        config._init_cache(params)
        constructor.assert_called_once_with(type="local")
        assert config.exact_cache_scope == ExactCacheScope.TEAM
        assert params["exact_cache_scope"] == "team"
        config._init_cache({"type": "local"})
        assert config.exact_cache_scope == ExactCacheScope.KEY


@pytest.mark.asyncio
async def test_invalid_scope_rejected_before_save(monkeypatch):
    from unittest.mock import MagicMock, AsyncMock
    from fastapi import HTTPException
    from litellm.proxy import proxy_server
    from litellm.proxy.management_endpoints.cache_settings_endpoints import CacheSettingsUpdateRequest, update_cache_settings

    client = MagicMock()
    table = client.db.litellm_cacheconfig
    table.find_unique = AsyncMock(return_value=None)
    monkeypatch.setattr(proxy_server, "prisma_client", client)
    monkeypatch.setattr(proxy_server, "store_model_in_db", True)
    with pytest.raises(HTTPException) as error:
        await update_cache_settings(CacheSettingsUpdateRequest(cache_settings={"exact_cache_scope": "global"}), UserAPIKeyAuth())
    assert error.value.status_code == 400
    table.upsert.assert_not_called()


def test_settings_round_trip():
    from litellm.proxy.management_endpoints.cache_settings_endpoints import _merge_over_saved
    assert _merge_over_saved({}, {"exact_cache_scope": "team"})["exact_cache_scope"] == "team"
    assert _merge_over_saved({"exact_cache_scope": "key"}, {"exact_cache_scope": "team"})["exact_cache_scope"] == "key"
