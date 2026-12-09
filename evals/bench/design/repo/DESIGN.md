# Larkspur Supply: design

How the shop works, written by the teams that own each part. The code in `shop/` follows it.

# Part 1 — Architecture

*Status: living document. Original draft by Henrik Aalto (2021), substantially rewritten by Priya Raghunathan and Tomasz Wieczorek (2023), with sections amended since by whoever happened to be on call when something broke. If a paragraph below disagrees with what you see in production, production wins and you should fix the paragraph.*

This part describes how Larkspur Supply's backend is put together: which services exist, what data each one owns, how a request travels from the storefront to a database and back, and what we promise ourselves about speed and uptime. Later parts of this document cover the order lifecycle rules, the money-handling rules, and the operational runbooks. Where this part touches on those, it links forward rather than repeating them. Section references use the form "see Part 3, *Order changes*" and are deliberately by title rather than number, because the numbers have been rearranged twice.

A word on scope. Larkspur sells home and garden goods (planters, hand tools, lighting, outdoor furniture, a growing seasonal range of seeds and bulbs) to customers in the EU and the US. We are about forty engineers split across five teams: Storefront, Orders, Payments and Fulfilment (one team, historically, though everyone agrees it should be two), Catalogue and Search, and Platform. Everything server-side is Python 3.11 unless stated otherwise. The storefront browser code is TypeScript and is out of scope here.

## Overview and guiding principles

The system grew from a single Django monolith, `larkspur-core`, that Henrik and two other people wrote in 2018. By late 2020 that monolith had about 380k lines, a deploy took 45 minutes, and a bad migration in the catalogue code could take down checkout. The decomposition that followed was pragmatic rather than pure. We did not set out to build "microservices"; we set out to stop one team's deploy from blocking another's, and to get the checkout path onto its own capacity.

Four principles survived the migration and are still invoked in design reviews:

1. **The order is the centre.** Almost everything we do either creates an order, changes an order, reads an order, or reacts to one of those. Services are drawn around who is allowed to *decide* things about orders, not around nouns in the database.
2. **Decisions live in one library.** The rules for what may happen to an order are Python functions in a single package, `shop/`. Services that need those rules import the package; they do not reimplement them. This has cost us some deploy coupling (every service that imports `shop` must be rebuilt when it changes) and we have accepted the cost, because the alternative, which we tried in 2021 with two slightly different copies of the rules, was worse.
3. **Reads are cheap, writes are careful.** The overwhelming majority of traffic is reads. We optimise read paths with caching and read replicas, and we are conservative about anything that changes state.
4. **Boring storage.** PostgreSQL for anything that must be correct, Redis for anything that may be stale, S3 for blobs. We have said no to several fashionable alternatives and have not regretted it yet.

## Service layout

There are eleven deployable services at the time of writing, plus the shared library. The table lists them with their owning team and the data they are the system of record for. "SoR" means that if two sources disagree, this service's data wins.

| Service | Team | Language/framework | SoR for | Notes |
|---|---|---|---|---|
| `storefront-web` | Storefront | Python / FastAPI (BFF) | nothing | Backend-for-frontend for the website and mobile apps. Aggregates calls to other services. |
| `orders-api` | Orders | Python / FastAPI | order headers, order lines, order status history | The API layer described in the next section. Imports `shop/`. |
| `orders-worker` | Orders | Python / Celery | nothing (executes jobs) | Consumes order events, runs deferred domain operations, sends the confirmation messages. |
| `payments-gw` | Payments & Fulfilment | Python / FastAPI | payment attempts, provider references | Thin wrapper around two payment providers. Never stores raw instrument data; see Part 4. |
| `fulfilment` | Payments & Fulfilment | Python / Django | pick lists, shipments, carrier labels | The oldest remaining Django code, directly descended from the monolith. |
| `catalogue` | Catalogue & Search | Python / Django | products, variants, prices, stock levels | Prices are per market (EU, US). Stock is authoritative here, mirrored to search. |
| `search` | Catalogue & Search | Python / FastAPI over OpenSearch | nothing | Derived index. Rebuildable from `catalogue`. |
| `customers` | Storefront | Python / FastAPI | customer profiles, addresses, consent flags | Authentication is delegated to an external identity provider; we store the mapping. |
| `notify` | Platform | Python / Celery | message templates, delivery log | Email and SMS. Receives events; never called synchronously on the checkout path. |
| `edge` | Platform | nginx + a small Lua layer | nothing | TLS termination, rate limiting, request IDs, canary routing. |
| `admin-console` | Orders | Python / Django | nothing (reads and calls APIs) | Internal back-office UI used by support and warehouse staff. |

Two things in that table are worth pausing on.

First, `orders-api` is the only service that writes order tables. `admin-console`, `fulfilment`, and `payments-gw` all go through its HTTP API (or publish events that `orders-worker` turns into API calls) rather than touching the orders database. This was not true until 2022; before then `fulfilment` wrote status rows directly, and we spent a miserable quarter reconciling the ones that disagreed with the API's view. The database role used by `fulfilment` no longer has write grants on the orders schema, so the rule is enforced by Postgres and not only by good intentions.

Second, `storefront-web` is deliberately dumb. It holds no business rules; it exists so the mobile apps and the website can share one aggregation layer and so that browser-facing concerns (sessions, CSRF, response shaping) stay out of the services. Whenever someone proposes putting "just a little" pricing or eligibility logic in the BFF, the answer is that it belongs in `shop/` or in the owning service.

### How services talk

There are three channels, and a given interaction should use exactly one of them.

**Synchronous HTTP/JSON** between services, on the internal network, with a mandatory `X-Request-Id` header that `edge` generates and everyone forwards. Timeouts are explicit at every call site (there is no "default timeout" in our HTTP client wrapper on purpose; it refuses to construct without one). Retries are only permitted on idempotent calls and use jittered backoff capped at two attempts. Inter-service clients live in `larkspur_clients/`, one module per service, generated from the OpenAPI documents and then hand-trimmed.

**Asynchronous events** over a single Redis Streams deployment (see *Data stores* for why that is not Kafka). Events are small: an event type, an order or customer identifier, a version number, and a timestamp. They never carry the full record; consumers that need the record fetch it. This was an early design decision by Priya and it has aged well, because it means a replayed event can never resurrect stale data, only prompt a fresh read.

**Scheduled jobs** via Celery beat, owned by the service that owns the schedule. There is a small, shameful table of cross-service cron jobs in the Platform wiki that we are trying to retire.

What we do *not* do: services do not share databases, do not call each other's internals through the library, and do not use the event stream as a request/response mechanism. The last one has been tried, twice, by well-meaning people, and both times someone ended up building a correlation-ID table and a timeout sweeper, at which point it was obviously just a worse HTTP call.

### The checkout path, end to end

Because the performance budgets later in this part are organised around it, here is the happy path of a checkout as it exists today.

1. The browser posts the basket to `storefront-web`, which resolves the customer via `customers` and prices the basket via `catalogue`.
2. `storefront-web` calls `orders-api` to create the order. `orders-api` runs the creation rules from `shop/`, writes the header and lines to Postgres in one transaction, and emits an `order.created` event.
3. `storefront-web` calls `payments-gw` to start a payment attempt against the new order. `payments-gw` talks to the chosen provider and returns either a redirect/challenge or a result.
4. When the provider reports a result, `payments-gw` posts it to `orders-api`, which applies the corresponding domain operation and emits `order.paid` (or the failed equivalent).
5. `orders-worker` reacts to `order.paid`: it asks `fulfilment` to create a pick list, asks `notify` to send the confirmation, and asks `catalogue` to commit the stock reservation.

Steps 1 to 3 are synchronous and user-visible; step 4 is driven by the provider and may arrive seconds or, for some bank methods, hours later; step 5 is entirely asynchronous. The consequence that surprises new engineers is that a customer can see "thank you" on the website before `fulfilment` knows the order exists. Support tooling is written with that gap in mind.

## The domain layer and the read cache

### The `shop/` package

`shop/` is a plain Python package with no framework dependencies: no Django imports, no FastAPI imports, no database drivers, no Redis client. It contains the domain functions that change orders, along with the small value types and constants they share. Roughly:

```
shop/
  __init__.py
  orders/          # the functions that change an order's state
  pricing/         # basket and line arithmetic used at creation time
  statuses.py      # the status vocabulary and its transitions
  money.py         # decimal helpers and currency handling
  clock.py         # an injectable "now", so tests do not sleep
  validation.py    # shared small validators
tests/             # property tests and table-driven tests live beside the code
```

The shape of the dependency is intentionally narrow. `shop/` does not know how an order record got into memory or where it will go afterwards; it is handed a record and the parameters of the operation and produces a result. Persistence is the caller's concern. The unit tests for `shop/` therefore run without any infrastructure, take under ten seconds for the whole package, and are the fastest signal we have about whether a rules change is safe. The exact contract of each operation, including what it accepts and what it hands back, is given where each rule belongs, across this document. This section is concerned only with the architecture around them.

An operation that will not do what it is asked raises `shop.errors.Refused` with a short code saying why. Each code is given where its case is described, across this document; the console maps codes to the messages agents see.

An order record, as `shop/` sees it, is a plain Python `dict`: keys for the header fields, a list of line dicts, a list of status-history entries, and a few bookkeeping fields (`version`, `updated_at`). We do not use ORM objects, dataclasses, or pydantic models at this boundary. That choice was made in 2021 because the same record has to be serialisable to JSON for the cache, to JSON for the API, and to a row for Postgres, and a dict is the lowest common denominator that none of those three complains about. There is a recurring proposal to introduce typed models at the boundary. The honest summary of the debate is that typed models would catch a class of typo bugs and would cost us a conversion step on every cache hit, and that we have not yet found the hour to measure the second half of that trade.

### The API layer

`orders-api` is the layer between the outside world and `shop/`. For each endpoint that changes an order it follows the same outline: authenticate and authorise the caller, obtain the order record, call the relevant `shop/` function with that record and the request's parameters, persist whatever the function produced inside a database transaction, publish an event, invalidate the cache entry, and shape the response. Endpoints that only read skip the middle steps.

The "obtain the order record" step is where the read cache enters. It is implemented once, in `orders_api/store.py`, as `load_order(order_id, *, consistency="cached")`. Handlers do not talk to Redis or Postgres directly. The `consistency` argument has two meaningful values:

- `"cached"` (the default): look in the read cache, fall back to the primary-read-replica pair on a miss, populate the cache, return the dict.
- `"fresh"`: skip the cache lookup and read from the primary, then repopulate the cache with what was read.

Which endpoints use which is a table in `orders_api/README.md`; the short version is that purely informational reads (order history pages, support search results, the "where is my parcel" widget) use `"cached"`, and anything that is about to apply a change reads with `"fresh"`. How the change-applying handlers then treat that record is specified in Part 3 and is not repeated here. We call out the choice of `"fresh"` for change paths here only because it is the direct product of the incident history below.

### The read cache

The cache is a dedicated Redis deployment (see *Data stores*), separate from the one that carries the event streams, so that a stampede on one does not starve the other. This separation was itself a post-incident decision.

**Keys.** The key format is

```
order:v{schema}:{order_id}
```

where `{schema}` is an integer that is bumped whenever the shape of the cached dict changes in a way readers care about, and `{order_id}` is the order's opaque identifier (a ULID, so keys sort roughly by creation time, which helps when scanning in an emergency). The value is the record serialised as JSON and compressed with zstd above 2 KiB; the median order compresses to about 1.4 KiB and the 99th percentile to about 9 KiB. There are two secondary key families:

| Key pattern | Contents | Written by | Used for |
|---|---|---|---|
| `order:v{schema}:{order_id}` | the full order record | `load_order` on miss, and the post-write refresh | all single-order reads |
| `ordlist:v{schema}:{customer_id}:{page}` | a page of order IDs (not records) for one customer | the customer order-history endpoint | the history page; entries are IDs so the records stay in one place |
| `ordgen:{order_id}` | a small integer generation counter | incremented on every write to that order | guarding against late cache fills (see below) |

Keeping lists as lists of IDs rather than lists of records is a lesson from the first version of the cache, where a customer's history page cached full records, and an update to one order had to find and patch every list containing it. We now accept an extra round of `MGET` on history pages in exchange for there being exactly one place a given order's data lives in cache.

**TTLs.** Time-to-live is chosen by the order's state, because orders that are still moving are read often and change often, while settled orders are read rarely and almost never change.

| Order state when cached | TTL | Rationale |
|---|---|---|
| Newly created or awaiting payment | 60 s | Changes fast; the customer is staring at the page. |
| Paid or in fulfilment | 300 s | Changes in bursts as fulfilment events land. |
| Shipped | 900 s | Changes only on carrier events. |
| Closed (delivered or otherwise finished) | 24 h | Practically static; the long TTL protects the replicas from the support-search pattern. |
| `ordlist` entries | 30 s | Short, since a new order must appear promptly. |
| Negative entries (order not found) | 5 s | Enough to blunt enumeration probes; short enough that a just-created order is not hidden. |

TTLs get a random jitter of plus or minus 10 percent at write time. This is cheap and it removed a visible sawtooth in replica load that came from a morning batch of orders all being cached within the same minute and all expiring together.

**Invalidation.** The rule is write-then-refresh, not delete. After a transaction that changes an order commits, `orders-api` does three things in order: increments `ordgen:{order_id}`; writes the new record to `order:v{schema}:{order_id}` with a fresh TTL for its new state; and deletes the customer's `ordlist` keys. It does this *after* commit, from an `on_commit` hook, never inside the transaction. If the process dies between commit and cache write, the stale entry simply lives until its TTL, which is bounded as shown above; the event consumers also perform an idempotent refresh when they see the `order.*` event, which closes most of that window.

The generation counter exists for the late-fill problem. A reader that misses the cache loads from a replica, which may lag the primary by a few hundred milliseconds, and then writes what it found into the cache. If a writer committed and refreshed in the interim, the reader's older data would overwrite the newer data. So a cache fill is a compare-and-set: the reader notes `ordgen` before reading, and its `SET` is done by a small Lua script that only succeeds if the counter is unchanged. A failed fill is silently dropped; the next reader will do it properly. Rajesh Nair wrote the script; it is eleven lines and has a test that tries very hard to break it.

**Operational controls.** The cache can be bypassed for reads entirely with the flag `orders.read_cache.enabled` (checked per request, flipped from the feature-flag console, takes effect within about five seconds). It can be bypassed per endpoint with `orders.read_cache.disabled_endpoints`. Both exist because of the incidents below, and both have been used in anger.

### Incident history that shaped the cache

The current design is a scar-tissue design. The relevant incidents, in order, with the lesson each one left:

**INC-0412 (March 2022): the stale confirmation page.** The first cache was a plain `GET`/`SETEX` with a five-minute TTL and invalidation by delete. A customer would pay, be redirected to the confirmation page, and see an order still shown as awaiting payment, because the page's read had hit an entry cached a moment before the payment event landed. Support received about 140 contacts over a weekend. Fix: the TTL-by-state table above, and write-then-refresh in place of delete. Lesson: a delete leaves a gap that the next reader fills with whatever the replica currently says.

**INC-0467 (July 2022): the late fill.** After the above fix, a subtler variant appeared: refreshed entries were occasionally overwritten with older data by a slow reader. It took Tomasz most of a week to catch because it required a replica lag spike coinciding with a write. Fix: the generation counter and the compare-and-set fill. Lesson: replicas lag, and any code path that writes to cache from replica data needs a guard.

**INC-0501 (November 2022, Black Friday week): the stampede.** A deploy of `orders-api` restarted all pods within a short span and flushed the in-process memoisation layer we had at the time. Every pod simultaneously missed the Redis entries for the hundred hottest orders (a promotional campaign had sent customers back to their confirmation links) and hit the replicas with identical queries. Replica CPU saturated for about six minutes. Fix: the in-process layer was removed (it duplicated Redis and made invalidation reasoning harder), and single-flight request coalescing was added in `load_order`, so concurrent misses for the same key within one pod produce one database read. Redis also gained `maxmemory-policy allkeys-lfu` at this point. Lesson: do not cache in two places.

**INC-0538 (February 2023): the schema bump.** A deploy added a field to the record and the new code read it from entries written by the old code, which did not have it. The failure mode was a flurry of 500s that cleared as entries expired, which made it look like an infrastructure blip. This is the incident that introduced the `v{schema}` segment in keys: a schema bump orphans the old entries instead of mixing them with the new ones, and the old ones age out on their TTLs. Cost of a bump: a temporary cold cache, so schema bumps are scheduled for low-traffic windows and announced in the Platform channel. Lesson: the cache is a deployment-compatibility surface, not just a performance feature.

**INC-0577 (September 2023): the cache outage.** The Redis primary for the cache failed over, and for about ninety seconds `load_order` raised connection errors instead of falling back to the database. Orders were readable by nobody. Fix: every cache operation is wrapped so that a Redis failure degrades to a database read, with a circuit breaker (opens after 20 failures in 10 s, half-opens after 15 s) to avoid hammering a recovering instance. A game-day exercise every quarter now includes killing the cache primary. Lesson: the cache is an optimisation and the system must be correct, if slower, without it.

**INC-0603 (April 2024): the hot key.** A single very large corporate order, refreshed by an integration partner's polling every two seconds, consumed disproportionate Redis network bandwidth because of its size (over 400 KiB, thousands of lines). We added a size cap above which records are not cached at all, and rate limiting on the partner's polling. The partner has since moved to webhooks. Lesson: assume someone will find the worst case.

The common thread across these is that the read cache must never be the only thing standing between a user and a correct answer, and the cache's design therefore concentrates on bounded staleness and safe degradation, not on perfect consistency. Anything that needs the true current state of an order asks for it (`consistency="fresh"`) and pays the primary-read cost, which is why that cost shows up in the performance budgets below.
**INC-0611, "ghost notes" (March 2025).** A note written on one order showed up on other customers' orders for up to the entry's TTL. The record an API worker hands to a domain operation is the cache's own object, shared by every request that process serves until the entry expires, and the operation had appended to the `notes` list it was handed. Since then every operation in `shop/` treats what it is handed as read-only, the lists and dicts inside it included, and gives back a new record with its change made; the API layer writes that one and evicts the old entry.

## Data stores

### PostgreSQL

We run PostgreSQL 15 on managed instances (one cluster per domain, not one giant cluster), in two regions: `eu-central` and `us-east`. Clusters and what they hold:

| Cluster | Owner | Contents | Size (approx.) | Replicas |
|---|---|---|---|---|
| `orders` | Orders | orders, lines, status history, outbox | 1.9 TB | 2 in-region, 1 cross-region async |
| `catalogue` | Catalogue & Search | products, variants, prices, stock | 310 GB | 1 in-region |
| `customers` | Storefront | profiles, addresses, consent | 420 GB | 1 in-region |
| `payments` | Payments & Fulfilment | attempts, provider references | 600 GB | 1 in-region, 1 cross-region async |
| `fulfilment` | Payments & Fulfilment | pick lists, shipments, labels | 780 GB | 1 in-region |

The `orders` cluster is where our worst operational habits cluster too. The `orders` schema carries a transactional outbox table: when `orders-api` commits a change, it writes the event into `outbox` in the same transaction, and a relay process publishes it to the event stream and marks it sent. This is what makes "commit and publish" atomic from the outside, and it replaced an earlier arrangement where we published after commit and occasionally lost the event when a pod was killed in between. The relay is at-least-once, so all consumers are idempotent by event ID. The outbox is trimmed nightly; rows older than seven days that have been sent are removed.

Data residency is handled by cluster placement. EU customers' records live in `eu-central`; US customers' records live in `us-east`. A small routing table in `customers` maps a customer to a home region, and `edge` and the BFF use it to send the request to the right region's `orders-api`. Cross-region replication is asynchronous and exists for disaster recovery only; nothing reads from a cross-region replica in normal operation. Legal's position on what may leave the EU is in Part 6, and where it constrains engineering design, it wins.

Migrations are run with Alembic for the FastAPI services and Django migrations for the Django ones, and every migration goes through the "expand, migrate, contract" pattern. A migration that locks a large table is blocked by a CI check that estimates lock time from table statistics; that check came after a 2021 incident in which an index creation on the old monolith's order table held a lock through a lunchtime traffic peak.

Connection management deserves a mention. Each service connects via PgBouncer in transaction-pooling mode. That means session-level features (advisory locks held across statements, `SET` without `LOCAL`, prepared statements in their default form) do not work, and a few libraries misbehave. New services are expected to use the Platform-provided database client, which already accounts for this.

### Redis

Three separate Redis deployments, all managed, all with replicas and automatic failover:

1. **Cache Redis**, for the read cache described above plus a few smaller caches (catalogue price lookups, customer profile lookups). Eviction policy is `allkeys-lfu`; persistence is off. Losing it is an inconvenience, not a data-loss event.
2. **Streams Redis**, for event delivery. Persistence is on (AOF, fsync every second). Streams are capped by length per stream, and consumer groups track progress. Because the outbox in Postgres is the durable record of what was published, we treat the stream as a transport and not as a source of truth; in the worst case the relay can re-publish from the outbox.
3. **Celery Redis**, as the broker for background tasks. Separate from Streams because their failure characteristics differ and because Celery's habits around key churn are unfriendly to everything else.

The question "why not Kafka?" arises about once a quarter. The answer as of this writing is volume and operational weight. Our peak event rate is a few hundred per second, and we have no consumer that needs long-horizon replay beyond what the outbox gives us. The cost of running Kafka well is a person, and we would rather spend that person elsewhere. The answer is on a six-month review timer; the trigger for revisiting is sustained peak above five thousand events per second or a concrete need for replay beyond seven days.

### OpenSearch

The product search index and the support-search index. Both are derived data, rebuilt from `catalogue` and from `orders-api` respectively. A full rebuild of the product index takes about forty minutes; the support index rebuild takes about three hours and is done off-peak with a flipped alias. Because they are derived, we do not back them up; we back up the sources. The one trap is that support staff come to trust the support search as if it were the system of record, and it is typically thirty to ninety seconds behind. The admin console shows the age of the index entry for exactly this reason.

### Backups and recovery objectives

| Store | Backup mechanism | RPO target | RTO target | Last restore drill |
|---|---|---|---|---|
| Postgres (all clusters) | continuous WAL archive plus nightly base backup | 5 min | 60 min | October 2026 |
| Redis Streams | AOF; relay re-publish from outbox | 0 (outbox is the record) | 15 min | August 2026 |
| Redis Cache | none | not applicable | 10 min (cold) | August 2026 |
| OpenSearch | none (rebuild) | not applicable | 4 h (full rebuild) | June 2026 |
| S3 documents | versioning plus cross-region replication | 15 min | 30 min | March 2026 |

The restore drills are real: Platform restores a randomly selected cluster into an isolated environment and one of the owning team's engineers runs a verification script against it. The drill in October 2026 found that the verification script itself had been silently passing on an empty `payments` schema for a month, which is the kind of finding that justifies doing them.

## Deploys and environments

### Environments

| Environment | Purpose | Data | Who deploys |
|---|---|---|---|
| `dev-<name>` | per-engineer ephemeral namespaces, created on demand from a branch | synthetic, seeded | the engineer, via the CLI |
| `ci` | automated test runs; torn down after each run | synthetic | CI |
| `staging` | integration testing, release candidates, load tests | synthetic, volume-matched to production at roughly 20% | CI on merge to `main` |
| `prod-eu`, `prod-us` | production, one per region | real | CI, with human approval gate |

There used to be a separate `preprod` that mirrored production data after anonymisation. It was retired in 2023 for two reasons: the anonymisation pipeline was a maintenance burden that regularly lagged the schema, and it was difficult to argue that data copied out of production, however scrambled, belonged anywhere Legal had not explicitly blessed. The loss is that `staging` data does not have the same lumpy real-world shapes (very large orders, unusual characters in names, strange addresses). Instead we maintain a library of "nasty fixtures" in `tests/fixtures/nasty/`, which now has about four hundred entries, many of them the post-mortem residue of production bugs.

### The pipeline

Every service has the same pipeline skeleton, defined in a shared CI template owned by Platform:

1. Lint and type-check (`ruff`, `mypy` in strict mode for `shop/` and gradual elsewhere).
2. Unit tests. For services importing `shop/`, this includes running the `shop/` test suite against the pinned version.
3. Build a container image, tagged with the git SHA. Images are immutable; there is no `latest`.
4. Integration tests in `ci`, against real Postgres and Redis containers.
5. On merge to `main`: deploy to `staging`, run the smoke suite (about 90 seconds) and, nightly, the load suite.
6. Promotion to production is a button, available to the owning team, that starts a canary.

Production deploys are gated by approval from someone other than the author. We do not deploy to production on Fridays after 14:00 Central European time, nor on any day in the two-week peak windows (the week of the US holiday sales and the last two weeks of the spring gardening season), unless the change is flagged as a fix for an active incident. That freeze policy is social, not technical, a source of periodic grumbling, and has caught more than one ill-timed change.

### Canaries and rollbacks

The canary is routed by `edge`. A new version receives 5% of traffic for ten minutes, then 25% for ten minutes, then 100%. Between stages an automated analysis compares error rate, p95 latency, and a service-specific set of business metrics (for `orders-api`: the ratio of successful creates to attempted creates, and the cache hit ratio) against the stable version. A canary that fails analysis rolls itself back and posts to the owning team's channel. Manual rollback is the same button reversed; because images are immutable, rollback is a re-deploy of the previous SHA and takes under two minutes. Database migrations are not rolled back automatically, which is the reason for expand/migrate/contract: any version of the code we might roll back to must work against the current schema.

Because services import `shop/` as a library, a change to `shop/` is released by publishing a new version to our internal package index and then bumping the pin in each consumer. Orders owns a bot that opens the bump PRs, and the services that consume `shop/` are listed in a file in the package's repo, so that release notes can mention them. Two services lagging a version behind each other is normal and tolerated for a week or two; the guideline is that `shop/` changes should be compatible with both the previous and the next version of the cache's schema, for the reasons in INC-0538.

### Infrastructure and configuration

Kubernetes on a managed offering in each region, one cluster per environment class. Infrastructure is defined in Terraform; application manifests are Helm charts generated from a per-service `service.yaml` that holds the handful of things teams actually vary (resource requests, replica bounds, environment, port, health-check paths). Secrets live in the cloud provider's secret manager and are mounted at runtime. Configuration that is not secret lives in the repo, reviewed like code.

A few conventions that have survived: pods are stateless and may be killed at any moment; every service exposes `/healthz` (process is alive) and `/readyz` (dependencies reachable); graceful shutdown drains in-flight requests for up to 25 seconds; and autoscaling is on request concurrency rather than CPU, a change made in 2023 after we noticed that CPU lagged the actual load by long enough to matter during flash promotions.

## Observability

### The three signals

**Metrics.** Prometheus-compatible, scraped every 15 seconds, stored for 30 days at full resolution and 13 months downsampled. Every service gets a standard set from the shared middleware: request rate, error rate, and latency histograms by route and status class; outbound call latency by target; database pool utilisation; event consumer lag. Service teams add their own business metrics under a prefix named for the service. Cardinality is policed: labels must come from a bounded set, and anything keyed by order or customer identifier is refused at review. The rule exists because of a 2022 episode in which a well-meaning engineer labelled a counter with the order ID and the metrics store ran out of memory in about forty minutes.

**Logs.** Structured JSON to stdout, collected by the platform agent and shipped to a log store with 14 days of hot retention and 90 days in cheaper storage. Every line carries `request_id`, `service`, `version`, and, when applicable, `order_id`. Log levels are used with some discipline: `ERROR` means a human should eventually look at this, and `WARNING` means something degraded but the request succeeded. Personal data in logs is a standing concern; there is a scrubber in the logging pipeline that masks email addresses and phone numbers in free text, and a lint rule that forbids logging whole request bodies. The rules on what may be logged are in Part 6.

**Traces.** OpenTelemetry, with head-based sampling at 5% of requests plus 100% of requests that exceed their latency budget or return a server error (the latter decided at the edge by a lightweight tail rule). The request ID doubles as the trace ID root, so a support ticket that quotes the ID shown on the website's error page can be turned into a full trace in one search. Traces cross the event boundary: events carry the traceparent, and consumers continue the trace, which makes the asynchronous tail of a checkout visible as a single waterfall. This took Platform most of a quarter and is probably the observability investment with the best return we have made.

### Dashboards

Each service has a standard dashboard generated from its `service.yaml`. In addition there are three hand-built dashboards that people actually look at:

