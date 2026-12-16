# `python -m harness claude` and the `/v1` API

The command is a thin client of the running server's `POST /v1/runs` (SSE). Nothing runs locally except HTTP.

```
python -m harness claude [PROMPT ...] [options]
```

| Option | Default | Meaning |
|---|---|---|
| `PROMPT` | stdin if empty or `-` | Request text. Multiple words are joined with spaces |
| `--stdin` | off | Also append stdin to the prompt (for `git diff \| …`) |
| `--url` | `$HARNESS_URL` or `http://127.0.0.1:8700` | Server address |
| `--key` | `$HARNESS_API_KEY` | API key. Prefer the environment variable: command lines are visible in `ps` |
| `--model` | `$HARNESS_CLAUDE_MODEL` or `claudecode/sonnet` | Any configured model reference |
| `--mode` | the key's mode | `read-only`, `ask`, `auto`. Cannot exceed the key's mode |
| `--effort` | provider default | `low`, `medium`, `high`, `xhigh`, `max` (new sessions only) |
| `--session` | new session | Continue an existing session id |
| `--timeout` | 900 | Seconds the server waits for the turn |
| `--quiet` | off | Do not print tool and thinking lines to stderr |
| `--json` | off | Wait and print the final JSON (`session_id`, `status`, `output`, `error`) instead of streaming |

Create a key (shown once) and paste the printed lines into `config.yaml` under `api_keys`; the file is re-read live:

```bash
python -m harness --data ./data_f apikey new claude-cli --user alice --mode read-only
```

The key acts as that user and its `mode` is an **upper bound**. API sessions are non-interactive: in `ask` mode any
action needing approval is denied. `auto` with the provider setting `allow_bypass: true` runs unattended.

## Output conventions

- stdout: the answer text only. stderr: tool lines (dim on a terminal), errors, `session: <id>`.
- Exit codes: `0` success; `1` run failed, cancelled or interrupted (Ctrl-C does not stop the server-side turn: use
  `POST /v1/sessions/<id>/cancel`); `2` usage error (missing key or prompt); `3` connection, HTTP or authorization error.

## Recipes

```bash
# Review staged changes, read-only, keep stdout clean
git diff --cached | python -m harness claude --stdin --mode read-only --quiet "Review for correctness bugs only" 2>/dev/null

# Multi-step work in one conversation
SID=$(python -m harness claude --json --mode auto "Add input validation to signup()" | python -c 'import sys,json; print(json.load(sys.stdin)["session_id"])')
python -m harness claude --session "$SID" --mode auto "Now write tests for the new validation"

# CI: fail the job if Claude Code reports an error
python -m harness claude --mode read-only --timeout 600 "Check that docs/ matches the CLI flags" || exit 1
```

## Raw API equivalent

```bash
curl -N http://127.0.0.1:8700/v1/runs -H "Authorization: Bearer $HARNESS_API_KEY" -H "Content-Type: application/json" \
  -d '{"prompt":"Summarise README.md","model":"claudecode/sonnet","mode":"read-only","effort":"low","stream":true}'
# event: session | delta ({"type":"text"|"reasoning","text":…}) | event | end ({"status","output","error"})
```

Other endpoints: `GET /v1/models`, `GET /v1/sessions/{id}?since=N`, `POST /v1/sessions/{id}/messages` (queue a message),
`POST /v1/sessions/{id}/cancel`.
