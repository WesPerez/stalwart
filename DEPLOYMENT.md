# Native deployment

Upstream `main` remains the vendor branch. `mine` contains the native Linux deployment.
Source lives in `/root/stalwart`. Build only on GitHub-hosted CI with `gci build mine-native.yml --ref mine` after pushing; follow the same request.
The Community binary enables RocksDB and uses one `stalwart.service`. It does not require Docker or a separate database/cache service.

Runtime releases are `/opt/stalwart/releases/<full-SHA>`, selected by `current`. Configuration and credentials are in `/etc/stalwart`; mail/database state is `/var/lib/stalwart`. Never commit these directories or print their secrets.
The installer `deploy/release.py` verifies repository ID, source SHA, original CI request, hosted artifact digest and package files while holding `/opt/stalwart/.deployment.lock`.
Competing invocations wait at most 60 seconds for the existing deployment to finish. The later invocation then rereads the journal and current release under the lock; timeout leaves deployment state untouched. `deploy/test_release_lock.py` checks acquisition after contention and timeout without accessing production.
Use `stalwart-native-release --sha <SHA> --request <request>` for a verified release, or `--poll` to select a successful push for the current `mine` head.
Polling first follows the original standby request; when none exists it selects the latest exact native `mine` push run. Both routes pass the same repository, SHA, event, job and artifact verification before staging.
The registered `stalwart-auto-update.timer` polls every five minutes. Its wrapper runs the updater from the active verified release. The service working directory follows `current`, allowing the shared release retainer to verify the running program before collecting unused releases. Journald applies the host retention policy, with a per-service rate limit.
Before upgrades the service is stopped and a verified complete data/configuration snapshot replaces `/var/backups/stalwart/latest`. The recorded source release and its CI artifact remain the program recovery source. An interrupted switching transaction blocks further snapshots; `--resume` rechecks the current candidate without replacing its recovery point. A schema-changing failure requires deliberate restoration; the updater never replaces newly received mail with stale data automatically.

This installation receives mail for `weesai.com`. One mailbox owns fifteen AgentRouter addresses. SMTP port 25 accepts local recipients; IMAP TLS uses 993; the HTTP API is on loopback 18080 behind the existing mail-domain Nginx host. Sending and unrelated protocols are disabled. Keep explicit cache/message limits and bounded logs.

Verify `/healthz/ready`, authenticated mailbox access, TLS identity, recipient mapping, local SMTP delivery followed by reading the stored message, and refusal to relay to an external domain. Never submit mail to an unrelated recipient as a test. Real internet delivery additionally depends on public MX and inbound port 25.