- **Checkout health**: success ratio per step, payment provider response times, and the age distribution of orders awaiting payment. This is the one displayed on the wall screen in the Amsterdam office and on a tab in most on-call engineers' browsers.
- **Order read path**: cache hit ratio, fill failures (dropped compare-and-set attempts), single-flight coalescing counts, replica lag, and the circuit breaker's state. It was built after INC-0501 and has been the first place anyone looks since.
- **Events**: outbox depth and age, relay throughput, per-consumer lag, and redelivery counts.

A "healthy" read path in normal trading shows a cache hit ratio between 88 and 94 percent for `"cached"` reads. Below 80 for more than ten minutes pages the Orders on-call, because it nearly always means either a schema bump we forgot about or the cache being unreachable and silently degrading. A fill-failure rate above 2 percent is a lower-severity ticket, since it means replicas are lagging.

### Service level objectives and alerting

We have SLOs for the user-visible journeys, not for individual services, on the theory that nobody cares whether `orders-api` is up if checkout works, and nobody forgives it if checkout is down while every service is green.

| Journey | SLI | Objective (30 days) |
|---|---|---|
| Browse and search | requests answered successfully under 800 ms | 99.5% |
| Add to basket and view basket | successful responses | 99.9% |
| Place order | order created and payment attempt started, successfully | 99.9% |
| View order status | successful responses | 99.7% |
| Confirmation messages | sent within 5 minutes of payment | 99% |

Alerts are based on burn rate against these objectives, with a fast window (page if the budget is burning at 14x over one hour) and a slow window (ticket if 2x over three days). Symptoms page; causes ticket. This is a principle that gets violated whenever a team feels nervous about a component, and the result is that the on-call rotation accumulates noisy pages until someone does a purge. A purge was done in January 2025, reducing weekly pages from about 40 to about 9.

The on-call rotation is per team, with Platform acting as a second line. Handovers happen Tuesday mornings (not Monday, since Monday is the day everything that broke over the weekend is first noticed by humans), and each handover has a short written note. Incident reviews are blameless in the usual sense. Their output is a document in the `incidents/` directory of the engineering wiki, numbered INC-nnnn as in the cache section above, with a required "what would have caught this earlier" section. That last section is the one that most often leads to a new dashboard panel or alert.

## Performance budgets

Budgets exist so that arguments about speed can be about numbers. They are set per journey and decomposed per hop, and every budget has an owner. They are measured at the service's own edge (server-side time) unless stated otherwise, from production metrics, over a rolling seven-day window, at the 95th percentile unless stated otherwise.

### End-to-end budgets

| Journey | p50 | p95 | p99 | Measured at |
|---|---|---|---|---|
| Product listing page API | 90 ms | 250 ms | 600 ms | `storefront-web` |
| Product detail API | 70 ms | 200 ms | 450 ms | `storefront-web` |
| Search query | 120 ms | 350 ms | 800 ms | `search` |
| Basket view and update | 80 ms | 220 ms | 500 ms | `storefront-web` |
| Create order | 250 ms | 700 ms | 1500 ms | `orders-api` |
| View order (cached read) | 25 ms | 80 ms | 200 ms | `orders-api` |
| Apply a change to an order (fresh read, domain operation, commit) | 120 ms | 350 ms | 900 ms | `orders-api` |
| Order history page (20 orders) | 60 ms | 180 ms | 450 ms | `orders-api` |

"Time to first byte of the confirmation page" is tracked as a front-end metric by the Storefront team and is outside this document's scope; for what it is worth, the server-side budgets above are set so that it comes in under 400 ms at p95 on a decent connection.

### Decomposition of the order read path

A cached read of one order should spend its 80 ms p95 roughly as follows, and anyone who adds a step to this path needs to say where the time comes from.

| Step | p95 allocation |
|---|---|
| `edge` and TLS (already-warm connection) | 5 ms |
| Authentication and authorisation | 10 ms |
| Cache lookup (network round trip plus decompression) | 6 ms |
| Deserialisation into the order dict | 2 ms |
| Response shaping | 8 ms |
| Reserve (headroom, GC pauses, noisy neighbours) | 49 ms |

The large reserve is not an accident. We would prefer to run with a lot of slack in a read path that is exercised thousands of times a minute. A miss adds a replica read (budgeted at 25 ms p95) and the fill (3 ms); with a 90 percent hit ratio, the blended p95 is comfortably inside the target, but the p99 is dominated by misses and by the occasional replica that is catching up.

The change-applying path is more demanding because its primary read bypasses the cache. The 350 ms p95 divides roughly into authentication (10 ms), the primary read (35 ms), the domain function itself (under 5 ms; this is plain computation and the unit tests assert a ceiling on it for a record with 200 lines), the transaction write including the outbox row (60 ms), the commit (40 ms), the post-commit cache refresh (10 ms), and response shaping (8 ms), with the rest again held in reserve. The commit step is the one that varies most, because the `orders` cluster's synchronous standby is in the same region but a different availability zone. A change in the cluster's synchronous commit settings was considered in 2024 to shave the p95 and rejected because it would weaken durability, which we value more than 40 ms.

### How the budgets are enforced

Budgets are written down in each service's `service.yaml` and compared against production by a nightly job, which produces a one-page report per team. A service that is over budget for three consecutive weeks gets an item on its team's board; this is a soft process, but it has worked better than hard gates, which people routed around. New endpoints must come with a budget in their PR description. Reviewers have, on occasion, asked "where will the time go?" and the PR's author has, to their credit, once or twice withdrawn the PR rather than answer.

A last remark, from the 2023 rewrite of this part, which still seems right. The budgets are not a promise to customers and they are not a performance target to be beaten. They are a tripwire. When a number drifts, the interesting question is not "how do we get it back" but "what changed", and in our experience the answer is nearly always one of: a new synchronous call on a hot path, a cache whose hit ratio dropped, or a database that has quietly outgrown its instance type. The observability section above exists so that those three answers are quick to find.

Forward references: the rules governing individual order operations are in Part 3. Money handling and payment provider specifics are in Part 4. Messaging and customer-communication rules are in Part 5. Data protection, retention, and logging rules are in Part 6. Runbooks for each of the incidents mentioned above, and for a dozen that were not interesting enough to describe here, are in Part 7.

# Part 2 — Money

This part of the design document covers everything in the Larkspur Supply platform that touches money: how we get paid, how we remember that we got paid, how we tell the tax authorities and our customers about it, and how the finance team closes the books each month. It was started by Henrik Dahl in the spring of 2021, when the shop was still one Django app and a cron box, and it has been edited by at least a dozen people since. Where a section carries a name in brackets, that person was the last to rewrite it substantially and is the right first contact. Where it does not, assume nobody currently owns the prose and the code is the better source of truth.

Money touches nearly every other part of the system, so you will find forward and backward references to Part 1 (orders and the catalogue), Part 3 (fulfilment and warehouses) and Part 4 (customer support tooling). References are written as "see Part N, *Section name*". If a section name has changed since this was written, search for the nearest heading; we have given up trying to keep numbered anchors stable.

A word on tone. Finance is the one area where "it mostly works" is not an acceptable state, because a bug does not show up as an unhappy customer on Twitter, it shows up as a discrepancy of 412.17 EUR in a spreadsheet three weeks later, found by someone who has to ask an engineer to work out which of 9,000 orders caused it. A lot of what follows is therefore about making discrepancies findable rather than about preventing them outright. We prevent what we can; we make the rest loud.

---

## Payments and the payment provider

### Who we use and why

Larkspur takes card payments, and a small but growing share of wallet and bank-redirect payments, through a single external payment provider. We say "the provider" throughout this document rather than naming it, partly because the provider has changed once already (see the history below) and partly because the integration is deliberately behind one module, `shop.payments`, which is the only place in the codebase allowed to import the provider's client library. The rest of the system talks to `shop.payments.PaymentGateway`, a thin interface with roughly eight methods, and to the `Payment` model, which is our local mirror of what the provider knows.

We chose a single provider for both the EU and the US storefronts because the alternative, one acquirer per region, roughly doubles the reconciliation work and we were not willing to pay that cost for the marginal improvement in authorisation rates that Marit Solberg's 2022 analysis suggested. That analysis is still in the finance wiki. The short version: for our basket sizes and customer mix the difference between a regional acquirer and the provider's pooled routing was under one percentage point of authorisations, which is real money at our volume but not enough to justify a second integration. We said we would revisit it if US volume ever passed a third of total. It has not, though it is closer than it was, and the question is on the roadmap for next year.

### Authorisation and capture

We use the two-step model: authorise at checkout, capture later. This is not the simplest model, and several engineers have asked over the years why we do not simply charge the card when the customer clicks "Pay". The reason is physical. A large share of our catalogue ships from more than one warehouse, and some items, particularly the heavy garden goods and anything made to order, can turn out to be unavailable between the click and the pick. If we charged immediately we would be reversing a meaningful fraction of payments, and customers read an unexpected reversal on a statement as a problem even when the money comes straight back. So the checkout flow authorises, and the capture happens when fulfilment tells us what is actually going out of the door.

The sequence for an ordinary order is:

1. **Checkout submits.** The browser has already exchanged card details for a provider-side payment method token using the provider's hosted fields. Our servers never see the card number. The checkout handler calls `PaymentGateway.authorise(order, token)`.
2. **Authorisation result.** The provider answers synchronously with one of: authorised, declined, or "requires action" (the customer must complete a 3-D Secure challenge). In the third case we return a redirect to the front end, and the final result arrives later by webhook. The `Payment` row is created in state `pending` before we call out, with an idempotency key derived from the order id and an attempt counter, so that a crashed request cannot produce two authorisations.
3. **Order moves forward.** When the `Payment` reaches `authorised`, the order leaves the checkout state machine described in Part 1 and becomes visible to fulfilment.
4. **Capture.** When a shipment is confirmed by the warehouse (Part 3), the fulfilment service calls `PaymentGateway.capture(payment, amount_cents)`. Capture amounts are in whole cents, in the currency of the payment (see *Currencies* below). A capture may be for less than the authorisation, which is the whole point of the exercise, and a single authorisation can be captured in more than one piece when an order ships in several parcels.
5. **Settlement.** The provider settles captured funds to our bank account on its own schedule, typically two business days later in the EU and one to three in the US, batched into payouts. Settlement is what finance cares about; capture is what the order cares about; the two are linked only by the reconciliation described below.

Authorisations do not last forever. Card networks let an issuer drop an authorisation after roughly a week, and the provider's documentation is deliberately vague about the exact number, which varies by network and issuer. In practice this means an order that sits unshipped for more than about five days is at risk of having its authorisation expire under us. A nightly job, `payments.refresh_authorisations`, looks for payments in state `authorised` older than four days with no capture and asks the provider for a fresh authorisation using the stored payment method. It is not elegant. It fails more often than anyone would like for cards that have been replaced in the meantime, and when it fails it raises a support task, not an exception. See Part 4, *Support queues*, for how those tasks are worked. Pavel Novak has a half-written proposal to replace the whole mechanism by capturing earlier for in-stock single-warehouse orders, which would shrink the problem rather than solve it.

### The `Payment` model

The `Payment` model holds: our id, the order id, the provider's reference, the currency, the authorised amount in cents, the captured amount in cents, a state, and a JSON blob of the last provider response, kept for debugging and for the reconciliation job. The state set is small: `pending`, `requires_action`, `authorised`, `partially_captured`, `captured`, `failed`, `voided`. It is a status column and not a ledger. In particular, it is **not** where we record the history of money movement; it is overwritten as things change. The record of what happened, in order, lives in the journal (next section). That distinction was learned the expensive way and is the reason the journal exists.

The captured amount is a running total. If you find yourself wanting to add a field to `Payment` that records "what happened at time T", you probably want a journal entry instead, or a provider webhook event row, which we also keep (below).

### Webhooks

The provider tells us about asynchronous events by POSTing to `/hooks/payments`. These include 3-D Secure completion, delayed bank-redirect confirmations, capture confirmations, asynchronous failures, payout creation, and the occasional dispute notice. Our handling rules are few but strict:

- **Verify the signature first**, before parsing anything. The signing secret rotates; the handler accepts the current and the previous secret for 48 hours after a rotation. Kasia Wójcik owns the rotation runbook.
- **Persist before processing.** The raw body, headers and arrival time go into `payment_webhook_events` in the same transaction that decides whether we have seen the event id before. Anything else is processed from that row, never from the request. This has twice let us replay a day of events after a bug fix, which is the entire argument for doing it this way.
- **Return 200 quickly.** We acknowledge as soon as the event is stored and enqueue processing on the `payments` queue. The provider treats a slow response as failure and will retry, which gives us duplicates for no benefit.
- **Handlers are idempotent and order-tolerant.** The provider does not guarantee ordering, and we have seen a capture confirmation arrive before the authorisation confirmation it depends on. Each handler looks at the `Payment` row's current state and the event's own timestamp and does nothing if the event is stale. A handler that cannot decide whether it is stale parks the event with status `deferred`, and a sweeper re-queues deferred events after ten minutes.

### Retries

There are three distinct retry situations and they have different owners, which has caused confusion.

*Our calls to the provider.* `PaymentGateway` wraps every outbound call with a retry policy for network-level failures and provider 5xx responses: three attempts, exponential backoff starting at 400 ms, always with the same idempotency key. We do not retry declines, and we do not retry anything the provider labels a client error. The idempotency key is the crucial part; without it a retried capture could capture twice, which is exactly the class of incident this section is trying to make impossible.

*The provider's calls to us.* The provider retries webhooks for up to three days with increasing gaps. We do nothing special beyond the idempotency described above, except that after about 24 hours of failing deliveries an alert goes to the payments channel. If we are down for longer than three days we have bigger problems, but the reconciliation job (below) would still find any missing events.

*Customer-facing retries.* If an authorisation is declined the customer can try another card; each attempt is a new `Payment` row linked to the same order, with an incrementing attempt counter in the idempotency key. We cap attempts per order per hour to protect against card-testing bots; the cap lives in `shop.payments.limits` and is tuned by the fraud contact, Ines Carvalho, not by engineering.

### Reconciliation with the provider

Everything above is how we believe we are getting paid. Reconciliation is how we check. Every day at 04:30 UTC, `payments.reconcile` fetches the provider's settlement report for the previous day: a list of every captured amount, and every payout, with the provider's references. It then compares, per currency:

1. the set of provider references in the report against the set we hold in `Payment`;
2. the amounts the report says were captured against the amounts our `Payment` rows say;
3. the totals the provider says it paid out against the totals that arrived in the bank statement feed, which finance uploads daily from the bank's export.

Reconciliation only works because the journal sees every movement once. Any operation that changes what a customer owes, or what we have given back, writes exactly one entry with `shop.journal.write(order["id"], kind, cents)`: `kind` is `refund`, `discount` or `fee`, and `cents` is the positive whole number of cents that moved. Money given back by a cancellation is a `refund`. Operations that move no money write nothing, and neither does an operation that is turned away: the auditors' import rejects zero-cent lines, and a line for a note or a change of owner shows up in their sampling as a movement nobody can explain.

The first two comparisons are automatic and produce a `reconciliation_run` row with counts and a list of exceptions. The third is semi-manual and is described under *Month-end close* since it is mostly finance's work. A fourth comparison, between the provider's report and the finance journal, was added in 2023 and is described in *The journal* below. It is the one that actually catches our own bugs.

