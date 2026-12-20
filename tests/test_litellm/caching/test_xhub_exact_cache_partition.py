from types import SimpleNamespace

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
