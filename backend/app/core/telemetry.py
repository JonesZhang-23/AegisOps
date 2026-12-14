import os
import asyncio
from contextlib import contextmanager
from contextvars import ContextVar

from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from opentelemetry.trace import StatusCode

provider = TracerProvider(resource=Resource.create({"service.name": os.getenv("OTEL_SERVICE_NAME", "aegisops-backend")}))
if os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT") or os.getenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"):
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
tracer = provider.get_tracer("aegisops.research")
propagator = TraceContextTextMapPropagator()
model_usage: ContextVar[list[tuple[int, int] | None] | None] = ContextVar("model_usage", default=None)


def estimate_model_cost(input_tokens: int | None, output_tokens: int | None) -> float | None:
    if input_tokens is None or output_tokens is None:
        return None
    try:
        input_rate = float(os.environ["EVAL_INPUT_USD_PER_MTOK"])
        output_rate = float(os.environ["EVAL_OUTPUT_USD_PER_MTOK"])
    except (KeyError, ValueError):
        return None
    if not all(0 <= rate < float("inf") for rate in (input_rate, output_rate)):
        return None
    return (input_rate * input_tokens + output_rate * output_tokens) / 1_000_000


def record_model_usage(span, input_tokens: int, output_tokens: int) -> None:
    span.set_attribute("gen_ai.usage.input_tokens", input_tokens)
    span.set_attribute("gen_ai.usage.output_tokens", output_tokens)
    cost = estimate_model_cost(input_tokens, output_tokens)
    if cost is not None:
        span.set_attribute("aegisops.gen_ai.estimated_cost_usd", cost)


@contextmanager
def collect_model_usage():
    calls = []
    token = model_usage.set(calls)
    try:
        yield calls
    finally:
        model_usage.reset(token)


def summarize_model_usage(calls: list[tuple[int, int] | None]) -> dict:
    metrics = {"model_calls": len(calls)}
    if all(call is not None for call in calls):
        input_tokens = sum(call[0] for call in calls)
        output_tokens = sum(call[1] for call in calls)
        metrics.update(
            input_tokens=input_tokens, output_tokens=output_tokens,
            estimated_cost_usd=estimate_model_cost(input_tokens, output_tokens),
        )
    return metrics


async def invoke_research_model(model, messages):
    calls = model_usage.get()
    if calls is not None:
        index = len(calls)
        calls.append(None)
    with research_span(tracer, "Research model", attributes={"gen_ai.operation.name": "chat"}) as span:
        response = await model.ainvoke(messages)
        if usage := response.usage_metadata:
            tokens = (usage["input_tokens"], usage["output_tokens"])
            record_model_usage(span, *tokens)
            if calls is not None:
                calls[index] = tokens
        return response


@contextmanager
def research_span(stage_tracer, name: str, **options):
    with stage_tracer.start_as_current_span(
        name, record_exception=False, set_status_on_exception=False, **options,
    ) as span:
        try:
            yield span
        except asyncio.CancelledError:
            span.set_attribute("aegisops.cancelled", True)
            raise
        except Exception as error:
            span.set_attribute("error.type", type(error).__name__)
            span.set_status(StatusCode.ERROR)
            raise
