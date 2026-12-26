# MCP server

`python -m promptsuite_telemetry mcp` speaks MCP over stdio and reads the same local database. Register it in your MCP client as a command server, for example:

```json
{ "mcpServers": { "promptsuite-telemetry": { "command": "/abs/path/to/python", "args": ["-E", "-P", "-m", "promptsuite_telemetry", "mcp"] } } }
```

`-E -P` keep the folder the client starts in off the module path. On Python 3.10 use `"-I"` in their place (virtual environment installs). An entry you added before 6.7.6 has to be changed by hand.

| Tool | Returns |
| --- | --- |
| `daily_usage` (`days`) | Prompts, total, input and output tokens and Copilot AI units per local-time day |
| `turn_summary` (`limit`, `include_preview`) | Recent prompts with tokens, AI units, latency and call counts; previews are opt-in |

Request lines are capped at 1 MB; longer lines get a JSON-RPC `-32600` error. Set `PROMPTSUITE_TELEMETRY_MCP_NO_PREVIEWS=1` to refuse `include_preview=true` for this server.
| `tool_stats` | Recorded tool calls and prompts per client |
| `waste_report` (`days`, `limit`) | Same data as `python -m promptsuite_telemetry waste` |
| `anomaly_alerts` (`days`, `baseline_days`, `factor`) | Same data as `python -m promptsuite_telemetry alerts` |
| `pr_summary` (`repo`, `branch`, `days`) | Same data as `pr-summary`, plus its Markdown and trailer text |
| `record_feedback` (`prompt_id`, `score` 1-5, `note`) | The only write: stores a rating on a prompt |

Query results are capped at 200 rows, and `daily_usage` uses the same local-time days and window as `stats`. Before answering, the read tools import any new Copilot telemetry (at most every 5 seconds, with a 1 second budget and a 2 MiB read cap per export file). If a bounded read ends inside a JSONL record, that record is skipped through its next newline across later syncs and logged so following records can import. Invalid arguments come back as tool errors (`isError`) so the client can correct them.
