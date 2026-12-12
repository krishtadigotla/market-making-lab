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

| Code | Meaning | Fix |
|---|---|---|
| MM-BOOK-002 | A price or size has more decimals than `config/products.toml` allows | Check the product's increments and update `config/products.toml` |
| MM-BOOK-003 | No fixed-point scale for a product | Add the product to `config/products.toml` |
| MM-API-001 | Unknown session id on `/api/stream` | Pick an id from `GET /api/sessions` |
| MM-API-002 | Live mode refused: the host is replay-only (`--demo`), the page is not on localhost (foreign `Origin`), or the product is not in `config/products.toml` | Replay a recording with `?session=<id>`, open the Terminal from localhost, or pick a listed product (e.g. ETH-USD) |
| MM-API-003 | Bad control frame: not a JSON object, unknown action, bad `speed`/`seek` value, `kill`/`resume` on a stream without the bot, `resume` without `confirm: true`, a replay-only action on live, or a live control before the feed is up | Replay: `{"type":"control","action":"play"|"pause"|"speed"|"seek",...}`; bot: `{"type":"control","action":"kill"}` or `{"type":"control","action":"resume","confirm":true}` |
| MM-API-004 | `mmlab serve` asked to bind a non-local address | Keep `127.0.0.1`, or pass `--allow-remote` |
| MM-API-005 | A stream control that is reserved but not implemented yet (`order`, `cancel`, `cancel_all`, `params`) | Wait for the paper-ticket milestone; see stream format v1.1 |
| MM-API-006 | A live client fell more than 20,000 frames behind and was dropped (so one slow tab never slows the live bot) | Reconnect; the stream resumes from the current state |
| MM-API-007 | The live engine hit an unexpected error and stopped (the recording so far is kept and finalized) | Reconnect to start a new live session; report the message |
| MM-BOT-001 | Missing or invalid bot parameter (`config/bot.toml` section, value, or a `risk_tier` not in the fee table) | Fix `config/bot.toml` or the override |
| MM-SES-004 | Asked to index a session that is still recording | Wait for the recording to finish |

Web terminal (client-side) codes, shown in the event log:

| Code | Meaning | Fix |
|---|---|---|
| MM-UI-001 | A stream frame was not JSON | Check that `mmlab serve` and the web build are the same version |
| MM-UI-002 | A stream frame has an unsupported format version (`v` is not 1) | Use a web build that speaks stream format v1 |
