# mmlab error codes

Every error prints a code, what happened, and a `fix:` line. Codes are stable.

| Code | Meaning | Fix |
|---|---|---|
| MM-REC-001 | Feed reconnects exhausted; session finalized with `status: failed` | Check network access to `advanced-trade-ws.coinbase.com`, then record again |
| MM-REC-002 | Session directory already exists | Choose another `--out` or remove the old session |
| MM-SES-001 | Not a session directory, or `meta.json` unreadable | Point at a directory made by `mmlab record` |
| MM-SES-002 | Session `schema_version` not supported by this build | Upgrade mmlab, or re-record |
| MM-SES-003 | Truncated or corrupt message stream | The recording was cut off mid-write; the records before the error are still valid |

CLI exit codes: `0` ok · `1` runtime failure · `2` usage error · `3` interrupted (session saved with `status: interrupted`).
