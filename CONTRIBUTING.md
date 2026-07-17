# Contributing

Contributions are welcome when they preserve the paper-first and fail-closed safety model.

## Development

```bash
python -m pip install -e '.[dev]'
ruff check .
mypy src
pytest
python -m build
```

Never add real API responses containing account data, credentials, webhooks, databases, logs,
or live approval manifests. New exchange behavior requires sanitized fixtures and tests for
timeouts, partial fills, idempotency, and recovery.

