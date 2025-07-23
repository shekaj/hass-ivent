# Home Assistant i-Vent Integration

Local Home Assistant custom integration for i-Vent ventilation devices, powered by [`pyivent`](https://github.com/davidmohar/pyivent) over LAN UDP (port `1028`).

### Prerequisites

- Nix + direnv (recommended — `flake.nix` provides Python 3.14 and `uv`), or Python `>=3.14.2` and `uv`

### Setup

```bash
# Enter the dev shell (or run `direnv allow` / `direnv reload`)
nix develop
uv sync
```

### Run Home Assistant locally

Create a throwaway HA config directory and symlink the custom component:

```bash
mkdir -p config/custom_components
ln -sfn "$(pwd)/custom_components/ivent" config/custom_components/ivent
```

Start Home Assistant with `--no-sync` so `uv run` does not prune packages Home Assistant installs into `.venv` on startup (such as `home-assistant-frontend`).

```bash
uv run --no-sync hass -c ./config
```

### Tests, Linting & Type Checking

```bash
uv run pytest
uv run ruff check
uv run ruff format --check
uv run mypy
```

(Pass `--no-sync` to `uv run` if you want to keep Home Assistant's dynamically installed runtime packages in `.venv` between test runs.)
