# Gallery market-close job

GitHub Actions is the scheduler: Tuesday–Saturday 08:30 KST, with a same-date
09:07 KST fallback. GitHub can delay or drop both invocations. The job rejects
out-of-window and non-session scheduled starts before obtaining credentials.
The date is the preceding U.S. market session with a verified regular close
from the local NYSE/Nasdaq calendar (update 20/market_calendar.py before 2029
and for announced exceptional closures).

The same-date Sites settlement and external queue feeds, all eight
date-matched Google Finance daily closes, and no skipped session or older
pending ledger orders are prerequisites. Intraday/extended-hours quotes are
not substitutes. “Daily return” compares consecutive regular closes.

The workflow serializes consumers and checks out current main. It commits the
date's ledger and its initial receipt, confirms external orders and commits
that receipt, then publishes using the deterministic date-specific post ID
and commits the final receipt. The ACK receipt requires all expected IDs to
be newly marked applied or proved already applied for the same date by the
Worker. An empty ACK never proves that a nonempty set was already processed.
No order IDs are logged by the new ACK path.

An interrupted stage can be retried during the same date by the next
scheduled invocation. If the next session is already due, use the existing
workflow's manual dispatch **retry_date** with the exact pending U.S. date
after checking logs and the ledger. The workflow rejects implicit skips but
does not invent data when the provider cannot return an exact historical
close or Sites returns a different settlement date. Older snapshots that
predate receipts are not automatically re-ACKed or re-published.
**diagnose_date** remains a read-only external queue probe.

Run fixture-only checks locally (no live settlement/ACK/publication):

    python3 -B -m unittest discover -s 20
