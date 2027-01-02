# OGC API Records deployment (RECORDS-3, #1907)

The OGC API Records surface (`/ogcapi/records`) is a **read-only** view of
the existing catalogue. It answers the same records, queryables and paging
as the CSW (`/csw`) — via `csw.queryables` and `csw.elementsets` — and is a
separate contract from the JSON:API (`/api`). It introduces no second
catalogue, no second search engine, no copy of any metadata and no new
service: everything is answered by the Django backend which already serves
`/csw`.

The surface is built on the decision record of #1906
([benchmark decision](../design/cswfacade-benchmark-decision.md)):
route B, a minimal direct provider on the existing ORM search components. No
pygeoapi, no CSWFacade, no additional container.

## Status within the epic

This is RECORDS-3 of epic #1904. The epic keeps the surface **disabled and
unpublished** until RECORDS-4 (authorization) and RECORDS-5 (publish) are
done. The routes exist in the code and are tested; no deployment answers them
unless its operator opens the gate deliberately.

## Enabling the surface

The single gate is the backend environment variable:

```
MRMAP_OGC_API_RECORDS_ENABLED=True
```

* Default **False**: while unset, no `/ogcapi/records` route resolves at all
  (the include in `backend/MrMap/urls.py` is not mounted — a request gets
  Django's 404, and the OGC API landing page never advertises routes which
  do not exist).
* It is read when the settings module loads; changing it requires a backend
  restart like every other settings-level decision.

The edge needs no change to enable it: `docker/nginx/mrmap.conf` already
proxies the `/ogcapi` prefix to the backend exactly like `/api` and `/csw`,
and the routing smoke test (`scripts/nginx_routing_smoke.py`) pins the mount.

## Endpoints

All documents are JSON; items and single records are GeoJSON
(`application/geo+json`). Every path is below the stable OGC API Records
prefix `/ogcapi/records` and carries no MrMap-internal spelling.

| Path | Document |
| --- | --- |
| `/ogcapi/records` | Landing page with links to all resources below |
| `/ogcapi/records/api` | This service's OpenAPI 3.0 definition (JSON) |
| `/ogcapi/records/conformance` | The declared conformance classes |
| `/ogcapi/records/collections` | The three collections (`dataset`, `service`, `application`) |
| `/ogcapi/records/collections/{collectionId}` | One collection |
| `/ogcapi/records/collections/{collectionId}/items` | A page of records as GeoJSON |
| `/ogcapi/records/collections/{collectionId}/items/{itemId}` | One record by its record id |

The collections are the three record tables of the catalogue — the
hierarchy levels `dataset`, `service` and `application`. A collection id is
one more spelling of an existing concept; no second classification exists.

### Items parameters

| Parameter | Meaning |
| --- | --- |
| `q` | Free text. The same words the CSW AnyText matches (the record's search vector with the CSW's text fallback). |
| `bbox` | Four or six numbers, CRS84. Records whose extent intersects the box. |
| `bbox-crs` | Only CRS84; anything else is a `400`. |
| `datetime` | RFC 3339 date-time or `start/end` interval (open bound `..`). Extent overlap decides; records without an extent are matched by their date stamp. |
| `limit` | Page size, default and maximum 1000 — the CSW's `maxRecords` ceiling. |
| `offset` | Records to skip. |
| `sortby` | Comma separated, `:asc`/`:desc`. Names: `title`, `date`, `modified`, `id` — the CSW's sortable properties. |

Paging is deterministic: records are ordered by the sort criteria and,
finally and always, by primary key — the merged order of the CSW (#1151), so
the same page of a stable catalogue shows the same records every time.
`numberMatched` is counted the way the CSW counts (#1188), never by a plain
`count()` over a queryset which joins the keywords. A query the surface
cannot answer is a `400` with the OGC exception report (`code`,
`description`); it never reaches the database.

The `next`/`prev` links of a page are absolute and built from the request
(`USE_X_FORWARDED_HOST`), so behind the shipped nginx they name the public
host and port of the deployment, never an internal one.

## Conformance classes

Only classes which the CI tests actually check are declared
(`registry/views_ows/records.py::CONFORMANCE`, mirrored in
`docs/ogcapi-records-schema.json` and asserted equal by
`backend/tests/django/registry/tests_ogcapi_docs.py`):

```
http://www.opengis.net/spec/ogcapi-common-1/1.0/conf/core
http://www.opengis.net/spec/ogcapi-common-1/1.0/conf/json
http://www.opengis.net/spec/ogcapi-common-1/1.0/conf/oas30
http://www.opengis.net/spec/ogcapi-common-2/1.0/conf/collections
http://www.opengis.net/spec/ogcapi-records-1/1.0/conf/core
http://www.opengis.net/spec/ogcapi-records-1/1.0/conf/json
http://www.opengis.net/spec/ogcapi-records-1/1.0/conf/record-core
```

OpenAPI, CRS, coordinate and query-profile classes are **not** declared;
facets, text-search, CQL and the HTML encoding are neither declared nor
implemented.

## Security boundary

* **Read-only.** There is no write path: the surface defines no POST/PUT/
  PATCH/DELETE route and no serializer which saves. A record whose stored
  XML document is missing is answered as 404 as a whole — partial records
  are never produced (the CSW's `test_csw_missing_backup` posture).
* **Visibility.** The surface reads the record tables exactly like the CSW
  reads them — the CSW's anonymous catalogue posture. RECORDS-4 decides
  whether the surface adopts an explicit visibility rule of its own; until
  that decision is implemented and published (RECORDS-5), the gate above
  keeps the surface off, and enabling it early is a deployment decision
  like exposing the CSW.
* **Input.** `q` goes through the CSW's search filter and the tsquery
  builder (`registry/expressions/search.py`); `bbox` and `datetime` are
  parsed and range-checked at the boundary and reach the database only as
  bound ORM expressions. There is **no RawSQL** on this path, and the CSW
  rule against it is enforced as a test
  (`backend/tests/django/registry/tests_ogcapi_records.py`).
* **No upstream fetch, no secrets.** Answering a request touches only the
  local database and the record's stored document; nothing is fetched from
  upstream services. Exception reports carry the surface's own wording —
  never a database error text, upstream URL, credential or document body —
  and log-level detail goes to the server log only.
* **Do not expose the surface without RECORDS-4.** Its authorization concept
  is the open question of the epic; the flag exists so the code can land
  merged and dark.

## Machine-readable contract

The OpenAPI document the `/api` route answers is built in
`registry/views_ows/openapi_records.py`; the offline contract test validates
it against `docs/ogcapi-records-schema.json` (path shapes, parameter names
and types, status codes and response schema names) without a running server,
and the link test validates the link relations of every document against the
same file.
