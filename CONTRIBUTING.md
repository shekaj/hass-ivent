# Contributing

## Development environment

### Prerequisites

- **Nix + direnv** (recommended — `flake.nix` provides Python 3.14 and `uv`), or
- Python **>=3.14.2** and [**uv**](https://docs.astral.sh/uv/)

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

Start Home Assistant with `--no-sync` so `uv run` does not prune packages Home Assistant installs into `.venv` on startup (such as `home-assistant-frontend`):

```bash
uv run --no-sync hass -c ./config
```

### Tests, linting, and type checking

All of them in one shot (ruff, mypy, pytest — same steps as CI):

```bash
check                 # in the Nix/direnv shell
# or:
nix run .#check
./hack/check
```

Or invoke tools individually:

```bash
uv run pytest
uv run ruff check
uv run ruff format --check
uv run mypy
```

`check` runs `uv sync --frozen`, which will prune Home Assistant packages that were installed into `.venv` at runtime. Pass `--no-sync` to individual `uv run` commands if you want to keep those.

CI runs **hassfest**, **HACS/Marketplace validation**, **ruff**, **mypy**, and **pytest** on pull requests (see [`.github/workflows/ci.yml`](.github/workflows/ci.yml)).

## Commit messages

This repository uses [Conventional Commits](https://www.conventionalcommits.org/):

```
<type>: <short description>
```

Common types in this project:

| Type | When to use |
| --- | --- |
| `feat` | New user- or developer-facing behavior |
| `fix` | Bug fix |
| `docs` | Documentation only |
| `chore` | Tooling, deps, CI, repo hygiene |
| `refactor` | Code change that is not a fix or feature |

Keep the subject line imperative and concise. Add a body when the *why* is not obvious.

## Pull requests

1. Branch from `main`.
2. Run tests and linters locally (or rely on CI).
3. Use a clear PR title (Conventional Commit style is welcome).
4. Describe what changed and how you tested it.

## Reporting issues

Use the [issue tracker](https://github.com/shekaj/hass-ivent/issues) linked from `manifest.json`. Include Home Assistant version, integration version, and debug logs when reporting connection problems.
