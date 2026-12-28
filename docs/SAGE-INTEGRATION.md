# Sage integration contract

The current `aelio.sage.Sage` is a local prototype. It must not authorize a
production tool call. The live gate uses `Catalog.tx()` and the workflow runtime
uses `node_authority`; a separate Sage database cannot make a belief check and
tool dispatch atomic.

## Storage boundary

Move Sage tables into the versioned catalog migration, with `tenant_id` on
sources, claims, facts, support, decisions, and dependency rows. Include tenant
identity in every unique key and query. Keep immutable claims and append-only
fact status transitions. Add a monotonic fact revision. A source contributes at
most one latest committed claim per subject/attribute and correlated sources
must share one support group.

## Claim publication

An agent or workflow may stage a claim while its run is active. A workflow claim
records `run_id`, `execution_id`, `node_id`, `authority_id`, and `receipt_id`.
Publish it only in a catalog transaction that verifies the run completed, the
workflow execution completed, and the producing receipt succeeded without
revocation. An abandoned parallel branch, uncertain receipt, failed run, or
uncommitted continuation cannot publish an authorizing fact. Successful
execution revokes node authority during cleanup, so a later commit check must
use the completed execution and unrevoked receipt rather than require an
authority row still marked valid.

## Dispatch fence

Routing records every fact ID, revision, and policy version that influenced
admission. Every consequential dispatch rechecks those exact revisions and
the active rule version in the same catalog transaction that reserves the
receipt and policy capacity. Unknown, contested, expired, withdrawn, or
changed facts fail closed to agent or human handling. The runtime gate still
evaluates the tool call. Retraction marks dependent routes and decisions
invalid, pauses their runs, and prevents new dispatch.

A database check alone cannot cancel an external write already in progress.
Sage-dependent side effects remain disabled until the effect adapter supports
a downstream revision fence or an equivalent transactional commit check, with
an idempotency key and reconciliation for uncertain outcomes.

## Acceptance tests before live use

1. A late result from an abandoned parallel branch never confirms a claim.
2. Retraction before dispatch blocks the call; concurrent retraction and
   dispatch have a linearizable result.
3. Restart and resumed runs cannot reuse stale fact revisions.
4. A tenant cannot read or support another tenant's fact.
5. Unknown, contested, stale, and withdrawn beliefs never authorize an action.
6. A side-effect adapter rejects a changed revision before its effect, and
   reconciles an uncertain result without repeating the effect.
