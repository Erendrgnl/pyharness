# Configuring the Claude Code provider

## Prerequisites

- The `claude` CLI is installed on the **server machine** and runs as the same OS user as PyHarness
  (`claude --version`). Anthropic's installer or `npm i -g @anthropic-ai/claude-code` both work.
- The server can reach the Anthropic API (or the gateway you configure for Claude Code). This provider does not work in
  an air-gapped deployment.
- Authentication, one of:
  - **API key**: set `api_key` / `api_key_env` on the provider (exported to the CLI as `ANTHROPIC_API_KEY`), or
  - **Claude Code's own login** (`claude auth login` as the server's OS user). Leave `api_key` empty.
  Check the terms that apply to your plan before sharing one login among several PyHarness users; for multi-user
  servers an API key is the safer default.

## `config.yaml`

```yaml
llm:
  providers:
  - id: claudecode
    api: claudecode            # runs `claude -p`; base_url is not needed
    models: [default, sonnet, opus, haiku]   # passed to `claude --model`; "default" omits the flag
    # api_key_env: ANTHROPIC_API_KEY         # optional; otherwise the CLI's own login is used
    # cli_command: /usr/local/bin/claude     # full path if `claude` is not on the server's PATH
    # cli_args: ["--append-system-prompt", "Answer in Turkish."]   # extra flags for every call
    # cli_env: {HTTPS_PROXY: "http://proxy:3128"}                  # extra environment for the CLI
    # timeout: 1800                          # seconds per turn (default 600)
    # allow_bypass: false                    # true: Full access = bypassPermissions (no prompts, no confinement)
    # restricted: false                      # true: `claude --restricted` (see permissions-and-security.md)
    # bridge_url: http://127.0.0.1:8700      # address Claude Code uses to reach the approval bridge
  default: openai/gpt-6-luna               # keep your usual default model
```

Config changes made in the admin UI (Model management) apply live; edits to the file need a restart only for
Python/plugin changes. The `claudecode` plugin (approval bridge + this skill) is enabled by default and can be toggled in
the plugin manager. If it is disabled, `ask` mode cannot show approval cards.

Model names are whatever `claude --model` accepts: aliases (`sonnet`, `opus`, `haiku`) or full ids
(`claude-sonnet-5-5`). Aliases follow the CLI's own mapping.

## Flags PyHarness adds to every call

```
claude -p --output-format stream-json --verbose --include-partial-messages
       [--model M] [--effort E] [--restricted]
       --session-id <uuid> | --resume <uuid>
       <permission flags for the access mode>
       <your cli_args>
```

The prompt is written to the process's **stdin**, so prompt text can never be mistaken for a flag. Calls without an
agent (for example a connection test in Model management) run with `--no-session-persistence --tools ""`.

## Things worth setting

| Goal | Setting |
|---|---|
| Different gateway (Bedrock, Vertex, proxy) | `cli_env` with the variables Claude Code documents for it |
| Fixed house style or language | `cli_args: ["--append-system-prompt", "..."]` |
| Ignore the server user's personal `~/.claude` settings | `cli_args: ["--setting-sources", "project"]` or `restricted: true` |
| Longer tasks | raise `timeout` (and the caller's `--timeout` for the CLI) |
| PyHarness behind TLS or a different bind address | `bridge_url` pointing at an address the local `claude` process can reach, such as `http://127.0.0.1:<port>` |

## Verifying the setup

1. `claude -p "say ok"` as the server's OS user works.
2. Model management → test the `claudecode` provider (plain call, no tools) answers.
3. A chat in **Read-only** mode: "list the files in this folder" streams `▸ Glob…` or `▸ Bash…` lines.
4. A chat in **Ask** mode: "create a file hello.txt" shows an approval card.
