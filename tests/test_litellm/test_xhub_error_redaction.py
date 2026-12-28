import json
from datetime import datetime, timezone
from unittest.mock import Mock

import pytest

import litellm
from litellm.litellm_core_utils.litellm_logging import StandardLoggingPayloadSetup

SECRET = "XHUB_TEST_PROMPT_SHOULD_NOT_LEAK"


def failure():
    exc = ValueError("Filtered")
    exc.body = {"message": "Filtered", "code": "content_filter", "innererror": {"code": "Filtered"}}
    exc.provider_specific_fields = {
        "details": [{"Messages": [SECRET]}, json.dumps([{"flagged_input": SECRET}])],
        "authorization": "XHUB_TEST_CREDENTIAL",
    }
    return exc


def test_standard_failure(monkeypatch):
    from litellm.litellm_core_utils.litellm_logging import Logging, get_standard_logging_object_payload

    monkeypatch.setattr(litellm, "turn_off_message_logging", True)
    now = datetime.now(timezone.utc)
    log = Logging(
        model="azure/gpt-4o-mini",
        messages=[],
        stream=False,
        call_type="aresponses",
        start_time=now,
        litellm_call_id="failure",
        function_id="sample",
    )
    exc = failure()
    exc.provider_specific_fields["malformed"] = '{"input":"' + SECRET
    payload = get_standard_logging_object_payload(
        kwargs={"model": "azure/gpt-4o-mini", "litellm_params": {"metadata": {}}},
        init_response_obj=None,
        start_time=now,
        end_time=now,
        logging_obj=log,
        status="failure",
        error_str="input_value=" + SECRET,
        original_exception=exc,
    )
    assert payload is not None
    assert SECRET not in str(payload["error_information"]) + str(payload["error_str"])
    assert payload["error_information"]["provider_specific_fields"]["code"] == "content_filter"


def test_invalid_provider_fields():
    from litellm.litellm_core_utils.provider_error_fields import sanitize_error

    cycle = {}
    cycle["self"] = cycle
    for value in (cycle, [SECRET], {1: SECRET}, {"invalid": float("nan")}, {"invalid": object()}):
        assert sanitize_error({"error_code": "429", "provider_specific_fields": value}, True) == {"error_code": "429"}


def test_callback_copy():
    from litellm.integrations.custom_logger import CustomLogger
    from litellm.litellm_core_utils.redact_messages import _redact_standard_logging_object

    exc = failure()
    info = StandardLoggingPayloadSetup.get_error_information(exc)
    assert info["provider_specific_fields"]["innererror"]["code"] == "Filtered"
    assert "XHUB_TEST_CREDENTIAL" not in str(info)
    details = {"standard_logging_object": {"error_information": info}}
    logger = CustomLogger()
    logger.turn_off_message_logging = True
    assert SECRET not in str(logger.redact_standard_logging_payload_from_model_call_details(details))
    assert SECRET in str(info)
    _redact_standard_logging_object(details)
    assert SECRET not in str(details)
    assert SECRET in str(exc.provider_specific_fields)


@pytest.mark.parametrize("store,off", [(False, False), (True, True), (True, False)])
def test_spend_row(monkeypatch, store, off):
    from litellm.proxy.spend_tracking import spend_tracking_utils as spend

    monkeypatch.setattr(spend, "_should_store_prompts_and_responses_in_spend_logs", lambda: store)
    monkeypatch.setattr(litellm, "turn_off_message_logging", off)
    meta = {"status": "failure", "error_information": {"provider_specific_fields": failure().provider_specific_fields}}
    params = {"metadata": meta, "proxy_server_request": {"body": {"metadata": meta}}}
    now = datetime.now(timezone.utc)
    row = spend.get_logging_payload(
        kwargs={"model": "unknown-xhub", "call_type": "pass_through_endpoint", "litellm_params": params},
        response_obj=None,
        start_time=now,
        end_time=now,
    )
    for key in ("metadata", "proxy_server_request"):
        assert (SECRET in str(row[key])) == (store and not off)
        assert "XHUB_TEST_CREDENTIAL" not in str(row[key])
    assert SECRET in str(meta)


@pytest.mark.parametrize("value", [7, ["legacy"], "legacy"])
def test_unknown_model_failure(monkeypatch, value):
    from litellm.proxy.spend_tracking import spend_tracking_utils as spend

    monkeypatch.setattr(spend, "_should_store_prompts_and_responses_in_spend_logs", lambda: False)
    now = datetime.now(timezone.utc)
    params = {"metadata": {"status": "failure", "error_information": value}}
    row = spend.get_logging_payload(
        kwargs={"model": "unknown-xhub", "call_type": "pass_through_endpoint", "litellm_params": params},
        response_obj=None,
        start_time=now,
        end_time=now,
    )
    assert json.loads(row["metadata"])["error_information"] == value


@pytest.mark.parametrize("capture", [False, True])
def test_exported_errors(monkeypatch, capture):
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from litellm.integrations.opentelemetry import OpenTelemetry
    from litellm.integrations.otel.emitter import stamp_error
    from litellm.integrations.otel.logger import _span_error_from_exception
    from litellm.integrations.otel.model.payloads import _parse_error

    monkeypatch.setattr(litellm, "turn_off_message_logging", False)
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("xhub")
    exc = failure()
    payload = {"status": "failure", "error_information": StandardLoggingPayloadSetup.get_error_information(exc)}
    logger = object.__new__(OpenTelemetry)
    logger._capture_in_span = Mock(return_value=capture)
    for server in (True, False):
        with tracer.start_as_current_span("v1") as span:
            logger._record_exception_on_span(span, {"standard_logging_object": payload}, redact_provider_prompts=server)
        with tracer.start_as_current_span("v2") as span:
            stamp_error(
                span, _span_error_from_exception(exc) if server else _parse_error(payload, capture_content=capture)
            )
        for exported in exporter.get_finished_spans()[-2:]:
            assert "content_filter" in str(exported.attributes)
            assert (SECRET in exported.to_json()) == (capture and not server)
            assert "XHUB_TEST_CREDENTIAL" not in exported.to_json()
    provider.shutdown()
