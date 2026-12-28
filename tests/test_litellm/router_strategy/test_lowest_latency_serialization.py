import json
from datetime import datetime, timedelta

import pytest

from litellm.caching.caching import DualCache
from litellm.caching.redis_cache import _cache_json_default
from litellm.router_strategy.lowest_latency import LowestLatencyLoggingHandler


@pytest.mark.asyncio
@pytest.mark.parametrize("sync_mode", [True, False])
async def test_latency_cache_values_are_json_serializable_floats(sync_mode):
    """Non-ModelResponse objects must still store numeric latency seconds."""
    cache = DualCache()
    handler = LowestLatencyLoggingHandler(router_cache=cache)
    model_group = "gpt-6.2-sol"
    deployment_id = "31cd6845-4c4d-481c-974b-c83a4acdfe1d"
    kwargs = {
        "litellm_params": {
            "metadata": {"model_group": model_group},
            "model_info": {"id": deployment_id},
        }
    }
    start_time = datetime.now()
    end_time = start_time + timedelta(seconds=2.5)
    response_obj = {"id": "resp_1", "output": []}

    if sync_mode:
        handler.log_success_event(
            response_obj=response_obj,
            kwargs=kwargs,
            start_time=start_time,
            end_time=end_time,
        )
    else:
        await handler.async_log_success_event(
            response_obj=response_obj,
            kwargs=kwargs,
            start_time=start_time,
            end_time=end_time,
        )

    cached = cache.get_cache(key=f"{model_group}_map")
    assert cached is not None
    latency = cached[deployment_id]["latency"][0]
    assert isinstance(latency, float)
    assert latency == pytest.approx(2.5)
    json.dumps(cached)


def test_redis_cache_json_default_serializes_timedelta_as_seconds():
    dumped = json.dumps(
        {"latency": [timedelta(seconds=1, microseconds=250000)]},
        default=_cache_json_default,
    )
    assert json.loads(dumped) == {"latency": [1.25]}


def test_redis_cache_json_default_rejects_unknown_objects():
    with pytest.raises(TypeError, match="not JSON serializable"):
        json.dumps({"value": object()}, default=_cache_json_default)
