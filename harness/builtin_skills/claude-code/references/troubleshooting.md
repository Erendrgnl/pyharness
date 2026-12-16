# Troubleshooting

| Symptom | Likely cause | What to do |
|---|---|---|
| `Claude Code komutu bulunamadı: 'claude'` | The server's PATH differs from your shell's (service, launchd, systemd) | Set `cli_command` to the absolute path (`which claude`) |
| `Claude Code hata döndürdü: … authentication / API key …` | No login or key for the OS user running PyHarness | Run `claude auth login` as that user, or set `api_key_env` / `api_key` on the provider |
| `Claude Code sonuç döndürmeden bitti (çıkış kodu N): …` | CLI crashed, unsupported flag (old version), network or proxy problem | Run the same flags by hand; upgrade the CLI; check `cli_env` proxy variables. The message ends with the CLI's stderr tail |
| `… 600 sn içinde bitmedi` | Long task or stuck tool | Raise provider `timeout`; split the task; press Stop and ask for a smaller step |
| Ask mode: no approval card, action silently denied | Session is non-interactive (API, CLI, sub-agent, schedule), the `claudecode` plugin is disabled, or the bridge URL is unreachable | Use the web UI for ask mode; enable the plugin; set `bridge_url`; for unattended work use `read-only` or `allow_bypass: true` with `auto` |
| Denial text: "onay gerekiyor ama oturum etkileşimsiz" | Same as above | Same as above |
| Bridge unreachable with `trusted_hosts` set | The host check rejects the `127.0.0.1:<port>` Host header | Add `127.0.0.1:<port>` to `server.trusted_hosts` or set `bridge_url` to an allowed address |
| Claude forgot earlier context | Session was reset on the Claude side (cleaned `~/.claude/projects`, different OS user or home) | PyHarness re-creates it with the same id; restate the key context in the next message |
| `session … already in use` / `No conversation found` | A previous turn died mid-way | PyHarness retries once with the other flag automatically; if it persists send the message again |
| Reasoning box is long | Tool lines are appended to the reasoning log by design | Use `--quiet` in the CLI; the final answer is kept separately |
| Effort selector has no effect | Level `none`/`minimal` is not a Claude Code level | Choose `low` … `max` |
| Wrong model answers | The model menu entry is a different provider | Check the header shows `claudecode/<name>`; the monitoring tab shows the resolved model id |
| CLI exit code 3 | Wrong `--url`, server down, invalid key, or key mode too low | `curl $HARNESS_URL/v1/models -H "Authorization: Bearer $HARNESS_API_KEY"` to separate the cases |

## Useful checks

```bash
claude --version
claude -p "say ok" --output-format json          # as the server's OS user
curl -s $HARNESS_URL/v1/models -H "Authorization: Bearer $HARNESS_API_KEY"
python -m harness claude --json --mode read-only "reply with the single word pong"
```

Run the server with `-v` to log the plugin's activity (`harness.claudecode`). The exact request that produced a turn
(model, mode, effort) is visible in the monitoring tab.
