# PyHarness

**Version 1.0** · [Türkçe](README.md) · English · Apache-2.0

A **plugin-based, multi-user agent server with a web UI**, written for Python 3.12. It adds tools, permissions, subagents, projects and live monitoring to a model — an OpenAI-compatible service, OpenAI Responses, or the local **Claude Code CLI**. There is no front-end build step and no CDN; it installs from pip packages only, so it works in air-gapped environments.

![PyHarness home screen](docs/images/i18n-en.png)

## Highlights

- **Agent loop:** model ↔ tool loop with live streaming (text and reasoning), cancellation and steering while it runs. Tools: `bash`, file read/write/edit/search, web search, MCP, skills.
- **Permission modes and approval cards:** *Full access · Ask · Read-only*, per session. Access outside the working directory only with approval and only for that session. Optional OS sandbox (bubblewrap / Seatbelt).
- **Multi-user:** roles, separate sessions and working directories, per-user MCP servers and skills.
- **Models:** `/chat/completions`, OpenAI `/responses` and **Claude Code CLI**; per-session reasoning level; provider management from the admin UI.
- **Subagents and Projects:** parallel subagents, defined profiles, orchestrated projects (3D task scene, token meter).
- **Monitoring:** a timeline of every model and tool call with tokens, time to first token, approval decisions and the exact request sent to the model.
- **Scheduled tasks, external API and CLI:** cron or one-time tasks; a `/v1` API; `python -m harness claude`.
- **Rich chat:** Markdown, highlighted code and diffs, mermaid, images/video; pdf, docx, pptx, xlsx and html viewers.
- **English / Turkish:** the UI, the command line and the generated config work in both languages.
- **Everything is a plugin:** plugins and bundles switch on and off live; add your own as a pip package.

## Quick start

```bash
git clone <repo-url> pyharness && cd pyharness
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt

.venv/bin/python -m harness --data ./data init     # data directory + first administrator
# define your model service in ./data/config.yaml (llm.providers) and pass the key via an environment variable:
export HARNESS_LLM_API_KEY='...'
.venv/bin/python -m harness --data ./data serve    # http://127.0.0.1:8700
```

**Windows:** use `.venv\Scripts\python` and install Git for Windows for the `bash` tool (Git Bash). There is no OS sandbox on Windows; `bash` commands are checked by the path guard only ([details, in Turkish](docs/installation.md#windowsta-çalıştırma)).

To try it without a real model: `python scripts/mock_llm.py --port 8001`, then set `base_url: http://127.0.0.1:8001/v1` in the config. The server binds to `127.0.0.1` by default; read [docs/security.md](docs/security.md#ağa-açarken) before exposing it to a network. See [`config.example.yaml`](config.example.yaml) for a commented configuration.

To use Claude Code as a model, add a provider with `api: claudecode` and pick `claudecode/sonnet` from the model menu:

```yaml
llm:
  providers:
    - id: claudecode
      api: claudecode
      models: [default, sonnet, opus, haiku]
```

## Language

The interface language is chosen with the **EN / TR** button at the bottom left (the first visit follows the browser language; anything other than Turkish shows English). The command line follows `HARNESS_LANG=en|tr` (or `LANG`). Your own content — session titles, subagent and skill names, model output — is never translated. Details (in Turkish): [docs/i18n.md](docs/i18n.md).

## Documentation

The detailed documentation under [`docs/`](docs/README.md) is currently **in Turkish** (topic pages with screenshots: installation, configuration, models, Claude Code, subagents, projects, scheduler, MCP, skills, permissions, security, API, architecture, plugins). Quick pointers for English readers:

| You want to… | Read |
|---|---|
| Install and configure | [`config.example.yaml`](config.example.yaml) (commented, English) · `python -m harness --help` |
| Understand the security model | [SECURITY.md](SECURITY.md) · [docs/security.md](docs/security.md) |
| Use the external API | [docs/api.md](docs/api.md) (request/response tables and `curl` examples are language-neutral) |
| Drive Claude Code | the English `claude-code` skill shipped in [`harness/builtin_skills/claude-code/`](harness/builtin_skills/claude-code/SKILL.md) |
| Write a plugin | [examples/harness-hello](examples/harness-hello) · [docs/plugins.md](docs/plugins.md) |
| Contribute | [CONTRIBUTING.md](CONTRIBUTING.md) |

## Tests

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
```

## Security in one paragraph

PyHarness lets agents run commands and write files. The defaults are conservative (local-only binding, "Ask" mode, path guard), but **a real boundary needs the OS sandbox (`sandbox.mode: auto`) and a dedicated unprivileged system user**. The Claude Code provider runs outside the harness sandbox. See [docs/security.md](docs/security.md).

## License

[Apache License 2.0](LICENSE). Third-party front-end libraries are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
