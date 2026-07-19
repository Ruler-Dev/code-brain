# Contributing

Code-Brain accepts small, testable changes that preserve provenance and the
fail-closed inner-harness boundary.

## Local checks

```bash
python -m pip install -e '.[dev,mcp]'
python -m ruff check .
python -m ruff format --check .
python -m pytest
```

Run the skill validator when the Mio/Codex skill schema tooling is available:

```bash
python /path/to/skill-creator/scripts/quick_validate.py skills/code-brain
```

## Change requirements

- Add a regression test for every defect.
- Keep ingestion passive: do not import or execute repository code.
- Preserve source/path/line/hash provenance in every retrieval adapter.
- Never add a raw-shell worker method. New jobs need a closed argument grammar,
  fixed script, capability decision, resource policy, audit record, and
  adversarial tests.
- Update architecture/security/adapter documentation with behavior changes.
- Do not make quality or performance claims without preregistered raw evidence.

Generated or external corpora do not belong in Git. Never commit downloaded
repositories, object stores, model weights, credentials, private code, or
worker audit logs.
