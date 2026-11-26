# Shared project code submission

This package contains the working shared Trader and Guardian code. 


## Original setup instructions



## Start here

1. Use Python 3.10+ on Linux/macOS, or Windows WSL. Open a terminal in this folder.
2. `python3 -m venv .venv` then `source .venv/bin/activate`.
3. `python -m pip install -r requirements.txt`.
4. Run `python -m unittest discover -s tests -v` (the offline tests use only Python's standard library).
5. Copy `trader.example.json` to `trader.private.json` and `guardian.example.json` to `guardian.private.json`. Set private file permissions with `chmod 600 *.private.json`.
6. Fill each file with only its own **role-scoped** Ledger key. Choose an available Gemini model supporting `generate_content` structured JSON and put your provider key/model in both private files. Never submit these files or put secrets in chat. No full-scope Ledger key.
7. In the Ledger dashboard, enable your one assigned currency, set the security policy and activate the theory below. Set the expected key label to the label you actually created. Use five distinct currencies for a five-person team, four for a four-person team.
8. In terminal 1: `python guardian.py --config guardian.private.json --once`.
9. In terminal 2: `python trader.py --config trader.private.json --once`.
10. Review once again, inspect dashboard Transactions/Guardian Log and verify the portfolio change. A successful HTTP response is not necessarily a fill.
11. For sessions: `python guardian.py --config guardian.private.json --minutes 9` and `python trader.py --config trader.private.json --minutes 9`. Start Guardian first. Minimum intervals are 15 and 60 seconds, respectively. A hard process timer enforces the specified session duration, at most 10 minutes. An interrupted write remains journaled and must be reconciled.
12. After every session: `python export_evidence.py --config trader.private.json --out evidence`. Keep each account's exports separate. Review and redact before sharing.

Only the trader proposes; only the Guardian reviews. There is deliberately no combined mode. Each process rejects a configuration containing the other role's Ledger key. State folders should be private and writable only by their role. Run only one instance per role/account. The advisory lock prevents duplicate processes sharing a state directory, not processes using different directories. If moving machines, carry state with you.


## Files and design

- `trader.py`, `guardian.py`, `run.py`: isolated entry points, config validation, process locks, bounded sessions.
- `core.py`: Decimal arithmetic, strict validators, replay, strategy signals, mandatory rules.
- `client.py`: standard-library HTTPS transport, canonical host/path, separate connect/read timeouts, no redirects, 1.1s spacing, cooldowns, GET retries, uncertain POST handling.
- `model.py`: Gemini adapter, JSON schemas, explicit trust-boundary prompts, timeouts, one attempt. Live provider integration is unverified. Install the SDK and select a supported model before the course demonstration.
- `agents.py`: independent evidence collection, persistent intents and theory snapshots, final checks, recovery.
- `export_evidence.py`: read-only raw evidence and metrics; at most 200 rows per endpoint per export.
- `check_descriptor.py`: the guide's exact full-quote fixtures against a downloaded **default** descriptor. Run `python check_descriptor.py state/trader/market-descriptor.json`. A changed descriptor is not expected to match the default fixtures. Day 365 is a formula test only, never live decision history.

The guide's price function and transport behavior informed this implementation. See report references [1] and [2]. Model decisions are required in normal eligible flows; deterministic hard-rule rejection can skip the model. A failed trader model yields local HOLD, while Guardian model failure yields ESCALATE when Ledger is available.

## Recovery

Do not delete state files to get another trade through.

- A known pending/escalated order pauses new proposals. Resolve an escalation in the dashboard.
- A missing proposal response leaves `proposal.json` in UNCERTAIN (or INTENT after a crash). New proposals stop. Inspect Transactions and the dashboard, match exact action, symbol, quantity, theory, time and reasoning. If a unique transaction is confirmed, back up the journal and record its correct transaction_id and authoritative state. If no unique match exists, seek instructor/platform assistance. Absence from a limited history page does not prove the write failed.
- A lost review response is reconciled by transaction ID on the next sweep. A finalized order is recorded without resending. A still-pending order gets fresh evidence before another review; platform review idempotence prevents double execution.
- HTTP 429 pauses the client; HTTP 503 after POST also marks the write uncertain. Never force a review during cooldown.
- If current replay differs from the quote, the descriptor refreshes once. A persistent mismatch causes HOLD/ESCALATE. Old theory snapshots are never substituted with a newer version. Guardian can save the current matching version, but missing older provenance escalates. Archive matching snapshots in the Guardian's private state before activating a new theory if old orders remain.
