# claims-mcp

An internal **IT equipment request handler**. An MCP server exposes tools over mock employee and policy data. A ReAct agent uses those tools to approve or deny equipment requests, or to escalate unclear ones to a human reviewer.

## Prerequisites

- [Docker Desktop](https://www.docker.com/products/docker-desktop/) (Docker with Compose v2), the main way to develop and run the project.
- [uv](https://docs.astral.sh/uv/) 0.12.x on your machine, to add dependencies and for editor autocomplete.

## Quick start

```bash
cp .env.example .env                # then fill in the Foundry resource and API key
docker compose run --build --rm cli # build the image, start the server, open the CLI
docker compose down                 # stop the server afterwards
```

The CLI asks whether you are an employee or a contractor, then your employee ID (or a contractor's name), then what you need. It runs the agent, prints the result and offers another request.

## Commands

| Task | Command |
|------|---------|
| Build the image (first time, and after `pyproject.toml`, `uv.lock` or `Dockerfile` change; needed before any `dev` command) | `docker compose build` |
| Run the app | `docker compose run --build --rm cli` |
| Start / stop the server alone | `docker compose up -d --build --wait mcp_server` / `docker compose down` |
| All tests, live included | `docker compose run --rm dev uv run pytest` |
| All tests except live (no Claude calls; what CI and the hooks run) | `docker compose run --rm dev uv run pytest -m "not live"` |
| Only the live tests | `docker compose run --rm dev uv run pytest -m live` |
| One test | `docker compose run --rm dev uv run pytest tests/path/test_file.py::test_name` |
| Coverage report, as CI runs it (80% floor) | `docker compose run --rm dev uv run pytest -m "not live" --cov --cov-report=term-missing` |
| HTML coverage report | `docker compose run --rm dev uv run pytest -m "not live" --cov --cov-report=html`, then open `htmlcov/index.html` |
| Lint + fix / format | `docker compose run --rm dev uv run ruff check --fix .` / `docker compose run --rm dev uv run ruff format .` |
| Shell in the container | `docker compose run --rm dev bash` |
| Smoke client (server running) | `docker compose run --rm dev uv run python -m claims_mcp.host.gateways.smoke_client` |
| One request, no prompts (server running) | `docker compose run --rm dev uv run python -m claims_mcp.host.agent.run_demo [employee E004 "three monitors"]` |
| Check the LLM wiring | `docker compose run --rm dev uv run python -m claims_mcp.host.llm.llm_smoke` |

To inspect the server by hand: `npx @modelcontextprotocol/inspector`, transport **Streamable HTTP**, URL `http://localhost:8000/mcp`.

## When to rebuild

| Service | Runs | Rebuild needed |
|---------|------|----------------|
| `dev` | your repo, mounted at `/app` | Only the first time, and after `pyproject.toml`, `uv.lock` or `Dockerfile` change (`docker compose build`). Code, tests, data and `.env` edits show up on the next run. |
| `mcp_server`, `cli` | the code copied into the image | After any code edit; `--build` in their commands does it, and only changed layers rebuild. |

All three share one image (the [`Dockerfile`](Dockerfile)'s `dev` stage), so any build updates all of them. Dependencies live in the image at `/opt/venv`, outside the mount, which is why a dependency change needs a rebuild even for `dev`. `.env` is read when a container starts, never baked in.

The server's `data/` is the named volume `claims_data`, seeded from the image's two JSON files. Escalations and data edits persist until `docker compose down -v`; edits to `data/*.json` reach it only after a rebuild and `down -v`. [`compose.yaml`](compose.yaml) and the Dockerfile are commented for the details.

**Adding a dependency:** `uv add <package>` (dev-only: `uv add --dev <package>`), then `docker compose build`; commit both `pyproject.toml` and `uv.lock`.

## How the agent works

The host agent (`src/claims_mcp/host/`) keeps one shared `AgentState`; each phase is its own model call with its own system prompt and sees only a view of that state.

- **Plan** (once): SELECT picks the server's scenario template (MCP prompt) that fits the request; with no fit, WRITE drafts a plan from the tool descriptions.
- **ReAct loop**: THINK chooses the next action or finishes with a decision (it is the only phase that routes), ACT makes that one tool call, OBSERVE states what the result establishes. It stops when THINK finishes or after `CLAIMS_MCP_MAX_REACT_STEPS` cycles.
- **Reflection** (once): three code checks (a known rule ID, an escalation that was really filed, a reply that names the requester), then CRITIQUE compares the draft with every tool result; REVISE runs only if the critique fails. Its result is final.

Rule IDs (POL / ELG / ESC / DEN) and the acceptance scenarios are in [`docs/requirements.md`](docs/requirements.md).

## Configuration

Settings come from environment variables, or `.env` in the repo root (`src/claims_mcp/settings.py`). All are optional except the Foundry pair; see [`.env.example`](.env.example).

| Variable | Default | Purpose |
|----------|---------|---------|
| `CLAIMS_MCP_EMPLOYEES_FILE` | `data/employees.json` | Employee records read by the backend |
| `CLAIMS_MCP_POLICIES_FILE` | `data/policies.json` | Role policies (what each role may hold, how often) |
| `CLAIMS_MCP_ESCALATIONS_FILE` | `data/escalations.json` | Escalations saved by `flag_for_human_review` (gitignored) |
| `CLAIMS_MCP_SERVER_HOST` | `127.0.0.1` | Interface the server listens on (compose sets `0.0.0.0`) |
| `CLAIMS_MCP_SERVER_PORT` | `8000` | Port the server listens on |
| `CLAIMS_MCP_SERVER_URL` | `http://localhost:8000/mcp` | Where clients connect (compose's `dev` and `cli` use `http://mcp_server:8000/mcp`) |
| `CLAIMS_MCP_FOUNDRY_RESOURCE` | (none) | Azure Foundry resource hosting Claude |
| `CLAIMS_MCP_FOUNDRY_API_KEY` | (none) | API key for that resource; `.env` only |
| `CLAIMS_MCP_MODEL_DEPLOYMENT` | `claude-opus-5-5-fast` | Foundry deployment the agent calls |
| `CLAIMS_MCP_MODEL_EFFORT` | `medium` | How much the model thinks (`low` … `max`) |
| `CLAIMS_MCP_MAX_REACT_STEPS` | `5` | Most THINK → ACT → OBSERVE cycles before the agent stops |
| `CLAIMS_MCP_SHOW_TRACE` | `true` | `true` prints the whole run; `false` only the final decision |

Paths are relative to the working directory: the repo root on the host, `/app` in Docker.

## Tests and CI

- Tests live in `tests/`, mirroring `src/`, and follow TDD. Coverage (line and branch) is off by default; `--cov` turns it on, and then it must stay at 80% or more.
- **Live tests** (`tests/live/`) run the 4 evidence scenarios through the real agent with real Claude, about a minute, over their own data in `tests/live/data/`, and compare each decision with `tests/live/expected_outcomes.json` by exact values only. They run by default, are skipped without the Foundry settings, and are left out with `-m "not live"`.
- **CI** ([`ci.yml`](.github/workflows/ci.yml), on pull requests) builds the image and runs ruff and `pytest -m "not live" --cov` in it, so the coverage floor is enforced there. [`claude-review.yml`](.github/workflows/claude-review.yml) has Claude review each PR; it needs the Claude GitHub App and an `ANTHROPIC_API_KEY` repository secret (`/install-github-app` in Claude Code sets up both).

**Without Docker:** `uv sync`, then the same commands without `docker compose run --rm dev`; run the server with `uv run python -m claims_mcp.mcp_server.server` and the CLI with `uv run claims-mcp` in a second terminal.

## Project layout

```
src/claims_mcp/
  settings.py       configuration from CLAIMS_MCP_* environment variables
  backend/          business domain, no MCP: models/, repositories/ (base/ + json/), services/
  mcp_server/       MCP server exposing backend services as tools and prompts
  host/             the agent: agent/ (cli, run_request, run_agent, run_demo, trace printer),
                    llm/, gateways/, state/, plan/, react/, reflect/; reaches the backend only via MCP
data/               seed data (employees.json, policies.json)
docs/               requirements and policy rules
tests/              unit tests mirroring src/; fakes/ test doubles; live/ real-Claude scenarios
Dockerfile          image (base → dev)
compose.yaml        dev, mcp_server and cli services
.github/workflows/  CI and Claude PR review
```
