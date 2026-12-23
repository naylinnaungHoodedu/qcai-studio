"""Background worker entrypoints for ingestion, RAG warmup, and analytics."""

from app.core.log_redaction import install_log_redaction

# Python imports this package before it runs any worker or job in it, so none prints an exception's text (DI-153).
install_log_redaction()
