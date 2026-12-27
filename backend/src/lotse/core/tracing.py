"""OpenTelemetry: one tracer provider per process, and the span attribute names.

Attribute names live here only: the OpenTelemetry GenAI conventions are still in
Development status and have been renamed before (spec section 13). Spans are made with
`core/spans.py`.
"""

from fastapi import FastAPI
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from lotse.settings import Settings

# GenAI semantic conventions (Development status).
GEN_AI_OPERATION = "gen_ai.operation.name"
GEN_AI_PROVIDER = "gen_ai.provider.name"
GEN_AI_REQUEST_MODEL = "gen_ai.request.model"
GEN_AI_INPUT_TOKENS = "gen_ai.usage.input_tokens"
GEN_AI_OUTPUT_TOKENS = "gen_ai.usage.output_tokens"

# Ours. Ids only, never names: a tenant's name is its own data.
REQUEST_ID = "app.request.id"
TENANT_ID = "app.tenant.id"
PURPOSE = "app.llm.purpose"
PROMPT_HASH = "app.prompt.hash"
COST_USD = "app.cost.usd"
ROUTE_TIER = "app.route.tier"
FAILURE_CODE = "app.failure.code"  # an AppError code; the forensics taxonomy maps it (M4)
OUTCOME = "app.outcome"  # how the work ended: answered, abstained, done, queued, dead, ...

THREAD_ID = "app.thread.id"
MESSAGE_ID = "app.message.id"
DOCUMENT_ID = "app.document.id"
DOCUMENT_VERSION = "app.document.version"

JOB_ID = "app.job.id"
JOB_KIND = "app.job.kind"
JOB_ATTEMPT = "app.job.attempt"

RAG_MODE = "app.rag.mode"  # hybrid, vector or keyword
RAG_HITS = "app.rag.hits"  # search results
RAG_CANDIDATES = "app.rag.candidates"  # hits scored by the reranker
RAG_SOURCES = "app.rag.sources"  # hits given to the answer model
RAG_TOP_SCORE = "app.rag.top_score"  # best rerank score, the abstention check's input
RAG_FALLBACK = "app.rag.fallback"  # why a step kept its input: timeout, error, off, ...
RAG_SENTENCES = "app.rag.sentences"  # sentences the model returned
RAG_KEPT = "app.rag.kept"  # sentences whose citations all name a source
RAG_DROPPED = "app.rag.dropped"  # sentences removed by the citation check
RAG_ABSTAINED = "app.rag.abstained"  # why no answer was given
RAG_REPAIRED = "app.rag.repaired"  # the first reply was invalid and repaired

EMBED_TEXTS = "app.embed.texts"
INGEST_CHUNKS = "app.ingest.chunks"
INGEST_EMBEDDED = "app.ingest.embedded"
INGEST_REUSED = "app.ingest.reused"


def configure(settings: Settings, service: str) -> TracerProvider:
    """The process's tracer provider, made on the first call; later calls return it.

    One per process because OpenTelemetry allows the global provider to be set once. Spans
    are exported only when `otlp_endpoint` is set. Tests install their own provider first.
    """
    current = trace.get_tracer_provider()
    if isinstance(current, TracerProvider):
        return current
    provider = TracerProvider(
        resource=Resource.create({"service.name": service, "deployment.environment": settings.env})
    )
    if settings.otlp_endpoint:
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(settings.otlp_endpoint)))
    trace.set_tracer_provider(provider)
    return provider


def instrument(app: FastAPI, settings: Settings) -> TracerProvider:
    provider = configure(settings, "lotse-api")
    FastAPIInstrumentor.instrument_app(
        app, tracer_provider=provider, excluded_urls="healthz,readyz"
    )
    return provider


def current_trace_id() -> str | None:
    span_context = trace.get_current_span().get_span_context()
    return format(span_context.trace_id, "032x") if span_context.is_valid else None
