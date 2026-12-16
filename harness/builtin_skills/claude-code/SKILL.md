---
name: claude-code
description: >-
  How to use Claude Code as a selectable model in PyHarness (provider `api: claudecode`, model `claudecode/<opus|sonnet|haiku>`) and how to send it requests from the terminal with `python -m harness claude`. Use when the user wants to run a task with Claude Code, delegate work to it, configure or secure the provider, understand its permission modes and approval cards, or debug a failing Claude Code turn.
---

# Using Claude Code in PyHarness

PyHarness can run the local **Claude Code CLI** (`claude`) as if it were a chat model. Pick `claudecode/sonnet` (or
`opus`, `haiku`, `default`) in the model menu, send a message, and Claude Code does the work in the user's workspace
while PyHarness provides the web UI, session history, permission prompts and monitoring.

Read this file first. Details live in `references/`:

| File | Read it when |
|---|---|
| `references/configuration.md` | You are setting up or changing the provider (`config.yaml`, authentication, flags) |
| `references/cli.md` | You are scripting requests with `python -m harness claude` or the `/v1` API |
| `references/permissions-and-security.md` | You need to choose a permission mode, explain approval cards, or review the security model |
| `references/troubleshooting.md` | A turn fails, hangs, loses its session, or approvals never appear |

## 1. Mental model

Claude Code is **an agent, not a completion endpoint**. This changes how it behaves compared with other models:

- **It runs its own tool loop.** Bash, Read, Edit, Write, Grep, Glob, WebSearch, WebFetch, sub-agents and any MCP servers
  configured for Claude Code on the server are executed by Claude Code itself, not by PyHarness.
- **PyHarness tools are not available to it.** `web_search`, `decide`, `present_file`, PyHarness MCP servers, PyHarness
  skills and scheduled-task tools are invisible to Claude Code. Use another model if the task needs them.
- **One PyHarness session = one Claude Code session.** The Claude session id is derived deterministically from the
  PyHarness session id; follow-up messages `--resume` it, so Claude Code keeps its own context, memory and compaction.
  PyHarness context compression is therefore never applied to these sessions.
- **The working directory is the user's PyHarness workspace** (the same folder the other agents use).
- **What you see in the chat:** streamed answer text, Claude's thinking and one line per tool call in the reasoning box
  (`▸ Bash: ls -la`, `▸ Edit: src/app.py`, `  ↳ error: …`), token usage and the cost in the monitoring tab.
- **Tool names and results are not stored as PyHarness `tool/result` events.** The audit trail for Claude Code's own
  tool use is the reasoning log plus the approval decisions recorded in the monitoring tab.

## 2. Quick start (web UI)

1. Make sure the provider exists (see `references/configuration.md`) and the server was restarted after editing
   `config.yaml`. Verify with: model menu → `claudecode/sonnet` is listed.
2. Open a chat (or the home screen), choose **model** `claudecode/sonnet`, choose an **access mode** and optionally a
   **reasoning level**.
3. Send the task. Example prompts that work well:
   - "Read the repository, find why `test_checkout` fails, fix it and run the tests."
   - "Review the uncommitted changes and list real bugs only."
   - "Refactor `utils/dates.py` to remove the duplicated parsing code. Show a diff when done."
4. When a card appears (**Claude Code: Bash**, **Claude Code: Edit**, …) review the exact input and choose
   *Allow*, *Allow for this session* or *Deny*. Claude Code continues with the verdict.
5. Press **Stop** to cancel: the `claude` process is killed. Send another message to continue the same conversation.

### Access modes

| PyHarness mode | What Claude Code receives | Typical use |
|---|---|---|
| **Read-only** | Only `Read, Grep, Glob, WebSearch, WebFetch`; everything else is denied without asking | Code review, exploration, questions |
| **Ask** | Normal Claude Code permission rules; every action that would prompt becomes an approval card | Day-to-day work with oversight |
| **Full access** | `bypassPermissions` **only if** the provider sets `allow_bypass: true`; otherwise `acceptEdits` (file edits inside the workspace are automatic, everything else still asks) | Trusted automation on a trusted server |

Non-interactive sessions (API keys, the CLI, scheduled tasks, sub-agents) cannot answer cards. In `ask` mode, anything
that needs approval is **denied** with a message explaining why. For unattended work use `read-only`, or `auto` with
`allow_bypass: true` on a server you control.

### Reasoning level

The selector next to the model maps to Claude Code's `--effort`: `low`, `medium`, `high`, `xhigh`, `max`.
`none`, `minimal` and "default" omit the flag, so Claude Code uses its own default. Raise the level for hard debugging
or design work; keep it low for mechanical edits.

## 3. Quick start (terminal)

```bash
export HARNESS_URL=http://127.0.0.1:8700
export HARNESS_API_KEY=hk_...          # python -m harness apikey new claude-cli --user alice --mode read-only

python -m harness claude "Summarise the architecture of this repository"
python -m harness claude --mode auto --effort high "Fix the failing tests and explain what you changed"
git diff | python -m harness claude --stdin "Review this diff for bugs"
python -m harness claude --session 8f268722bc184b0d "Now add a regression test"
python -m harness claude --json "List the TODO comments" > result.json
```

The answer streams to **stdout**; tool lines and thinking go to **stderr** (silence with `--quiet`); the session id is
printed to stderr at the end, so `2>/dev/null` gives clean output for pipes. Exit codes: `0` success, `1` the run
failed or was interrupted, `2` usage error, `3` connection or authorization error. Full reference:
`references/cli.md`.

The same requests appear in the web UI session list (origin `api`), so a person can open the session and follow along.

## 4. Delegating from another model

A different model (for example a GPT model) can hand work to Claude Code through a **defined sub-agent**:

1. In *Sub-agents*, create a profile (for example `claude-coder`) whose **model** is `claudecode/opus` and whose
   instructions describe when to use it ("Implements and tests code changes in the workspace. Give it a complete,
   self-contained task description and the expected outcome.").
2. The main agent calls `spawn_agents` with that profile. The sub-agent's progress is visible in the side panel.

Sub-agent sessions are non-interactive, so approvals cannot be answered. Give the profile a provider with
`allow_bypass: true` only if you accept that Claude Code then runs without prompts; otherwise it can edit files in the
workspace (`acceptEdits`) but will be denied anything else. Always write a self-contained brief: Claude Code does not
see the parent conversation, only the task text it receives.

## 5. Writing good requests for Claude Code

- State the **goal and the done-condition** ("tests in `tests/api` pass", "no behaviour change").
- Name the **files or directories** that matter; Claude Code explores on its own, but pointers save time and cost.
- Say what **must not** change (public interfaces, generated files, lockfiles).
- Ask for a **short final report**: what changed, what was verified, what remains. That final message is what PyHarness
  stores as the answer.
- Split unrelated tasks into separate sessions; one session carries one conversation context.

## 6. Operating rules for agents using this skill

- Never put API keys, tokens or passwords into prompts sent to Claude Code; the prompt is stored in the session log.
- Prefer `read-only` for analysis. Escalate to `ask`, then `auto`, only when the task needs it.
- Do not claim that PyHarness's `path_guard` or sandbox restricts Claude Code's own tools. They do not
  (see `references/permissions-and-security.md`); use the provider's `restricted: true` for a real file boundary.
- If a turn fails, report the error text verbatim and consult `references/troubleshooting.md` before retrying.