Exceptions fall into four buckets, and the finance team has names for each: **ghosts** (the provider has a capture we do not know about), **orphans** (we think we captured something the provider has no record of), **drifts** (both sides know about it but disagree on the amount), and **lates** (the provider's report for the day was published after our run started, so everything looked missing). Lates are by far the most common and are usually cleared by the 08:00 rerun. Ghosts are the worrying ones; in four years we have had three, all traced to the same ordering bug in the capture-confirmation webhook handler, which Ola Berg fixed in 2023 and whose regression test is, by common consent, the best-commented test in the repository.

### Things we have not solved

- We do not yet handle disputes (chargebacks) end to end. Notices arrive by webhook and create a support task; the response workflow, evidence upload and the accounting for a lost dispute are manual and live in the finance wiki. This is the largest remaining gap in the integration and has been "next quarter" for three quarters.
- Wallet payments settle with slightly different reporting, and the reconciliation job has a special case for them that is the ugliest function in `shop.payments.reconcile`. Cleaning it up is a good starter project for someone who wants to learn how the report format works.
- We have no story for a second provider as a hot standby. If the provider has a long outage, checkout is down. We accepted this risk explicitly in 2022. The discussion is linked from the architecture decision records, and the decision stands.

### A short history of the payments integration

The first version of the shop, in 2018, charged cards directly at checkout through a provider that no longer exists in our stack; the code for it lived in `shop/billing.py` and was, in the words of the engineer who wrote it, "a function with an opinion". It had no webhooks at all. We learned about failed captures when a customer wrote in. In 2020, during the first pandemic surge, volume tripled in a month and the polling approach fell over: the nightly job that asked the old provider about every open order started taking longer than a night. The migration to the current provider took the best part of five months in 2021, ran both providers in parallel for the last six weeks, and is the reason the `Payment` model has a nullable `legacy_reference` column that nobody has had the courage to drop. The migration is also what produced the principle that the provider is only ever touched through `shop.payments`, which we now enforce with an import-linter rule in CI.

---

## The journal

### What it is

The journal is the finance team's append-only record of money movements. It is a table, `journal_entries`, written to through exactly one function:

```python
from shop import journal

journal.write(order_id, kind, cents)
```

Every entry has an order id, a `kind` (a short string naming what sort of movement this is), an amount in whole cents, and a timestamp and sequence number that the function fills in itself. Entries are never updated and never deleted. If an entry turns out to be wrong, the correction is a further entry. There is no `journal.update()` and no `journal.delete()`, and the database role the application connects with has `INSERT` and `SELECT` privileges on the table and nothing else. This is enforced by Postgres, not by convention, and it is the single most important property of the whole thing. Do not "temporarily" grant more.

The list of valid kinds is owned by the finance team and kept in the finance section of the repository's `docs/` tree; it is changed by a pull request that finance must approve. The module refuses unknown kinds. We deliberately do not list them here, because this document is a design narrative and the list is a living contract with accounting, and two copies of it would drift. If you need to know what the journal currently says about some operation, consult the finance-owned list and the owning team's section, not this part.

### Why it exists

Before the journal there was the `Payment` model, an `orders.total` column, and a lot of faith. That was fine until the first external audit in 2021, when the auditors asked a deceptively simple question: for this order, show me every movement of money, in the order it happened, as it was known at the time. We could not. `Payment` held the latest state. The order held its latest totals. The provider's dashboard held the true capture history but only for 13 months and in a format we did not control. Reconstructing a single order took an engineer most of an afternoon; the auditors wanted forty of them sampled.

The design that came out of that was the simplest one that would answer the question, and deliberately not clever. Alinta Reyes, then our finance controller, wrote the requirements on one page:

1. Every movement of money gets a line, written at the moment we decide it happened.
2. A line can never be changed afterwards.
3. Lines can be summed per order and per period without joining anything else.
4. The auditors must be able to get all of it without asking us.

Everything about the journal's design follows from those four lines. The journal is not a general event log (we have one of those, and it is for engineers). It is not the source of truth for order state (that is the order). It is not a replacement for the provider's records either, which remain the authority on what actually happened on the card networks. It is our own account of what we believe happened and when, kept in a form accountants trust.

### Why a function and not a model

`journal.write` is a plain function, not a Django model method, for reasons of discipline rather than technology. A model invites `.save()` calls, bulk operations, admin edits and fixtures. A function invites one thing. The function opens its own short transaction when none is active, joins the caller's transaction when there is one, and assigns the sequence number from a Postgres sequence so that ordering is unambiguous even when two writers race. The sequence has gaps, because a rolled-back transaction still consumes a number; finance knows this and the nightly import tolerates gaps but not reordering or duplicates.

If the caller's transaction rolls back, the journal entry rolls back with it. That is intentional and subtle: an entry means "we decided this happened and the decision stuck". Code that wants to journal something *and* survive a rollback of the surrounding work has the wrong mental model, and should be talked out of it in review.

### The auditors' nightly import

At 02:00 UTC an export job writes all entries with a sequence number above the last exported watermark to a dated CSV file and an accompanying checksum file, and places both in a bucket that the external auditors have read-only access to. The auditors' own tooling pulls from that bucket every night and loads the data into their working papers. Our side of the arrangement is therefore small: produce the file, make the file correct, never alter a file once it is published. The file format is versioned in its first line; a change to the format needs thirty days' notice to the audit firm, a rule that sounds bureaucratic until you imagine their import failing silently.

The export job checks three things before publishing and refuses to publish if any fails: sequence numbers are strictly increasing within the file, the first sequence number is greater than the previous file's last, and the number of rows matches a `COUNT(*)` taken in the same snapshot. A refusal pages the on-call engineer, not finance. In four years it has paged twice, both times because of a deploy that held a long transaction open across the export window and made the snapshot disagree with itself.

One consequence worth knowing: because the auditors import nightly and keep what they have imported, a journal entry that has been exported is, practically speaking, history that other people hold copies of. This is the real reason corrections are additive. Even if the database permitted an update, the update would diverge from the auditors' copy and nobody could tell which was right.

### Reconciliation of the journal against the provider

Starting in 2023 the daily provider reconciliation (see above) gained a fourth comparison: the provider's settlement report against the journal, per order and per currency. This is the check that turned the journal from a record we hoped was complete into one we know is. It sums the entries for each order that relate to money moving through the provider and compares the net to what the provider reports for the same references. A mismatch becomes a drift exception, with the order id and both amounts attached, and lands in the finance team's queue before 09:00 their time.

In the first month after turning it on this found 37 orders where the journal and the provider disagreed, which was humbling. Thirty-four were the same root cause: a code path that adjusted the money movement without telling the journal. The remaining three were provider-side adjustments we had no way of knowing about. The code path was fixed, and for the three the finance team added a documented procedure and a way to record the correcting entry. It is now rare for the comparison to produce anything and the team treats each exception as a bug to be root-caused, not as a ticket to be closed.

A detail that matters for anyone building on top: the comparison runs on the provider's day boundaries, which are not ours. An entry written at 23:58 UTC for a capture the provider stamps at 00:01 will appear as a mismatch in the first day and clear in the second. The job tolerates one day of lag before raising an exception, so alerts about brand-new mismatches should be read with the timestamps in hand.

### History

- **2021.** First version, written in a fortnight after the audit finding. The table had no sequence column and relied on `created_at`. Two entries with identical timestamps, written by two workers, exposed the problem within the week.
- **2021, autumn.** Added the Postgres sequence and the `INSERT`/`SELECT`-only role. Moved the module from `shop/finance.py` to `shop.journal` and made `write` the only public function.
- **2022.** The auditors' nightly import replaced a monthly manual extract. Previously someone in finance ran a query on the first working day of each month and emailed a spreadsheet. The change took the month-end close (below) from eleven working days to eight, and let the auditors sample from the same data finance used.
- **2023.** The fourth reconciliation comparison, described above. Also, the kind list moved into finance's hands; before this, engineers had been adding kinds in pull requests with only another engineer reviewing, and finance found out when a new word appeared in a report.
- **2024.** Per-period totals became a materialised view refreshed after each export, replacing a slow ad hoc query that the controller's team ran during close. The view is read-only and rebuildable; it is not a second source of truth.

### Things people ask

*Can I read from the journal in application code?* Yes, through the helper functions in `shop.journal.queries`, which are read-only. Please do not build business logic that depends on summing journal entries in a hot path; the journal is optimised for append and for nightly bulk reads, and a per-request aggregate across a large order history is a performance incident waiting to be written.

*Can I write entries in a test?* Tests run against a scratch database where the role restrictions do not apply, but the module's own checks still do. Use the `journal_fixture` to start from an empty table and assert on `journal.entries_for(order_id)` rather than on raw SQL; that keeps the tests valid if the physical table layout changes.

*Can I backfill?* Only finance can authorise a backfill, and it is done by writing new entries through `journal.write` with the real timestamp recorded in the entry's reference text, never by inserting rows directly. The sequence number then reflects when finance recorded it, which is honest.

*What about orders that existed before the journal?* The first export includes an opening-balance set, produced by a one-off script that is kept in the repository's `scripts/archive/` directory and which nobody should run again.

---

## Tax

### Scope

Larkspur sells to consumers in the EU and in the United States. Tax is therefore two quite different problems stuck together: value-added tax in the EU, where the tax is a defined part of the price and the shop is the collector, and sales tax in the US, where the amount depends on where the buyer is and on the nexus we have established, and where the rules are a patchwork we would not wish on anyone. We handle the first in-house and, for the second, rely on a tax calculation service. This section describes both and the seam between them.

### EU value-added tax

Prices shown to EU customers are tax-inclusive, as consumer law in most member states requires. The catalogue stores a net price in cents and a tax class; the storefront multiplies in the rate for the destination country. Each tax class (`standard`, `reduced`, `zero`, and a handful of country-specific oddities for things like certain plant products and books) maps to a rate per member state in the table `tax_rates`, which is effective-dated: a row has a `valid_from` and, when superseded, a `valid_to`. A rate change is made by adding a row, never by editing one, for the same reason the journal is append-only: an invoice issued last March must be explainable in December.

Since the One Stop Shop scheme took effect in July 2021, we charge the rate of the customer's country on cross-border sales, and file a single quarterly return through the scheme in the member state where we are registered, instead of registering in every state we sell to. Before that date, we were registered in three states and the returns were a source of much sorrow. The quarterly OSS return is prepared by the finance team from a report that engineering maintains, `reports/oss_quarterly`, which groups taxed sales by destination country and rate. That report is the one place where engineering and the tax adviser, an outside firm, meet directly; changes to it go through finance.

Which country's rate applies is determined by the shipping address, with the billing address as a fallback for items with no shipping, such as gift vouchers when we sell them digitally. The address determination lives in `shop.tax.jurisdiction`, and has a short list of special territories (for example parts of member states that sit outside the EU VAT area) with their own handling. A special-territory sale to a private customer is treated as an export from the VAT area, with the customs implications that follow. Stefan Lindqvist maintains the list and updates it when the tax adviser sends a bulletin; it has changed four times in three years, which is more often than you would guess.

Business customers with a valid VAT number can buy without VAT charged, under the reverse-charge mechanism, once we have validated the number. Validation calls the EU's VIES service, which is notoriously unreliable. The checkout therefore treats VIES failures as "not validated", charges tax normally, and lets the customer reclaim it through the invoice correction process finance runs by hand. We considered caching positive results for a period and decided that a number's validity can change and an out-of-date "valid" is worse than a retry. The decision is recorded in the ADR index under "VIES behaviour".

### US sales tax

Sales tax in the US depends on the destination state, county, city and sometimes special district, on the product category, and on whether the state has decided that a marketplace-style rule or a threshold applies to us. We do not try to know this ourselves. We call an external tax calculation service at checkout, with the line items, their categories and the full destination address, and it returns the tax per line and a breakdown by jurisdiction. We store the response on the order, and we store the service's transaction reference, because the service also files and remits for the states in which we have asked it to, and its reports are what finance reconciles.

Because the answer comes from a remote service, the checkout has to cope with that service being slow or down. If the call fails, the checkout waits briefly and retries once; if it still fails, it falls back to a conservative estimate computed from a table of state-level rates, shows the customer that the amount is estimated, and flags the order for a recalculation job to resolve before the payment is captured. The estimate has never been wrong enough to matter in aggregate, but individual customers dislike a changing total, and Ellen Park's team has a dashboard on the rate at which fallbacks occur. The target is below 0.1 percent of US orders. It has been closer to 0.4 in busy weeks.

Nexus changes are a business decision, not an engineering one. When finance tells us that a new state's threshold has been crossed, someone updates the service's registration list and a feature flag, `tax.us.nexus_states`, so that our own fallback table knows to include it. The flag is the single place engineering needs to touch.

### Where tax appears in the system

Order lines carry a tax class, a tax amount in cents, and the rate applied, so that the values on a historic order do not change when rates do. Order totals are the sum of line values and tax as the storefront displayed them. Shipping, which is taxable in some jurisdictions and not in others, is treated as its own line with its own class, a decision that cost two weeks in 2022 and saved a much larger amount of trouble afterwards.

Tax amounts reach the journal and the invoice through the order; neither recomputes them. If you are tempted to calculate tax in a third place, please talk to Stefan first. We have had incidents caused by two code paths that each calculated the right thing differently.

### Reports and filings

| Report | Who consumes it | Cadence | Source |
|---|---|---|---|
| OSS quarterly return | Tax adviser, via finance | Quarterly | `reports/oss_quarterly` |
| EU domestic VAT return (home state) | Tax adviser, via finance | Monthly | `reports/vat_domestic` |
| US sales tax summary | Finance, to compare with service filings | Monthly | Service report plus `reports/us_tax_summary` |
| Tax class audit | Engineering and finance | Twice a year | `reports/tax_class_audit` |
| Intrastat-style goods movements | Finance | Monthly | Part 3 shipment data, plus `reports/intrastat` |

The twice-yearly tax class audit is a quieter ritual. It lists every catalogue item with its tax class and a sample of how it was taxed in each country, and finance reviews it with the tax adviser to catch misclassification. Most findings are catalogue-side (a new item imported with the default class when it should have been reduced), and a surprising number are caused by suppliers' feed files with mislabelled categories. See Part 1, *Catalogue ingestion*, for the ingestion checks that now catch the commonest case.

### Open questions

- Digital items (e-gift vouchers, plant-care e-books) have different rules in different places, and our current handling is a handful of special cases. A proper treatment would model the product type and the customer's location evidence explicitly; we have the design but not the time.
- Post-Brexit sales to Great Britain are handled as an export with the buyer responsible for local import taxes, which is increasingly unpopular with British customers. Registering in the UK is a finance decision with an engineering cost of roughly a quarter, and the numbers are being gathered.
- A consolidated "tax view" of an order, for support, would save the support team a great deal of time. At present they read three screens.

---

## Month-end close

### What it is

At the end of each calendar month the finance team closes the books for that month. In practical terms this means: all the money movements of the month are reconciled to the bank and the provider; revenue is recognised for the period; accruals are posted; tax figures are agreed; and the month is declared closed, after which its numbers are the ones that go into management reporting, the board pack and, eventually, the statutory accounts. The close is a finance process first and an engineering concern second. Engineering's role is to provide data, to keep the platform from surprising the people doing the close, and to be reachable.

The close takes eight working days now, down from eleven in 2021 and fourteen in 2019. The finance leadership's goal is five. Most of the gain so far has come from automating the reconciliation, not from anything clever.

### The people

- **Controller** (currently Alinta Reyes's successor, Dorothea Kimani) owns the close and decides when a month is closed. Nobody else may declare it.
- **Senior accountant, revenue** (Tomás Ferreira) runs the revenue recognition and the bank reconciliation.
- **Senior accountant, tax** (Hana Yilmaz) prepares the tax numbers and liaises with the tax adviser.
- **Finance operations analyst** (a rotating role, currently Maëlle Dubois) works the exception queues: the reconciliation exceptions, the unmatched bank lines, the manual adjustments.
- **Engineering liaison** (a named engineer from the payments team, rotating monthly) is the person finance contacts when the data looks wrong. During the close this person is on a lighter load and is expected to answer within the working hour.
- **External auditors** appear at quarter-end and year-end, not monthly, but their nightly import (see *The journal*) means their data is current throughout.

### The checklist

The authoritative checklist is a document in the finance wiki that the controller edits. The following is the version at the time of writing, included because engineers often ask what the rhythm is and because several steps depend on engineering data.

| Day | Step | Owner |
|---|---|---|
| WD1 | Start of close is announced; the close window opens. | Controller |
| WD1 | Confirm the provider reconciliation for the final day of the month ran and its exceptions are triaged. | Ops analyst |
| WD1 | Pull the bank statement feed for the whole month and check there are no gaps. | Revenue accountant |
| WD2 | Match provider payouts to bank lines; list unmatched items. | Revenue accountant |
| WD2 | Review the journal's period totals against the provider's monthly settlement summary. | Ops analyst |
| WD3 | Resolve or explain every drift exception from the month. | Ops analyst, with engineering liaison |
| WD3 | Prepare the shipment-based revenue cut-off using Part 3's end-of-month shipment data. | Revenue accountant |
| WD4 | Post revenue recognition and deferred-revenue entries. | Revenue accountant |
| WD4 | Post accruals (carrier invoices not yet received, provider charges, payroll). | Controller |
| WD5 | Tax figures agreed: domestic VAT, OSS data for the quarter, US sales tax summary. | Tax accountant |
| WD6 | Draft management accounts circulated within finance. | Controller |
| WD7 | Review meeting; open items assigned or accepted. | Controller and team |
| WD8 | The month is declared closed. | Controller |

Everything between WD1 and WD8 is subject to slipping, and it does: in an average month the controller moves two or three items. Quarter-end closes carry additional steps for the auditors' review and the OSS return, and add a day or two.

### Timing and the flag

The close does not start the instant the calendar rolls over, because the provider's report for the last day of the month is not final until the early hours of the first. It starts when the controller announces it, which is typically before 09:00 on the first working day, and ends when the controller declares the month closed. While it runs, a flag is set in the platform that engineers can read as `shop.calendar.closing()`, which returns `True` from the announcement to the declaration and `False` otherwise.

The flag is set and cleared by the controller through a small internal admin screen. It is not computed from the date. This is a deliberate decision: a computed flag would be true on a fixed schedule, which is wrong in the months where the close starts late because of a holiday or a data problem, and wrong again when it overruns. The flag is stored in a single row in the finance schema, cached for sixty seconds by `shop.calendar`, and the admin screen writes an audit record of who changed it and when, to answer the inevitable question "who left it on?". Twice in three years someone has. The second time it stayed on over a weekend, which prompted the reminder that is now emailed to the controller every morning the flag is on.

If you are writing code that needs to know whether a close is in progress, call the function; do not reimplement it, and do not cache its result for longer than the module already does. How the rest of the platform behaves while it is true is described by the teams that own those behaviours, in their own sections, not here.

### Engineering's duties during the close

These are about people, not code:

1. The engineering liaison is announced in the payments channel on WD1 and answers questions on the same day. If the liaison is unavailable, the payments team lead covers.
2. Deploys to the payments and finance services follow a more cautious cadence from WD1 to WD8: not forbidden, but they need the liaison's acknowledgement in the deploy ticket. This is a norm, not a technical control, and it is mostly followed.
3. Ad hoc data requests from finance during the close take priority over feature work. Most are short: "show me every order with a drift exception in the last week and what the journal says about each". We keep a collection of saved queries for the common ones, in the finance wiki, and add to it whenever someone has to write a new one twice.
4. After the declaration, a short retrospective note records anything surprising. These notes are where the idea for the fourth reconciliation comparison originally came from.
While the flag is up the journal must not grow. An operation that would write to it does nothing and gives the code `period-closed`. Notes and moving an order to another account write nothing to the journal, so the desk carries on with those during the close.

### Why eight days

Eight is a result, not a target. The big rocks are the bank reconciliation, which depends on the bank's own feed and cannot be speeded up from our side; the carrier invoices, which arrive late and are accrued; and the review loop. The reconciliation tooling takes about thirty minutes of the controller's team's time on a good day, compared with two working days when it was manual. The remaining fat is mostly in waiting for people. The finance team would like engineering to produce a "pre-close" report on the 28th that flags likely exceptions before the month ends; this is a good idea that has been on the backlog since the 2023 retrospective.

---

## Invoices and receipts

### The distinction

An **invoice** is a tax document. In most of the EU, and for our business customers everywhere, we must issue one with specified content: our legal name and address and VAT number, the customer's details where required, a unique sequential number, the date, the supplied goods, the tax by rate, and the total. A **receipt** is a friendlier record of payment, and is what the ordinary consumer wants and receives by email; for consumers in the EU, the receipt carries enough information to serve as a simplified invoice where national rules allow, and for the few countries where they do not, the full invoice is issued instead. In the US there is no equivalent requirement for ordinary consumer sales, and the receipt is just a receipt.

In the code, both are generated by `shop.documents`, which has a `render_invoice(order)` and a `render_receipt(order)`. They share a template layer and a common "document model" built from the order; they differ in which numbering series they draw from and in which fields are mandatory.

### Numbering

Invoice numbers are gap-free and sequential per legal entity and per calendar year. Gap-free is a legal requirement in several of our markets, and it is the reason invoice numbers come from a dedicated table with a row lock rather than from a database sequence, which would leave gaps whenever a transaction rolled back. Allocation therefore happens inside a transaction that also records the document, so a rollback releases the number. The cost is a short serialisation point at the moment of issue, which is acceptable at our volume. Receipts use a separate series with no gap-free promise, because they are not tax documents.

Numbers carry a prefix by entity and year, for example `LS-EU-2026-` and `LS-US-2026-`, followed by a seven-digit counter. The prefix is data, not code: the entity configuration lists it, and the counter resets each year through a new row.

### When documents are generated

A receipt is generated and emailed when payment is captured for a shipment, one per capture, so an order that ships in two parcels produces two receipts. An invoice is generated on the finance-side trigger for the month the supply took place, normally at shipment, and attached to the same email for customers who need one, or made available from the account page for customers who ask later. The document is rendered once and the resulting PDF is stored; later views serve the stored file and do not re-render, so that a change in the template or the address format never rewrites history. If a document was wrong, a corrected document is a new document that references the one it supersedes; the original stays.

Anything that changes after the document is issued, such as a later change to the customer's address, appears in the next document, not in the first. We have had long discussions with the tax adviser about the one scenario that does not fit this, a customer who supplies a VAT number after purchase and wants an invoice that shows no tax; the answer is a corrected invoice process run by finance, as described under *Tax*.

### Content and localisation

Documents are rendered in the customer's language where we have a translation (eight languages at the time of writing) and in English otherwise. Dates, number formats and currency symbols follow the locale, and the legal text is a per-entity, per-country snippet maintained by finance and the tax adviser, not by engineering. The legal text lives in a directory of Markdown files that finance edits through a pull request. We tried a web editor and nobody used it.

Amounts are printed from the cents stored on the order lines, and the totals on the document are the order's totals. The template does not do arithmetic of its own, a rule that Kasia Wójcik added after an incident in which a template summed a column of already-formatted strings.

### Storage and retention

Stored documents go to an object bucket with versioning, in the region of the entity: EU documents in the EU, US documents in the US. Tax law in the markets we operate in generally requires retention for between six and ten years; we keep them for ten, and the bucket has a lifecycle rule that moves documents older than two years to cheaper storage. Deletion is not possible for the application role; the retention controls are described in the data-protection section in Part 5. When a customer exercises a right to erasure, tax documents are exempt from erasure for the legally required period, and the personal data in them is retained under that basis, a position approved by our data protection officer.

### The customer's view

The account page lists every order with its receipts and, where applicable, invoices. The email attaches the receipt. For business customers, the account page offers a "request invoice" action that generates the invoice with the details they provide, if the supply has taken place. A frequent support question is "why do I have two receipts for one order?"; the answer is the parcel split above, and the support macro now says so.

### Open items

- Some customers want one consolidated invoice per month. This is easy to want and surprisingly hard to do well given the numbering rules; there is a design sketch from 2024 which nobody has had time to review.
- Structured electronic invoicing is becoming mandatory for business sales in several EU countries over the next few years. We will need to emit a machine-readable format alongside the PDF. The document model was built with this in mind, which is the main reason it exists as a separate layer, but the actual export has not been written.

---

## Currencies

### Two currencies

Larkspur trades in euros (EUR) and US dollars (USD). EU storefronts display and charge in euros, the US storefront in dollars. There are no other display currencies, and no customer can pay in a currency other than the one of the storefront they shop in. The simplicity of this is on purpose. Every additional currency multiplies the reconciliation work, the reporting work and the number of ways in which a number can be wrong, and the commercial case for a third has not yet been made. It was last considered when the UK business was being looked at, and the answer was still no.

### Prices are stored in whole cents

Everywhere in the system, a monetary amount is an integer number of the currency's minor unit, which for both our currencies is the cent. A price of 19.99 euros is stored and passed around as `1999`. The database columns are `bigint`, the Python values are `int`, and the JSON on our internal APIs carries integers. Floats and `Decimal` are not used for stored or transmitted amounts; where a calculation needs a percentage, it works from the integer and produces an integer, in a helper in `shop.money`, and nothing else in the codebase should invent its own way of doing so.

The reasoning goes back to the first version of the shop, which stored prices as floating-point euros and was, within a few months, producing totals that were a cent away from what the sum of the lines suggested. The migration to integer cents in 2019 touched about three hundred places and is the largest single refactor in the repository's history; the commit message simply reads "money is integers now".

Display is the only place where an amount becomes something other than an integer, and it happens in the presentation layer, via `shop.money.format(cents, currency, locale)`. That function knows about the decimal separator, the symbol placement and the thousand separator for each locale. Nothing upstream of it should ever contain a decimal point.

Because every amount is an integer, every amount also needs to carry its currency. A bare `1999` means nothing; it could be a cheap bird feeder or an expensive one. The convention is a small value object, `shop.money.Money`, for use inside services, and an adjacent `currency` field next to any amount column or JSON field in storage and APIs. Several older modules pass bare integers and rely on the surrounding context; they are being converted as they are touched. The journal is one of these older interfaces: `journal.write(order_id, kind, cents)` carries no currency of its own, because the currency is determined by the order, and the order knows which entity and storefront it belongs to.

### One currency per order

An order has exactly one currency, fixed at checkout from the storefront. It does not change afterwards, and all of its lines, its tax, its shipping and its payments are in that currency. This avoids a whole family of problems we have no wish to meet, such as an order with a EUR line and a USD capture. The one place where more than one currency meets is reporting, which is the next point.

### Reporting across currencies

Finance reports in euros, the group's reporting currency. USD figures are converted for the management accounts and the board pack, using a monthly rate that the controller sets at the start of each close (see *Month-end close*) from the central bank's published reference rate for the last working day of the month. The rate is recorded in `fx_rates` with the date and the source, and is never edited; a corrected rate is a new row. Daily operational dashboards use a rate refreshed each day from the same source, labelled as indicative, because people will otherwise compare them with the monthly figures and be confused when the numbers differ slightly.

The platform itself does not convert amounts between currencies at transaction time. There is no "exchange rate" in the checkout, because there is no cross-currency purchase. This is also why the exchange rate table is read by reporting jobs and finance tools and by nothing in the order path. If you find yourself importing `fx_rates` in a service that handles orders, stop and ask why.

### The provider and currencies

The provider takes payment in the order's currency and settles in the currency of the corresponding bank account: EUR to our euro account, USD to our dollar account. Because we have not asked for conversion, nothing is converted between capture and bank. The reconciliation (see *Payments and the payment provider*) is therefore always per currency and never across them, which keeps its logic simple and its numbers checkable by anyone with a calculator.

Prices in the catalogue are maintained separately for each storefront currency rather than derived from one by formula. This is a commercial choice made by the merchandising team, who set USD prices by hand for competitive reasons and for the usual price-point habits; it also means there is no single "base price" in the schema, a fact that surprises new engineers. See Part 1, *Pricing*, for how the price lists are structured.

### Mistakes we have made

- In 2020 a scheduled job that exported products to a marketplace formatted the USD price with a comma as the decimal separator because it inherited the locale of the server. The listing prices were mangled for about two hours, and the post-mortem produced the rule that formatting only happens in `shop.money.format`.
- In 2022 a report summed EUR and USD amounts as though they were the same unit, because the column was called `total_cents` and nobody had labelled it. The error was caught by the controller, who observed that the US share of revenue appeared to have doubled overnight. It was the origin of the currency-next-to-amount convention.
- In 2023 a developer proposed storing amounts as `Decimal` "to make the tests more readable". The proposal was declined after a conversation which did not take very long, and the test helpers now have a function that builds a `Money` from a readable string.
- In 2022 the consumer-protection review found discounts a cent short on small baskets, because the percentage was computed with Python's `round()`, which rounds halves to even. Both entities then committed to the rule that a fraction of a cent always goes to the customer: a discount is rounded up to the next whole cent, so 10% off 25 cents is 3 cents.

### What may change

The likeliest change is the addition of a third currency, pounds sterling, if the UK business case works out. The integer-cents design was always meant to accommodate that, as the pound has the same minor-unit structure. It would not accommodate currencies with no minor unit or with three decimal places, and we have no plan to sell in those. If we ever do, the design of `Money` will need a per-currency exponent, and the `shop.money` module is where that work would begin. In the meantime it is worth stating the assumption so that the next person to read this knows exactly what is being assumed: every currency we handle has a hundred minor units to the major unit, and every amount we store is a whole number of them.

---

*End of Part 2. Continue with Part 3 — Fulfilment and warehouses.*

# Part 3 — Trust, safety and compliance

This part collects everything that exists to keep Larkspur Supply from losing money to bad actors, from losing customers' data to worse ones, and from losing our right to operate to regulators and card networks. It is written by the people who run those systems day to day (Trust & Safety, the Payments platform group, and the small Privacy office that reports into Legal), and edited by engineering where the code is concerned. Where a section describes behaviour that is enforced elsewhere in the codebase, we try to link to the owning part rather than restate it, because restated rules drift.

A few conventions used throughout. Customer identifiers are the integer `customer_id` found in `shop.accounts`; we never use email addresses as keys in services, only in the identity service. "Provider" means our card payment provider, currently the same company that has been our provider since the 2019 migration; we deliberately avoid naming it in design documents so that the documents survive a vendor change. "T&S" is the Trust & Safety team, "Privacy office" is the two-person group under the Data Protection Officer (DPO), and "Payments platform" is the engineering team that owns `payments-svc`. Section references such as "see Part 2" point to the other parts of this document set.

The audience for this part is mostly engineers who have just been paged by something in it, and new joiners who want to understand why a checkout sometimes takes an extra second or why a particular support macro exists. It is intentionally more narrative than the other parts. Several of the mechanisms here exist only because of an incident, and the incident is the best explanation we have.

## Fraud signals

### The scoring pipeline

Every checkout attempt is scored synchronously by `risk-svc` before the payment authorisation request is sent to the provider. The call is made from the checkout orchestrator with a hard budget of 400 ms; if `risk-svc` does not answer in time, checkout proceeds with a fixed fallback score of 35 and the event is flagged `score_degraded` in the decision log so that analysts can find those orders afterwards. We chose proceed-with-fallback over fail-closed after the March 2022 outage of the feature store, when failing closed cost about a day of orders in the EU; the trade-off is explicitly accepted by T&S and Finance and is reviewed whenever the fallback is used for more than a few minutes in a week.

The score is an integer from 0 to 100. It is the output of a gradient-boosted model (retrained roughly every eight weeks by the Data science group, shadow-deployed for two weeks before promotion) combined with a small set of hand-written rules that sit on top. The model was originally a logistic regression; we moved away from it in 2021 when the rule list had grown past sixty entries and nobody could say which ones still earned their keep. The rules that survived are the ones that encode things a model trained on our own history cannot know:

- Anything the provider's network-level risk signal marks as "high" is floored at a score of 70, regardless of what the model says.
- Delivery to an address on the shared freight-forwarder list (maintained by T&S, roughly 1,900 entries, updated weekly) adds a fixed amount for orders over a threshold that T&S tunes per region.
- A mismatch between billing country and the region of the account (see [Regions](#regions)) is a feature of the model, not a rule, but T&S have asked more than once for it to become one. It stays a feature for now because the true-positive rate is much lower than people assume: expatriates, students and people buying gifts account for most of the mismatches.

Features come from three places. The first is the order itself: basket composition, value, shipping method, delivery address, how many distinct items of a high-resale category are in the basket. The second is the account: age, number of prior completed orders, the number of saved payment tokens, whether email and phone have been verified, time since last password change. The third is the session: device fingerprint hash, IP-derived geography and autonomous system, the time between landing on the site and checkout (fast is suspicious, and so is suspiciously uniform), and a bot-likelihood value from the edge layer.

Score bands drive the decision. These are defaults; each region has its own overrides in `risk_policy.yaml`, because the US and EU populations have different base rates and different tolerances for friction.

| Band | Score | Default action |
|---|---|---|
| Green | 0–39 | Authorise and proceed |
| Amber | 40–64 | Proceed, but request 3-D Secure / step-up authentication where the card supports it |
| Orange | 65–84 | Authorise, then hold the order for manual review before it is released to the warehouse |
| Red | 85–100 | Decline at checkout with a generic message |

The generic decline message is deliberate. Early versions told the customer "our fraud system has flagged this order", which turned out to be an excellent way to teach fraudsters which of their attempts to refine. The checkout now says only that the payment could not be completed and suggests trying another method. Support agents can see the real reason in the decision log but are instructed not to read it out.

### The manual review queue

Orange-band orders, plus anything a rule routes explicitly (first order over a value threshold, delivery address on a watch list, amber score with failed step-up), land in the manual review queue. The queue lives in the T&S console (see [Holds](#holds) for the console itself) and is backed by the `risk_cases` table owned by `risk-svc`.

An account the reviewers put on hold is frozen as far as orders go: no order of a held account may be changed, not even by a note (notes were how messages reached a ring through the desk in 2023), and no order may be moved onto a held account. Every order operation asks `shop.accounts.held()` first, before any other check, and stops with the code `account-held`.

Each case carries the order, the score and the top contributing features, the velocity flags, a snapshot of the account's history, and links to any previous cases on the same card fingerprint, device or address. Reviewers see the features in plain language ("account is 4 minutes old", "third distinct card on this device today"), not the model's internal feature names; the translation table is maintained by hand and is one of the more tedious artefacts in the system.

A reviewer can take one of four outcomes: **release**, **request verification**, **reject**, or **escalate**. "Request verification" sends the customer an email asking them to confirm the order through their payment app; this is a manual process and the single largest source of reviewer time. Reject means the authorisation is voided and the customer is told the order could not be processed. Escalate goes to a senior reviewer, usually for orders over 3,000 EUR/USD or where the reviewer suspects an ATO that should also lead to a hold.

Operational numbers, as of the autumn 2026 review:

- Roughly 1.3% of orders enter the queue.
- About 62% of those are released, 21% rejected, 12% are resolved by verification, and 5% escalated.
- The target is for 90% of cases to be decided within four hours during staffed hours (07:00 to 22:00 CET on weekdays, a reduced rota on weekends, and a US-based rota for the western time zones). Out-of-hours cases wait. We have debated an overnight rota several times; the cost of one has never beaten the cost of the delayed orders, though Finance reopens the question each time the order volume climbs.
- The queue has a hard ceiling for age: a case older than 36 hours is auto-escalated to the duty lead, and the authorisation is likely to have expired by then in any case, which is its own problem (see [Chargebacks](#chargebacks) for how expired authorisations interact with the provider).

## Holds

### Why holds exist

A *hold* is a flag, placed by a human in Trust & Safety, that marks a customer account as one that needs extra care. It is separate from the fraud score, and the difference matters. The score is an automated judgement about a single checkout attempt, recomputed each time. A hold is a standing decision by a person about an account, made on evidence that usually spans many sessions and often many systems, and it persists until another person lifts it. A score cannot express "this account's owner has told us their email was compromised and we are waiting for them to prove they are who they say"; a hold can.

Holds were introduced in 2020 after a run of account takeovers in which compromised accounts kept placing orders faster than anyone could review them. Before that, the only lever T&S had was to disable the login entirely, which was disproportionate for a legitimate customer whose credentials had been phished and which also locked the person out of their own order history while we sorted things out. A hold is a lighter, more targeted tool.

The reasons recorded for holds fall into a short list, stored as a reason code on the hold record:

| Reason | Typical origin | Rough share of holds |
|---|---|---|
| `ato_suspected` | Velocity signal, customer contact, credential-stuffing alert | 38% |
| `payment_dispute` | A chargeback or repeated disputes on the account | 22% |
| `identity_verification` | A verification request left unanswered | 14% |
| `legal_request` | A formal request from a court, regulator or law enforcement | 3% |
| `abuse_pattern` | Review found a pattern across accounts | 17% |
| `other` | Free text, requires a comment | 6% |

The `legal_request` reason is handled specially: only the Legal team can place or lift it, and T&S staff cannot see the content of the request, only that it exists. This arrangement came out of a conversation with outside counsel in 2022 and is the one place where the hold system respects a boundary between teams rather than just recording a decision.

### Where holds live and how code checks them

Holds are recorded in `shop.accounts`, the account module that every service depends on, rather than in `risk-svc`'s own tables. This was a deliberate decision in the original design review. The risk service is allowed to be down; the shop's accounts are not. Putting holds in the accounts module means that any service that needs to know whether an account is held can ask the same place that tells it the account exists, with no extra network hop to a service that might be degraded.

The interface is deliberately small:

```python
from shop import accounts

if accounts.held(customer_id):
    ...
```

`shop.accounts.held(customer_id)` returns a plain boolean. It answers for the account as it is at the moment of the call and nothing more: no reason code, no placer, no timestamp. Code that needs those goes to the hold history through the T&S API, which is access-controlled and audited. This is intentional: the reason for a hold is sensitive (it may mention a legal request, or a suspicion that the customer is not who they claim to be), and the fewer places that can see it, the better. Engineers should be wary of any change that makes the reason more widely available, even in a debug log.

The function reads from a small in-process cache that is invalidated by a message on the account-events topic, with a hard cap of 30 seconds on staleness. That cap was chosen by T&S, who judged that a half-minute lag between placing a hold and its taking effect everywhere was acceptable, and it matches the cap on the other account fields cached the same way. Worst case, an order placed in that window sees a stale answer; the nightly reconciliation job (`holds_reconcile`) flags any order that completed within the window for a customer who is now held, so that someone can look at it by hand. In the last year it flagged eleven such orders, of which two were eventually treated as fraud.

What each service does when `held` returns true is determined by that service and by the policies recorded in the part of this document that owns it. This part does not repeat those policies; it explains why the flag exists and who controls it. See the sections on checkout and fulfilment in Parts 1 and 2 for what the individual services do with the answer.

### Who places and lifts holds

Placing a hold requires membership of the `trust-safety` group in the internal directory, and the console records who did it and when. Lifting a hold requires the same group, and there are two additional rules that exist for good reasons:

- A hold may not be lifted by the same person who placed it. The second-person rule is enforced in the console, not in the database, and it was added after a review found a reviewer who placed holds on accounts belonging to people they knew personally and then lifted them again. Nothing dramatic came of it, but it was the sort of thing an auditor would have found.
- Holds with reason `legal_request` can be placed and lifted only by members of the `legal-ops` group, and never by T&S.

A hold carries a mandatory comment. It is free text, kept in the hold history, never shown to the customer, and subject to the retention rules in [Data protection](#data-protection). Reviewers are asked to write comments as if the customer might one day read them, because under a subject access request (see below) they might.

Customers are not automatically told that a hold has been placed on their account. They are told when they contact support, and a macro in the support tooling provides the approved wording. We have had an uncomfortable internal argument about whether silence amounts to a violation of the transparency obligations in the GDPR, and the current position, agreed with the DPO, is that a hold is an operational safeguard, not an automated decision with legal or similarly significant effect, because a human decides every one. That position depends on the hold always being a human decision. The moment someone proposes placing holds automatically from the score, the Privacy office must be involved, and this is the reason `place_hold` has no API accessible to anything but the T&S console and the Legal tooling.

### How often

Volumes are modest. In the twelve months to October 2026 there were about 2,400 holds placed across both regions, on a base of a little over 1.1 million active accounts. Roughly 70% were lifted within five working days, usually because the customer completed verification; about 12% were still in place after ninety days, and those are reviewed by a senior member of T&S every quarter, because an account that has been held for a year is either effectively dead or a decision that no one wants to own. The most recent quarterly review closed 61 holds that had simply been forgotten after the original case ended.

Weekly numbers fluctuate. A credential-stuffing wave can push placements from a typical forty per week to several hundred in a couple of days, which is the situation the console's bulk tools were built for.

### Incidents

**The Christmas bulk hold (December 2021).** During a credential-stuffing wave, an analyst used a spreadsheet export to run a bulk placement. The export had been sorted independently of the ID column, so the IDs and the comments no longer lined up, and 1,140 accounts were held, of which about 300 belonged to customers who had never been attacked and were in the middle of the pre-Christmas rush. The checkout team noticed on the afternoon of the second day, from the support queue, not from any alert. Remediation took six hours, mostly spent identifying which accounts had been wrongly held, because the hold history recorded the operation but not which rows had come from the bad export. Two changes followed: bulk operations now require the second approver and show a sample of the accounts affected before commit, and the cap of 500 was introduced. A third change, an alert on the rate of holds per hour, was added a month later; it has fired three times since, twice for real attacks.

**The stale cache (June 2023).** After a deploy to `accounts-svc` changed the topic name for account events, services on the old topic stopped receiving invalidations. The 30-second staleness cap was supposed to cover that, but a bug in one consumer treated a missing invalidation as "no change, extend the entry", and the cap was not enforced in that path. A hold placed against an active account took effect in the warehouse service about four hours late, and during that time the account placed two further orders. The root cause was the cap being implemented in one consumer and trusted in the others; it is now part of the shared client library, not something each service reimplements, and the `holds_reconcile` job was written as a consequence. If you are tempted to cache `held` in your own service, please use the library.

**The auditor's question (November 2024).** An internal audit asked how many held accounts had been unheld by the person who placed them. The answer, from the console's logs, was zero since the rule went in; but the question took three days to answer because the audit view was not yet in place, which is why it exists.

## Chargebacks

### The shape of the problem

A chargeback is a dispute opened by a cardholder with their issuing bank. The issuer provisionally pulls the funds back from us through the provider, and we have a short window to supply evidence if we want to contest it. Our rate has hovered around 0.35% of card transactions by count for the last three years, which is comfortably below the thresholds at which the card networks start to take notice (these thresholds are in the provider contract, and the figures are not repeated here because they change). It is nonetheless the metric that Finance, T&S and Payments platform all watch most closely, because the consequences of crossing a network threshold are severe: monitoring programmes, higher processing costs, and in the worst case the loss of the ability to accept the card brand at all.

Disputes arrive in four broad flavours, and the proportions have been stable for some time:

| Category | Share | Notes |
|---|---|---|
| Fraud (cardholder says they did not authorise) | ~46% | Mostly stolen cards; correlated with the Orange and Amber bands |
| "Item not received" | ~24% | Genuine losses in transit, but also friendly fraud |
| "Not as described" / quality | ~18% | Concentrated in furniture and in seasonal goods |
| Processing and other (duplicate charge, wrong amount) | ~12% | Often our bug or the issuer's, rarely malicious |

### How a dispute travels through the system

The provider notifies `payments-svc` by webhook when a dispute opens, is updated or is resolved. The webhook handler is idempotent on the provider's dispute ID, because the provider retries aggressively and, on two occasions, has delivered the same notification out of order. `payments-svc` writes a row to the `disputes` table, links it to the order and to the payment, and emits a `dispute.opened` event on the finance topic. Several consumers care:

- The dispute worker in Payments platform assembles an evidence bundle automatically: the order record, delivery tracking and proof of delivery from the carrier integration, the customer's IP and device fingerprint at checkout, the account's history of prior undisputed orders, and any prior customer-support contact relevant to the order. The bundle is submitted to the provider through the dispute API before the deadline. The deadline varies by network and reason, from about seven to twenty-one days; the worker aims to submit on day five.
- T&S gets a notification on the case, especially for fraud-category disputes, and uses it as a signal: a dispute of reason "fraud" on an account is evidence about that account and about the card fingerprint, and flows into the velocity counters and the risk model's labels. A fraud dispute does not by itself place a hold, but it does generate a task for T&S to look at the account. When the account has several disputes, `payment_dispute` is the usual reason used if a hold is placed (see [Holds](#holds)).
- Finance sees the provisional reversal in its ledgers and tracks the amount at risk; how the dispute is represented in the books is the concern of the accounting part of this document, not this one.
- Support is notified so agents know not to promise things on an order that is under dispute, and the order page shows a banner to internal users.

Whether to contest a dispute is a decision made by a person in Payments operations for amounts above a threshold and by a rule for the rest. The rule is simple and was derived from the economics: below a small amount, the cost of handling a contested dispute exceeds the expected recovery, so the default is to accept it and move on; above it, the default is to contest if the evidence bundle includes proof of delivery to the billing address or a verified authentication result. The threshold is a configuration value reviewed twice a year. We do not, as a matter of policy, contest disputes where our own records suggest the customer has a valid complaint; the dispute worker flags those for a human look rather than submitting a weak bundle, since repeatedly losing contested disputes can hurt the dispute ratio more than accepting them would.

## Data protection

### Where we stand

Larkspur Supply is a controller under the GDPR for the personal data of its EU customers and, through its UK arrangements, under the corresponding UK rules for the small number of customers there. For US customers, state privacy laws (California above all, followed by a growing list of others) apply, and we run a single programme that meets the stricter EU standard everywhere where it is practical to do so. This is partly principle and partly cost: running two programmes had an operational price that nobody wanted to keep paying after 2021. Exceptions exist where US law imposes obligations that EU law does not (the opt-out of "sale" or "sharing" of personal information, for example), and those are implemented per region (see [Regions](#regions)).

The DPO is an employee, reports to the General Counsel, and has an explicit right to escalate to the board. The Privacy office is two people. They maintain the record of processing activities, review new features for privacy impact, run the data subject request process and are the first contact for the supervisory authority. If you are about to ship a feature that collects a new category of personal data, a conversation with them is cheap and an incident is expensive.

### Data subject requests

Customers can ask to access, correct, delete or port their data, to restrict or object to processing, and, in the US, to know, delete or opt out. We refer to all of these as DSRs. They arrive through a form in the account area, by email to a privacy address, and occasionally by post, and are all entered in the DSR tracker by the Privacy office, which is a case management tool with a clock on every request: one month under the GDPR (extendable in complex cases), forty-five days under the main US state laws.

Identity verification comes first. For a logged-in customer making a request from the account area, the existing session is enough; for any other route, the Privacy office asks for confirmation through the email address on file and, for deletion requests, a second factor. They resist requests to verify using government ID because that creates more sensitive data than it protects.

The work itself is performed by a pipeline called `dsr-runner`, owned jointly by the Privacy office and Platform engineering:

1. **Discovery.** `dsr-runner` reads the data catalog and, for each system that holds personal data, calls its registered DSR adapter with the `customer_id`. About thirty systems participate, from the order database to the support tool, the email platform and the data warehouse.
2. **Access and portability.** Each adapter returns its data in a defined JSON shape; the runner assembles a package, and the Privacy office reviews it for third-party personal data (other people's names in support messages, for example) before it is released through a time-limited link.
3. **Erasure.** Each adapter is told to delete or anonymise. Which of these happens depends on what the retention rules require us to keep (see below). The adapter returns a result per record class: erased, anonymised, retained with reason. The retained-with-reason list is part of the response to the customer, who is told, in plain language, that we cannot delete the invoice for an order because tax law requires us to keep it for a set number of years.
4. **Propagation.** Processors (the email platform, the provider, the carriers) are notified of the erasure through their own interfaces, and the response is logged. The provider, for example, holds data it needs under its own obligations, and we cannot instruct it to delete those.

Erasure of an account is not the same as deletion of the rows. We keep a minimal tombstone record per erased customer (the `customer_id`, the date and a hash of the identifier that allows us to detect re-registration with a known-fraudulent identity). The hashed identifier has been the subject of a lengthy discussion with the DPO, whose conclusion is that keeping it is justified for fraud prevention provided it is salted per region, is not used for anything else and is itself subject to a retention period; ours is eighteen months, which was the shortest that T&S could live with.

A held account (see [Holds](#holds)) can still exercise its rights. Holds do not suspend DSRs, and the Privacy office is the only party who may delay an erasure to preserve evidence, which they do only on a documented request from Legal. In the past year this happened twice.

Volumes, from the DSR tracker: about 1,900 requests in the last twelve months, of which 61% were erasure, 27% access, and the rest corrections, objections and portability. Median time to completion is eleven days; the 95th percentile is twenty-six, and almost always a result of the manual review step on the access package, which is a bottleneck whenever the support tool contains long threads. A project to redact third-party data automatically has been on the roadmap for two years, and we have learned not to put a date on it.

### Retention

Retention is defined by class in the data catalog, and each class has an owner who must justify its period. The principal classes are:

| Class | Typical period | Basis |
|---|---|---|
| Order and invoice records | 10 years (EU), 7 years (US) after the end of the financial year | Tax and accounting law |
| Payment records (tokens, provider references, dispute records) | 7 years | Card-network rules and disputes |
| Account profile (name, addresses, preferences) | Life of the account, plus 30 days after deletion request for backup rollover | Contract |
| Support conversations | 3 years after closure | Legitimate interests (quality, disputes) |
| Fraud and risk case data | 3 years after case closure; tombstone hashes 18 months | Legitimate interests |
| Marketing consent records | 6 years after the last interaction | Demonstrating consent |
| Web analytics (pseudonymised) | 14 months | Legitimate interests |
| Server and access logs | 90 days | Security |
| Hold history | 3 years after the hold is lifted | Legitimate interests |
| Backups | 35 days, rolling | Operational |

Free text is screened before it is stored at all, notes and delivery instructions among it, so that a card number a customer reads out never enters retention: a run of 13 to 19 digits, with or without spaces or dashes between groups, counts as a card number, and every digit but the last four is replaced with `*`, the separators left as they are. Shorter numbers, order and phone numbers among them, are left alone.

Two practical consequences. First, "delete my data" almost never means deleting everything, and the customer-facing explanation matters as much as the implementation. Second, a retention period is a maximum, not a target. Services are expected to run a deletion job at the period and to report on it in the quarterly privacy dashboard. The dashboard is the data protection equivalent of a smoke detector: nobody looks at it until something is burning, and the lesson from the 2022 audit, which found three tables with records older than their stated period, was that a dashboard no one reads is not a control.

Backups are the awkward part. Erasure from backups is not done on request; instead, erased records are re-erased from any restored backup before it is used, via a replay of the erasure log, and backups expire after 35 days in any case. The DPO has signed off on this, and it is described in the response to customers if they ask.

## Card data

### The principle: we do not touch it

Larkspur Supply does not store, process or transmit raw card numbers on its own systems. That is not a boast but a design constraint, and probably the single most valuable architectural decision in the history of the shop. The card entry fields on our checkout are served by the provider, in frames hosted on the provider's domain; keystrokes go from the customer's browser to the provider directly; and what our servers receive in return is a *token*, a reference that stands for the card and is usable only by our merchant account with the provider.

All downstream systems work with tokens, together with a few safe attributes the provider returns: the brand, the expiry month and year, the funding type (credit, debit, prepaid), the issuing country, and a *card fingerprint*, a stable identifier that is the same for the same card across tokens and customers. The fingerprint is what the velocity checks and the fraud features use. It is not a hash we compute ourselves; it is computed by the provider, and we cannot reverse it or compute it for a card we have not seen.

The mobile apps use the provider's native SDK to the same end. The only code path in the whole company that handles a card number in memory is in that SDK and in the provider's frames; neither is ours.

### Scope reduction and what remains in scope

The Payment Card Industry Data Security Standard applies to any entity that stores, processes or transmits cardholder data or can affect the security of that data. The goal of our architecture is to be as far out of the scope of that sentence as can be arranged. We validate annually at the lightest tier available to merchants who fully outsource card capture and who deliver the payment page in a way that cannot be influenced by our own code (the exact self-assessment questionnaire is recorded in the compliance folder and changes occasionally with the standard's versions).

"Out of scope" does not mean "nothing to do". What remains is:

- **The checkout page.** Although the card fields are the provider's, our page serves the script and the frame that contain them. The more recent versions of the standard pay particular attention to scripts on payment pages, because attackers have learned to inject skimming code into merchants' pages. We maintain an inventory of every script allowed on checkout, and a content security policy that permits only those scripts; each change to the inventory needs the sign-off of a Payments platform engineer and a security engineer. Third-party tags (analytics, chat widgets, marketing pixels) are not loaded on the payment step at all, which is a source of constant, polite friction with Marketing.
- **Segmentation.** The services that deal with tokens (`payments-svc`, the dispute worker, a few reporting jobs) run in their own network segment with their own deployment pipeline. Other services call `payments-svc` through a narrow internal API, and none of them ever receives more than the safe attributes listed above.
- **Staff and processes.** Support agents do not see card numbers because we do not have any, and the support tooling never offers a field for them. When a customer reads a card number out over the phone or pastes it into an email, which still happens, the agent is instructed to ask them to use the secure payment link instead. The scale of this problem is not trivial; the incident described below was one of its consequences.
- **Service providers.** The provider, the carrier integrations that see no payment data, and the hosting vendor are each recorded in the register of service providers with their own attestation on file. We collect the provider's attestation of compliance each year and check its expiry date; letting one lapse is an item on the audit list.
- **Logs and data stores.** The long-standing requirement is that no system should contain raw card numbers, and the security team runs a scanner across storage, logs, the data warehouse and the support tool to look for strings that could be card numbers. Hits are triaged within a working day.

### The yearly assessment

Compliance is on an annual cycle, run by the security team with Payments platform and Finance. The pattern, with some variation:

1. **January to February.** Scoping review. We re-confirm what is in scope against the current standard version and any architectural changes in the prior year. Any new service that touches tokens is added to the segment inventory.
2. **March to April.** Evidence gathering: the script inventory for checkout, the network segmentation tests, access reviews for the token segment, vulnerability scan results from an approved scanning vendor (quarterly external scans are a requirement, and we also run internal scans), and the penetration test report, which is performed annually and after significant changes by an external firm that rotates every three years.
3. **May.** Completion and sign-off of the self-assessment questionnaire by an executive officer, together with the attestation that the provider and other service providers have valid compliance status.
4. **June onward.** Remediation of findings, which are tracked as ordinary tickets in the security backlog and reported to the risk committee.

The most recent assessment, completed in May 2026, produced four findings, none critical. The first two were housekeeping: an expired attestation from an infrequently used vendor, and an access review that was overdue by two weeks. The third was a stale entry in the script inventory, a retired A/B testing tool whose script could in principle still be loaded on one legacy checkout template. The fourth was the discovery by the scanner of a string of digits in a support-ticket attachment that, on inspection, turned out to be a valid card number.

That fourth finding leads directly to the incident the team still talks about.

## Regions

### Two regions, one account per customer

Larkspur Supply operates in two regions, `"eu"` and `"us"`. Each customer account belongs to exactly one of them, and which one is given by `shop.accounts.region(customer_id)`, which returns the string `"eu"` or `"us"`. Region is set at account creation, from the country the customer selects at signup (cross-checked against the IP-derived country, with the customer's selection winning when they differ), and it is carried by the account for its lifetime. A customer who moves countries is not silently re-homed; they contact support and the account is migrated by the Platform team as a small project, because a region is not merely a label but determines where the data lives and which entity the customer contracts with.

There is no third region. We have had a handful of requests to add one for the UK, and a more serious one for Canada, but for now UK customers are in `"eu"` for historical reasons, served by the EU entity under a UK addendum, and Canadian customers are in `"us"`. The brittleness of this arrangement is well understood and discussed under open questions at the end of this section.

Services should treat the region as a property of the *account*, and not infer it from anything else, such as the shipping address, the currency, the card's issuing country or the IP. A customer in Madrid may ship a gift to Chicago; an American expatriate in Lisbon may have a US card and a Portuguese address. Region follows the account, and the other attributes are inputs to other decisions. This rule is boring and has saved us from a number of subtle bugs, mostly in reporting, where the temptation to derive region from currency is strong and wrong, since several `"us"` accounts transact in CAD.

### Legal entities

The two regions are served by two legal entities:

| Region | Entity | Registered in | Role |
|---|---|---|---|
| `"eu"` | Larkspur Supply B.V. | The Netherlands | Contracting party, merchant of record, controller for EU customers |
| `"us"` | Larkspur Supply, Inc. | Delaware, with operations in Ohio | Contracting party, merchant of record, controller for US customers |

Because the entities keep separate books, an order can only move to an account in the same region as the one that has it; a move across regions is turned away with `other-region`. Moving an order to the account that already has it gives `no-change`, so the desk sees the slip.

A parent holding company in the Netherlands owns both. Intercompany arrangements (a services agreement under which the shared engineering and support teams work for both entities, and a licence for the brand and the platform) are the province of Finance and Tax, and they are discussed in the finance part of this document set where they touch bookkeeping. For Trust and compliance purposes, the points that matter are:

- Each entity holds its own merchant account with the provider, so card tokens, dispute records and settlement are separate per entity. A token created under the EU entity cannot be used under the US entity. This is the principal reason a region change for an account is a project and not a flag flip.
- Each entity is the controller of the personal data of its own customers, with the parent and the shared teams acting as processors under an intra-group data processing agreement. The Privacy office represents both, and the DPO's remit covers both, which is a deliberate simplification.
- Sales tax for the US entity and VAT (including the one-stop-shop scheme for cross-border EU sales) for the EU entity are handled by the finance systems; they are mentioned here only to make it clear that region is a determinant of tax treatment and is not merely a presentational concern.

### Data residency

The EU has no general legal requirement that personal data of EU residents must stay physically in the EU, but transfers outside the European Economic Area need a legal mechanism, and in practice the cleanest and most defensible answer is to avoid transfers when we can. Our posture:

- **Primary storage.** `"eu"` accounts and their orders, addresses, support history and risk data are stored in the EU deployment, in two availability zones in Frankfurt, with disaster recovery in Dublin. `"us"` accounts are stored in the US deployment, in Ohio, with disaster recovery in Oregon. Each region has its own databases and its own instance of `shop.accounts`; there is no cross-region database replication of personal data.
- **Routing.** A thin global routing layer at the edge looks up the account's region from a small, non-sensitive mapping (hashed identifier to region), and sends requests to the right deployment. The mapping contains no personal data beyond what is needed to route, and it is the one structure that is replicated globally. The edge layer, for this purpose, is a processor under a data processing agreement with the usual transfer safeguards.
- **Shared services.** Some services are global: the product catalogue, search indexes and the CDN. These carry no customer personal data. The internal tools used by shared teams (Keystone, the support platform, the data warehouse) are the harder cases, covered next.
- **Support and T&S access.** The support team is distributed across Amsterdam, Kraków and Columbus, and T&S has analysts in two of the three locations. EU data viewed from a US location is a transfer. We rely on the EU–US data privacy framework for transfers to the US entity and on standard contractual clauses for the parent and other processors; the transfer impact assessment is on file with the Privacy office, who review it annually. An internal rule of thumb used by the tooling is that support agents based outside the EU see EU customers' records only through the console; the console logs every access.

# Part 4 — Selling

This part describes the machinery that turns a visitor into an order: the catalogue that says what we sell, the search that helps people find it, the promotions tooling marketing uses to steer demand, the checkout that collects intent and money, the order record that carries everything afterwards, and the gift card product that sits slightly off to the side of all of it. Part 3 covers the platform primitives (queues, the service template, the shared database conventions) and Part 5 covers money movement and the ledger. Where this part touches those, it says so and stops.

A note on authorship. This part has been edited by at least a dozen people since the first draft in 2021, and the seams show. Where a section carries a "History" subsection, that is deliberate: several of our current oddities only make sense once you know what they replaced. Where a section carries "Open questions", the question is genuinely open; do not treat it as a decision.

---

## Catalogue

### What the catalogue is, and is not

The catalogue service (`catalogue-api`, repository `larkspur/catalogue`) owns product *descriptions*: titles, long copy, attributes, images, categories, the relationships between products, and the list prices per market. It does not own stock levels (that is `inventory`, Part 6) and it does not own what a customer will actually pay on a given day, because the final price is assembled at basket time from list price plus whatever promotions apply (see Promotions below). This split was argued over for most of a quarter in 2021. The pull towards one "product service that knows everything" is strong and has been resisted successfully, mostly because the three data sets change at wildly different rates: copy changes weekly, prices change daily during campaigns, stock changes every few seconds.

The service is a Flask application backed by its own PostgreSQL schema, fronted by a read-through cache. About ninety-five percent of calls are reads. Writes come from exactly two places: the merchandising back-office (humans, via the admin UI) and the supplier feed importer (machines, nightly plus an ad-hoc trigger). Nothing else writes to it, and if you find yourself wanting to, talk to the Catalogue team first.

### Entities

There are four main tables and a couple of satellites.

| Entity | Notes |
|---|---|
| `product` | The thing a customer thinks of as "the trowel". Has a slug, a title per locale, a brand, a status (`draft`, `live`, `retired`), and a free-form `attributes` JSON column that we have been trying to tame since 2022. |
| `variant` | The thing you can actually put in a basket: a specific size, colour or pack count. Carries the SKU, a barcode, weight in grams, and dimensions. Every product has at least one variant, even if it is a boring single-SKU item. |
| `category` | A node in a tree, at most five levels deep. A product belongs to exactly one *primary* category (used for breadcrumbs and tax class defaults) and any number of *secondary* ones (used for navigation and campaign landing pages). |
| `price_entry` | A list price for a variant in one market, with a validity window. Markets are `eu`, `us` and, since last spring, `uk` (which is handled as its own market and not as part of `eu`). |

Satellite tables hold media references, supplier cross-references, and the compliance flags discussed below.

SKUs follow the pattern `LS-<category code>-<five digits>-<variant suffix>`, for example `LS-POT-00412-L`. People do try to infer things from the SKU. Do not; the category code reflects where the product was *first* filed, which is often not where it lives now.

### Prices and the market model

List prices are stored as integer minor units (cents, or the local equivalent) together with a currency code. A variant may have several `price_entry` rows for the same market with non-overlapping validity windows; this is how merchandising schedules a permanent price change for midnight on the first of a month without anybody being awake. The catalogue returns the entry whose window contains "now", and if none does, the variant is treated as unpurchasable in that market. That last behaviour has bitten us twice (a gap of a single minute between two windows once removed forty products from the US site at the stroke of midnight Pacific), and the back-office now refuses to save overlapping or gappy windows. Please keep that validation if you touch the form.

Prices shown to EU customers include VAT; prices shown to US customers exclude sales tax, which is computed at checkout. The catalogue stores the *net* price for both and exposes a gross figure for the EU only as a convenience computed from the tax class. Tax classes themselves live in the tax service (Part 5).

### Variants, bundles and kits

We sell three kinds of composite thing and they are not the same:

1. **Variants** of one product (a planter in three sizes). Independent stock, independent SKU.
2. **Bundles**, which are marketing groupings ("the herb garden starter set") that are priced as a unit but are fulfilled as separate lines. A bundle is a basket-time construct: the basket service expands it into its constituent variants and tags the lines with a `bundle_ref`. Stock is checked per constituent.
3. **Kits**, which are physically assembled in the warehouse and have a SKU of their own with a bill of materials. Stock for a kit is derived from its components by the inventory service plus a count of pre-assembled units.

Bundles are by far the most common. Kits exist for about sixty products, mostly raised-bed sets, and they are a standing source of confusion because the catalogue shows them exactly like any other variant.

### Compliance attributes

Because we ship plants-adjacent products and chemicals-adjacent products (fertiliser, slug pellets, a few solvents) across two regulatory regimes, variants carry compliance flags: `hazmat_class`, `restricted_regions` (a list of country or US state codes), `age_restricted`, and `plant_health_certificate_required`. These are consulted by checkout (to refuse to ship a thing to a place it cannot go) and by the fulfilment router (to choose a carrier that can carry it). They are populated by the compliance analyst in merchandising, not by suppliers; the supplier feed importer deliberately ignores any compliance columns in the feed. This was a decision made after a supplier's spreadsheet quietly flipped `restricted_regions` to empty for an entire range of weedkiller.

### Content workflow

A product starts as `draft`. A merchandiser fills it out; a second person (never the same one) moves it to `live`. Going live triggers three things: a cache invalidation, an event on the `catalogue.product.published` topic, and a search re-index request. `retired` hides the product from navigation and search but keeps the page reachable by direct link for twelve months, with a "no longer available" banner, because search engines and old emails keep linking to them and a hard 404 costs us measurable traffic.

Translation is a separate lane. Titles and long copy are stored per locale (`en`, `de`, `fr`, `nl`, `es`, `it`, plus `en-US`). A missing translation falls back to `en`, and the storefront shows a small badge in preview mode so merchandisers can see where that is happening. Machine translation is used for first drafts only, and a human has to approve the German and French; the other locales have been allowed to go live on machine translation since 2023, which is a decision that is revisited about once a year and always survives by a narrow margin.

### The supplier feed importer

Roughly 70 percent of products originate from supplier feeds: CSV, a few XML, and one memorable fixed-width file from a ceramics supplier in Portugal. The importer (`catalogue-ingest`) is a set of per-supplier adapters that all emit a common intermediate record, which is then diffed against the current state. Differences are classified as *safe* (stock-neutral attribute fixes, new images), *needs review* (price changes, new variants), or *rejected* (anything touching compliance flags, anything that would delete a live variant). Safe changes are applied automatically; the rest land in a review queue in the back-office.

A tripwire guards against the adapter-bug failure mode: if a single run would change more than 8 percent of a supplier's live variants, the whole run is held for human review regardless of classification. The threshold was chosen empirically; the largest legitimate run we have seen touched 5.5 percent (an annual price list), and the largest erroneous one touched 100 percent.

### History

The first catalogue was a table in the monolith with a `price` column and no concept of markets. Opening the US store in 2022 forced the split into variants and price entries, and the migration was done in three passes over a summer. The most expensive mistake was assuming that one product had one weight; garden products have wildly different shipping profiles per variant, and we under-quoted shipping on large planters for about five weeks before somebody in finance noticed the carrier invoices. The weight and dimensions moved to the variant that autumn.

### Open questions

- The `attributes` JSON column is an escape hatch that has become a second schema. A proposal from late last year would promote the twenty most-queried attributes to real columns and put a typed schema on the rest. It has stalled on the question of who owns attribute definitions across categories.
- We still have no good model for "products that are only sold with another product" (for example, the specific lawnmower blade that fits only one mower). Currently handled with a note in the copy and a hope.
- Retiring variants whose stock is not yet zero: merchandising wants them hidden immediately, warehouse wants them purchasable until the last unit leaves. Today the back-office makes you choose and nobody is happy.

---

## Search

### Shape of the system

Search is a thin service (`search-api`) in front of an OpenSearch cluster (three data nodes, two replicas of every shard, hosted by our cloud provider's managed offering). The index holds one document per *product*, not per variant; variants are nested objects inside the product document so that a filter on "size: large" can still return the product. We tried indexing per variant in 2022 and the result pages filled with near-duplicates.

Documents are built by an indexer that listens to the `catalogue.product.published`, `catalogue.product.updated` and `inventory.availability.changed` events and re-renders the document from three sources: catalogue (text, attributes, categories), inventory (an in-stock flag per market, not a count), and the analytics warehouse (a popularity score refreshed nightly). A full reindex takes about 25 minutes and is done into a fresh index followed by an alias swap, so the storefront never sees a half-built index. Partial updates are applied in place and typically visible in under ten seconds.

### Query path

A search request passes through four stages:

1. **Normalisation.** Lowercasing, Unicode folding, stripping of obviously useless punctuation, and a small locale-aware stemmer. "Terracotta" and "terra cotta" are brought together by a synonym list rather than by stemming.
2. **Intent detection.** A small rules-based layer recognises SKUs, order numbers (so a customer who types their order id into the search box is gently redirected to their account), and a few hundred "head queries" that are mapped to curated landing pages instead of live results. "Christmas tree" is the canonical example; it goes to a campaign page between mid-November and early January and to a "plant pots" page the rest of the year, which is a joke someone put in a comment in 2023 and nobody has removed.
3. **Retrieval.** A weighted multi-field match over title, brand, category path, attributes and long copy, boosted by exact-phrase matches in the title.
4. **Re-ranking.** A hand-written function combining text score, popularity, in-stock status and a margin hint supplied by merchandising. Out-of-stock products are not removed, but they are pushed below any comparable in-stock result.

The weights live in a YAML file in the repository and are changed by pull request; the Search team reviews. They are not tunable from an admin UI, and this is intentional. A previous attempt at a tuning UI produced a configuration nobody could reason about.

### Synonyms and merchandising rules

Synonyms (`secateurs` ↔ `pruners` ↔ `pruning shears`; `hose` ↔ `hosepipe`) are maintained in a spreadsheet by the merchandising analyst and exported nightly. UK/US spelling and vocabulary differences are the single largest source of zero-result queries, and "garden hose / hosepipe" alone accounts for a visible slice of our early-summer traffic. A zero-result report is generated weekly; the top fifty queries are reviewed in the Tuesday merchandising meeting.

Pinned results ("for the query `compost`, show these three products first") are supported through the same mechanism as curated landing pages. They expire: every pin has a mandatory end date, no more than ninety days out. This rule exists because the cluster once spent most of a year showing a discontinued product first for the single most common query on the site.

### Facets

Facets (category, brand, price band, rating, plus per-category attributes such as pot diameter or watering capacity) are computed in OpenSearch and cached for sixty seconds per query hash. Price-band facets are market-specific; the EU bands are on gross prices and the US bands on net, to match what the customer sees. This is a reliable source of bugs whenever someone builds a new filter and forgets that the field is "the same number but not the same meaning" across markets.

### Autocomplete

Suggestions come from a separate, much smaller index built from popular queries, product titles and category names, queried with a prefix match and returned in under thirty milliseconds at the 95th percentile. Suggestions for products that are retired or entirely out of stock in the viewer's market are filtered out at query time. We deliberately do not personalise autocomplete; the privacy review in 2023 found the data protection cost outweighed what the experiment showed in conversion, which was a lift of about a third of a percent and not statistically distinguishable from nothing.

### Relevance experiments

Search is the most-tested surface on the site. Experiments use the shared assignment service described under Promotions below, and each one has a named owner and a written hypothesis before it is allowed to launch. The Search team's standing rule of thumb is that a ranking change must survive two full weekly cycles, because garden commerce is violently seasonal and a result that looks like a win on a sunny weekend in April can be nothing of the sort in November.

### History

Search began as a `LIKE` query in the monolith. The first OpenSearch deployment (2021) was run by the platform team and tuned by whoever had last complained. The principal reform was the 2023 decision to separate *retrieval* (find candidates, cheap and recall-oriented) from *re-ranking* (order them, expensive and precision-oriented), which let us stop arguing about field weights in one place and start measuring the two stages independently.

### Open questions

- Semantic (embedding-based) retrieval has been prototyped twice. It helps on long, descriptive queries ("something to stop slugs eating my hostas") and hurts on short, precise ones. The open question is whether to run it as a second retrieval source or only as a fallback when lexical retrieval returns fewer than a handful of results.
- Cross-locale search: a German customer who types an English term. Today they get what they get.
- How much should "in stock" weigh against relevance in the three weeks before Christmas, when half the catalogue flickers out of stock? Nobody likes the current answer.

---

## Promotions

### Who runs what

Promotions are owned, operationally, by the marketing team and, technically, by the Promotions squad (four engineers, part of the Commerce group). The arrangement is that marketing can launch, schedule, pause and end campaigns without an engineer, using the campaign console; engineers own the rules engine behind the console, its configuration schema, and its on-call. The rules the engine applies when it actually adjusts a basket are documented separately in the pricing rules section maintained by the owners of that area, and are intentionally not duplicated here. This section covers the *process* around promotions: how campaigns are described, scheduled, tested and rolled back.

### Vocabulary

Marketing and engineering used to mean different things by the same words, so we settled on a glossary.

| Term | Meaning |
|---|---|
| Campaign | A named, dated marketing effort ("Spring Planting Week"). A campaign has an owner, a budget code and a calendar window. It may contain any number of promotions. |
| Promotion | A single configured rule within a campaign, with its audience, its eligibility conditions and its mechanics. |
| Promo code | A string a customer types at checkout that unlocks a promotion. Codes are either *generic* (`SPRING`) or *single-use* (one per recipient, generated in bulk for email campaigns). |
| Automatic promotion | A promotion that applies without a code to any basket that qualifies. |
| Audience | A saved segment (new customers, lapsed customers, newsletter subscribers, a named list). Defined in the CRM and referenced by id. |
| Placement | Where the campaign is advertised: homepage banner, category page strip, email, paid social, partner site. |

### Campaign lifecycle

A campaign is a draft, then submitted for review, then approved, then scheduled, then running, then ended. Approval is by a second person in marketing and, for any campaign above the budget threshold agreed with finance, by a finance partner as well. The console sends a Slack message to `#promo-launches` thirty minutes before anything goes live and again when it does, which sounds like a small thing and has become the single most useful piece of operational tooling in the Commerce group.

Every campaign has a mandatory *end* date. Open-ended promotions are not allowed. Campaigns can be ended early by anyone on the marketing duty rota or by the Promotions on-call engineer; that action is a single button called "Stop now", it takes effect within about a minute everywhere including the cache layers, and it does not require approval. The asymmetry is deliberate: starting something takes two people and a day, stopping it takes one person and a minute.

### Promo codes

Generic codes are created in the console with a usage cap, an optional per-customer cap and a validity window. Single-use codes are generated by a batch job against a campaign and exported to the email platform; the engine stores a hash of each, not the raw string, so that a database leak does not hand out free product. The code alphabet omits characters that are easy to confuse (`0`/`O`, `1`/`I`/`L`), and codes are case-insensitive on entry.

Customer-facing behaviour when a code does not apply is a notorious UX problem. The engine can say precisely *why* a code did not apply (expired, already used, basket below minimum, wrong audience, excluded product in basket), and the product team has gone back and forth for years on how much of that to reveal. Today the checkout shows one of four friendly messages; the full reason is logged and visible to customer support in the order tooling. The support team argued for exposing more, security argued for exposing less because the detailed messages make code-guessing easier, and the current compromise is that rate limits are applied per session and per IP regardless of the message.

### A/B tests

Experiments, including promotional ones, run on the shared assignment service. A visitor is hashed (by a stable first-party identifier, or by account id once logged in) into a bucket, and each experiment maps bucket ranges to variants. The properties we care about:

- **Stickiness.** A visitor sees the same variant for the life of the experiment, across devices once logged in.
- **Independence.** Experiments hash with different salts, so that being in the treatment of one says nothing about being in the treatment of another.
- **Exposure logging.** A visitor is logged as exposed only when they actually saw the thing, not when they were assigned. Search experiments log on first results page; promotional experiments log when the banner or checkout message is rendered.

The analysts require a pre-registered primary metric and a minimum run time. For promotions the primary metric is almost always contribution margin per visitor and almost never conversion rate, because a promotion that raises conversion by giving things away is trivially easy to build and is rarely what the business wants. That is the lesson of the weekend described below, learned expensively.

Experiments on pricing-adjacent mechanics (anything changing what a basket costs) have an extra rule: they must be reviewed by the Promotions squad *and* a legal reviewer in the EU, because showing two customers different prices for the same item at the same moment has consumer-protection implications we do not wish to explore by accident. In practice the tests that survive review vary the *presentation* ("free delivery over a threshold" vs "save on your first order") rather than quietly charging different people different amounts.

### The bad weekend (November 2023)

This is written up in full in the postmortem (PM-2023-11); the short version belongs in a design document because it shaped most of the process above.

What came out of the post-mortem, and what the order code enforces since: a discount is a whole percentage of the goods and never touches shipping; anything above 40% or below 1% is turned away with `discount-limit`; and an order carries one discount at a time, a new one replacing the old rather than adding to it, which is how the weekend's stacked codes reached 70%.

The campaign was a Black Friday pre-sale for newsletter subscribers. Marketing had configured it correctly according to what they intended. The engine, however, evaluated the audience condition against a segment that, due to a CRM sync failure the previous day, had been silently replaced by an *empty* list, and an empty audience was interpreted as "no restriction". The promotion therefore went live for every visitor on the site, on Friday evening, with a single generic code that had by then been posted to a couponing site.

Compounding factors, in rough order of importance:

1. The campaign had been approved on Wednesday and scheduled to start at 18:00 on Friday. Nobody was watching at 18:00 on a Friday except the on-call engineer, who was watching the *engineering* dashboards, which were green.
2. The finance alert that was supposed to fire when promotional spend exceeded the campaign budget by a factor of two was configured in the console but not wired to a pager. It posted to a channel muted by most of its members.
3. The "Stop now" button existed but required a login that, for two of the three marketing duty people, had expired.
4. A cache layer held the active promotion list for up to ten minutes, so ending the campaign did not end it.

Orders ran at roughly five times normal rate for about thirty-one hours before it was fully stopped on Sunday morning. Marketing's own estimate of the cost of the promotional spend was well into six figures; finance's was higher; neither estimate counted the customer-support load on the Monday, which was the worst of the year. A decision was made to honour all orders placed under the code (cancelling them was considered and, for brand reasons, rejected), though a small number of orders that were obviously resale-driven were reviewed individually by support.

What changed afterwards:

- Empty audience lists are now an error at evaluation time rather than a wildcard. A promotion with an audience whose resolved membership is zero will not activate and will page the Promotions on-call.
- Spend alerting is wired to PagerDuty, with a threshold relative to the *expected* spend declared at approval time (a required field since December 2023).
- "Stop now" uses the same single-sign-on session as the rest of the console and cannot be separately locked out. The duty rota is tested quarterly by someone actually pressing it on a sandbox campaign.
- The promotion list cache has a hard maximum of sixty seconds and is invalidated explicitly on stop.
- Large campaigns launch *dark* first: the engine evaluates the promotion against live traffic in shadow mode for an hour, logging what would have been applied, and the launch is held until someone compares the shadow numbers against the forecast.
- The pre-launch checklist has an item, added by a person who had been on the receiving end of Monday, that reads "Who is looking at this at 18:00 and what are they looking at?"

### Open questions

- Stackability of multiple promotions on the same basket is governed by the pricing rules, but *who may configure* conflicting promotions is a process question we keep re-litigating. A linter in the console that warns when two active campaigns overlap in audience and placement has been prototyped.
- Partner and affiliate codes have an awkward ownership story; the partnerships team owns the relationship, marketing owns the console, and fraud owns the aftermath.
- We would like a proper holdout group (a small slice of visitors who never see any promotion) to measure true incrementality. The business case is clear; the finance objection is that the holdout is an opportunity cost they can see and the benefit is a number they cannot.

---

## Checkout

### Overview

Checkout is a three-step flow in the storefront (details, delivery, payment) over a single backend service, `checkout-api`. The service is stateful in the sense that it owns a *checkout session*, which is a server-side record linked to a basket. The browser holds only an opaque session token; every price shown on the page comes from the server on each step, never from the client. Part of the reason is security and part is that the display logic had once been duplicated in JavaScript and drifted from the server by a few cents on certain mixed baskets, which is the kind of discrepancy customers screenshot.

### From basket to session

The basket service owns mutable baskets: add, remove, change quantity, apply a code. When the customer presses "Checkout", the basket is *frozen* into a checkout session. Freezing does four things:

1. Re-validates every line against catalogue (is the variant still live in this market?) and inventory (is it available in the quantity requested?).
2. Re-evaluates promotions against the frozen contents and records the outcome on the session.
3. Places a short-lived stock reservation per line. Reservations last 20 minutes and are extended by activity on the session, up to a maximum of 60 minutes. After that the lines are released and the customer is told on their next click.
4. Computes the totals and writes them onto the session.

Anything that changes the basket after the freeze, from another tab say, creates a new session and abandons the old one. This was a design choice made for simplicity: concurrent edits of a live session were the cause of the oldest class of "I was charged for the wrong thing" tickets.

### Step 1: details

Collects the email address, the delivery address, and optionally a billing address. Addresses are validated by an address service, which normalises them, rejects obviously impossible ones, and — importantly — returns the *delivery zone* (an internal classification used for shipping rates and compliance). Guest checkout is the default and about 62 percent of orders are placed by guests. An account is offered on the confirmation page rather than before payment, which is one of the best-measured conversion wins in our history.

If any variant in the basket carries a compliance restriction that applies to the entered destination, this is where it surfaces, with the offending line named and an explanation. We prefer to show this at address entry and not at payment, since discovering at the last step that you cannot receive the product is the sort of thing people talk about on forums.

### Step 2: delivery

Shows the shipping options available for the destination and the contents, each with a price and an estimated delivery window. The shipping service (Part 6) produces these; checkout merely displays them and records the one chosen. Parcel-versus-pallet splitting is done there too, so a basket that contains both a trowel and a fifty-kilo bag of compost may come back as two shipments with two prices and two dates. The customer sees them as one choice with a clear breakdown.

Click-and-collect exists at nine locations in the EU (partner garden centres) and is displayed as a delivery option whenever the destination is within range and all the lines are collectible.

### Step 3: payment

The payment step embeds the payment provider's hosted fields so that raw card details never reach our servers or even our JavaScript. Wallets (Apple Pay, Google Pay, PayPal) and, in the EU, iDEAL, Bancontact and SEPA direct debit are offered according to market. A gift card can be applied at this step; it is treated as a payment instrument rather than as a promotion, which is explained in the Gift cards section below, and the remainder, if any, is taken by the chosen method.

On submit, `checkout-api` does the following in order:

1. Locks the session so that a double-click cannot submit twice.
2. Re-checks the reservations are still held; if not, it attempts to re-reserve and fails the submit if it cannot.
3. Creates the order record in status `open` (see Order lifecycle) with totals copied from the session.
4. Asks the payment service (Part 5) to authorise and capture the amount due.
5. On a definite success, tells the order service to mark the order paid, emits the `order.paid` event, and releases the reservations into committed allocations.
6. On a definite failure, leaves the order `open`, unlocks the session, and returns a message to the customer.
7. On an *indefinite* outcome — a timeout, a provider error that does not say whether anything happened — the session stays locked, the order stays `open`, and a reconciliation job asks the provider what happened. The customer is shown a "we're confirming your payment" page that polls.

Step 7 is the part that took longest to get right and deserves a sentence of justification. The simple approach is to treat any non-success as failure and invite the customer to try again. That approach produces double charges at a rate that is small but not zero, and each one costs more in support time and goodwill than the entire engineering cost of the reconciler.

### Idempotency

Every submit carries an idempotency key derived from the session id and an attempt counter. The payment service honours it; so does the order creation step, which looks for an existing order for the session before inserting one. A retry from the browser, a retry from our own gateway and a retry from the payment provider's webhook therefore all converge on the same order.

### 3-D Secure and the redirect problem

Strong customer authentication in the EU means a meaningful fraction of card payments bounce the customer out to their bank and back. The return trip may arrive minutes later, on a different device, or never. The session therefore survives the redirect, and the confirmation page is driven by order state fetched from the server and not by anything in the return URL. We learned this one from a bug in which customers whose bank app took more than ten minutes to approve found their session gone and their order unpaid, though the bank had approved the charge.

### Abandonment and recovery

A session that has an email address attached and is untouched for an hour is eligible for one recovery email (with a link that rebuilds the basket, not the session). Customers who unsubscribed from marketing still get none; this is a transactional-adjacent grey area that Legal has ruled on twice and that the email service enforces centrally. Recovery email performance is reported on the weekly growth dashboard; the number is respectable and the team resists the urge to send a second one.

### Taxes and totals

Totals are assembled in a fixed order by a single module so that every consumer — the page, the order, the invoice — agrees: lines, then shipping, then promotional adjustments, then any fees, then tax as applicable to the market. The *rules* inside that sequence (what each adjustment is allowed to do and how amounts are rounded) belong to the pricing and finance owners and live elsewhere. What checkout is responsible for is that it asks that single module, once per step, and never computes a total on its own.

### Performance and failure budget

The payment step has a service-level objective of 99.9 percent availability measured at the storefront, and the whole of checkout is permitted to degrade in only a handful of defined ways: promotions may be skipped (the basket is priced at list and the customer is told), recommendations may be hidden, address autocompletion may fall back to manual entry. Payment, reservation and order creation may not degrade; if they fail, the customer sees an honest message and we page someone.

### History

The first checkout was a single page with a single form, posted to the monolith, and it created the order in the same transaction as the payment call. That worked until the payment call began to take seconds, at which point it held database transactions open and took the site down on a busy Sunday. The extraction of `checkout-api`, with its explicit session and the "create order first, in `open`, then pay" sequence, was the principal outcome of that incident and is the origin of the `open` status in its present form.

### Open questions

- Express checkout from the basket page and from product pages (wallet button, no steps) bypasses Step 1 and therefore bypasses the compliance warning at address entry. The current fix is to run the same check when the wallet returns an address, which works but produces a rather abrupt failure.
- Pay-later products have been proposed three times. Finance's position is that the credit risk sits somewhere we do not want it; marketing's is that competitors have it. This is a business decision more than an engineering one.
- Multi-shipment orders: should the customer pay once and receive multiple deliveries, or be treated as having placed several orders? Today it is one order and we have built a lot around that assumption.

---

## Order lifecycle

### The order record

An order is, at its heart, a flat record. In Python services we pass it around as a plain `dict` with the following fields:

| Field | Meaning |
|---|---|
| `id` | The order identifier, a string of the form `LS-` followed by digits. Assigned when the order is created at checkout and never reused. |
| `customer` | Identifier of the customer the order belongs to. For guest orders this is a synthetic guest customer created at checkout so that every order has one. |
| `status` | One of `"open"`, `"paid"`, `"shipped"`, `"delivered"`, `"cancelled"`. |
| `goods_cents` | The value of the goods on the order, in integer cents. |
| `shipping_cents` | The delivery charge, in integer cents. |
| `discount_cents` | The amount by which promotions, if any, have reduced what the customer owes, in integer cents. |
| `fees_cents` | Any additional charges attached to the order, in integer cents. |
| `paid_cents` | The amount of money that has been collected against the order so far, in integer cents. |
| `refunded_cents` | The amount of money that has gone back to the customer so far, in integer cents. |
| `notes` | Free-text annotations attached by staff or by automated processes, as a list of strings. |

All amounts are integers in the minor unit of the order's currency. The currency is carried by the surrounding order service rather than by the dict; within a single order every amount is in the same currency. The module that defines the operations on these dicts, and the exact behaviour of each of them, is covered by the owners of the order domain in their own section; the description here is deliberately about how an order *moves*, and does not restate the behaviour of the individual operations.

In the database the order service stores the same fields in an `orders` table plus a set of child tables (lines, shipments, events). The dict is the in-memory shape that the service functions, the test suite and the internal tooling use. Anything you read about an order in logs or in the support console is this dict, usually with child collections attached under additional keys. Those extra keys are not part of the core definition.

### The statuses

There are five statuses. They describe where an order is in its life, not what is true of its money, though the two are obviously related.

**`open`.** The order exists and is waiting for money. Orders are born in this status when the customer submits the payment step (see Checkout), and a great many of them stay in it only for a few seconds. An order may also sit in `open` for longer: during an indefinite payment outcome, during a bank redirect, for a customer who chooses bank transfer where it is offered, or because a payment attempt failed and the customer has not come back. Nothing is picked or packed for an `open` order and stock reservations attached to it are time-limited. A reaper job looks for `open` orders that have been idle for longer than the configured window and sweeps them out of consideration, which is the main way orders become `cancelled` without a human being involved.

**`paid`.** The amount due has been collected and the order is released to the warehouse. This is the status in which most orders spend the largest part of the working day from the point of view of customer support ("it's paid, it hasn't been sent yet"). In this status the order is visible to the fulfilment router, which turns it into one or more shipments. It is also the status in which an order can still be affected by changes of mind and by problems found in picking: a product that turns out to be damaged, an address the carrier cannot serve.

**`shipped`.** At least one parcel has been handed to a carrier and the carrier has acknowledged it. For orders split across several shipments this status is entered when the *first* shipment is dispatched, and the order stays `shipped` until all shipments are accounted for; the per-shipment detail lives in the shipment records and not in the order status. We debated a `partially_shipped` status at length and left it out for the reason that every consumer of order status would have had to grow a new branch, and almost none of them needed one.

**`delivered`.** Every shipment on the order has been delivered, as reported by the carrier's tracking or, in a small number of cases, confirmed manually by support. For most purposes this is the end of the happy path: it starts the returns window, triggers the review request email, and is the point at which the order becomes eligible for various reconciliation and reporting runs.

**`cancelled`.** The order will not proceed. It can be reached from different places for different reasons: the customer abandoned payment, the reaper swept it, support intervened, the warehouse could not supply it. A `cancelled` order stays in the system permanently; we never delete orders, because finance, support and the audit trail all expect to be able to find them. The specifics of how and when an order may enter this status, and what happens to any money already collected, are governed by the order domain's rules and by finance, and are not restated here.

### How an order moves

The ordinary route is linear:

```
open  ->  paid  ->  shipped  ->  delivered
```

with `cancelled` reachable as an exit. The following describes the events that drive the ordinary route, and which service is responsible for each.

1. **Checkout creates the order** in `open`, copying the totals from the frozen session into `goods_cents`, `shipping_cents`, `discount_cents` and `fees_cents`. `paid_cents` and `refunded_cents` start at zero and `notes` starts empty.
2. **Payment confirms.** The payment service emits a confirmation, the order service records the amount collected in `paid_cents`, moves the order to `paid` and emits `order.paid`. The ordering of those steps inside one database transaction is deliberate: no subscriber should be able to see a `paid` order whose `paid_cents` is still zero.
3. **Fulfilment picks it up.** The fulfilment router consumes `order.paid`, selects a warehouse (or two) per line, and creates shipments. The warehouse management system takes it from there.
4. **A parcel leaves the building.** The carrier integration confirms the handover, which causes the order service to move the order to `shipped` and emits `order.shipped` carrying the tracking references.
5. **The carrier confirms delivery.** Delivery events arrive from carrier webhooks (and, for two carriers that lack webhooks, from a polling job). When every shipment is delivered, the order moves to `delivered` and `order.delivered` is emitted.

Cancelling a paid order gives back everything not yet refunded: `refunded_cents` becomes `paid_cents`. A cancelled order is final as far as money and ownership go: a refund, a discount, a fee, another cancellation or a change of owner fails with `closed`. Notes can still be added to it.

Money does not change the status once an order has been paid; in particular, whatever has happened to `refunded_cents` is a separate matter from the position of the order on this path. The rules for those money operations are in the owners' sections.

### Events

Every status change emits an event on the `order.*` topics, with the full order dict as the payload as of that moment. The event stream is the main integration surface: the email service, the loyalty system, the analytics warehouse, the finance ledger feeder (Part 5) and the customer account page all consume it. Because consumers are many and some are slow, events carry a monotonically increasing `version` per order, and consumers are required to ignore any event whose version is not newer than the one they have already processed. Out-of-order delivery happens in practice and it has caused at least two nasty bugs in the loyalty points code.

### Time in status

Typical dwell times are worth knowing, because they inform every alert threshold. Most `open` orders become `paid` within about thirty seconds. The median `paid` order is shipped within six working hours of payment in the EU and nine in the US, with a long tail for oversized goods that are routed to pallet carriers. The median `shipped` order is `delivered` in two days in the EU and four in the US. The tails are what matter: operations reviews every order that has been `paid` for more than three working days and every order that has been `shipped` for more than fourteen calendar days, with a daily list produced by a scheduled job.

### Reading status from outside

Several systems want a simpler picture than five statuses and compute it themselves. The storefront account page shows "Processing" for `open` and `paid` orders together (customers do not distinguish them and it is a bad idea to tell a person who has just paid that their order is "open"), "On its way" for `shipped`, "Delivered" and "Cancelled". Finance and support treat the five statuses literally. If you add a new place that shows status, please check with Support first; the mapping above was agreed with them and they have macros that depend on it.

### History

Early orders had only `pending`, `complete` and `failed`, and their meanings blurred. `failed` in particular meant at least four distinct things, which made it very hard to say how many orders had been lost to payment problems and how many had been abandoned. The 2022 redesign replaced the three statuses with the five above, and a one-off migration mapped historic orders with a mixture of heuristics and a rather large spreadsheet. A small number of pre-2022 orders retain odd values in `notes` as a consequence, which is the main reason that the `notes` field is a list of strings and not a single text blob: the migration appended its explanations to it.

### Open questions

- Whether `paid` and `shipped` need an intermediate "packed" status. Warehouse operations would like one; the storefront has no use for it. The compromise so far is to expose it on the shipment and keep it off the order.
- Returns currently sit outside the lifecycle (a returned order is still `delivered`). Support find this unnatural, finance find it convenient, and the data team have strong opinions about what it does to delivery-rate metrics.
- Whether to model the order as an event-sourced aggregate instead of a mutable row plus events. This is a perennial proposal. The practical blocker is not technical but the sheer amount of reporting that reads the table directly.

---

## Gift cards

### Why they are a separate thing

Gift cards look like a promotion and behave like a payment method, and for a long time we could not agree which. The decision, taken in the 2022 design review and not seriously reopened since, is that a gift card is *stored value we owe to the holder*, which makes it a liability on our books and a payment instrument at checkout. It is deliberately not a promotion. The practical consequences: it does not pass through the promotions engine, it is not subject to campaign scheduling, it does not appear in `discount_cents`, and the value redeemed counts towards what has been *paid* on an order, not towards a reduction in what is *owed*. The accounting treatment is described in Part 5; what follows is the product.

### Kinds of card

| Kind | How it is created | Notes |
|---|---|---|
| Digital | Bought on the site; delivered by email at a time the buyer chooses | By far the most common, around 85 percent of cards sold. |
| Physical | Bought on the site; printed and posted with the order | Handled in the warehouse as an ordinary SKU with a card-specific pick step. Activated at dispatch, not at purchase. |
| Issued | Created by customer support or marketing | Used for goodwill gestures and partner giveaways. Each issuance requires a reason code and is reported monthly to finance. |

A fourth kind, the corporate bulk card, was built in 2023 for a single large customer and has been used by three others since. It is created through a CSV upload in the back-office and produces a batch of digital cards with a shared expiry; the code is the original author's and is not something we are proud of.

### Anatomy of a card

A card has a public *code*, an internal id, an initial value and a remaining balance (both in minor units of one currency), a currency, an issue date, an expiry date, and a status (`pending`, `active`, `exhausted`, `expired`, `voided`). Cards are denominated in a single currency, and a card issued in euros can be redeemed in an EU order only. The proposal to allow cross-currency redemption died when it was discovered that nobody could agree whose exchange rate applied; our position is that cards issued in one currency are for spending in that currency.

Codes are sixteen characters drawn from the same unambiguous alphabet as promo codes, grouped in fours for display, with a short check component so that most typing mistakes are rejected locally before a network call is made. Because a gift card code is a bearer instrument — whoever holds it can spend it — the redemption endpoint is rate limited aggressively and the service logs every failed attempt with the originating address. There is a standing alert for patterns that look like enumeration.

### Purchase

A gift card goes into the basket as an ordinary line, but with four peculiarities. It has no shipping unless physical. It is not eligible for most promotions (the pricing rules' exclusion list maintains this). It is exempt from stock reservation if digital. And it is not charged to tax on sale in the way ordinary goods are, because the tax event occurs at redemption rather than at purchase (the tax service's section describes this).

The card is created in `pending` when the order is created, and activated by the `order.paid` event. This two-step approach is for a good reason: a card sold on an order that never gets paid must never become spendable, and the only reliable way to guarantee this is to make activation conditional on a payment event we trust. Activation for digital cards then triggers the delivery email, scheduled for the buyer's chosen date (defaulting to immediately). The email includes the code and a plain-language statement of the terms.

### Redemption

At the payment step, the customer enters a code. The gift card service is asked for the card's current state and *places a hold* on an amount, which is the lesser of the card's balance and the amount due. The hold exists so that two simultaneous checkouts cannot both spend the same balance. Holds last as long as the checkout session does and are released if the session is abandoned. When the order is paid, the hold becomes a redemption, the balance is reduced, and the redeemed amount is part of what the order has collected. Any remaining amount due is taken from whichever method the customer chose. A customer may combine several cards on one order; the service applies them in the order entered.

If the redemption covers the whole amount due, the payment step does not call the payment provider at all, and the order moves to `paid` on the strength of the gift card service's confirmation. This path has fewer moving parts than the card path, which makes it a convenient one for testing, and a historical source of surprise whenever a payment-related behaviour was assumed to be "always there".

### Balance, expiry and the law

Gift cards in the EU member states where we sell are subject to a patchwork of expiry rules and, in a few cases, requirements to refund small remaining balances in cash; in the US, state escheat and unredeemed-property laws apply and vary significantly. The product decision, driven by Legal, is to set one expiry policy that is at least as generous as the strictest jurisdiction we serve and to apply it globally, rather than to maintain a per-country matrix. The current policy is that cards expire three years after the issue date, with a reminder email at ninety days and again at thirty days before expiry. A card past expiry is moved to `expired` by a nightly job and its balance is reported to finance, who handle the accounting and any statutory transfers.

Customers can check a balance without logging in, by entering the code on a public page. That page is the same endpoint that the enumeration alerts watch, and it is deliberately slow (a fixed response time, regardless of outcome) to deny attackers a timing signal.

### Fraud

Gift cards are the preferred way to launder stolen card details: buy a card with a stolen card, sell the code on. The fraud team's rules therefore run at purchase with stricter thresholds than for ordinary goods (a new account, a high-value digital card, a delivery email at a different domain from the billing country, and so on), and a card can be held in `pending` for manual review even after payment has been confirmed. Reviewed cards are normally released within the hour during working hours. The first quarter after we introduced this rule, the proportion of chargebacks attributable to gift card purchases dropped to roughly a fifth of what it had been; the cost was a measurable but small increase in support contacts from honest buyers wondering why their card had not arrived.

Support has a "void" action which sets the card to `voided` and returns its remaining balance to zero. It is protected by a two-person approval for balances above a threshold, and the audit log of voided cards is part of the monthly review.

### Interaction with the order record

The redeemed amount is recorded on the order as part of `paid_cents` and also, with more detail, in the gift card service's redemption table, which links the card, the order and the amount. The order dict itself does not carry any gift card fields; consumers needing the breakdown (the invoice generator, the reconciliation job) look it up from the redemption table by order id. We considered adding a `payments` list to the order dict and decided that it would invite the same consumers to start parsing it for logic.

### History

The first gift card implementation (2021) was a promo code with a large single-use balance. It worked until the first customer tried to use half of one, at which point we discovered that the promotions engine had no concept of a remaining balance and the order had been priced as though the whole card applied. The bug was caught in review by the finance analyst rather than by tests, and the gift card service was split out as a proper ledger-adjacent system within a quarter.

### Open questions

- Whether to allow top-ups of an existing card. Marketing want it; Legal's view is that it changes how the card is classified in several jurisdictions.
- Apple Wallet and Google Wallet passes for digital cards. Easy to build, awkward to keep consistent with the balance in the service, and there is real doubt about whether customers would use them.
- Whether to let the buyer choose an exact delivery time and not merely a date. This sounds trivial and is the source of nearly all of our time-zone bugs, since the recipient's time zone is not known.

---

*Next: Part 5 — Money.*

# Part 5 — Fulfilment and support

This part covers what happens after the customer presses "Place order" and the payment has been authorised: how goods leave a building, how we learn that they have left, what we do when they come back, and how the people on the support desk touch all of that. It is the part of the document that the fewest engineers read in full and the most engineers get paged about, so it leans toward history and operational detail more than the earlier parts do.

A word on authorship. The warehouse sections were written mostly by Ingrid Vossberg and Tomasz Wieczorek, who ran the integration with the Rotterdam WMS between 2021 and 2023. The carrier section is Delphine Arnaud's, with additions from Marcus Oyelaran after the 2024 carrier rebid. Returns was rewritten twice and is now mostly Priya Raghunathan's. The support desk section is a joint effort between the platform team and the support operations leads, Hanneke de Wit and Dwayne Kessler, and where it describes how agents actually work it is Hanneke's and Dwayne's description, not ours. Cross-references to other parts use the form "see Part N".

Terminology used throughout: an **order** is the customer-facing commercial record (Part 2); a **shipment** is a physical parcel or group of parcels leaving one warehouse under one carrier tracking reference; a **fulfilment request** is the message we send to a warehouse system asking it to pick and pack some lines of an order. One order can produce several fulfilment requests, and one fulfilment request can produce several shipments. The word "parcel" is used loosely in older Slack threads and should not be read as a data model term.

---

## Warehouses

Larkspur runs two warehouses, both operated by third-party logistics providers under contract, and neither of them owned by us. This matters more than it sounds: we do not control their floor layout, shift patterns or software, and almost every integration decision in this section is a consequence of that.

### Rotterdam

Rotterdam (internal code `RTM1`) serves the EU. It is a 14,000 square metre shared-user building in the Waalhaven area, operated by a Dutch 3PL that also handles several other garden and DIY brands. We occupy roughly a third of the racked space and a dedicated bulky-goods bay for planters, garden furniture and the larger terracotta lines. The warehouse management system is an off-the-shelf product that the 3PL customises per client; we talk to it through an SFTP drop of XML files plus, since 2023, a small REST facade the 3PL put in front of it after we complained for two years about file latency.

Rotterdam ships to all EU member states we sell into, plus Norway and Switzerland through a customs-aware flow described in Part 3 (the customs paperwork is generated on our side and sent along with the fulfilment request; the warehouse prints it). It also ships to the UK, although the UK business is small enough that it was only ever described as "temporary" in the 2022 plan and has been temporary ever since.

### Columbus

Columbus (internal code `CMH1`) serves the US. It is a smaller building, about 6,500 square metres, run by a US 3PL with whom we have a simpler relationship: they run a modern cloud WMS with a proper JSON API and webhooks, and the integration took one engineer six weeks instead of Rotterdam's two quarters. Columbus does not handle bulky goods; large items for US customers are drop-shipped from the manufacturer for the handful of SKUs we sell that way (see Part 4 for the catalogue flag), and those orders have a different shipment lifecycle that we cover below under "Drop-ship exceptions".

There was a long-running debate in 2023 about opening a second US site on the West Coast. The cost model never worked at our volume, but the debate left a legacy in the code: warehouse selection is expressed as an ordered list of candidate sites per destination region, not as a hard-coded mapping, and several tests still pass a list of three warehouses that does not exist in reality. Please do not "clean up" those tests; they are the only thing exercising the fallback path.

### Warehouse selection

The allocation step (see Part 4, "Inventory and allocation") decides which warehouse a line is picked from. In practice the answer is almost always "the nearest one that has stock". Edge cases:

- An EU order containing a line that is only stocked in Columbus (a few US-only brands) is split. The EU lines go to Rotterdam, the US-only line goes to Columbus, and the customer receives two shipments. The split is visible on the order page. We have measured that customers dislike this less than they dislike a delay, so we split by default.
- A US order that contains a bulky line is rejected at checkout, not at allocation. That check lives in the cart service and is mentioned here only so that nobody goes looking for it in the warehouse code.
- When a warehouse is flagged as degraded by operations (a power cut, a WMS outage, a strike at the port), the allocator skips it and the order is either allocated to the other site where that makes geographic sense or left in `awaiting_stock`. The flag lives in a small table, `warehouse_status`, edited by the on-call operations engineer through an admin form. It has no automatic expiry, which has bitten us at least twice.

### The fulfilment request

When an order passes fraud review and allocation succeeds, the orders service emits a `FulfilmentRequested` event per warehouse. A thin adapter per warehouse (`adapters/rtm1.py` and `adapters/cmh1.py`) converts it into the warehouse's native format. The adapters are deliberately dumb: they translate fields, they do not make business decisions, and they keep a copy of every outbound payload for ninety days because the 3PLs, quite reasonably, ask us to prove what we sent.

Each fulfilment request carries our order reference, a line reference per line, SKU, quantity, the delivery address as it stood when the request was created, the requested carrier service, and a free-text "pick notes" field. The pick notes field is populated by the support desk in some situations (a fragile item, a customer who asked for the plant to be packed separately) and is passed through verbatim. Address changes after the request has gone out are the single largest source of operational pain in this part of the system; see "Address amendments after release" below.

### Picking

Both warehouses use wave picking, but the waves are different shapes.

Rotterdam picks in three waves a day on weekdays, released at 08:00, 11:30 and 14:30 local time, with a reduced single-wave Saturday. Orders arrive continuously, but the WMS only considers an order for a wave if it is in the building's system by the wave's release time minus fifteen minutes. This is the "freeze" that the 3PL insists on, and it is why the cut-off times quoted to customers are earlier than the wave times. Small orders (up to four lines, none bulky) are picked in a batch using trolleys; bulky-bay orders are picked individually with a reach truck.

Columbus picks continuously. Orders drop into a pick queue as they arrive and are released to pickers in small batches, with a service target of "picked within four working hours of release". There is no wave freeze, which is why the US cut-off is a simple clock time.

Both sites do a pick verification scan at the pack bench. A mismatch between the scanned SKU and the expected one generates a "short pick" or "wrong item" exception, which the WMS reports back to us. We map these to a small set of internal exception reasons in `fulfilment/exceptions.py`; this is covered in the section on shipping states because an exception is what changes an order's progress.

### Packing

Packing is where we have the least influence and the most customer-visible effect. A few points worth recording:

- Both sites choose the carton from a size table the WMS maintains. We send dimensions and weights per SKU in the catalogue feed; if those are wrong the carton is wrong, the dimensional weight is wrong, and the carrier invoice is wrong. Roughly one in forty carrier invoice disputes traces back to a bad catalogue dimension, not a carrier error. Part 4 describes the catalogue data-quality checks that were added after the 2023 ceramics incident, when a set of glazed plant pots was entered in centimetres where the feed expected millimetres and we shipped forty-centimetre pots in a carton designed for four-centimetre ones.
- Gift wrap is a real physical service at both sites. The 3PLs charge us per wrapped item, we charge the customer a line fee, and the two numbers have never matched. Finance is aware. Where gift wrap appears as a fee on an order it is treated by the warehouse as an instruction to wrap and include a card; the message on the card comes through in the pick notes field.
- Plants and live goods (bulbs, seedlings, bare-root roses) are packed only on Monday to Wednesday at Rotterdam so they do not sit in a carrier depot over a weekend. The orders for these lines are held back by the allocator until the next eligible day. That logic is the reason a customer who orders a rose on a Thursday sees a "ships Monday" message at checkout.
- Packing slips are generated by the warehouse, not by us. Customers occasionally ask why the slip shows prices; the answer is that Rotterdam's default template shows them and we have asked twice for it to be changed, with partial success. The US slip does not show prices.

### Cut-off times

The cut-off is the time before which an order placed on a working day is expected to be handed to the carrier the same day. It is surfaced at checkout ("Order within 3h 12m for dispatch today") and quoted in the help centre. It is not a promise of delivery, and the product pages are careful not to describe it as one.

| Warehouse | Working days | Standard cut-off (local) | Notes |
|---|---|---|---|
| Rotterdam (`RTM1`) | Monday to Friday | 14:00 CET/CEST | Aligned to the 14:30 wave minus the 15-minute freeze, with margin |
| Rotterdam (`RTM1`) | Saturday | 09:30 | Single wave; only for in-stock, non-bulky orders |
| Rotterdam (`RTM1`) | Bulky bay | 11:00 CET/CEST | Weekdays only; the bulky carrier collects at 16:00 |
| Columbus (`CMH1`) | Monday to Friday | 15:00 Eastern | Final carrier pickup at 17:30 |
| Columbus (`CMH1`) | Saturday, Sunday | none | No weekend dispatch |

After the carrier's scan, the parcel is out of our hands, and so is the order: a `shipped` or `delivered` order can no longer be cancelled or given a new fee, and the answer to either is `too-late`. A refund still goes through, which is how returns are paid out.

Two things regularly surprise newcomers. First, the cut-off is evaluated in the warehouse's local time, not the customer's, and not UTC. The checkout countdown uses a small library function, `fulfilment.calendar.next_cutoff()`, which knows each site's holiday calendar; it is the one place where daylight saving transitions were handled properly after a bad week in March 2022, and everything that needs a "dispatch today?" answer should call it rather than reimplementing it. Second, the holiday calendars are not the same as public holiday calendars. Rotterdam's 3PL closes on some days that are not national holidays (the Friday after Ascension Day, for example) and Columbus operates on some US federal holidays at reduced capacity but still dispatches. These calendars are maintained by the operations team in a YAML file in the `fulfilment-config` repository and are reviewed every November for the following year.

Peak season changes the picture. From the week before Black Friday until the 23rd of December, Rotterdam adds a fourth wave at 16:30 and moves the standard cut-off to 15:00; Columbus extends its pickup to 18:30. The relevant overrides are date-ranged entries in the same YAML file. In 2023 someone forgot to remove the extended cut-off in January and the checkout promised same-day dispatch for orders the building would not touch until the following morning. Nobody was hurt, but the support queue was not pleased.

### Address amendments after release

Once a fulfilment request has been sent, changing the delivery address is a request to the warehouse, not a database update, and it can fail. Both 3PLs support an "amend before pick" message. Neither supports amending after the carrier label has been printed; at that point the only options are to intercept the parcel with the carrier (which costs money and works about two times in three) or to let it be delivered and handle the aftermath. The support desk knows this and has a macro for it (see "The support desk"). Engineers should know that the order's address in our database and the address on a printed label can differ, and that the carrier's manifest is the authority on where the parcel actually went.

### Drop-ship exceptions

A small slice of the catalogue, mainly large garden buildings and a few premium outdoor lines, is drop-shipped by suppliers in both regions. Those orders skip the warehouse adapters and go to a supplier portal integration (`adapters/dropship_generic.py`) that is, frankly, an email with an attachment and a polling job. The supplier confirms shipment by replying with a tracking number, which a human on the operations team keys into an admin screen. The lifecycle is the same as for warehouse orders from the order's point of view, but the "shipped" event is much later and much less reliable. Marcus has an open proposal to move the three largest suppliers onto an EDI feed; it has been "next quarter" for five quarters.

---

## Carriers and shipping states

### Carriers

We use a small number of carriers per region and select among them by service level, destination and parcel profile.

| Region | Carrier (internal key) | Used for | Notes |
|---|---|---|---|
| EU | `postnl` | Default standard parcels from `RTM1` to NL, BE, LU | Collection included in the warehouse contract |
| EU | `dpd` | Standard parcels to DE, FR, AT, IT, ES and others | Pickup point delivery available |
| EU | `dhl_express` | Express and Switzerland/Norway | Customs data required in advance |
| EU | `tdn_pallet` | Bulky goods | Two-person delivery; booked slot |
| US | `ups` | Default ground and express | Weekday collection at `CMH1` |
| US | `usps` | Lightweight, low-value parcels | Used where it is cheaper than UPS Ground |
| US | `fedex_freight` | Oversize and bulky drop-ship | Booked per consignment |

Carrier selection is a rules table, not code, maintained by the operations team and loaded at startup. The table is evaluated top to bottom and the first matching row wins. Before the 2024 rebid it had around sixty rows and nobody could explain the order; Marcus pruned it to nineteen and wrote the explanation for each row into a comments column, which we consider one of the more valuable pieces of documentation in this entire system.

The 2024 rebid replaced a second EU carrier (internal key `gls`, still visible in old data) with `dpd` for most lanes, mainly on cost and pickup-point coverage. Historical shipments carry the old key forever, and report code that switches on carrier keys must tolerate unknown or retired values. A small number of orders from the transition months were split across both carriers in a single order, which produced some amusing tracking pages.

### The carrier integration

Each carrier has an adapter in `carriers/` with the same shape: `create_shipment`, `cancel_shipment`, `fetch_tracking`, and a webhook handler where the carrier supports one. Webhook support is uneven. `dpd` and `ups` post events to us reliably; `postnl` posts events for most statuses but not all; `usps` is polled. For polled carriers, a scheduled job (`track_poll`) asks for updates on every open shipment on a staggered schedule, more frequently in the first two days after dispatch and daily after that.

Raw carrier events are stored untouched in `carrier_events` and then mapped to our own small vocabulary by a per-carrier mapping function. That mapping is the interesting part. Carriers have between thirty and two hundred distinct status codes each, many of them administrative (data received, label created, pre-advice sent) and many of them overlapping. We collapse all of them to a handful of internal tracking events and discard the rest from the customer-facing view, though we keep them for support.

### What "shipped" and "delivered" mean

The customer-visible order status and the internal shipment status are related but not identical, and conflating them has caused a lot of bug reports. The vocabulary we settled on in 2022, after an argument that lasted most of a quarter, is as follows.

An order becomes **shipped** when the carrier scans it. Not when the warehouse prints the label, not when the warehouse tells us it has packed the parcel, and not when the parcel has been put on a pallet awaiting collection. The first scan by the carrier, whether that is at collection from the dock, at their depot, or at a pickup point drop, is the event we treat as the moment of shipping. The warehouse messages that precede this (`packed`, `label_printed`, `handed_over_to_dock`) are recorded and visible to support but do not move the customer-facing status.

An order becomes **delivered** on proof of delivery. That means a delivery scan with a signature, a photo, a recipient name or a pickup point hand-over, as supplied by the carrier. A "delivery attempted" or "left with neighbour" event with no proof is not delivery for our purposes; neither is the parcel arriving at the final depot. For pickup points, delivery happens when the customer collects the parcel, not when it is dropped at the point, which is an unpopular choice with the customer notifications team because it means the "delivered" email goes out later than the carrier's own app tells the customer.

Why we were so strict: before 2022 we treated the warehouse's "packed" message as shipped. Customers received "your order has shipped" emails for parcels that sat on the dock for two days, and the contact rate for "where is my order" ran at about nine per cent of orders in peak weeks. After the change, the contact rate on that reason dropped by more than a third, and the emails became honest. The trade-off is that "shipped" lags the physical reality by a few hours, and for the last wave of the day it can slip to the next morning, which the first week of the new behaviour generated a few confused tickets about.

### Order and shipment states

The shipment has its own state machine, separate from the order. The states are listed below; the order's status is derived from its shipments by a reducer in `orders/status.py`, which is described in Part 2, and we describe here only the shipment side.

| Shipment state | Meaning | Set by |
|---|---|---|
| `requested` | Fulfilment request sent to the warehouse | Adapter on send |
| `accepted` | Warehouse acknowledged the request | Warehouse message |
| `picking` | At least one line has been released to a picker | Warehouse message |
| `packed` | Packed and weighed, label created | Warehouse message |
| `shipped` | First carrier scan received | Carrier event |
| `in_transit` | Moving through the carrier network | Carrier event |
| `out_for_delivery` | On the final-mile vehicle | Carrier event |
| `delivered` | Proof of delivery received | Carrier event |
| `exception` | Something needs a human; see below | Various |
| `returned_to_sender` | Carrier is sending it back | Carrier event |
| `lost` | Declared lost after carrier claim window | Operations |

Two points. First, `in_transit` and `out_for_delivery` are not guaranteed to appear; some carriers jump from the first scan straight to delivery, and the reducer must not assume the intermediate states were visited. Second, `exception` is a flag more than a state. Historically it was implemented as a state and then, in 2023, someone noticed that a parcel could be in an exception while remaining in transit, so the flag now lives alongside the state in the shipment record. Old rows still carry `exception` as their state; a migration is on the list and has been for a while.

### Out-of-order and duplicate events

Carrier events arrive late, in the wrong order, twice, or not at all. The handling is conservative: each event has the carrier's own timestamp, and the shipment's state only moves forward along the main path of the table above, judged by timestamp and not by arrival order. A delivery event that arrives before a shipped event (this happens with `usps` when a poll gap straddles a quick local delivery) results in both timestamps being recorded and the state landing on `delivered`. Duplicates are discarded using a hash of carrier, tracking reference, event code and carrier timestamp. This logic was written by Delphine in a single weekend after the November 2022 `postnl` outage replayed three days of events in reverse, and it has been surprisingly stable since.

The one case that still needs human attention is a shipment that has been in `in_transit` for longer than the carrier's own service promise plus a grace period. A nightly job lists those into the "stuck shipments" report, which the operations team works through each morning. A shipment on that report gets a carrier trace request; if the carrier does not respond in the claim window it is marked `lost`, which is the one state change that is always made by a person.

### Tracking pages and notifications

Customers see our own tracking page, not the carrier's. The page shows the collapsed internal events and links to the carrier page for detail. We send emails at shipped, out for delivery (for carriers that give us that event reliably) and delivered. SMS exists for the US only and is opt-in. Notification content is the notifications team's business, covered in Part 6, but be aware that changes to how we map carrier events change when emails fire; a seemingly cosmetic change to a mapping function once caused customers to receive "delivered" emails for parcels left at pickup points.

### Partial shipments

An order with lines allocated to different warehouses, or lines held back because of live-plant day restrictions, will have several shipments. The order is "shipped" in the customer-facing sense when any shipment has been scanned, but the order page makes the partial nature clear (a banner reading "2 of 3 packages on their way"). The order moves to "delivered" only when every shipment is delivered, other than any that have been cancelled or lost. This was the subject of one of the longest threads in the old `#orders-design` channel, and the people who argued for "delivered when the first is delivered" lost, mostly because support could not cope with the contact volume that would have created.

### Customs and duties

For lanes where duties apply (UK, Switzerland, Norway and a small number of US-bound drop-ship items from EU suppliers) we collect the data the carrier needs ahead of time and tell the customer, at checkout, whether duties are included in the price (delivered duty paid) or payable on delivery. Which lanes are which is a configuration table the finance team owns. If customs holds a parcel, the carrier event arrives as an exception, the shipment's flag is set, and support sees it in the console; engineers rarely get involved unless the data we sent to the carrier was wrong.

---

## Returns

### Principles

Returns at Larkspur are a customer-service feature before they are a logistics feature. The product team's position, which engineering has never seriously contested, is that a friendly return flow costs less than the conversion it buys. The policy details (windows, eligible categories, who pays for return postage) are owned by the commercial team and published in the help centre; this section deliberately does not restate them, because they have changed three times in four years while the machinery has stayed largely the same. When in doubt, the help centre and the policy configuration in `returns/policy.yaml` are the sources, not this document.

### The return request

A return begins in one of two ways. A customer signed in to their account can start a return from the order page, choosing lines and quantities and giving a reason from a short list (too large, too small, damaged on arrival, not as described, changed mind, arrived late, other). Alternatively, a support agent can raise one on the customer's behalf from the support console, which is the route used for phone and email customers and for guest checkouts that do not have an account to sign in to. Either route creates a `ReturnRequest` record linked to the order and its lines.

Reasons matter more than they look. They feed the weekly quality report that goes to the buyers, and "damaged on arrival" with a photo attached is also the trigger for a carrier claim. The list of reasons was cut from eighteen to seven in 2022 after the analysts showed that most customers picked the first one that vaguely applied, so the extra granularity was noise.

### Return labels and routes

Depending on the destination and the item, the customer is offered a prepaid label, a drop-off at a pickup point, or a collection. Labels are created through the same carrier adapters as outbound shipments, using the `create_shipment` call with a reverse flag. For bulky goods, the return is arranged by the operations team by hand, and the request waits in a queue for a person to book the collection. The label is emailed and also available as a PDF from the account page.

Returns go to the same warehouse that shipped the goods, or the nearest one in the case of a split. This is a deliberate simplification; the 2023 proposal to route all EU returns to a single cheaper site was costed and set aside because the carrier price differences did not outweigh the added transit time.

### Receipt, inspection and disposition

When a return arrives at a warehouse, it is scanned in against the return request. Warehouse staff inspect it and assign a **disposition**, which is the 3PL's decision about what happens to the physical goods:

| Disposition | Meaning |
|---|---|
| `restock` | Goods are as new and go back on the shelf |
| `restock_open_box` | Goods are fine but packaging is damaged; sold from the outlet range |
| `refurbish` | Needs a minor fix (re-wrapping, cleaning) before resale |
| `scrap` | Not resaleable; written off |
| `supplier_claim` | Defective; sent back to the supplier |

Rotterdam reports dispositions through the REST facade within about a day of receipt. Columbus reports them by webhook, usually within hours. In both cases the disposition arrives as a message with the return reference and per-line outcomes. Adapters map them to the table above; anything they cannot map falls through to a `needs_review` bucket that the operations team handles manually. That bucket is, at the time of writing, about two per cent of returns and mostly consists of live plants that a warehouse operator did not know how to categorise.

Restocking is not automatic. A `restock` disposition produces an inventory adjustment event, but the stock count in the storefront only changes once the warehouse's next stock snapshot confirms it. We learned this the hard way when optimistic restocking caused overselling of a popular watering can during a spring promotion.

### Money back

The commercial outcome of a return, whether the customer receives money, a replacement or a credit, is decided by the finance rules described in Part 7 and in the payments chapter, and applied through the same refund machinery that the support desk uses. This part does not describe those rules. What it records is the sequencing history: for a long time we refunded on warehouse receipt, then briefly on carrier scan of the return label (to make the experience faster), then back to receipt after the 2023 fraud review found a pattern of empty-box returns. The current behaviour is a policy setting. Support agents can see where a return stands in its lifecycle, and the console shows the status next to the financial state of the order, which is why the two vocabularies are mapped at the console layer and not in the data model.

### Exchanges

An exchange is modelled as a return plus a new order created by the console with a zero-priced link back to the original. This is an accidental design that became permanent. It has caused various reporting oddities, in that exchange orders appear in the sales figures with an odd value, and the analytics team filters them by a flag. A first-class exchange object has been proposed more than once; the cost has always outweighed the benefit at our scale.

### Returns without a return

Sometimes the right answer is to tell the customer to keep the goods or dispose of them: a broken ceramic pot worth a few euros does not justify two carrier legs. The support desk makes that call using their own judgement and guidance from the team leads, and records it on the order. From the data side such cases are visible only as the absence of a return request, which makes them hard to count. The support analytics team estimates they account for roughly one in eight damage-related contacts.

### Carrier claims and supplier claims

Damaged-on-arrival returns with photographs feed two downstream processes: a claim with the carrier for transit damage, and a claim with the supplier for manufacturing defects. Both are handled by the operations team out of a shared spreadsheet, which we agreed was embarrassing in 2024 and have not yet replaced. The spreadsheet's columns map to fields in the return request, and a nightly export keeps it fresh. If you are asked to build a claims tracker, start by talking to Dwayne; he has opinions.

### Known problems

- Return labels for a split order sometimes point at the wrong warehouse when both sites hold part of the order; the selection logic uses the first shipment on the order.
- Customers who return an item after the carrier's own return window for the label has expired get an error from the carrier adapter that we show as a generic failure. Support sees it, customers see a vague message.
- Disposition messages from Rotterdam have, twice, arrived for a return that we had no record of, because the warehouse received an item with an old packing slip reference. These sit in a dead-letter queue until someone notices.

---

## The support desk

### Who the agents are

The support desk is a team of about thirty-five agents, split between an office in Utrecht (covering EU languages: Dutch, English, German and French, with Spanish and Italian handled by a small pool) and a remote team in the US central time zone. A small third group, the "specialists", handle the cases that need judgement beyond the standard scripts: high-value orders, suspected fraud, complaints that have escalated, and anything involving the legal team. Support operations is managed by Hanneke de Wit (EU) and Dwayne Kessler (US); the head of customer experience is above them and sets the service targets in the section on Service levels.

Agents are paid for resolving cases, not for speed, and the incentive scheme reflects that. This is relevant to the engineers because it explains why agents are willing to spend time reading the order history in detail and why the console is built for information density rather than a minimal look.

New agents spend two weeks on a training sandbox that mirrors production schemas with generated data. They shadow for another two weeks before they take their own queue. Specialists are promoted from the agent pool after about a year.

### The console

The agents work in the **support console**, an internal web application the platform team calls `deskboard` and the agents call "the desk" or, less affectionately, "the console". It is a single-page application backed by a Python service (`services/deskboard`) that fronts the orders, customers, payments, shipments and returns services. It does not own any data of its own except macros, queue configuration, saved searches and an audit trail of what agents did.

The history is worth knowing. Until 2021 agents used a heavily customised off-the-shelf helpdesk product for conversations and a separate admin panel, built into the monolith, for anything that touched an order. Agents had two windows open all day and copied order numbers between them. The first version of the console, built in a hackathon by two backend engineers and a designer, put the conversation next to the order and was adopted within a month because it removed the copy-and-paste step. The helpdesk product is still there for email and chat transport and for its reporting, but the agent's working view is ours.

The main screen has three columns. On the left is the queue list and the agent's current tickets. In the middle is the conversation with the customer, with the macro picker below it. On the right is the **order panel**, showing the order the conversation has been linked to, its lines, its shipments with tracking, its payment history, its returns, any notes left by colleagues, and a timeline that merges all of those in time order. The timeline has been the single most praised feature and the single most expensive to keep fast; some orders with many events take noticeably longer to render, and the platform team keeps a performance budget for it.

Agents see different capabilities depending on their role. Most agents can do the routine order actions; some actions are available only to team leads or specialists, and a few require a second person to approve. The role definitions live in the console's configuration and are managed by Hanneke and Dwayne, not by engineering, which was a deliberate change in 2023 after engineers spent too much time on "can agent X do Y" requests.

### What agents do with an order

Almost every ticket that matters involves reading an order and sometimes changing it. The actions an agent can take from the order panel are, in the order of how often they are used:

- **Write a note.** Notes are the team's shared memory about an order. Agents leave a note when they have spoken to the customer, when they have promised something, when they have asked the warehouse to do something, or when they simply want the next person to have context. The conventions about how to write a good note are taught in training and revised by the team leads; the platform's side is just that notes are stored with the order and shown on the timeline with the author and time.
- **Add a fee.** Agents add fees to orders at customer request, the two common ones being rush handling (for a customer who wants an order to jump the queue) and gift wrap (when the customer remembers after checkout). These are the same fee concepts the storefront uses at checkout, applied by hand afterwards. Gift wrap on an order that is already picking needs a warehouse conversation first, and the macro for it walks the agent through asking.
- **Issue a refund.** The most consequential routine action. Refunds come from returns, from damage or delivery problems, from goodwill, from price adjustments, and from cancellations. The console presents the refund dialog with the order's payment and previous refunds to hand. The financial side is described in the payments chapter; the support side is that every refund carries a reason selected from a list that the finance team maintains and reviews monthly.
- **Cancel an order.** Customers change their minds, and so do fraud rules. An agent cancels an order from the console when the customer asks, usually after checking where the order is in fulfilment, because the answer to "can you still cancel this?" depends on whether the warehouse has already started working on it. Agents often phone or message the warehouse contact before they cancel anything that is in picking, which is why the console shows the shipment's last warehouse message prominently.
- **Move an order to another customer account.** The most unusual action, and one that exists because of a recurring real-world problem: customers who checked out as a guest and then created an account under a different email, a gift buyer who wants the order to live in the recipient's account, a shared household with two accounts, a customer who placed an order from a work address and wants it in their personal account, or a business buyer whose employee used the wrong login. In all of these the customer asks, and an agent makes the change from the console after satisfying themselves about who is asking. How agents verify the person is a matter of the support team's procedure, which Hanneke maintains and which the identity and security team reviews.

The details about what can and cannot be done in each of these actions are in the rules that owners are adding to this document and are intentionally not duplicated here. What this section is for is to describe the human side: who does it, how they decide, and how it fits into the rest of the day.

### Macros

A **macro** is a saved response plus a set of structured steps. When an agent picks "Where is my order?" the macro fills the reply with the customer's name, the latest tracking events and the expected delivery window, and it also opens the shipment panel so the agent can check the data before sending. Some macros only produce text. Others pre-fill an action dialog: the "refund for damaged item" macro opens the refund dialog with the reason set and a prompt to attach a photo to the conversation; the "gift wrap request" macro opens the fee dialog and a note template.

There are around two hundred macros in the EU set and a hundred and forty in the US set, with considerable overlap that is being reduced slowly. Macros are owned by the team leads, versioned in a small table, and reviewed quarterly; the console keeps the version used on each ticket so that quality reviewers can see what the agent was reading when they replied. The macro editor is a plain form with a Markdown-like template language that lets authors reference order fields. A common source of customer-facing mistakes is a macro referring to a field that does not exist on a given order type (a drop-ship order has no pickup point, for example); the platform team added a "preview against sample orders" button after one such incident put the string `None` into several hundred emails in a single morning.

Two macros are worth calling out because they bridge into engineering.

The **address change** macro asks the agent to check the shipment state, then, if the order has not yet been released, to use the console's address editing action, and if it has, to open a warehouse request. The text of the macro tells the customer which of those happened. This is the macro with the most feedback from agents and the most requests for tooling improvements, because the warehouse step is manual.

The **lost parcel** macro creates a carrier trace request, writes a note and schedules a follow-up. It is the only macro that creates a task in the operations team's queue, which means it is the only place where a support agent's click causes work for a different group of humans.

### Queues

Tickets arrive from email, web chat, a contact form linked to the order page and, in the US only, SMS. Each is classified on arrival by a combination of rules and a small text classifier the data team built, and placed in a queue. The queues, as of this writing:

| Queue | What goes in it | Staffed by |
|---|---|---|
| `where_is_my_order` | Delivery status questions | All agents, mostly automated first reply |
| `order_changes` | Address, items, cancellations, account moves | EU and US agents |
| `returns_refunds` | Return requests, refund questions | EU and US agents |
| `damaged_defective` | Photos, claims, replacements | Experienced agents |
| `payments` | Failed payments, double charges, invoices | Payments-trained agents |
| `vip_specialist` | High-value or flagged customers | Specialists |
| `escalations` | Cases moved up from other queues | Specialists, team leads |
| `fraud_review` | Orders held by fraud rules for a person to look at | Specialists |
| `general` | Anything unclassified | Anyone |

Agents pull from queues; they are not assigned tickets. A ticket that is picked up is locked to its agent for a while, and if the agent does not touch it the lock expires and it returns to the queue. The lock timeout has been argued about at length, because too short a timeout causes agents to collide and too long a timeout hides tickets from the people who could solve them. The current value was set with a spreadsheet and some stubbornness.

Follow-the-sun routing is partial. The US team sees EU tickets that have waited past a threshold during the European night, but only for the English-language queues, and only when the US team has capacity. The reverse is not true; the EU team does not pick up US tickets, because US customers and carriers use different terms and conventions and the cost of misunderstandings was higher than the benefit.

### Escalations

Escalation is a first-class action in the console. An agent escalates when they need a decision beyond their role, when the customer has asked for a manager, when the case touches legal or safety (a defective heater is a recall conversation, not a refund conversation), when a pattern suggests a systemic issue, or when they simply have not been able to resolve the ticket within the time the service levels give them.

The route is:

1. The agent flags the ticket and chooses an escalation reason. The ticket moves to `escalations`.
2. A team lead or specialist picks it up, usually within the target in the next section, and either resolves it or hands it to a function outside support (finance for a payment dispute, operations for a warehouse issue, legal for anything with a regulator or lawyer in it, engineering for suspected bugs).
3. If the case is a suspected bug, the specialist raises a ticket in the engineering tracker using a template that links the order and the support conversation. Platform's on-call rotation triages those daily. Good bug reports from support are some of the best we receive, because the specialists reproduce before reporting.

A recurring conversation is about whether engineering should be a destination of escalations at all. The compromise reached in 2023 was a weekly "desk and dev" thirty-minute call where the top five support-originated issues are reviewed, with the on-call engineer taking urgent items out of band. It works because both sides keep it short.

### Auditing and quality

Every action an agent takes in the console is written to the audit trail with the agent, the time, the ticket, the order and the before and after of whatever they changed. The audit trail is how the quality team reviews work and how the finance team reconciles manual actions. It is also what engineers look at when somebody says "the system did X", because most of the time a person did it. The audit trail is read-only to everyone, and its design is covered in Part 8.

For the same reason a note keeps its author: it is stored as `{"text": ..., "by": ...}`, the text trimmed of the whitespace around it. An empty note is refused (`empty-note`), and so is one over 500 characters (`note-too-long`).

The quality team samples tickets weekly and scores them on accuracy, tone and process; the scores feed coaching and appear in the scorecards agents see. A reviewer can see which macro version was used and the full timeline of the order at the moment of the reply. Quality scoring has been the source of friction now and then: agents who feel scored on things the console constrains them to do (a macro the team leads mandated, say) have a point, and the review rubric has been adjusted twice in response.

### Tooling pain points

The things that agents most often ask engineering for, in rough order of frequency over the last year:

1. Faster order search, particularly by partial name and postcode.
2. A way to see all of a customer's accounts when the same person has several (which also bears on the account-move requests described above).
3. A preview of what a customer saw at checkout, including the promised dispatch date and the fees displayed.
4. Bulk actions for incidents; when a carrier has a regional outage, agents want to reply to forty tickets with one update.
5. Better visibility of what the warehouse said, in plain language, rather than the raw message.

Item 4 shipped as a pilot in the autumn of 2025, and agents report it is the best thing to happen to the console since the timeline. Item 3 is the subject of a design currently in review.

### What engineering should know when changing order code

Anything that touches orders also touches the console, usually in ways that are not obvious from the orders service. Agents see raw statuses, event names and reason codes, and they have learned to read them. A renamed status is a retraining exercise. Before changing the vocabulary of an order, shipment or return state, warn the support operations leads, and give them at least a fortnight if the change is visible. That one request has prevented more incidents than any test suite we have.

The limits the console relies on are enforced in `shop/`, not in the console. A refund never takes back more than the customer has paid and not yet had back (`paid_cents - refunded_cents`); asking for more gives `over-refund`. An amount typed in for a refund or a fee must be a positive whole number of cents; anything else is `bad-amount`.

---

## Service levels

Service levels in this part are of two kinds: those we promise customers, and those we promise each other. They are different, they have different owners and they fail in different ways, so they are kept apart here.

### Promises to customers

Customer-facing promises are the responsibility of the commercial and customer experience teams. Engineering's job is to make the numbers on the page come from the same place as the numbers in the system. In summary:

- **Dispatch**: orders placed before the cut-off on a working day are dispatched the same day, where the items are in stock at the allocated warehouse. Orders for live plants follow the packing days in the Warehouses section. This promise is displayed at checkout and on the order confirmation.
- **Delivery windows**: the storefront shows a range, not a date, built from the carrier service's advertised transit time plus our dispatch lead time. The range is deliberately conservative. Over the last four quarters, between ninety-three and ninety-six per cent of parcels in the EU and between eighty-nine and ninety-four per cent in the US arrived within the range shown. The US figure is lower mainly because of weather and the ground network's own variance, and we have debated widening the range and decided to keep it, with the dissent noted.
- **Support response**: customers are told they will receive a first reply within one working day. In practice most are answered much faster, but the published promise is the conservative one.

### Promises inside the company

Internal targets are agreed between the support, operations and platform leads at the start of each year and reviewed each quarter. They are targets rather than contractual obligations, and missing one is a reason to look, not a reason for blame.

| Measure | Target | Notes |
|---|---|---|
| First reply, email, standard queues | 4 working hours | Measured from arrival to first human reply |
| First reply, chat | 90 seconds to first human message | Chat is staffed during opening hours only |
| First reply, `vip_specialist` | 1 working hour | Includes SMS in the US |
| Resolution, `where_is_my_order` | 1 working day | Most are resolved by the first reply |
| Resolution, `order_changes` | 1 working day | Clock pauses while waiting for the customer |
| Resolution, `returns_refunds` | 2 working days | Excludes warehouse inspection time |
| Resolution, `damaged_defective` | 3 working days | Claims continue after the customer is satisfied |
| Escalation pick-up | 2 working hours | From flag to a specialist or lead taking the ticket |
| Escalation resolution | 3 working days | Or handover to another function, with a note |
| Fraud review | 4 working hours | The order is held, so there is a customer waiting |
| Warehouse acknowledgement | 15 minutes | From request sent to `accepted` |
| Warehouse dispatch | by the cut-off day | Measured at first carrier scan |
| Carrier event latency | 30 minutes median | From carrier timestamp to our record |
| Stuck-shipment report | cleared by 11:00 | The daily report of overdue shipments |

"Working hours" means the staffed hours of the relevant desk, so the EU target and the US target do not run at the same time of day. The queue clocks pause outside those hours and on each desk's holiday calendar, which is kept separate from the warehouse holiday calendar even though the two overlap, because the Utrecht office observes some days the warehouse does not and the reverse.

### How the clocks are measured

The service-level clock is the responsibility of the helpdesk transport and is mirrored into our own reporting database nightly. A ticket has a clock per target, started when it enters a queue, paused when it waits on the customer or on another team, and stopped when the target event happens. The pause states cause most arguments about the numbers. If an agent forgets to put a ticket into the waiting state, the clock keeps running and the agent's figures look worse than their work; if an agent puts every ticket into waiting, the figures look better than the service. The quality team spot-checks for both.

Warehouse and carrier measures come from our event store, not from the 3PLs' own dashboards, because the 3PLs measure time to "packed" while we care about time to first carrier scan. The difference between those is the largest single contributor to our dispatch figures disagreeing with theirs, and some of the weekly operational calls consist of people discovering this again.

### Reporting

There are three reports that matter.

- The **daily operations digest**, emailed at 07:30 Rotterdam time, lists open exceptions, stuck shipments, queue depths and any warehouse flagged as degraded. It is generated by a scheduled job in the reporting service and has been quietly reliable for so long that nobody remembers who wrote it.
- The **weekly service review**, a spreadsheet-like dashboard reviewed on Monday mornings by the support and operations leads, with trends against the internal targets above. This is where the "contact rate per hundred orders" figure lives, which is the closest thing we have to a single measure of whether the fulfilment chain is working.
- The **quarterly business review** for each 3PL and carrier, built from the same event store, where we put the data on the table and haggle. Marcus owns the carriers' packs and Ingrid, who moved to the finance systems team in 2024 but still gets asked, owns the Rotterdam one.

### What happens when targets are missed

Most misses have mundane causes: a carrier backlog, an unexpected promotion, an agent absence. The first response is operational. Team leads move people between queues, operations phones the warehouse, and the storefront banner (a configuration value in the CMS, editable by the on-call content person) is updated to warn customers of delays. Repeated or large misses go to a short review that identifies a cause and an owner; reviews for the same cause twice in a quarter are escalated to the heads of function.

There is a standing list of causes that we have seen enough times to name, and the list is a decent guide to where the system is fragile:

1. Warehouse wave freezes interacting badly with late-day promotions (the checkout promises dispatch today, the freeze says tomorrow).
2. A carrier regional outage during peak season, with tracking events delayed for hours and "where is my order" tickets spiking before any parcel is actually late.
3. Holiday calendar errors, in either direction, but especially the combination of an Easter weekend and an Ascension Day closure.
4. Address changes that miss the window to amend, and generate both a ticket and an intercept cost.
5. Disposition delays from Rotterdam that hold up refunds and lead to second contacts.
6. Support staffing shortfalls in the week after a major promotion, when the contacts come in later than the orders.

### Open questions

Some things remain undecided and are recorded here so they are not forgotten, rather than because anybody is working on them.

- Should the customer-facing "shipped" event also be available in a "handed to the carrier" variant for people who want earlier information? Support suspects customers do not care; the product team suspects they do.
- The US has no equivalent of the EU's pickup-point network. Would a locker partner be worth the integration effort, given our volume? The carrier rebid conversation touched this and moved on.
- Agents want a single "customer timeline" across orders. It is technically straightforward, but it would make the console considerably more powerful and so raises questions the security and privacy teams want to consider before work begins.
- The service-level table above has no measure for customer satisfaction after the interaction, because the survey response rate is too low to be meaningful. A move to a short post-resolution thumbs-up is in discussion.
- Whether the carrier selection table should be moved from a file to the database and editable from an admin screen. Operations says yes. Platform says that the file at least gets reviewed in a pull request.

*Next: Part 6 covers notifications and customer communication, including the email templates that fire from the shipping and delivery events described above.*

# Part 6 — Decisions and history

This part of the design document is the memory of the engineering organisation. Parts 1 through 5 describe how Larkspur Supply works today; this part records why it works that way, what we tried first, and which outages taught us something. It is deliberately less tidy than the rest of the document. Most entries were written close to the time of the decision by the people who made it, and have been edited only for spelling and for broken links. Where a later decision overturned an earlier one, both entries are kept and they point at each other.

Three things to keep in mind when reading.

First, an entry in the decisions log records what we believed at the time. Several of them look naive in hindsight. That is fine; the log is not a scoreboard. If you find yourself wanting to rewrite an old entry because it turned out to be wrong, add a new entry that supersedes it instead and put the new number in the old entry's "Superseded by" line.

Second, the post-mortems are blameless. Names of individuals appear only where a role is needed to make the timeline readable (for example "the on-call engineer"). We refer to people by role wherever we can.

Third, the glossary at the end of this part is the canonical spelling and meaning of internal vocabulary. If a term is used in Parts 1–5 and its meaning there differs from the glossary, the glossary is the one to fix, and then the other part should be corrected.

---

## 6.1 Decisions log

Format: each entry has a number (`ADR-NNN`), a date, an owner team, a short status, and then Context, Decision, Consequences. Entries are numbered in the order they were merged, which is not always the order the decision was taken. Dates are the date the decision was agreed, not the date the work finished.

### ADR-003 — Stop adding features to the monolith; extract along the seams we already have

- **Date:** March 2021
- **Owner:** Platform
- **Status:** Accepted; largely executed by late 2023

**Context.** In early 2021 Larkspur ran as a single Django application, internally called "the Barn", deployed as one artefact to a handful of VMs. It had grown out of a template theme and a plugin ecosystem that nobody had ever fully audited. About twenty engineers committed to it. A full test run took 38 minutes, a deploy needed a Thursday-afternoon change freeze, and the checkout code shared database tables with the blog and with the supplier price-list importer. Two bad releases in February 2021 were both caused by changes in code that had no business interacting with checkout.

There was real pressure to "go microservices" from a few directions, including a contractor who had done it at a previous employer. The platform team was sceptical: we had no deploy tooling for dozens of services, no tracing, and no one on call who knew how to debug a distributed failure.

**Decision.** We would not do a rewrite and we would not carve the monolith into many small services. Instead we would extract a small number of services along seams where the code was already semi-isolated and where the operational profile genuinely differed: catalogue and search indexing, the storefront rendering layer, the customer account service, and the fulfilment-facing integration code. Everything else stays in the Barn until there is a concrete operational reason to move it. Each extraction needs a written one-page justification that names the failure or scaling problem it removes.

**Consequences.**
- The Barn is still alive in 2026 and still carries the long tail of back-office features. We have made peace with that. It is now about a quarter of its former size.
- We ended up with seven services rather than seventy, which kept the on-call burden tolerable (see ADR-021).
- The one-page justification rule slowed down a few extractions that probably would have been fine, and prevented at least two that would have been mistakes.
- Shared-database coupling was the hardest part. The "strangler" period in which both the Barn and a new service wrote to the same tables lasted much longer than planned for the account service (about eleven months).

### ADR-007 — PostgreSQL as the system of record; no second primary store

- **Date:** May 2021
- **Owner:** Platform, with input from Data
- **Status:** Accepted

**Context.** The Barn ran on MySQL 5.7, installed years earlier by the original agency. As we began extracting services we needed to decide what each new service would use. Options discussed: stay on MySQL; move everything to Postgres; let each team choose (including a document store that two teams were keen on); adopt a managed distributed SQL product.

Concerns about MySQL were mostly practical: weak support for partial indexes and for the kinds of constraints we wanted, surprising behaviour with the `utf8` charset (we had already lost a week to the three-byte limit when a supplier sent emoji in a product title), and a replication setup that only one person understood.

**Decision.** PostgreSQL (managed, version 13 at the time, upgraded in lockstep since) is the system of record for every service. Each service owns its own logical database and exposes data to others only through its API or through the event stream (ADR-009). Redis is permitted for caches and short-lived coordination state but is never the only copy of anything we would be sad to lose. We would migrate the Barn from MySQL to Postgres once the first two extracted services were stable, not before.

**Consequences.**
- The Barn migration finally happened in October 2022 over a weekend, with about 70 minutes of read-only mode. It was less painful than feared because we had spent a year removing raw SQL and MySQL-specific functions.
- The document-store enthusiasts were not happy. One team later used `jsonb` columns heavily to get most of what they wanted; this is mostly fine, but we have since had to add a lint rule against unindexed `jsonb` containment queries on large tables.
- Having one database technology means one set of backup, restore and upgrade drills. The quarterly restore test (ADR-021) depends on this.
- We did not solve cross-service reporting with this decision. The analytics replica and the warehouse pipeline are described in Part 5.

### ADR-009 — A durable queue and an event stream rather than direct service-to-service calls for anything asynchronous

- **Date:** September 2021
- **Owner:** Platform
- **Status:** Accepted; amended by ADR-016

**Context.** As soon as we had more than one service, people started making synchronous HTTP calls between them from inside request handlers. Within a few months a slow response from the catalogue service would hang storefront page renders, and a retry loop in the account service had turned a short blip into a self-inflicted load spike. We also had a growing set of "do this later" jobs (sending emails, regenerating thumbnails, pushing stock levels to marketplaces) running as Celery tasks on a Redis broker. We had lost tasks twice when a Redis node was replaced.

**Decision.** Two separate mechanisms, deliberately:

1. A *work queue* for jobs that one service wants performed by itself later, built on a managed broker with persistence (we chose RabbitMQ over SQS mostly because the team already had operational experience with it, and because we wanted priority queues). Python workers use a thin wrapper, `larkspur.jobs`, that enforces idempotency keys and a standard retry policy.
2. An *event stream* for facts that other services may care about, published to Kafka topics. Events are immutable, versioned, and carry a producer-assigned identifier. Consumers must be able to tolerate duplicates and out-of-order delivery within reason.

A service may make a synchronous call to another service only when the user is waiting on the answer, and then with a timeout no longer than 800 ms and a circuit breaker from the shared client library.

**Consequences.**
- Running both RabbitMQ and Kafka is more to look after than either alone. We have occasionally regretted it and occasionally been glad of it. The usual debate is whether the work queue should simply move onto Kafka as well; see the open questions at the end of this section.
- The idempotency-key convention in `larkspur.jobs` has prevented several classes of duplicate-processing bug, but only for jobs that actually use the wrapper. Hand-rolled consumers still exist in the Barn.
- Event schema evolution has been the main source of friction. We use a registry and a "no breaking changes without a new topic version" rule, which works but has left us with `.v1` topics we cannot yet retire.

### ADR-011 — Feature flags are a runtime service, not a settings file

- **Date:** January 2022
- **Owner:** Platform; storefront team consulted
- **Status:** Accepted

**Context.** Flags in the Barn were Django settings overridden by environment variables. Changing one meant a deploy. Over the years some had been removed from code but not from configuration, and some were read in dozens of places with slightly different defaults. During the autumn 2021 peak we wanted to dial back an expensive recommendation widget under load and could not do so without a release in the middle of the busiest week of the year.

**Decision.** Adopt a self-hosted open-source flag service with a small internal SDK, `larkspur.flags`. Evaluation is local (the SDK keeps a cached ruleset refreshed every 15 seconds) so that a flag-service outage degrades to "last known values", not to errors. Every flag has an owner, a creation date, an expiry date and a kind: `release`, `ops`, or `experiment`. Release flags must be removed within 60 days of reaching full rollout; a weekly job opens a ticket against the owning team for every flag past its expiry.

Flag evaluation must never block a request path on the network. Flags may not be used to encode business data (for example, a list of supplier identifiers). We had one early attempt to do that and it was reverted.

**Consequences.**
- The expiry job generated 140 tickets in its first week, which was embarrassing and useful.
- `ops` flags turned out to be the most valuable category. During the 2024 spring sale the storefront team turned off personalised ranking and the "recently viewed" strip using two ops flags and kept the site fast.
- The SDK's local cache means that a flag change takes up to roughly 15 seconds, plus clock skew, to take effect everywhere. Runbooks say to wait a full minute before concluding that a flag change did not work.
- Experiments are still run with a separate tool owned by the growth team. We have not unified them and do not currently plan to.

### ADR-013 — Move site search from the database to a dedicated search engine; choose OpenSearch

- **Date:** April 2022
- **Owner:** Search and Discovery
- **Status:** Accepted; see also Post-mortem 6.2.1

**Context.** Search had started as `ILIKE` queries with a few hand-written ranking tweaks, then grew a Postgres full-text implementation, then a nightly-built synonym table. Typo tolerance was poor ("trowl" did not find trowels), faceting on price and material was slow on the larger categories, and the German and French catalogues needed language-aware analysis that we were doing in application code.

Candidates evaluated: staying with Postgres full-text and investing further; a hosted search SaaS; Elasticsearch; OpenSearch; Typesense. The SaaS option was the fastest to adopt and was rejected mainly on cost at our query volume and on concern over how much of our ranking logic we could express. Elasticsearch's licence change in 2021 pushed us toward OpenSearch, and a managed OpenSearch offering from our cloud provider meant we did not need to staff a cluster-operations specialisation.

**Decision.** Run a managed OpenSearch cluster (three data nodes, three dedicated masters) owned by the Search team. The catalogue service publishes product-changed events; an indexer consumes them and writes to a versioned index (`products_v{N}`) behind an alias. Reindexing creates a new versioned index and swaps the alias. Query-time ranking is a function of text relevance, a popularity signal updated hourly, and merchandising boosts configured in the back-office. Search is allowed to be eventually consistent with the catalogue, within a target of 90 seconds at p95.

**Consequences.**
- Zero-result queries fell sharply in the first month after launch, and the search-to-product-page click rate improved measurably. Search owners still keep the "no results" report as a standing review item.
- Per-language analysers are configured in code under `search/analysis/`. Adding a language is now a day of work rather than a project; see ADR-017 for the other half of that story.
- The alias-swap approach to reindexing is safe in principle but gave us the failure described in Post-mortem 6.2.1, where a partial index was swapped in.
- Search is now a hard dependency of category pages. A degraded-mode fallback was added after the incident (it serves a pre-rendered, cached listing).

### ADR-016 — Amend ADR-009: events carry a stable envelope, and consumers acknowledge only after side effects are durable

- **Date:** February 2023
- **Owner:** Platform
- **Status:** Accepted

**Context.** Two production incidents in late 2022 had the same shape: a consumer acknowledged a message, then crashed before it had completed the work, and the work was silently dropped. In one of them the lost work was a stock-level update, which meant the storefront showed an item as available for several hours after the last unit had gone. Separately, every team had invented a slightly different event payload shape, making the generic tooling (replay, dead-letter inspection, tracing) awkward.

**Decision.** All events and queue messages share a common envelope: `id`, `type`, `version`, `occurred_at`, `producer`, `trace_id`, and `payload`. The shared consumer library acknowledges a message only after the handler returns without raising. The default handler timeout is 30 seconds; handlers that need longer must say so explicitly and are expected to checkpoint. Poison messages go to a per-consumer dead-letter queue after five attempts, with an alert if the dead-letter queue is non-empty for more than 15 minutes during staffed hours.

**Consequences.**
- At-least-once delivery is now the contract everywhere, and the duplicate-tolerance requirement in ADR-009 is stricter in practice. A handful of services needed a processed-ids table.
- The `trace_id` in the envelope is what finally made cross-service debugging bearable.
- Dead-letter alerts were initially noisy because of a single misbehaving consumer in the Barn. That consumer was fixed rather than the threshold being raised.

### ADR-017 — Internationalisation: message catalogues in the repository, translation by an external vendor, no translated strings in the database

- **Date:** July 2023
- **Owner:** Storefront
- **Status:** Accepted

**Context.** Larkspur launched in English with German and French added in 2022 and Dutch planned. Translated strings were split across gettext `.po` files, a table of "content blocks" edited in the back-office, and a spreadsheet maintained by marketing. Nobody could say with confidence which source a given string on the site came from. Translators were emailing spreadsheets back and forth, and we had once shipped a German page containing a partially translated sentence with an English variable name in the middle of it.

**Decision.** Source of truth for interface strings is ICU MessageFormat catalogues checked into each service repository under `locales/`. A translation management platform synchronises with the repositories; a vendor translates new keys, and a bot opens a pull request with the results. Product content (titles, descriptions) is a different thing and stays in the catalogue service with per-locale fields, because its lifecycle is different. Back-office-edited content blocks are allowed only for marketing content with an explicit expiry. Every string key must have a human-readable description for translators. No string may be built by concatenating translated fragments.

**Consequences.**
- The "no concatenation" rule caught a surprising number of existing violations, mostly in transactional emails.
- Pseudo-localisation (a build that stretches and accents every string) is part of the storefront test suite; it found truncation problems in the mobile app that no one had reported.
- Right-to-left support is explicitly out of scope. If we ever need it, the layout work is the hard part, not the catalogues.
- Translation turnaround from the vendor is about two working days, which has constrained how late in a release cycle copy can change.

### ADR-018 — The mobile app: a single native-feeling cross-platform codebase on top of the existing API, not two native apps and not a wrapped website

- **Date:** November 2023
- **Owner:** Mobile (a team of four at the time)
- **Status:** Accepted; revisit scheduled for 2027

**Context.** About 55% of storefront traffic is on phones, but conversion on mobile web was well under desktop, and repeat customers were asking for an app, particularly for reorder and for tracking deliveries. The company had previously shipped a wrapped-web-view app (2019) that was retired after it received poor reviews and drained batteries.

Options: two native apps (best fidelity, needs roughly eight engineers we did not have); a cross-platform framework with one codebase; a progressive web app; a re-wrapped website. We built a throwaway prototype of the first two flows in React Native and in a PWA and tested both on mid-range Android devices, which are common among our customers.

**Decision.** React Native with TypeScript, one codebase, consuming the same public API the web storefront uses (via the backend-for-frontend described in Part 2). The app does not get privileged endpoints. Anything the app needs that the web does not, such as push-token registration, is added to the public API surface and documented as such. Release cadence is every two weeks via staged rollout, with a remote kill switch for individual screens implemented on top of `ops` flags (ADR-011). Offline support is limited to browsing previously viewed products and viewing the delivery tracking screen.

**Consequences.**
- We reached feature parity on the main shopping flows in about seven months, faster than expected, but the long tail of platform-specific polish (keyboard behaviour, share sheets, accessibility labels) absorbed more time than the framework's marketing suggested.
- The "no privileged endpoints" rule has been uncomfortable. Mobile engineers occasionally want a leaner payload; we have mostly answered with sparse field selection on the public API rather than a second API.
- An older app version can stay in use for a very long time after a new release. We therefore maintain a minimum supported API version and a soft-update prompt; hard-blocking a version requires approval from the head of engineering.
- The app crash-free rate is a standing metric reviewed monthly alongside storefront latency.

### ADR-019 — Warehouse management system integration through an anti-corruption service and files-as-a-fallback

- **Date:** February 2024
- **Owner:** Fulfilment Systems
- **Status:** Accepted

**Context.** Our main warehouse in the EU and the two third-party logistics partners in the US each run their own warehouse management systems (WMS), with different data models and different ideas of what counts as real-time. The first integration was a script that polled one WMS's SOAP API every two minutes and wrote directly into Barn tables. When the vendor upgraded their system, the script broke and so did the stock figures on the website. The second integration was, by necessity, a nightly CSV over SFTP.

**Decision.** All WMS conversations go through one service, `wms-gateway`, that speaks each vendor's protocol on one side and Larkspur's own canonical vocabulary (see "Canonical stock event" in the glossary) on the other. Nothing else in the company talks to a WMS directly. The gateway translates, validates and publishes events, and it keeps raw copies of every inbound and outbound payload for 90 days to settle arguments with vendors. For partners that can only do batch files, the gateway ingests them on a schedule and flags staleness explicitly to consumers, so that the storefront can decide whether to trust the figure.

Where a vendor offers both an API and files, we implement files first: they are a slower but simpler contract, and they have survived more vendor upgrades than the APIs have.

**Consequences.**
- New warehouse partners cost about three to five weeks of gateway work instead of a project touching half the codebase.
- The gateway is itself a single point of failure for stock accuracy; it runs in two zones with an active-passive arrangement, and its alerts page the Fulfilment Systems on-call directly.
- Staleness is surfaced as data rather than hidden, which required the storefront to learn to display "limited availability" instead of false precision. Product managers had opinions about that wording for months.
- The raw payload archive has proved its worth a few times, including in Post-mortem 6.2.3.

### ADR-021 — On-call: a single weekly rotation per service group, with a written runbook for every alert that can page

- **Date:** June 2024
- **Owner:** Engineering management and Platform
- **Status:** Accepted

**Context.** Until 2024 on-call was informal. A few people who "knew the systems" were phoned, often repeatedly and often at night. Two of them left within a year, and their exit interviews mentioned it. We also had an alerting setup grown by accretion: around 300 alert rules, roughly a third of which paged, and many of which had never been acted on.

**Decision.**
- Services are grouped into four on-call groups (Storefront and Search, Accounts and Identity, Fulfilment and Integrations, Platform and Data). Each group has a weekly primary and a secondary, rotating Monday at 10:00 UK time, with a handover note in the group's channel.
- Only alerts that need a human within 15 minutes may page. Everything else goes to a ticket queue reviewed each morning.
- Every paging alert must link to a runbook in the repository next to the service. An alert with no runbook is demoted to a ticket until one exists. This rule produced roughly 90 runbooks in six weeks.
- On-call engineers get a time-off allowance after a week in which they were paged out of hours more than twice, and the allowance is not negotiable by their manager.
- A quarterly game day exercises one scenario per group, and the Postgres restore test is run by the Platform group on a rotating service each quarter.
- Compensation for on-call was agreed with People Operations and is documented in the staff handbook, not here.

**Consequences.**
- Page volume dropped by about two thirds within a quarter. Several alerts had been duplicates of each other.
- Small groups of three or four engineers per rotation mean that holidays are awkward. We reduced this by letting engineers from adjacent groups volunteer for secondary shifts.
- Customer support's escalation path to engineering was redefined at the same time and is described in Part 5.

### ADR-024 — Reproducible builds and a single shared Python base image

- **Date:** January 2025
- **Owner:** Platform
- **Status:** Accepted

**Context.** Services were written in Python 3.8 through 3.11 with a mixture of `pip`, `pip-tools` and Poetry. A security patch to a transitive dependency took three weeks to land everywhere because each repository had to be checked individually. One service was running an interpreter version that had passed end of life.

**Decision.** One internal base image (`larkspur/python-base`) per supported Python minor version, rebuilt weekly with OS patches, and at most two Python minor versions supported at any time. All services use `uv`-managed lockfiles. A scheduled job opens dependency-update pull requests on each repository and a dashboard lists repositories whose lockfile is more than 30 days stale. Services may choose their web framework; they may not choose their base image.

**Consequences.**
- The Barn finally moved off Python 3.9 in spring 2025, seven months after the original plan, because of a long-forgotten C extension.
- The weekly rebuild means a base image may change under a service between two deploys. Teams that pin by digest rather than tag avoid surprises; the default templates now do this.
- Developers who wanted a newer interpreter for a single service were told no, and some are still unhappy about it.

### ADR-027 — Observability: OpenTelemetry end to end, with sampling decided at the edge of each service group

- **Date:** September 2025
- **Owner:** Platform
- **Status:** Accepted

**Context.** Metrics lived in one vendor's product, traces in a second, and logs in a third, each with its own naming convention. The `trace_id` introduced by ADR-016 did not appear in the logs of the older services, which made the tracing less useful than it should have been. The bill for logs in particular had tripled in a year.

**Decision.** Standardise on OpenTelemetry for instrumentation. Collectors run per node. Logs are structured JSON with mandatory `service`, `env`, `trace_id` and `level` fields; free-text-only logging is rejected by the shared logging helper in CI. Head sampling for traces is set per service group (storefront traffic at 5%, fulfilment integrations at 100%, because their volumes are small and their failures are expensive to diagnose). Error traces are always kept regardless of sampling. Retention is 14 days for debug-level logs, 90 days for the rest.

**Consequences.**
- We have one dashboard convention and one alert-definition format, which is what made the ADR-021 "alert must have a runbook" check enforceable in CI.
- Tail-based sampling would have been better for finding rare slow requests, but its operational cost was too high for now. It is in the open questions below.
- Vendor lock-in is lower, but the migration consumed most of one quarter for the Platform group.

### ADR-029 — Adopt a modular approach to the storefront frontend: server-rendered pages with islands of interactivity

- **Date:** April 2026
- **Owner:** Storefront
- **Status:** Accepted; migration in progress

**Context.** The storefront started as server-rendered templates, acquired a large single-page-application bundle in 2020 for the product page and checkout, and had by 2026 become slow on mid-range phones. Largest-contentful-paint at p75 on mobile web was over four seconds, and Search and Discovery's own data showed that category pages were losing visitors before the product grid appeared.

**Decision.** Return to server-rendered HTML for all catalogue and content pages, and keep client-side code to small, independently loaded interactive pieces ("islands"): the image gallery, the variant picker, the cart drawer, the search suggestions box. Checkout remains a dedicated application because of its state complexity, but shares the design system. Each island has a performance budget (maximum 30 kB compressed JavaScript) enforced in CI.

**Consequences.**
- Early measurements on migrated category pages show roughly a one-second improvement in p75 largest-contentful-paint on mobile.
- The migration is incremental and is expected to take until mid-2027. During that time the two rendering approaches coexist, which is a source of design inconsistencies that the design-system team tracks.
- Some engineers who joined for the single-page-application work are not enthusiastic. Pairing and a visible budget dashboard have helped.

### Open questions carried from the decisions log

These are the questions that keep coming up in architecture review and have not been settled. They are written down so that we stop rediscovering them.

1. **Should the work queue move onto Kafka?** Running RabbitMQ alongside Kafka was a pragmatic choice in 2021. Kafka's consumer-group model and retention make replay easy but make per-message retry with delay awkward. Nobody has yet proposed a design that handles priority jobs well on Kafka.
2. **Tail-based tracing sampling.** Discussed in ADR-027. The blocker is memory in the collector tier, not licensing.
3. **Do we still need the Barn at all?** Probably yes for at least two more years. The remaining pieces are mostly back-office and supplier-facing, and nobody has made the case that their operational profile justifies extraction under the ADR-003 rule.
4. **A second search cluster for the mobile app.** The app's query shapes differ from the web's and its traffic spikes after push campaigns. This is discussed in each planning cycle and so far deferred.
5. **Data residency of logs.** Part 5 describes what we collect; whether logs from EU traffic may be stored outside the EU is still with legal.

---

## 6.2 Post-mortems

All three post-mortems below follow the same template: summary, impact, timeline (times in UTC), causes, what went well and badly, and actions with owners and current state. They have been chosen because they illustrate systemic issues, not because they were the worst incidents we have had. Order-related incidents are covered separately in Part 4.

### 6.2.1 Search outage after a partial reindex (October 2023)

**Summary.** On a Tuesday afternoon, an alias swap in OpenSearch promoted an incompletely built `products_v14` index to serve live traffic. For 47 minutes, category and search pages returned only a fraction of the catalogue. The first alert was a drop in click-through, not an error rate, and the cause was identified only after someone compared document counts between the old and new index.

**Impact.**
- Roughly 47 minutes in which search and category listings showed about 18% of products (the first segment of the reindex, ordered by internal identifier, which happened to contain mostly seasonal garden stock).
- Product detail pages were not affected; direct links and the home page worked.
- Marketing had an email campaign landing on affected category pages during the window. Click-through from that campaign was visibly depressed that day.
- No data was lost. The catalogue itself was never touched.

**Timeline (UTC).**

| Time  | Event |
|-------|-------|
| 13:02 | Search engineer starts a planned reindex to introduce a new German compound-word analyser. Script `reindex.py` builds `products_v14` in the background and is configured to swap the alias at the end. |
| 13:31 | The bulk indexing job hits a rate limit on the managed cluster, logs a warning, and retries. A second warning appears at 13:34. Neither warning is routed to any channel. |
| 13:38 | The script exhausts its retry budget for one batch, logs "giving up on batch 4412", and continues. This is the intended behaviour for single-document failures, but this was a batch of 500. |
| 13:49 | Reindex "completes". The script's final check compares the count of indexed documents against `count(*)` from a catalogue API response that was itself cached from the previous day. The check passes (see Causes). Alias swapped. |
| 13:51 | Category-page traffic begins returning thin listings. Customers see fewer results; some see "No products found" for subcategories. |
| 14:02 | The click-through dashboard alert fires into the Storefront and Search channel. Interpreted as a reaction to the campaign email, and not acted on. |
| 14:14 | Customer support receives the first complaint ("where did all your trowels go?"). Within 10 minutes, five more. |
| 14:21 | On-call engineer (a secondary at the time; the primary was in a meeting) looks at the support tickets and opens the search dashboard. Query latency looks normal; error rate is zero. |
| 14:29 | On-call notices that total indexed documents on the live alias is 11,600 against about 64,000 expected. |
| 14:33 | Alias rolled back to `products_v13`. Listings recover immediately; edge caches are purged for the category pages. |
| 14:38 | Confirmed recovery. Incident closed at 14:50 after cache purge propagated. |

**Causes.**
1. **The reindex script trusted its own success.** It skipped failed batches and did not make the failure visible in its final summary. The pre-swap verification compared the number of documents indexed against a number that came from a cached source, so it could not detect a shortfall.
2. **Alias swaps were a manual and ungated step.** There was no promotion step requiring a second person or an automated comparison against the live index.
3. **Detection was by business metric rather than by a health check.** The search service's own health endpoint reported healthy because it only checked that the cluster responded.
4. **Rate limits on the managed cluster were not documented in our runbook.** The bulk indexing throughput had worked in staging, where the catalogue is a tenth of the size.

**What went well.** The versioned-index-behind-alias design (ADR-013) made rollback a single command and a matter of seconds. The previous index had not been deleted. Support tickets, though noisy, were the early signal that actually led to diagnosis.

**What went badly.** The 12 minutes between the first alert and any human looking at it; the interpretation of the click-through alert as "just the campaign"; the fact that the dashboard that mattered, document counts, lived on a page few people had seen.

**Actions.**

| # | Action | Owner | State |
|---|--------|-------|-------|
| 1 | Reindex script fails loudly on any skipped batch and prints a summary of skipped document ranges | Search | Done, Nov 2023 |
| 2 | Pre-swap check compares candidate index count to live index count (tolerance 2%) and to a fresh count taken directly from the catalogue database replica | Search | Done, Nov 2023 |
| 3 | Alias swap becomes a separate command that requires a named approver in the channel | Search | Done, Dec 2023 |
| 4 | Add a health check that compares live-alias document count with a trailing seven-day baseline, paging if the gap exceeds 10% | Search / Platform | Done, Jan 2024 |
| 5 | Degraded-mode listing: pre-rendered category pages from the last known good state, served if search health is red | Storefront | Done, Mar 2024 |
| 6 | Document managed-cluster rate limits and bulk-load tuning in the Search runbook | Search | Done |
| 7 | Staging catalogue sampled at production size for reindex tests | Search / Platform | Dropped: cost too high. Replaced by a quarterly rehearsal against a restored production snapshot. |

**Lesson for the wider organisation.** Any script that ends in an irreversible-feeling promotion needs a check that does not share its blind spots with the script. This was added to the pull-request checklist for operational tooling.

---

### 6.2.2 CDN misconfiguration serving stale and mixed-locale pages (May 2024)

**Summary.** A change to the content-delivery-network cache key, intended to improve hit rates for static assets, accidentally removed the language preference header from the cache key for HTML pages. For about three hours on a Friday afternoon and evening, visitors to German and French pages were sometimes served cached English pages (and the reverse), and pages for logged-in customers occasionally showed the wrong greeting banner. No personal data other than a first name in a banner was exposed, and we determined this by log inspection. This incident is why the "Vary" handling is now explicitly tested.

**Impact.**
- An estimated 7% of HTML responses in the affected window were of the wrong language. The figure was estimated by comparing the CDN access logs, which record cache keys, with the language actually requested.
- Around 40 logged-in sessions saw another customer's first name in the header greeting. We confirmed that no further account data was exposed, because the greeting is the only personalised element rendered into cacheable HTML (an exception that should not have existed, see Causes 3).
- The German-language support queue received 31 contacts mentioning English pages; marketing's German newsletter was sent in the same window.
- Conversion in Germany for the afternoon was roughly 20% below normal. We have not tried to put a precise value on lost sales.

**Timeline (UTC).**

| Time  | Event |
|-------|-------|
| 11:50 | Platform engineer deploys a new CDN configuration from a pull request titled "Raise static cache hit ratio". The change normalises the cache key to host, path and a whitelist of query parameters. |
| 11:55 | Hit ratio on dashboards rises from 81% to 94%. Positive reaction in the Platform channel. |
| 12:40 | Storefront developer in Berlin notices English text on a German category page while working from home and posts a screenshot in the general channel. Two colleagues reply that they cannot reproduce it. |
| 13:30 | German customer support posts that customers are reporting English pages. Treated as a possible translation-sync regression from the previous day's release. |
| 14:05 | Storefront team begins checking the translation catalogue deploy. Nothing wrong found. |
| 14:35 | A support agent reports that a customer says the site greeted them with a stranger's name. Escalated as a potential privacy incident. Incident commander appointed. |
| 14:48 | Platform engineer connects the report with the CDN change deployed earlier. |
| 14:52 | CDN configuration reverted to the previous version. |
| 14:55 | Full cache purge of HTML objects started. The purge takes 11 minutes to propagate to all edges. |
| 15:10 | Spot checks show correct language in all four locales. |
| 15:40 | Log analysis begins to determine the range of affected sessions. |
| 17:20 | Preliminary conclusion: only first-name greeting exposed. Data protection officer informed; the officer's assessment is recorded separately and is not reproduced here. |

(Times in the 11:50 to 15:10 range cover the affected window of about three hours and twenty minutes.)

**Causes.**
1. **The cache key change dropped the `Accept-Language` / locale cookie dimension.** The storefront chooses its locale from a cookie first and the request header second. The old CDN configuration included a hash of both in the key. The "simplified" configuration did not.
2. **No test exercised cached responses for different locales.** The existing end-to-end tests ran against the origin, not through the CDN, because the CDN was considered "just infrastructure".
3. **A personalised element existed in a cacheable page.** The greeting banner was rendered on the server into the shared HTML for convenience, with a response header intended to mark it uncacheable. The CDN configuration ignored that header for HTML pages by design, since the assumption was that HTML contained no personalisation. The assumption had been false for two years.
4. **Detection relied on people.** Nothing automatically compared the language of the response with the language requested. The first sign was a developer's screenshot at 12:40, which was dismissed for 50 minutes.
5. **The change was reviewed as a performance tweak.** The reviewer checked syntax and expected hit ratio and did not ask what the previous key had contained and why.

**What went well.** The CDN configuration is in version control, so reverting was a one-line change. The incident commander was appointed within minutes of the privacy-related report. Log retention made the exposure analysis straightforward.

**What went badly.** Almost two hours elapsed between the first credible report and the correct hypothesis. The Berlin screenshot was an important early signal and there was no obvious place for such reports to go.

**Actions.**

| # | Action | Owner | State |
|---|--------|-------|-------|
| 1 | Cache key for HTML objects includes locale explicitly; documented with the reason in a comment block at the top of the configuration | Platform | Done, May 2024 |
| 2 | Synthetic monitor requests each locale through the CDN every minute and checks the `lang` attribute and a locale-specific phrase; pages if mismatched | Platform | Done, June 2024 |
| 3 | Greeting banner moved to a client-side fetch that is never cached | Storefront | Done, June 2024 |
| 4 | CDN configuration changes require a second reviewer from a team that is not Platform, plus a checklist of "what did the old key vary on" | Platform | Done |
| 5 | A "staging CDN" with the same configuration structure as production so that cache tests can be written | Platform | Done, Sept 2024 |
| 6 | A single `#site-looks-wrong` channel monitored during staffed hours, with an automatic acknowledgement and a link to an incident-declaration guide | Engineering management | Done |
| 7 | Review for any other personalised data in cacheable responses; add a response-linting test | Storefront / Security | Done; found one further case (a "saved items" counter), fixed |

**Lesson for the wider organisation.** Performance changes to shared caching infrastructure are correctness changes. The reviewer's question should be "what was the old behaviour guaranteeing", not "does the new configuration work".

---

### 6.2.3 Carrier tracking API change breaks delivery estimates (February 2025)

**Summary.** One of our two main parcel carriers announced a change to its tracking API with 60 days' notice and then, without further notice, deployed it three weeks early. The new version changed the format of scan-event timestamps (local time without an offset instead of ISO 8601 with offset) and renamed a status field. Our carrier-integration service parsed the new payloads without raising an error and produced delivery estimates that were off by several hours or, in some cases, a full day. Customers saw wrong "arriving by" dates in the app and on the tracking page. The problem was visible for about 29 hours.

**Impact.**
- About 11,000 parcels in transit had incorrect estimated delivery windows during the period. Many of them were shifted by less than a day; roughly 1,800 showed a date that was wrong by one day or more.
- Customer support received around 260 additional contacts, most asking whether a parcel was late.
- Push notifications for "out for delivery" fired at wrong times for about 3,000 recipients, including some at very early morning hours in the US.
- No parcels were actually delayed by this event. It was purely a presentation and communication failure.

**Timeline (UTC).**

| Time (day 1) | Event |
|------|-------|
| 02:10 | Carrier deploys the new API version to production, three weeks ahead of their published date. The old field names remain present for some endpoints but with the new timestamp format. |
| 06:00 | Carrier-integration service's scheduled poll starts fetching new-format payloads. |
| 06:05 | Parsing succeeds. Because timestamps lack an offset, our parser assumes UTC. For the carrier's EU depots this is wrong by one or two hours, for the US depots by four to eight. |
| 09:30 | Estimate recalculation job begins producing shifted windows for parcels with scans from the new payload format. |
| 12:00 | A customer-support lead raises one case with Fulfilment Systems ("the parcel was delivered yesterday but the tracking says tomorrow"). Treated as a one-off carrier data quality problem. |
| 17:30 | Additional contacts. Support asks in the engineering channel whether anything changed. |

| Time (day 2) | Event |
|------|-------|
| 07:40 | A tracking-page monitor, which compares our displayed estimate with the carrier's own page for a sample of 100 parcels, flags a mismatch rate of 41%. This alert had been configured for the carrier migration but set to ticket-only, not paging. |
| 08:15 | Fulfilment Systems on-call reads the ticket queue, identifies the timestamp issue within 20 minutes by comparing raw payloads from the gateway archive (the one we kept for 90 days under ADR-019) from before and after 02:10 on day 1. |
| 09:05 | Hotfix deployed: the parser rejects any timestamp without an explicit offset and falls back to treating the scan as "time unknown", suppressing the estimate and showing the carrier's own link. |
| 09:30 | Estimates stop being shifted. Stale shifted estimates still stored. |
| 11:45 | Backfill job recalculates estimates for all in-transit parcels using a corrected parser that applies the depot's local zone from a lookup table. |
| 13:00 | Push notification queue inspected; pending incorrect "out for delivery" messages drained without sending. |
| 15:20 | Incident closed. A short customer-facing statement was published on the help centre. |

**Causes.**
1. **A silent assumption in the parser.** When a timestamp lacked an offset, the code assumed UTC and carried on. A parser that raises on ambiguous input would have failed loudly within minutes on the first payload.
2. **Our contract tests with the carrier used recorded responses.** They could not detect a change the carrier shipped. The carrier's sandbox did not mirror production behaviour at the time of the change.
3. **The only signal that would have caught this early was ticket-only.** The mismatch monitor was created during the migration work and was never promoted.
4. **The carrier's announcement, which we had received, was filed in a shared mailbox and the integration owner had changed since.** Ownership of external-vendor notices was ambiguous after a team reorganisation.
5. **Delivery estimates feed push notifications automatically** with no sanity check on how far a new estimate can move from the previous one.

**What went well.** The raw payload archive from ADR-019 allowed an exact comparison of old and new formats in minutes. The gateway's separation from the storefront meant the hotfix could be shipped without a storefront release. The backfill was idempotent and could be run safely twice.

**What went badly.** The first support report was treated as an isolated case for more than five hours. Our own monitor identified the problem 29 hours after onset, at a time when it was watched only by the ticket queue reader. The estimate calculation had no concept of "too good to be true" and happily produced dates of "yesterday".

**Actions.**

| # | Action | Owner | State |
|---|--------|-------|-------|
| 1 | Parsers for carrier payloads raise on any timestamp lacking an explicit offset; zone lookup handled in a separate, tested table | Fulfilment Systems | Done, Feb 2025 |
| 2 | Estimate mismatch monitor promoted to paging if mismatch rate exceeds 15% in a one-hour window | Fulfilment Systems | Done, Feb 2025 |
| 3 | Estimate recalculation refuses to move an estimate by more than 36 hours in either direction without a human acknowledgement; push notifications are held when the estimate source has changed format | Fulfilment Systems | Done, Mar 2025 |
| 4 | Vendor notices tracked in a register with a named owner per vendor; quarterly review by the head of Fulfilment Systems | Fulfilment Systems | Done |
| 5 | Nightly canary: the integration fetches a handful of live tracking numbers from each carrier and validates them against a JSON schema; any schema drift opens a ticket and pages if more than one field has changed | Fulfilment Systems | Done, Apr 2025 |
| 6 | Support runbook updated: a second report of a similar symptom within an hour is to be raised to engineering on-call, not treated as isolated | Customer Support / Engineering | Done |
| 7 | Ask carriers to commit to a formal change window and to provide a production-like sandbox in contract renewals | Operations | Open; one of two carriers agreed |

**Lesson for the wider organisation.** Every integration with an external party should have an automated check that notices when the external party's data stops looking like what we expect, independent of whether the external party tells us in advance. The cheapest such check is a schema comparison against a live sample.

---

## 6.3 Glossary of internal terms

This glossary is alphabetical. Entries mark in parentheses the part of this document where the term is explained in depth, when there is one. Terms in the glossary that are also ordinary English words (for example "island") are used with the specific meaning below.

**Alias (search).** A stable name in OpenSearch (`products`) that points at one concrete versioned index (`products_vN`). Reindexing builds a new index and then repoints the alias. See ADR-013 and Post-mortem 6.2.1.

**Anti-corruption service.** A service whose only job is to translate between an external system's model and our own, so that the external model does not leak into the rest of the codebase. `wms-gateway` is the main example. See ADR-019.

**Back-office.** The internal web application, still part of the Barn, used by merchandising, support and operations staff. Not to be confused with the "admin" pages of individual services, which are for engineers.

**Barn, the.** The original Django monolith. Named in 2021 by a long-departed engineer who observed that it was big, red in the dashboards, and full of things nobody remembered putting there. See ADR-003.

**BFF (backend for frontend).** The thin service that sits between the storefront/mobile clients and the other services, composing responses so that clients make one call rather than many. Described in Part 2.

**Blast radius.** The set of customers or functions affected if a change goes wrong. We ask for a written estimate in the change description for infrastructure changes. See Post-mortem 6.2.2 for an example where it was underestimated.

**Brownout.** A deliberate reduction of features during high load (for example turning off recommendations) to protect core flows. Implemented through `ops` flags. See ADR-011.

**Canonical stock event.** The Larkspur-defined event describing a change in available quantity of a product at a location, independent of the warehouse system that reported it. Produced by `wms-gateway`. See ADR-019.

**Canary (deployment).** A release to a small percentage of traffic or instances before full rollout. Also used, more loosely, for scheduled synthetic checks such as the carrier canary in Post-mortem 6.2.3; context usually makes the meaning clear.

**Catalogue service.** The service that owns product data: titles, descriptions, attributes, media, per-locale fields. Does not own prices in the sense of what a customer pays; see Part 3.

**Change freeze.** A period when only emergency changes may be deployed. Used to be weekly (see ADR-003), now limited to peak trading weeks and announced by engineering management.

**Circuit breaker.** A pattern, supplied by the shared client library, that stops calling a failing dependency for a short time. Required for synchronous inter-service calls. See ADR-009.

**Content block.** A piece of marketing text or imagery edited in the back-office and rendered into storefront pages. Distinct from interface strings and from product content. See ADR-017.

**Dead-letter queue (DLQ).** The per-consumer queue to which messages are moved after repeated failures. A non-empty DLQ is an alert condition. See ADR-016.

**Degraded mode.** A pre-planned reduced experience, such as serving cached category listings when search is unhealthy. Distinct from a brownout, which is chosen deliberately under load; degraded mode is typically automatic.

**Envelope.** The common wrapper (`id`, `type`, `version`, `occurred_at`, `producer`, `trace_id`, `payload`) around every event and queue message. See ADR-016.

**Event stream.** The Kafka-based log of facts published by services. Contrast with the work queue. See ADR-009.

**Flag kind.** One of `release`, `ops` or `experiment`. Determines the expected lifetime of the flag. See ADR-011.

**Game day.** A scheduled exercise in which a failure scenario is deliberately introduced or simulated in a safe environment to test runbooks and people. Quarterly. See ADR-021.

**Gateway.** Unqualified, usually means `wms-gateway`. The API gateway at the edge of the platform is always called "the edge" in conversation to avoid confusion.

**Idempotency key.** A caller-supplied identifier that makes it safe to repeat a job or call; the second attempt with the same key has no further effect. Enforced in `larkspur.jobs`. See ADR-009.

**Island.** A small, independently loaded interactive component on an otherwise server-rendered page. See ADR-029.

**Kill switch.** A flag, usually of kind `ops`, whose purpose is to turn off a feature quickly. The mobile app has per-screen kill switches. See ADR-018.

**Last known good.** The most recent state of a rendered page, index, or configuration that was verified healthy. Used as the fallback in degraded mode.

**Minimum supported API version.** The oldest version of the public API that the production system will answer. Raised only with approval from the head of engineering. See ADR-018.

**Merchandising boost.** A configured adjustment applied to search ranking for products the business wants to promote. Edited in the back-office and expressed as a multiplier with an end date. See ADR-013.

**On-call group.** One of the four sets of services sharing a weekly rotation. See ADR-021.

**Ops flag.** See *Flag kind*.

**Poison message.** A queue or stream message that causes its consumer to fail every time it is processed. Ends in the DLQ.

**Primary / secondary (on-call).** The first and second engineers to be paged in a group's rotation. The secondary is paged only if the primary does not acknowledge within ten minutes, or if the primary asks for help.

**Pseudo-localisation.** A test mode that mechanically transforms every translatable string (accents, padding) to expose hard-coded text and layout problems. See ADR-017.

**Runbook.** A short document stored in the repository next to the service, describing what an alert means and the first three things to check. Every paging alert must link to one. See ADR-021.

**Seam.** A boundary in the old monolith where the code was already comparatively isolated, used as the place to cut when extracting a service. See ADR-003.

**Staleness (stock).** An explicit measure of how old a stock figure is, attached to the canonical stock event by `wms-gateway`. Allows consumers to choose between precision and caution. See ADR-019.

**Strangler period.** The time during which both the Barn and a new service handle the same function while traffic is gradually moved. Named after the strangler fig pattern.

**Trace ID.** The identifier that follows a request across services and into logs. Part of the envelope. See ADR-016 and ADR-027.

**Versioned index.** An OpenSearch index whose name carries a generation number, so that old and new generations can coexist. See *Alias (search)*.

**Work queue.** The RabbitMQ-based queue for jobs a service wants done later by itself. Contrast with the event stream. See ADR-009.

**Zone (availability).** One of the independently failing data-centre locations that managed services are spread across. Where this document says a service "runs in two zones", it means two of these.

---

*Maintainers of this part: Platform and Engineering management. To propose a new decision-log entry, copy the template from `docs/adr/TEMPLATE.md`, number it with the next free `ADR-NNN`, and open a pull request; the architecture review meets every other Thursday and entries are normally merged within two weeks of agreement.*
