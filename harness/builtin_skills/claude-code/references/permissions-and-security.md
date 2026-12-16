# Permissions and security

## How PyHarness modes map to Claude Code

| PyHarness mode | `claude` flags | Who decides |
|---|---|---|
| Read-only | `--permission-mode dontAsk --tools Read,Grep,Glob,WebSearch,WebFetch --allowedTools …same…` | Nobody asks; everything else is unavailable |
| Ask | `--permission-mode manual --permission-prompt-tool mcp__harness__approve --mcp-config <bridge>` | The user, through approval cards |
| Full access, `allow_bypass: false` (default) | `--permission-mode acceptEdits` + the same prompt tool | Edits are automatic; other actions need a card |
| Full access, `allow_bypass: true` | `--permission-mode bypassPermissions` | Nobody. Claude Code can run any command and touch any path the OS user can |
| any mode with `restricted: true` | adds `--restricted`; bypass is never used | Claude Code's own confinement (see below) |

## The approval bridge

For `ask` and `acceptEdits`, PyHarness gives each running turn a one-time URL
`/mcp/claudecode/<token>` and registers it as an MCP server named `harness`. When Claude Code would prompt it calls the
tool `approve({tool_name, input, tool_use_id})`. PyHarness shows a card **"Claude Code: <tool>"** with the exact input
and answers with `{"behavior":"allow"|"deny", …}`.

- *Allow for this session* remembers the **tool name** (for example `Bash`) for the rest of the session, not the command.
  Use *Allow* when each command matters.
- Cards time out after `agent.approval_timeout_s` and count as a denial.
- The token exists only while the turn runs and is never written to the session log. The endpoint is reachable by anything
  that can reach the server port and knows the token, so keep the port off untrusted networks.
- Decisions are recorded with the session; the monitoring tab shows them.

## What PyHarness does **not** enforce for Claude Code

- `path_guard` and `sandbox.mode` only inspect PyHarness's own `bash` and file tools. Claude Code's Bash and file tools
  are separate processes. With sandbox mode `none`, a Claude Code `Bash` call is limited only by the OS user's rights.
- Workspace-outside access grants ("Folders" in the chat header) do not apply.
- Claude Code reads the server user's `~/.claude` settings, hooks, MCP servers and `CLAUDE.md` files unless you restrict
  it. Hooks and MCP servers there run with the server's privileges.

Treat the `claudecode` provider as **admin-grade access to the server account**. On shared servers:

1. Keep `allow_bypass: false`.
2. Consider `restricted: true`. It removes command-running tools, ignores user/project settings files, starts no plugin
   language servers and confines file tools to the working directories. It also removes `WebFetch` unless re-added with
   `--tools` in `cli_args`. Claude Code becomes a code reader/editor rather than a shell user.
3. Run the server as a dedicated low-privilege OS user, ideally in a container, with only the workspaces mounted.
4. Remember every PyHarness user who can pick the model can use the provider's login or API key and spend its budget.
   Limit who sees the model by only configuring the provider on instances meant for trusted users.

## Data handling

Prompts, file contents Claude Code reads, and tool output are sent to Anthropic's API (or your configured gateway).
Do not use the provider for material that must not leave your network.
