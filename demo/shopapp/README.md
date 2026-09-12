# Aelio observable shop

This is the first complete product slice:

```text
browser chat → OpenAI Responses API → SQLite tools
             → Aelio instrumentation → OTLP/HTTP :4318/v1/traces
             → redacted raw spool → normalized Parquet → DuckDB queries
             → live variants, runs, tools and token dashboard
```

## Is an Aelio SDK required?

No—not when the agent framework already exports compatible OpenTelemetry GenAI
spans. Point its OTLP exporter at Aelio. A plain provider SDK does not always
emit the session/tool/token contract, so this demo uses the small
`aelio.instrumentation` helper to create those spans. Prompt capture is an
explicit demo setting and does not affect whether the SDK is required.

## Run it

From the repository root:

```bash
python -m pip install -e '.[shop-demo]'
export OPENAI_API_KEY='your-key'
python -m demo.shopapp.server
```

Open:

- Chat playground: <http://127.0.0.1:8787/>
- Live dashboard: <http://127.0.0.1:8787/dashboard>
- OTLP traces endpoint: `http://127.0.0.1:4319/v1/traces`
- OTLP health: <http://127.0.0.1:4319/healthz>

The default model is `gpt-4o-mini`. Override it without editing code:

```bash
SHOP_MODEL='your-model-id' python -m demo.shopapp.server
```

Enable the runtime rules in `rules.yaml`:

```bash
python -m demo.shopapp.server --gate
```

The API key is read only from the environment. It is never accepted by the
browser UI, written to SQLite, or added to telemetry.

This demo records developer and user prompts by default so they can be viewed
inside each variant's drill-down. Disable that content capture with:

```bash
AELIO_RECORD_PROMPTS=0 python -m demo.shopapp.server
```

Prompt retention is intentionally separate from general content retention.
Tool results, model output, and framework message dumps remain redacted even
when prompt capture is enabled.

## What is persisted

- `shop.db`: dummy customers, orders, inventory, tickets and tool side effects.
- `spool/*.json`: atomically written OTLP evidence; only explicitly emitted
  prompt text is retained, while other content-bearing attributes are redacted.
- `store/*.parquet`: normalized, append-only canonical events.
- `store/manifest.json`: batches already normalized, for idempotent restart.

DuckDB queries the Parquet directory as a single `events` table. The dashboard
includes a read-only SQL panel, or use the API directly:

```bash
curl --get http://127.0.0.1:8787/api/query \
  --data-urlencode "sql=SELECT activity, count(*) FROM events GROUP BY 1"
```

For this local milestone, Parquet + DuckDB is the analytical engine. The OTLP
and canonical Event boundaries are storage-neutral, so a hosted ClickHouse
writer can be added without changing the demo agent or dashboard contract.

Click any row in the dashboard's variant table to see its full directed graph,
retry edges, member runs, raw tool paths, and captured prompt timeline.

## Useful prompts

- `Find the orders for Asha Menon.`
- `Check shipping for order 88401.`
- `Is order 88430 eligible for a full refund?`
- `Check whether SKU CAM-X2 is in stock.`

Use a fresh database with `python -m demo.shopapp.db`. The seed is deterministic.
