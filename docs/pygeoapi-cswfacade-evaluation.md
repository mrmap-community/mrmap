# pygeoapi CSWFacade as an OGC Records API for MrMap CSW — Evaluation

**Status:** Completed timeboxed spike, December 2026. Documentation only: no
dependency, service or architecture decision is taken here, and no
production endpoint is proposed. Issue #1905, epic #1904.

This spike evaluates whether the CSW *facade* of [pygeoapi] — a
`pygeoapi` provider which answers the OGC API — Records operations by
forwarding them to a downstream CSW 2.0.2 catalogue — could sit in front of
MrMap's native `/csw` endpoint. Everything labelled **measured** below comes
from running the actual packages in a disposable environment; everything
labelled **source-derived** comes from the pinned installed source or the
official upstream documentation of that exact version; everything labelled
**outstanding** could not be measured in this environment and must not be
treated as verified.

The experiment was run with **pygeoapi 0.25.0** (released 2026-12-12, MIT,
requires Python ≥ 3.12) and **OWSLib 0.36.0** (released 2026-05-26, BSD-3),
against MrMap's own CSW implementation at commit `c5aca88`.

## Background and Standards

pygeoapi is the reference implementation of the OGC API standards. Its
CSWFacade provider (`pygeoapi/provider/csw_facade.py`) implements the
*records* API surface by acting as a **CSW 2.0.2 client** against the CSW
URL given as the provider's `data` property; all requests are built and
answered through [OWSLib]'s `CatalogueServiceWeb`.

| Specification | Version | Role here |
|---|---|---|
| OGC API — Records | 1.0 (OGC 20-004r1) | the API the facade exposes (`/collections/{id}/items`, `datetime`, `q`, `bbox`, `sortby`, `offset`/`limit`) |
| OGC Cat: Records API | 1.0 conformance classes | core, queryables, filtering (+ "sort", "additional parameters", "bounding box", "datetime", "q", "CQL2", "openapi", "html") |
| OGC CSW | 2.0.2 (OGC 07-066r1) | the protocol the facade speaks downstream; MrMap's `/csw` speaks it natively |
| ISO 19115-3 / ISO 19139 | — | the metadata MrMap publishes (`gmd:MD_Metadata`) |

Two conformance facts frame the whole evaluation:

- **CSW 2.0.2 defines no mandatory conformance classes** (07-066r1, §7.3).
  What a catalogue supports is advertised in its capabilities; MrMap
  advertises Filter 1.1 (`ImplementsFilter`, `ImplementsBasicLogicalOperators`,
  `ImplementsBFunctions`, sortables) and ISO 19139 output — not the Dublin
  Core record profile.
- **The OGC API Records core conformance class makes only `limit`
  mandatory**; `offset`, `datetime`, `q`, `bbox` and `sortby` belong to the
  filtering/beyond-core classes. pygeoapi advertises `CONFORMANCE_CLASSES_RECORDS`
  globally, independent of whether the configured provider actually supports
  an operation — so the advertised conformance of a CSWFacade deployment is
  only as true as the facade's forwarding below.

[pygeoapi]: https://github.com/geopython/pygeoapi
[OWSLib]: https://github.com/geopython/OWSLib

## Scope and Method

**In scope:** the read-only CSW core/DC interoperability of the facade
against MrMap's `/csw`; the requests the facade actually emits; the query
semantics of the filters it builds; the security boundary of a facade in
front of MrMap; the integration options.

