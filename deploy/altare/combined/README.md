# Altare: Amora Core + Discord in one app

This image runs the same Core and Discord code from one reviewed commit. It
does not run Firefox or Chromium. A future browser app must be separate and
receive only its scoped browser credential, never Discord, Aiven or model
provider credentials.

## Build and staging

GitHub checks the image on pull requests without publishing. After merge,
dispatch **Altare - combined Core and Discord image** on `main` with
`PACKAGE_ALTARE_COMBINED`. It runs the local Container smoke tests again and
publishes one linux/amd64 image to GHCR, without deploying any host. Use the
reported immutable digest, and leave automatic image updates disabled during
validation. Keep the package private if it is private. Do not use a sealed
Core image as a bundle input.

For a local build from a clean checkout with Docker Engine and its default
Buildx driver:

```sh
bash deploy/altare/combined/build-smoke.sh "$(git rev-parse HEAD)"
```

Configure Altare to expose a single Core port, matching `PORT` (or the
provided `SERVER_PORT` if `PORT` is not set; fallback is 8765). Use a
synthetic environment and a staging database/volume for the first deploy,
with `AMORA_BUNDLE_MODE=staging` (default) and no Discord bot token or
production PostgreSQL approval. For an HTTPS staging app, keep
`AMORA_MODE=cloud` and set the actual HTTPS `AMORA_PUBLIC_ORIGINS` and a
strong synthetic admin token; the Docker smoke test uses local mode only
inside a networkless container. Keep the public staging URL limited to
testing. Verify live Altare startup, localhost and HTTPS `/ready`, logs
`BUNDLE_CORE_READY` and `BUNDLE_DISCORD_DISABLED`, and stability across
stop/start and redeploy. The worker does not bind an HTTP port; the
supervisor derives its Core URL from the local Core port. It forwards signals
to both processes and stops the app if either enabled process exits.

If Altare's managed HTTPS proxy rewrites the request's `Host` to the
allocation authority, independently verify the exact value reaching the app
using an isolated test, then set `AMORA_ALTARE_UPSTREAM_AUTHORITY` to that
single `*.altare.global` hostname **and matching port** (use the exact
hostname, not a wildcard). Keep `AMORA_PUBLIC_ORIGINS` restricted to the
real public HTTPS origin; do not put the allocation there or trust forwarded
headers as a workaround. Reverify the authority if the allocation changes.

## Audit the saved private configuration

Dispatch **Altare - audit combined config without applying** on reviewed
`main` as the owner with `CHECK_ALTARE_COMBINED`. This checks both existing
GitHub secret bundles in memory and logs only the presence/absence of
reviewed variable names (including owner call, typed-audio prerequisites
and stickers); it never prints values, even flag values or Discord IDs.
It does not export, apply, deploy, contact Altare/Aiven or open a Gateway.

Use the verified app/team UUIDs. Leave the public-origin input empty for
the current private loopback setup. For a future public app, the exact
canonical Altare-managed HTTPS origin must be independently verified and
pinned in `ALTARE_COMBINED_VERIFIED_ORIGIN` before any audit accepts it.
A candidate passing this offline audit is not evidence that deployment or
Aiven is ready. Missing endpoint pins, mounted CA, complete approved feature
values and a single-Gateway check must be addressed before cutover.

## Real cutover

Read the existing [cutover runbook](../../../docs/engineering/ALTARE_FULL_CUTOVER_RUNBOOK.md)
before using the live database or bot. Keep Aiven PG18 authoritative and
independently verify recovery, TLS certificate readability, durable storage,
remote environment values and external network compatibility. Altare and
Northflank must never connect the same Discord bot simultaneously.

For the controlled cutover, only after the Northflank Discord worker has
been **verified stopped**, use the production cloud environment and set
`AMORA_BUNDLE_MODE=production` plus
`AMORA_BUNDLE_DISCORD_ACTIVATION=NORTHFLANK_DISCORD_STOPPED`. Inject the real
`DISCORD_BOT_TOKEN` only at that step, along with the shared
`AMORA_MESSAGING_SERVICE_TOKEN` and reviewed worker settings. The activation
value acknowledges the operator's single-Gateway check; it does not verify
Northflank remotely. A staged token alone cannot start the worker. After
Core reports ready, independently verify Discord text/audio behavior, the
exact release, and reconnect/shutdown behavior before moving traffic. If
rollback is required, stop the Altare bundle and confirm its Gateway is off
before restarting the Northflank worker.

The processes receive different environment subsets but share a container
and UID. This limits accidental credential inheritance, not OS-level access
between the processes; it is not a sandbox boundary.
