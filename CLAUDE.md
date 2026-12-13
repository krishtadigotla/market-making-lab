# proj1 — Market-Making Lab

## Testing

- Run: `python3 -m pytest` (tests live in `tests/`)
- gstack:verify: python3 -m pytest
- Test observable behavior and invariants (PnL identity, inventory limit, order-book priority), not internals.
- When fixing a bug, add a regression test that fails before the fix.
- Never commit code that makes existing tests fail.