**Out of scope:** transactions (the facade implements no `create`/`update`/
`delete`/`import`; the base provider's stubs raise `NotImplementedError`);
CQL2 (upstream's own capability table marks it ❌ for CSWFacade);
harvesting; any production deployment; the native OGC API Records
alternative (epic issue #1906).

**Method, and what the environment allowed:** this runner has no Docker and
may not start services, so a full disposable MrMap deployment with a live
pygeoapi process could not be executed — those measurements remain
**outstanding** (§ Outstanding Measurements). What *was* executed for real,
in-process, with the installed packages:

1. **Request capture** — a harness patched the OWSLib 0.36.0 transport
   functions (`owslib.catalogue.csw2.openURL`, `owslib.catalogue.csw2.http_post`)
   that `CatalogueServiceWeb._invoke` uses, recorded every CSW request the
   pygeoapi 0.25.0 CSWFacade emits, and answered it from canned XML fixtures
   in the exact shapes MrMap's builder produces. 16 cases. This is
   authoritative for *what the facade sends and how it parses*: the real
   facade code paths ran.
2. **Filter compilation** — the verbatim `csw:Constraint` XML the facade
   posts was fed through MrMap's actual constraint path: the installed
   `pygeofilter` 0.4.0 FES parser, MrMap's `FES11Parser`
   (`registry/ows_lib/xml/contrib/fes/v11/parser.py`) and MrMap's
   `to_filter`-equivalent Django compiler (`pygeofilter.backends.django`),
   against MrMap's real `FIELD_MAP`. This measures how MrMap's code reacts
   to the facade's filters — down to the compiled `Q()` objects and the
   exception class each case raises — without a database or network.

The spike artifacts (harness, fixtures, config, raw JSON results) are the
reproducible evidence; the config is in § Facade Configuration and the
harness and commands in § Reproducing This Evaluation.

## Facade Configuration

The configuration used is the CSWFacade example of the pygeoapi 0.25.0
documentation (`docs/source/publishing/ogcapi-records.rst`), with MrMap's
endpoint and record identifiers applied:

```yaml
providers:
  cswfacade:
    type: feature
    name: CSWFacade
    data: http://localhost:8000/csw
    id_field: identifier
    time_field: datetime
```

**Measured/source-derived properties of this provider type (0.25.0):**

- `time_field` must be one of the nine supported property names
  (`type, title, description, keywords, date, created, updated, rights,
  language`); the constructor raises `ProviderConfigurationError` otherwise.
- The upstream documentation's own capability table (ogcapi-records.rst,
  "CSW Facade") claims ✅ for properties, q, bbox, datetime, sortby,
  multiple sorting and domains, and ❌ for property display, CQL,
  transactions and hits. **The measurements below contradict several of
  those ✅ against MrMap.**
- `owslib` is **not declared** in any of pygeoapi 0.25.0's requirements
  files (`requirements-main.txt`, `requirements-docker.txt`,
  `requirements-dev.txt`), although `csw_facade.py` imports it
  unconditionally. An installation following only the declared requirements
  fails at import of this provider. This is a missing requirement (§
  Missing Requirements).
- pygeoapi registers the provider under the name `CSWFacade`
  (`PYGEOAPI_PROVIDER` mapping in `pygeoapi/provider/__init__.py`); the
  config above is the whole integration surface on the pygeoapi side.

## Emitted CSW Requests (Measured)

Every facade operation opens a **fresh** `CatalogueServiceWeb(self.data)`
connection per call (`_get_csw`), which means **one GetCapabilities GET
before every single query and get**. The measured wire traffic:

| Facade call | Emitted CSW requests (measured) |
|---|---|
| `query(...)` | `GET ?service=CSW&version=2.0.2&request=GetCapabilities` → `POST /csw` (`csw:GetRecords`) |
| `get(id)` | `GET ...request=GetCapabilities` → `GET ...request=GetRecordById&outputFormat=application%2Fxml&outputSchema=http://www.opengis.net/cat/csw/2.0.2&elementsetname=full&id=...` (KVP, GET) |
| `get_domains(props)` | `GET ...GetCapabilities`, one probe `POST csw:GetRecords`, then **one `POST csw:GetDomain` per property** (measured: 9 properties → 9 GetDomain posts, 2 GetCapabilities in total) |

The verbatim GetRecords body the facade posts for an unfiltered query
(measured):

```xml
<csw:GetRecords xmlns:csw="http://www.opengis.net/cat/csw/2.0.2"
  xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
  xmlns:ows="http://www.opengis.net/ows"
  outputSchema="http://www.opengis.net/cat/csw/2.0.2"
  outputFormat="application/xml" version="2.0.2" service="CSW"
  resultType="results" maxRecords="10"
  xsi:schemaLocation="http://www.opengis.net/cat/csw/2.0.2
  http://schemas.opengis.net/csw/2.0.2/CSW-discovery.xsd">
  <csw:Query typeNames="csw:Record">
    <csw:ElementSetName>full</csw:ElementSetName>
  </csw:Query>
</csw:GetRecords>
```

Key wire facts, all measured from the posted bodies:

- **`outputSchema` and `typeNames` are hardcoded** to the CSW Dublin Core
  profile (`http://www.opengis.net/cat/csw/2.0.2`, `csw:Record`) and
  `ElementSetName` is hardcoded to `full`; `resultType='hits'` is forwarded
  as `resultType="hits"`.
- **Paging:** `maxRecords` = `limit`; `startPosition` is forwarded from
  pygeoapi's 0-based `offset` verbatim. Measured: `offset=0` posts
  **without** a `startPosition` attribute at all (OWSLib omits `0`),
  `offset=5` posts `startPosition="5"`. Whether this is off-by-one against
  CSW's 1-based `startPosition` can only be settled against the live
  deployment (§ Outstanding Measurements) — upstream's own live test
  (`tests/provider/test_csw_provider_live.py`) asserts the *response*
  `nextRecord` and feature counts, not the request attribute.
- **Filters** are posted as `<csw:Constraint version="1.1.0"><ogc:Filter
  xmlns:ogc="http://www.opengis.net/ogc">…</ogc:Filter></csw:Constraint>`,
  built by `owslib.fes2`. Measured shapes:
  - `bbox` → `<ogc:BBOX><ogc:PropertyName>ows:BoundingBox</ogc:PropertyName>
    <gml:Envelope><gml:lowerCorner>{miny} {minx}</gml:lowerCorner>
    <gml:upperCorner>{maxy} {maxx}</gml:upperCorner></gml:Envelope></ogc:BBOX>`
    — note the **xy→yx swap** pygeoapi performs so OWSLib emits lat/lon.
  - `q` → `<ogc:PropertyIsLike wildCard="*" singleChar="?" escapeChar="\">
    <ogc:PropertyName>csw:AnyText</ogc:PropertyName>
    <ogc:Literal>*{term}*</ogc:Literal></ogc:PropertyIsLike>`.
  - `datetime` instant → `ogc:PropertyIsEqualTo` on the `time_field`'s DC
    property; extent → `ogc:PropertyIsGreaterThan` **and**
    `ogc:PropertyIsLessThan` (strict, exclusive) on it.
  - `properties` → `ogc:PropertyIsEqualTo` on the DC name, joined by
    `ogc:And`; only the nine mapped properties are accepted — anything else
    raises `ProviderInvalidQueryError` client-side before any request
    (measured).
  - `sortby` → `<ogc:SortBy><ogc:SortProperty><ogc:PropertyName>dc:title
    </ogc:PropertyName><ogc:SortOrder>DESC</ogc:SortOrder>…</ogc:SortBy>` —
    in the **ogc** namespace; the CSW record schema names this element
    `csw:SortBy` (see the sorting row of the matrix).
- **Errors:** a `ows:ExceptionReport` downstream raises `ows.ExceptionReport`
  inside OWSLib's `_invoke`; the facade's `query()` catches it and raises
  `ProviderQueryError` (measured), but `get()` wraps `getrecordbyid` in a
  `try` that catches **nothing** — an ExceptionReport from the GetRecordById
  propagates uncaught (source-derived, `csw_facade.py` `get`). A downstream
  connection error surfaces from `_get_csw` as `ProviderConnectionError`
  (measured). An unknown `sortby` property raises an unhandled `KeyError`
  out of `query()` (measured: `KeyError: 'state'`), not a typed error.

## Comparison Matrix

Legend: **measured** = executed here against real code; **source-derived** =
read from the pinned source of the exact version; **outstanding** = needs
the live deployment.

### Query parameters

| Case | Facade → wire (measured) | MrMap reaction | Verdict |
|---|---|---|---|
| IDs | `dc:identifier` → feature `id` (OWSLib `_parserecords`) | MrMap emits `gmd:fileIdentifier`, no `dc:identifier` | **mismatch** — see "Core/DC" below |
| Counts | `numberMatched`/`numberReturned` from `csw:SearchResults` attrs | builder sets them via `count_records`/len | works shape-wise; with gmd-shaped results pygeoapi reports **numberMatched=3, numberReturned=0** (measured) |
| `q` | `PropertyIsLike csw:AnyText *term*` | `FIELD_MAP` has no `csw:AnyText` key (it names its free-text queryable `AnyText`), and pygeofilter's Django `like` splits on `%`, not FES `*` → compiled `Q(csw:AnyText__exact=...)`; MrMap's `.filter()` raises `FieldError`, which its `GetRecords` catches → `InvalidQuery` refusal (measured: `Q(('csw:AnyText__exact','water'))`) | **broken**: free-text search through the facade is refused by MrMap |
| `bbox` | `ogc:BBOX` + `gml:Envelope`, `ows:BoundingBox`, yx-corners | MrMap's FES parser has **no `BBOX` handler** (it is commented out in `contrib/fes/v11/parser.py`: "FUTURE: ast.BBox() seems incompatible"); measured: `NodeParsingError: Cannot parse XML tag {…ogc}BBOX` → `InvalidParameterValue` (locator `csw:Constraint`) | **broken**: bbox filtering through the facade is refused by MrMap |
| `datetime` | `PropertyIsEqualTo`/`GreaterThan`+`LessThan` on `dc:date` | `FIELD_MAP` has no `dc:date` key (it names the column `date`); compiles to `Q(dc:date__gt=…)` (measured) → `FieldError` → `InvalidQuery` | **broken** |
| `type`/identifier properties | `PropertyIsEqualTo` on `dc:type`, `dc:title`, … | `dc:type`→`hierarchy_level` via `FIELD_MAP`: measured `Q(('hierarchy_level__exact', …))`, `dc:title` → `Q(('title__exact', …))` | **works** — the only filter vocabulary that works end-to-end |
| Pagination | `maxRecords` + optional `startPosition` (above); `resultType` | MrMap answers 1-based paging (`start_position -= 1`, `views.py:672`), caps `maxRecords` at 1000 (695); omitted `startPosition` = first page | shape works; **off-by-one for `offset>0` outstanding** |
| Detail lookup | `get()` → **KVP GET** `GetRecordById` with DC `outputSchema` | MrMap refuses KVP `GetRecordById` whose `outputSchema` is not the gmd schema (`views.py:244–259`) → `InvalidParameterValue`; OWSLib raises `ExceptionReport`; facade `get()` catches nothing | **broken**: detail lookup raises an unhandled exception; even if the schema check passed, the DC response branch would find no records and raise `ProviderItemNotFoundError` (measured) |
| Sorting | `ogc:SortBy/ogc:SortProperty` — **measured: inside `csw:Query` but in the *ogc* namespace** | CSW 2.0.2 (07-066r1 Table 4) names the element `csw:SortBy`; MrMap reads `/csw:GetRecords/csw:Query/csw:SortBy/ogc:SortProperty` (`elementsets.py:116`) → sees none; measured: `requested_sort_by` finds 0 `SortProperty` under `csw:SortBy` while the body contains 1 `SortProperty` under `ogc:SortBy` | **silently ignored** — namespace mismatch between OWSLib 0.36.0 and the CSW schema; the upstream ✅ for sortby does not hold against MrMap; additionally an unmapped property crashes with `KeyError` (measured) |
| Links | `links[0].href` = the facade's own `data` + `&request=GetRecordById&id=…` | exposes the **internal** MrMap CSW URL in public API responses | leak (§ Security) |
| Errors | `ExceptionReport` → `ProviderQueryError` in `query()`, uncaught in `get()`; bad property → `ProviderInvalidQueryError` before the wire | MrMap refuses KVP-only `outputSchema`/`typeNames` checks for POST (`views.py:236` open comment) | partial |

### Response-shape / core-DC compatibility (the central finding)

MrMap's `GetRecords` answers with `gmd:MD_Metadata` records nested under
`csw:SearchResults` (`registry/ows_lib/csw/builder.py`), advertises only the
gmd output schema and `typeNames="gmd:MD_Metadata"`, and does not implement
`GetDomain` (`views.py:973–996` answers `OperationNotSupported` for it).
The facade posts and parses exclusively the CSW Dublin Core record profile.

Measured consequences, feeding OWSLib exactly the XML shape MrMap's builder
emits:

- `GetRecords`: OWSLib's DC branch searches `./csw:Record` descendants;
  gmd-shaped results contain none → **pygeoapi returns an empty feature
  collection while `numberMatched` is non-zero** — a silently empty API, the
  worst failure mode, because it looks like "no data found".
- `GetRecordById`: same, plus the schema refusal above.
- Records with a **duplicate `dc:identifier`** collapse in OWSLib's result
  dict (it keys records by `identifier`); a fixture with duplicate
  identifiers therefore under-reports on one page. **Duplicate identifiers**
  and **multiple keywords** per record cannot distort the gmd-shaped case —
  it already yields nothing — but must be re-measured for the DC case
  (§ Outstanding Measurements).
- `get_domains` is doubly refused: MrMap has no `GetDomain`, and the probe
  `GetRecords` DC parse of gmd results would come back empty anyway.

**Conclusion of the matrix:** of the filter parameters the upstream
capability table marks ✅, only plain property equality (`dc:title`-style,
and only for names present in MrMap's `FIELD_MAP`) survives end-to-end
against MrMap's current CSW. `q`, `bbox` and `datetime` are refused by
MrMap's constraint handling, `sortby` is silently dropped due to an element
**namespace** mismatch between OWSLib 0.36.0 and MrMap's xpath, and the
fundamental record-shape mismatch (DC client vs gmd server) makes **every
record response empty**. No claim of unsupported *features* is made here in
either direction: each refusal names its measured cause.

## Security Review

- **No authorization in the facade.** `CSWFacadeProvider` has no
  authentication or permission concept; it connects to the downstream CSW
  anonymously (no `username`/`password` are ever set on
  `CatalogueServiceWeb`). Whatever MrMap's `/csw` answers to an anonymous
  request is what every facade consumer sees. Today `/csw` queryables answer
  from `model.objects` without a visibility filter (`csw/queryables.py`),
  and the **coordinate with issue #1897** is exactly this: until #1897
  lands, a facade on top of `/csw` would publish *all* records regardless of
  their visibility state, behind a *second* public API surface. A facade
  must not be exposed before #1897's authorization work is applied to the
  CSW record sources and verified.
- **Anonymous vs restricted:** pygeoapi supports its own auth (API
  manager/basic), but that would authenticate users *of the facade*, not
  *toward MrMap* — every facade user would share one anonymous downstream
  identity, so per-user record visibility can never be enforced through
  this architecture.
- **Proxy links:** `links[].href` embeds the facade's configured `data` URL
  verbatim (measured). With `data` set to an internal service URL, the
  public OGC API would advertise internal topology (SSRF-adjacent: the link
  is presented to users, not fetched by the server, but it discloses the
  internal name); the deployment must set `data` to the same public URL the
  edge serves, and the edge must keep the forwarded headers MrMap already
  relies on for its own URL building (`docker/nginx/mrmap.conf`: `Host`,
  `X-Forwarded-Host`, `X-Forwarded-Proto`).
- **No credentials in configs or URLs:** none were used; the mock URL,
  harness output and this document contain no credentials. If a downstream
  ever required credentials, OWSLib supports them only via constructor
  arguments, which the facade does not pass — i.e. the facade cannot even
  talk to an authenticated CSW, reinforcing the anonymous-only finding.
- **Request isolation:** each facade call constructs a fresh CSW client
  (measured), so no client state leaks between requests — but at the cost
  of two downstream requests per API request (§ Integration).
- **Upstream XML exposure:** the facade parses untrusted upstream XML with
  OWSLib/lxml defaults. The attack surface is the response of a catalogue
  the operator configures, i.e. an operator-trusted server; combined with
  the missing `GetCapabilities` caching it means every API request parses
  two upstream documents.

## Integration Options

| | A. `pygeoapi.django_` inside MrMap | B. Isolated temporary process (what the spike ran as) |
|---|---|---|
| How | MrMap's `INSTALLED_APPS` += pygeoapi's Django package, one extra `path()` | standalone `pygeoapi` WSGI app (flask/docker) pointing `data:` at MrMap's `/csw` |
| Reality check | `pygeoapi/django_/settings.py` is a **standalone project settings module**, not a drop-in app: it ships `DEBUG = True`, a hardcoded `SECRET_KEY`, a sqlite `DATABASES` entry and `ROOT_URLCONF = 'django_.urls'` (source-derived, 0.25.0). Reusing it inside MrMap means overriding essentially all of it and importing `django_.urls`, which routes **the whole pygeoapi surface** — collections, EDR, tiles, processes, STAC — under the mount | `pygeoapi`'s own flask app / docker image, config from § Facade Configuration |
| Worker impact | every `/csw`-backed API request runs **two** blocking HTTP calls (GetCapabilities + GetRecords/GetRecordById, OWSLib default timeout 10 s) inside MrMap's gunicorn workers → a slow upstream doubles the request concurrency demand and can starve the workers serving the admin UI and map proxy | same cost, but in an isolated pool that can be sized/restarted independently; MrMap workers untouched |
| URL prefix / forwarded headers | must reproduce pygeoapi's URL building under a MrMap prefix; `pygeoapi` uses the incoming `Host` for its landing/configuration links | needs the same `Host`/`X-Forwarded-*` discipline as any proxied app; `links[]` additionally mirror the config's `data` URL (not the request URL) |
| Public vs internal URLs | one process, one edge; risk of leaking `INTERNAL_API_URL`-style values into pygeoapi config | facade can sit on a dedicated internal vhost; its `data` must be the **public** MrMap CSW URL so emitted links and routing stay consistent (see proxy links above) |
| Fit with the spike verdict | highest coupling, and the coupling buys nothing while the record shape mismatches | **recommended for any follow-up experiment**: zero MrMap changes, disposable, honest failure domain |

Either way the facade adds a second stateless HTTP hop with two downstream
requests per upstream request and no caching; this is a deployment
architecture decision beyond the approved spike scope and needs a
maintainer decision (AGENTS.md) before any implementation. **No production
container or endpoint is proposed before security acceptance**, per the
issue.

## Missing Requirements

Measured, minimal, per party:

1. **pygeoapi declares no `owslib` requirement** — the CSWFacade provider is
   unusable on a spec-conformant install (import error). (pygeoapi)
2. **Record shape:** the facade speaks only the DC `csw:Record` profile;
   MrMap publishes `gmd:MD_Metadata` only. Either the facade gained a
   configurable `typeNames`/`outputSchema` plus an ISO19139 record parser
   (substantial new code in the facade), or MrMap would have to answer the
   DC record profile (a second response vocabulary — a substantial
   architecture change needing maintainer decision). Without one of these
   the facade returns empty result sets with non-zero `numberMatched`.
3. **`GetDomain`:** MrMap does not implement it → facade domain queries
   refused. pygeoapi calls `get_domains` only on the queryables endpoint
   with `profile=actual-domain` (`api/itemtypes.py:183`) and catches **only
   `NotImplementedError`** there — but the facade does not raise that: its
   `GetDomain` posts into MrMap's `OperationNotSupported` answer, OWSLib
   raises `ExceptionReport`, and the facade lets it escape → an unhandled
   server error on that endpoint. (pygeoapi)
4. **`sortby` namespace:** OWSLib 0.36.0 posts the sort block as
   `ogc:SortBy` (inside `csw:Query`); the CSW 2.0.2 record schema defines it
   as `csw:SortBy/ogc:SortProperty`, which is what MrMap reads. Upstream
   OWSLib bug or a MrMap leniency decision — must be decided; measured
   symptom is silent unsortedness. Also, unmapped `sortby` properties crash
   `query()` with `KeyError`.
5. **Hardcoded DC `outputSchema` for GetRecordById (KVP)** is refused by
   MrMap and the resulting `ExceptionReport` escapes `get()` uncaught —
   pygeoapi should catch it like `query()` does; and the schema should come
   from the provider config.
6. **MrMap constraint gaps vs the facade's filter vocabulary:** `BBOX` has
   no handler in the FES11 parser (measured refusal), and `csw:AnyText` /
   `dc:date` are absent from `FIELD_MAP` (measured `FieldError` →
   `InvalidQuery`). Closing these would make q/datetime *work* — bbox needs
   a real spatial handler decision (the commented-out code records an AST
   incompatibility) — but none of this fixes the empty-result blocker (2).
7. **`startPosition` off-by-one:** unresolved by design here (see matrix);
   settle it in the live run before trusting paging.

None of these are small enough to call the facade "minimally fixable to be
CSW core/DC compatible with MrMap" — the record-shape blocker (2) is a
fork-of-the-facade-sized decision.

## Go / No-Go Inputs

**Against a go (decisive):**
- The DC-client vs gmd-server mismatch makes *every* record response empty
  while claiming matches (measured). This is not a configuration issue.
- `q`, `bbox`, `datetime` refused and `sortby` silently dropped against
  MrMap (measured), contradicting the facade's own advertised capabilities.
- No authorization concept; shares one anonymous downstream identity;
  blocked by/pending #1897.
- Two downstream HTTP requests per API request, GetCapabilities uncached.
- Undeclared `owslib` dependency.

**For a go (weak, partial):**
- Pure-property equality filtering on names shared with MrMap's
  `FIELD_MAP` works today (measured).
- Paging shape, resultType, maxRecords cap, error taxonomy into typed
  pygeoapi errors behave sanely *for DC-shaped catalogues*.
- Isolation option B requires zero MrMap code changes.

**Recommendation (spike input only, not a decision):** **no-go** for
adopting pygeoapi CSWFacade as MrMap's OGC API Records path in its current
state; the native OGC API Records option (#1906) avoids blockers 1–7
entirely because it reads the same record sources under MrMap's own
authorization. If the committee still wants a CSW-backed records API, the
only credible route is a maintained fork adding an ISO19139 profile to the
facade plus the fixes in § Missing Requirements — a scope far beyond this
spike that needs its own decision.

## Outstanding Measurements

The following could not be measured without a live deployment (this runner
forbids Docker/services) and **must not be treated as verified**:

- End-to-end live responses (status codes, timing, real capabilities
  negotiation), the `startPosition` off-by-one question, and DC-profile
  behaviour on hypothetical DC-shaped fixtures (duplicate `dc:identifier`,
  multiple `dc:subject` keywords, missing geometry → facade logs a GeoJSON
  warning and drops the geometry, source-derived).
- pygeoapi's HTTP layer (flask app, OpenAPI, `/conformance`, collection
  landing pages) — only the provider class was exercised.
- Behaviour under the nginx edge (forwarded headers, URL prefix) and under
  load (worker starvation numbers).

## Reproducing This Evaluation

Prerequisite: a disposable Python ≥ 3.12 environment (the spike used a venv
outside the repository; **no repo dependency changed**):

```bash
python3.12 -m venv /tmp/opencode/pygeoapi-spike/venv
/tmp/opencode/pygeoapi-spike/venv/bin/pip install pygeoapi==0.25.0 owslib==0.36.0
```

1. **Live deployment (outstanding here, commands for the CI/dev stack):**
   start the dev stack with MrMap's CSW fixtures (the behave CSW scenarios in
   `backend/tests/behave/` define the reproducible dataset), point the §
   Facade Configuration at `…/csw`, and issue:

   ```bash
   # GetCapabilities of both sides
   curl 'http://localhost:8000/csw?service=CSW&version=2.0.2&request=GetCapabilities'
   # the facade's view of the same collection
   curl 'http://localhost:5000/collections/mrmap/items?limit=10'
   curl 'http://localhost:5000/collections/mrmap/items?bbox=0,0,1,1'
   curl 'http://localhost:5000/collections/mrmap/items?q=water'
   curl 'http://localhost:5000/collections/mrmap/items?datetime=2024-01-01/2025-01-01'
   curl 'http://localhost:5000/collections/mrmap/items?sortby=-title'
   curl 'http://localhost:5000/collections/mrmap/items?offset=5&limit=5'
   curl 'http://localhost:5000/collections/mrmap/items/urn:uuid:<id>'
   ```

   Expected, from the measured provider behaviour above: empty feature
   collections with non-zero `numberMatched`, `InvalidQuery`/`InvalidParameterValue`
   refusals for q/bbox/datetime, unsorted results, and a 500-class crash for
   the detail lookup.

2. **In-process (what was actually run here):** the request-capture harness
   (patch `owslib.catalogue.csw2.openURL`/`http_post`, answer from canned
   DC- and gmd-shaped `csw:SearchResults` fixtures, drive
   `CSWFacadeProvider` through the 16 cases of § Emitted CSW Requests), and
   the filter-compilation run (post each captured `csw:Constraint` through
   `FES11Parser` and the pygeofilter Django compiler against MrMap's
   `FIELD_MAP`). These need MrMap's `backend/` importable with the pins of
   `backend/.requirements/base.txt` (Django 6.0.11, pygeofilter 0.4.0); no
   database, no network.

Fixtures used for the response shapes (the two `csw:SearchResults` documents
the harness answers with — one DC-shaped, one built by MrMap's own
`CswResponseBuilder` for gmd records, i.e. the authoritative fixture shape)
and the raw JSON of the 16 measured cases are the evidence referenced
throughout; they live in the spike working directory, not the repository.

## Evidence Appendix (measured, pygeoapi 0.25.0 / OWSLib 0.36.0)

| # | Case | Measured result |
|---|---|---|
| 1 | plain query | DC fixture → features with `id`/geometry/links; **link href exposes downstream `data` URL** |
| 2 | paging `offset=5,limit=5` | POST: `maxRecords="5" startPosition="5"` |
| 3 | bbox | POST contains `ogc:BBOX`/`gml:Envelope` yx-corners `1 0`/`3 2` for bbox `[0,1,2,3]` |
| 4 | datetime instant / extent | `PropertyIsEqualTo` resp. `GreaterThan`+`LessThan` on `dc:date` |
| 5 | property `title=X` | `PropertyIsEqualTo dc:title`; unknown property → `ProviderInvalidQueryError` before wire |
| 6 | `q=water` | `PropertyIsLike csw:AnyText` `*water*` with `wildCard="*"` |
| 7 | sortby `title DESC` | `ogc:SortBy/…/DESC` inside `csw:Query` but in the **ogc namespace** (MrMap reads `csw:SortBy`); unmapped property → unhandled `KeyError` |
| 8 | `resulttype=hits` | forwarded as `resultType="hits"` |
| 9 | gmd-shaped results | `numberMatched=3`, **0 features** (silent empty) |
| 10 | GetRecordById (gmd-shaped) | `ProviderItemNotFoundError`; DC `outputSchema` in KVP URL |
| 11 | downstream ExceptionReport | `ProviderQueryError` from `query()` |
| 12 | downstream down | `ProviderConnectionError` |
| 13 | `get_domains` | 1 probe GetRecords + 9 GetDomain POSTs, 2 GetCapabilities; refused downstream (no GetDomain in MrMap) |
| 14 | constraint → MrMap FES11 parser: bbox | `NodeParsingError: Cannot parse XML tag {…ogc}BBOX` → `InvalidParameterValue(csw:Constraint)` |
| 15 | constraint → MrMap: q | `Q(('csw:AnyText__exact','water'))` → `FieldError` → `InvalidQuery` (and `*`-vs-`%` wildcard mismatch) |
| 16 | constraint → MrMap: datetime / property | `Q(('dc:date__gt',…))` → `FieldError` → `InvalidQuery`; `dc:title`/`dc:type` compile to real model fields and work |

Additionally measured: one GetCapabilities GET precedes **every**
GetRecords/GetRecordById; `offset=0` posts no `startPosition` attribute.

## References

- OGC API — Records 1.0 (OGC 20-004r1), core and filtering conformance
  classes — via Grounded Docs `ogc-api-records` 1.0.0.
- OGC CSW 2.0.2 (OGC 07-066r1), §7.3 (no mandatory conformance classes) and
  the record schema's `csw:SortBy/ogc:SortProperty` definition inside
  `csw:Query` (what a compliant GetRecords sort block looks like; OWSLib
  posts `ogc:SortBy` instead).
- pygeoapi 0.25.0: `pygeoapi/provider/csw_facade.py`,
  `pygeoapi/django_/settings.py`, `pygeoapi/django_/urls.py`,
  `docs/source/publishing/ogcapi-records.rst` (CSWFacade example + capability
  table), `tests/provider/test_csw_provider_live.py` — all at tag
  `0.25.0`. *Grounded Docs does not index pygeoapi; the official upstream
  sources at the exact tag were used and this gap is reported per the
  documentation policy.*
- OWSLib 0.36.0: `owslib/catalogue/csw2.py` (`getrecords2`, `getrecordbyid`,
  `_parserecords`, `_invoke`), `owslib/fes2.py` — at tag `0.36.0`.
- MrMap: `backend/csw/` (views, queryables, elementsets),
  `backend/registry/ows_lib/csw/builder.py`,
  `backend/registry/ows_lib/request/ogc_request.py`,
  `backend/registry/ows_lib/xml/contrib/fes/v11/parser.py`,
  `docker/nginx/mrmap.conf`.
- Related issues: #1904 (epic), #1897 (CSW authorization), #1906 (native
  OGC API Records).
