---
paths:
  - "**/*.py"
---

# Python Tooling Conventions

These conventions apply across all Python packages (`api`, `bff`, `mcp_adapter`, `server`) and scripts.

## Environment & Packaging (uv)

- Use `uv` for all dependency and virtual environment management — never `pip` directly
- Each package has its own `pyproject.toml`; root `pyproject.toml` is the uv workspace config
- Pin Python to 3.14 in every `pyproject.toml`

```toml
# Root pyproject.toml
[tool.uv.workspace]
members = ["packages/server", "packages/api", "packages/bff", "packages/mcp_adapter"]

# packages/api/pyproject.toml
[project]
requires-python = ">=3.14"
```

## Configuration (OmegaConf)

- Config schemas are plain dataclasses, no Pydantic: `RootConfig` and `ServerConfig` in `packages/server/server/config.py`, and each layer's own in its `config.py`
- `load_config()` in `packages/server/server/config.py` reads the YAML with OmegaConf, applies `--config` overrides, and builds the dataclasses. The CLI hands the API and BFF their sections through `set_config()`
- Never pass raw OmegaConf objects into application code

## CLI (Typer)

- Use Typer for the service entrypoint and all auxiliary scripts in `scripts/`
- CLI concerns (arg parsing, config path resolution) stay inside the Typer command function; resolved config is passed into application logic

```python
app = typer.Typer()

@app.command()
def serve(config: str = typer.Option(None, help="Path to config file")):
    cfg = load_config(config)
    uvicorn.run("server.app:create_app", host=cfg.host, port=cfg.port, factory=True)
```
