# CSW client: capabilities, operations and safe transport

**Status:** Proposed contract of the CSW client work. The issue numbers quoted
below (#1537 - #1541) are the tickets as they stood before the epic was split
into the current issues, so a number may name the original ticket rather than
the issue which owns its subject today; the text is authoritative. It defines
what a builder, an execution layer and a response viewer are built against; it
does not assert that any of them is implemented, and it decides no architecture
question that a maintainer has not answered.

**Standards:** [OGC 07-006r1 - CSW 2.0.2](https://www.ogc.org/standards/cat)
(its request parameter tables, its KVP and XML binding clauses, and Annex D for
the ISO application profile),
[ISO 19139](https://www.isotc211.org/standards/19139/) as the application
profile carried by `outputSchema="http://www.isotc211.org/2005/gmd"`, and
OGC 04-095 / 04-095c1 (Filter Encoding Implementation Specification 1.1.0)
for the filter language a `Constraint` carries - the language its
`version="1.1.0"` selects, spelled as `ogc:Filter` in the namespace
`http://www.opengis.net/ogc`, which is the only version the pinned client
sends and parses. Filter Encoding 2.0 (OGC 09-026r2, `fes:Filter` in
`http://www.opengis.net/fes/2.0`) is not sent or parsed here and must never
be advertised. Clause and table numbers are deliberately not quoted: what is
required below is spelled out, so an implementation never has to look a
number up.

**Related:** [live service previews](live-service-previews.md) owns the preview
API and its bounds, [metadata collection](metadata-collection-design.md) owns the
harvesting bookkeeping, [OWS Context interoperability](ows-context-interoperability.md)
is the other consumer of catalogue records; federated search (#1310) is not
specified here and is blocked on the same transport decisions this note lists.

## Scope

Discovery only: a user of a registered `CatalogueService` asks that catalogue what
it holds and reads one record back, without storing anything. Three pieces are
specified here and implemented independently:

- **Builder** - turns a user intent plus the stored capabilities into one legal
  CSW 2.0.2 request document or query string.
- **Execution** - sends it through the one transport policy of the deployment.
- **Response viewer** - renders what came back, and renders the refusal when
  nothing did.

Out of scope: harvesting and persistence (#690, #1412), publication operations
(`Transaction`, `Harvest`), the deployment's own `/csw` server (`backend/csw/`,
which is the interoperability counterpart, not this client), and federated
catalogue search (#1310), which needs its own admission policy.

## Reuse before anything new

Every rule below is enforced by code that already exists. A new component which
duplicates one of these decisions is a defect, not a feature.

| Concern | Authoritative implementation | Reuse | Gap for discovery |
| --- | --- | --- | --- |
| Request objects, KVP merging | `registry.ows_lib.csw.CatalogueServiceClient`, `registry.ows_lib.request.utils.update_queryparams` | yes | GET KVP only; no `GetDomain`, no POST XML envelope |
| Request document assembly | `registry.ows_lib.csw.builder.CSWBuilder.build_get_records`, `build_get_record_by_id`, `_build_fes_filter`, `_build_cql_filter`, `_build_sort` | yes | written for the server side; no client caller |
| Capabilities parsing and persistence | `registry.mappers.configs.csw202` + `registry.models.service.CatalogueService.xml_backup` | yes | none - the document is stored at registration |
| Advertised operation URLs | `CatalogueServiceOperationUrl` (`operation`, `method`, `url`) via `service.operation_urls` | yes | `catalogue_preview` asks for the `GET` row only; a POST row is read by nothing today |
| Outbound transport | `registry.ows_lib.client.core.OgcClient.send_request` (`MAX_REDIRECTS = 5`, same-host) and `extras.ssrf.GuardedSession` | yes | none |
| Bounded, redirect-free read | `registry.helper.preview.PreviewSession` (`RESPONSE_LIMIT`, `TIME_LIMIT`, `allow_redirects=False`) | yes | preview-specific entry points only |
| XML parsing | `registry.helper.xml.parse_untrusted` (#1468), enforced by `scripts/xml_parse_guard.py` | yes | none |
| Record field extraction | `registry.mappers.configs.dataset` field XPaths via `MDMetadataXmlMapper`, used by `_catalogue_preview_record` without the persistence handler | yes | none |
| Browser fetch and rendering | `frontend/src/components/Resource/Generic/ServiceShow/LivePreview/` (`usePreview`, `CataloguePreview`, `PreviewMap`) | extend | no state matrix, no query builder UI |

The gap is therefore narrow: **a POST XML request builder, a `GetDomain` request,
an explicit unsupported-answer path, and a viewer that covers every state**.
Everything else is already decided elsewhere and is quoted here, not restated.
There is no OWSLib, `django-ows-lib` or `defusedxml` in `backend/.requirements/base.txt`;
`lxml`, `requests` and `pygeofilter` are what the contract may build on, so no
proposal below assumes a third-party CSW client.

## The existing implementation and OWSLib

The scope of the contract is the International ISO Application Profile of CSW 2.0.2
as OGC profiles it: **OGC 07-045** (`CSW-ISO-AP`). It bounds *what a request may ask
for* - the profile registers the `gmd:` element set, the queryables and the
`gmd:MD_Metadata` type name this note's examples carry - while the request and
response XML itself is the base CSW 2.0.2 standard (OGC 07-006) plus the
FES 1.1.0 filter encoding - `ogc:Filter` at `Constraint@version="1.1.0"` -
that the tables above spell out. That scope is the yardstick for the comparison the
issue's standard-first rule asks for: which operation a client needs, and which of
them an existing implementation already covers.

The existing implementation is `registry.ows_lib.csw`:

- `csw.py` holds `CatalogueServiceClient` - `send_request` sends through
  `OgcClient` and retries once without compression on a truncated gzip body
  (GET only, `Accept-Encoding: identity`, never accepting the incomplete body);
  `get_records_request` and `get_record_by_id_request` build the KVP GET
  requests, adding `maxRecords` and `startPosition` only when they have a value,
  binding the `gmd` and `csw` prefixes in `NAMESPACE`, and carrying the chosen
  `constraintLanguage` (`FILTER` or `CQL_TEXT`) at `CONSTRAINT_LANGUAGE_VERSION`
  `1.1.0`; `get_records_constraints`, `queryable_type_name()` and
  `advertised_max_records()` read the advertised bounds out of the stored
  capabilities document the parameter matrix takes its values from.
- `builder.py` holds `CSWBuilder` - `build_get_records` and
  `build_get_record_by_id` build the POST XML request document,
  `_build_fes_filter` and `_build_cql_filter` spell one request's `Constraint`
  as FES 1.1 XML (`ogc:Filter` in `http://www.opengis.net/ogc`) or as CQL text,
  and `_build_sort` and `add_bbox_constraint` add the
  `SortBy` and `BBOX` clauses. The same module also builds this deployment's own
  `/csw` answers (`CSWCapabilities`, `build_get_records_response`), which is
  where the "one authoritative implementation" rule asks a builder to live.

The two bindings share those rules instead of repeating them:
`registry.helper.preview` sends `GetRecords` as KVP with `get_records_request`
and `send_request`, `registry/ows_lib/request/ogc_request.py` translates KVP
parameters into the `CSWBuilder` document when the security proxy secures a
request, and `tests_csw.py` and `tests_builder.py` pin both spellings. Adding the
POST binding to the discovery client is therefore a caller of `build_get_records`
- decision 2 below - not a second builder.

The comparable library implementation is OWSLib (`owslib.csw.CatalogueServiceWeb`
for the operations, `owslib.fes` and `owslib.fes2` for filter encoding - the
CSW 2.0.2 path of OWSLib builds its constraints with `owslib.fes`, the FES 1.1
module, and never with `owslib.fes2`). Per operation, against the OGC 07-045
scope of this contract:

| Operation | Registry client (`registry.ows_lib.csw`) | OWSLib (`CatalogueServiceWeb`, `owslib.fes`) | Verdict |
| --- | --- | --- | --- |
| `GetCapabilities` | stored at registration; the client reads the advertised bounds from it with `get_records_constraints`, `queryable_type_name()` and `advertised_max_records()` | constructor parses it; `identification`, `operations`, `contents` expose service metadata and the advertised queryables | **Reuse the registry path.** The authoritative capabilities for a registered catalogue are the stored ones; OWSLib parses them but stores them nowhere MrMap reads |
| `GetRecords` | the preview path sends it today: `get_records_request` builds the KVP (only non-empty parameters) and `send_request` sends it; `CSWBuilder.build_get_records` builds the POST XML document | `getrecords2(constraints, typenames, esn, maxrecords, startposition, sortby)` sends it and fills `results` with `matches`, `nextrecord`, `returned`; `getrecords(cql=...)` sends the CQL form | **Reuse.** The client and builder already spell every parameter the matrix names, one `constraintLanguage` per request; OWSLib adds no capability the matrix cites |
| `GetRecordById` | `get_record_by_id_request` builds the KVP and the single-record harvest path sends it today; `CSWBuilder.build_get_record_by_id` builds the POST XML document | `getrecordbyid(id, outputschema, esn)` sends it and parses `records` | **Reuse.** Both bindings are built here and `send_request` sends them; what the contract still needs is the viewer's record shape, which is preview-side, not a request builder |
| `GetDomain` | nothing builds or sends it | `getdomain('GetRecords.resultType')` fills `results` with `values` | **Gap requiring a change**, and the only one on the request side: build and send it with #1539, where OWSLib could be adopted with that work rather than before it |
| `DescribeRecord` | not used | `describerecord()` | **Out of scope** for #1537; not used by any documented rule |
| `Transaction`, `Harvest` | never sent - publication writes the database, never a CSW POST | `transaction(...)`, `harvest(...)` | **Excluded deliberately**; an upstream write would make MrMap a second repository |
| Filter encoding | `_build_fes_filter` (FES 1.1 XML: `ogc:Filter` in `http://www.opengis.net/ogc` inside a `Constraint` whose `version` attribute is `1.1.0`) and `_build_cql_filter` (CQL text), one language per request, plus `_build_sort` and `add_bbox_constraint`; `get_records_request` carries the same choice as KVP | `owslib.fes` `PropertyIsEqualTo`, `PropertyIsLike`, `BBox`, `And`/`Or` build filter trees which OWSLib serializes into a `Constraint` it also pins at `1.1.0`; `owslib.fes2` spells FES 2.0, which the CSW 2.0.2 path never sends | **Reuse the registry builders**: a `Constraint` from the parameter matrix is one structure spelled as FES 1.1 XML or CQL text, and `CSWBuilder` is the single authoritative implementation of that spelling |

The comparison therefore keeps `registry.ows_lib.csw` as the client the contract is
built on. OWSLib covers every operation the matrix advertises and parses the
responses, which makes it a reasonable *future* base for the viewer (#1538) and
for `GetDomain` (#1539); what it does not cover is what this contract specifies
on top of an operation - the gzip-truncation retry of `send_request`, the
page-parameters-only-when-set rule of `get_records_request`, and the reading of
the advertised bounds from the stored capabilities document. That is the
generic-gap test the issue sets: no documented rule needs a capability OWSLib has
and the registry client cannot reach, so the contract extends the existing client
(the `GetDomain` gap above, the POST caller of decision 2) instead of adopting a
dependency it would immediately have to work around.

## Discovery operation matrix

| Operation | Method | In scope | URL the request is sent to | Unsupported when |
| --- | --- | --- | --- | --- |
| `GetCapabilities` | GET | yes, read only | `OgcClient.get_operation_url_by_name_and_method(GET_CAPABILITIES, GET)` - the `xlink:href` of that operation in the stored document | nothing is stored, or `registry.helper.preview.stored_client` refuses a stored version which is not the version of the document → `discovery` |
| `GetRecords` | GET today, POST proposed | yes | the `CatalogueServiceOperationUrl` row for (`GET_RECORDS`, `GET`): `catalogue_preview` builds the query string with `get_records_request` and then re-points the request at that row (`registry/helper/preview.py`, "the registry operation URL, not a caller-supplied distribution URL") | the catalogue answers `OperationNotSupported`; the row is missing (see below); the document names no such operation, which `get_operation_url_by_name_and_method` reports as `InitialError` |
| `GetRecordById` | GET today, POST proposed | proposed | the row for (`GET_RECORD_BY_ID`, the method used), built the same way | as `GetRecords` |
| `GetDomain` | GET | optional | the row for (`GET_DOMAIN`, `GET`) | the operation is **optional** in CSW 2.0.2 - its absence hides the control, it never fails the search. MrMap's own `/csw` does not implement it |

Two components decide where a request goes, and the note has to say which one is
authoritative for what. `OgcClient.get_operation_url_by_name_and_method` reads the
href of the operation **out of the stored capabilities document**
(`OperationsMetadata/Operation[@name]/DCP/HTTP/{Get,Post}`, first hit wins,
`InitialError` when the operation or the verb is absent); `catalogue_preview` then
**overrides** that URL with the `operation_urls` row of the registered service. So
the row is where the request goes - which is also what the SSRF admission policy
has to allow - and the document is the authority for *whether* the operation may be
attempted at all and for everything it advertises: `advertised_max_records()`,
`get_records_constraints`, the queryables. Neither may be ignored; an implementation
which sends to the document's href instead of the stored row, or which attempts an
operation the document does not name, has picked one answer to "where does this go"
and is the defect to refuse in review.

`DescribeRecord`, `GetRepositoryItem` and every publication operation are out of
scope; `OGCOperationEnum` carries them (`DESCRIBE_RECORD`, `GET_REPOSITORY_ITEM`,
`HARVEST`) and no discovery code may send them. A request the contract does not
list must never leave the deployment.

## Parameter matrix

Names are spelled exactly as the CSW 2.0.2 request parameter tables spell them. KVP names are
case-insensitive, a repeated parameter hands its first value, and only a name
the request analysis collects is heard at all: `OGCRequest.ogc_query_params`
reads from a fixed whitelist, so a parameter outside it never reaches the
answered request - a builder which invents one has to be matched there first, as
the paging of a KVP `GetFeature` had to (#1155). The XML binding spells the
service identity `service`, not the KVP `SERVICE` (#912).
`CatalogueServiceClient` is the authority for what MrMap sends today.

| Parameter | Values MrMap sends | Rule |
| --- | --- | --- |
| `service` | `CSW` | always |
| `version` | `2.0.2` | the registered version, never a value taken from the caller |
| `request` | `GetRecords`, `GetRecordById`, `GetDomain` | always |
| `typeNames` | `gmd:MD_Metadata`, or `csw:Record` as the discovery fallback | comma-separated QNames; every prefix must be bound in `NAMESPACE`, which `get_records_request` already emits for `gmd` and `csw` |
| `outputSchema` | `http://www.isotc211.org/2005/gmd` | a literal identity, never fetched; any other value is a refusal (`schema`), not a redirect of the request |
| `elementSetName` | `full` for record reads, `summary` for a list | `brief`, `summary` and `full` are the three defined sets |
| `resultType` | `hits` to count, `results` to read | `hits` answers no records, so the count must not travel the results path: `_catalogue_preview_paging` refuses a `numberOfRecordsReturned` which disagrees with the records it was given - right for a page, wrong for a count |
| `maxRecords` | `PAGE_SIZE = 25` for a preview page; the probed step size for a harvest run | a hint, never a guarantee (#694): `CatalogueServiceClient.advertised_max_records()` reads the advertised `GetRecords` constraint case-insensitively with an optional prefix, `HarvestingJob.probe_max_step_size` starts from `min(max_step_size, that hint)` and halves down to `MIN_STEP_SIZE` inside one loop until the catalogue answers, and never exceeds the size a run started from |
| `startPosition` | 1-based, capped at 1,000,000 by the preview action | 0 or negative is `malformed`/400, an excess is `limit`/400 |
| `constraint` | an `ogc:Filter` or a CQL text | only together with `constraintLanguage`; a `Constraint` without one is refused with `MissingConstraintLanguageParameterException`, an unparsable one with `InvalidParameterValueException` locating `Constraint` |
| `constraintLanguage` | `FILTER` or `CQL_TEXT` | the client sends it together with `CONSTRAINT_LANGUAGE_VERSION` = `1.1.0`, the only filter version it names (`registry/ows_lib/csw/csw.py`). `FILTER` goes to `pygeofilter.parsers.fes.parser.parse` and `CQL_TEXT` to its ECQL parser, both pinned `pygeofilter==0.4.0` and called from `registry/ows_lib/request/ogc_request.py`; an unknown language is refused locating `CONSTRAINTLANGUAGE`. The vendored `registry/ows_lib/xml/contrib/fes/` parser is a FES 1.1 `PropertyName` workaround subclassing the pinned parser's FES 1.1 parser, and nothing in this repository imports it - a builder names the parser it uses, it does not assume this one |
| `NAMESPACE` | `xmlns(gmd=http://www.isotc211.org/2005/gmd),xmlns(csw=http://www.opengis.net/cat/csw/2.0.2)` | binds every prefix `typeNames` uses; `get_records_request` emits this binding, and a QName whose prefix is bound nowhere is not a type name |
| `SortBy` | optional | comma-separated `property[:A\|D]`, which `parse_sortby_param` reads as `(property, ASC\|DESC)` pairs; the counterpart server refuses a property it does not sort on with `InvalidParameterValue` locating `SortBy` or `csw:SortBy` and names the sortable ones |
| `Id` | one or more `fileIdentifier`s per record read | comma-separated, the canonical spelling for that operation, which the request analysis collects case-insensitively; a caller-supplied URL is never an identifier (see below) |
| `ElementName`, `DistributedSearch`, `HopCount`, `outputFormat` | not sent | the deployment advertises `outputFormat: application/xml` as a server; as a client it sends nothing that is not in this table |

## Bindings

**GET KVP.** The query string is merged onto the stored operation URL by
`update_queryparams`, which keeps blank values on purpose (#1154). Empty values
travel; they are not dropped and they are not the same request as an omitted
parameter.

**POST XML.** The body is built with `CSWBuilder`, whose skeleton comes from the
packaged `cswDiscovery.xsd` (`XSD_LOOKUP[("csw", "discovery", "2.0.2")]`), so the
envelope is schema-shaped rather than string-concatenated. `Content-Type:
application/xml` is set only when a body exists - `registry.helper.preview.operation_request`
already does exactly this. `elementSetName`, `typeNames` and `constraint` are
elements and attributes of that document, and the request document names the
service identity as `service`.

Which binding is used is **decided from the stored capabilities**, never from a
guess: the operation must advertise a `DCP/HTTP/Get` or `DCP/HTTP/Post` `xlink:href`
(`OgcClient.get_operation_url_by_name_and_method` refuses an operation that
advertises no URL for the method). POST is used only when the document says POST
is offered for that operation and the GET form cannot carry the request - the
`ogc:Filter` case.

## Version and profile negotiation

`2.0.2` is the only supported version (`SUPPORTED_CSW_VERSIONS`, ADR-0002). The
version sent is the version the service was registered with; a mismatch between
the stored document and `OGCServiceVersionEnum.label` is `discovery`, not a
silent re-request. Schema identities the contract knows:

- `http://www.isotc211.org/2005/gmd` - ISO 19139, the only `outputSchema` sent.
- `http://www.opengis.net/cat/csw/2.0.2` - core CSW records (`csw:Record`, and the
  `csw:SummaryRecord` / `csw:BriefRecord` element sets).

Anything else - a profile, a `gml` or `gmi` schema, an unconstrained `Any` - is
refused as `schema` before the request is sent. The namespace URIs come from
`registry.ows_lib.xml.consts.NAMESPACE_LOOKUP`, which compares them literally and
never dereferences them; a fixture or a test must not fetch one either.

## Queryables and `GetDomain`

Nothing reads the queryables a catalogue advertises today, and there is no single
place to read them from: implementations spell them differently and they are not all
at the same level. The capabilities fixture of this repository, a pycsw catalogue,
names three constraints on `GetRecords` - `SupportedISOQueryables`,
`SupportedDublinCoreQueryables` and `AdditionalQueryables` - and a fourth,
`XPathQueryables` (`allowed`), on `OperationsMetadata` itself, next to
`PostEncoding` (`XML`, `SOAP`) and `MaxRecordDefault` (`1000`). MrMap's own `/csw`
names one queryable constraint, `SupportedISOQueryables` with five values
(`Abstract`, `Title`, `ResourceIdentifier`, `Type`, `Modified`) and a `PostEncoding`
of `XML`. What a catalogue advertises and what it accepts are two different lists,
and only one of them is readable before the request is sent: `FIELD_MAP` of
`backend/csw/queryables.py` answers a wider spelling of the same ideas (`title` /
`Title` / `dc:title`, `abstract` / `dc:abstract` / `description`, `subject`,
`coverage` / `ows:BoundingBox`, `date` / `dc:modified`, `type` / `dc:type`,
`ResourceIdentifier`, `identifier`, `AnyText`). The normative way to ask about
properties themselves is `GetDomain`.

So the read must be tolerant and the send must be narrow: a builder may send a
property only when the stored capabilities name it - under whichever of those
spellings, at either level - or when `GetDomain` answered it. The two reads
`CatalogueServiceClient` already has show how wide that gap is: `advertised_max_records()`
matches local names and accepts an optional namespace prefix, while
`get_records_constraints` spells the `ows` prefix into its XPath expression and
resolves it through the stored document's own prefix bindings
(`OperationsMetadata/Operation[@name='GetRecords']/Constraint/Value`). A builder that
wants to be tolerant follows the first, and `queryable_type_name()` (prefers the
advertised name of the `type` property, falls back to a bare `type`) is the precedent
for the send. How much the narrower read costs is visible in the fixtures: the page
size the pycsw document advertises is named on `OperationsMetadata`, and
`advertised_max_records()` looks only at the constraints of the `GetRecords`
operation, so it answers nothing for that catalogue although the document does say
`1000`. An unadvertised property is not tried against the catalogue to see what
happens; it is not offered.

`GetDomain` is the only way to ask for the *values* of a property. What it will
answer is itself advertised, as the values of its `ParameterName` parameter, and
that list is not what one would hope: the pycsw document of the fixtures offers
`GetRecords.typeNames`, `GetRecords.ElementSetName`, `GetRecordById.outputSchema`
and the like - request parameters, not record properties. A viewer which assumed
"any property" from the mere presence of the operation is the defect this section
exists to prevent. The operation is optional in the standard, unimplemented in this
deployment's client and refused by its own server, so it is optional here too:

- the UI asks for a value list only when the operation is advertised,
- a refusal - missing operation row, `OperationNotSupported`, or a response
  without `DomainValues` - renders the free-text form of that filter,
- no refusal of `GetDomain` may disable search itself.

## Identifier semantics

One identifier means one thing: `gmd:MD_Metadata/gmd:fileIdentifier/gco:CharacterString`,
which is the field the ISO mapper stores as `file_identifier` and the name
`/csw` answers for the `identifier` queryable. A `GetRecordById` request is built
from that value and from nothing else. A URL, a harvested row's primary key, or a
`ResourceIdentifier` is not an identifier for this operation; `previews[].serviceId`
and `previews[].selection` are registry identities of a *different* resource and
must not be routed to CSW.

## Transport: browser or backend, never a relay

The catalogue URL is a value an administrator registered and reviewed. Two
execution paths exist and the contract adds no third. **Backend execution is the
default**; the note and decision 1 below state one position, and browser direct is
the opt-in exception, never the assumption.

**Backend execution** is the default path and the only one a catalogue's UI may
rely on. It is the contract `registry.helper.preview` already implements, and a new
execution path must go through it rather than beside it:

- the caller names a registered service and a page, never a URL; the request URL
  is rewritten onto the persisted `CatalogueServiceOperationUrl` for that operation
  and method (`catalogue_preview` does this today),
- permissions are read first: `registry.view_catalogueservice` on the object,
  checked through `extras.permissions.allowed` (#734), and that same object
  permission gates every link the answer offers,
- credentials come from the service's own stored authentication and are attached
  only to the request for that service; nothing from the incoming request is
  copied - no headers, no cookies, no `Authorization` (SEC-16). `AuthTypeEnum`
  basic/digest is the only supported scheme, with `buffer_auth_response` placed
  ahead of digest's own response hook,
- redirects are refused outright (`allow_redirects=False`, 3xx → `unavailable`),
  and the general client refuses a hop to another host at all (`_host_of`,
  `MAX_REDIRECTS = 5`) - a redirect may change the scheme, never the host,
- DNS and address policy is the single `GuardedSession` policy (#1474):
  `MRMAP_FETCH_DENY_NETWORKS` / `MRMAP_FETCH_ALLOW_NETWORKS` with the IANA
  special-purpose defaults, re-checked at connect time against the resolved
  address, refused as `requests.exceptions.ConnectionError`. It is documented in
  `docs/source/administration/fetch-host-policy.md` and audited in
  `docs/source/development/outbound-ogc-request-audit.rst`.

**Browser direct** may be enabled per catalogue where the browser can do the work
the backend otherwise does, and only there: it needs the catalogue to send
`Access-Control-Allow-Origin` for the MrMap origin on the request actually made -
including the preflight an `application/xml` POST forces. CORS behaviour of third
party catalogues cannot be verified from this repository, so each new catalogue
must be recorded as browser-reachable or not before its UI is enabled; a failed
preflight looks like `unavailable` to the user, which is why the reason is named
in the log and never in the response body. Enabling it must not create a second
set of bounds: the parameter matrix, the states table and `usePreview`'s
cancellation apply to both paths alike.

**No generic URL relay.** A request is never assembled from a caller-supplied URL
or host, and `/csw-client` is an SPA route served by the frontend - nginx keeps
`/csw` and the API on Django and everything else on the SPA, which
`scripts/nginx_routing_smoke.py` guards. Adding a server endpoint that takes a
catalogue URL, an arbitrary target, or a request body to forward is a new SSRF
surface and needs a maintainer decision. For the same reason **no new
non-standard JSON:API action** is introduced: the three preview actions are the
existing shape, they are plain JSON with `Cache-Control: no-store`, and adding a
CSW CRUD action would need explicit approval.

## Bounds, parsing and cancellation

| Bound | Value | Owner |
| --- | --- | --- |
| Response size | `RESPONSE_LIMIT = 8 MiB`, counted while streaming | `PreviewSession.buffer_response` |
| Wall clock | `TIME_LIMIT = 15` s for one preview read | `PreviewSession` |
| Connect / read timeout | `(3, 3)` s | `PreviewSession.send` |
| Records per page | `PAGE_SIZE = 25`, more is `limit`/502 | `catalogue_preview` |
| Start position | 1-based, `<= 1_000_000` | `integer()` |
| Redirects | 0 in the preview path, same-host and `<= 5` in the general client | `PreviewSession` / `OgcClient` |
| Retries | none in the read path (`retry: false` in the hook, no retry in `PreviewSession`); the one gzip retry of `CatalogueServiceClient.send_request` retries only a `ChunkedEncodingError`/`ContentDecodingError`, only for GET, only with `Accept-Encoding: identity`, and never accepts the incomplete body | client |
| Cancellation | `AbortSignal` per request, 250 ms debounce, aborted responses re-checked and thrown away | `usePreview` |
| Caching | `gcTime: 0`, `staleTime: 0`, `Cache-Control: no-store` | `usePreview` / the action |

These are the bounds of one bounded discovery read. A harvest run is not one: it
scales its own request timeout with the page size it asked for
(`HarvestingJob.get_request_timeout`) and it is the only path allowed to store
what comes back.

Parsing is always `parse_untrusted` (`resolve_entities=False`, `no_network=True`).
`parse_trusted` belongs to documents this deployment wrote itself, never to a
remote answer. A response that is not XML is `format`, an `ows:ExceptionReport`
or `ServiceException` is `ogc`, XML that parses but is the wrong document is
`schema`, and paging attributes that disagree with the records they describe are
`malformed` - each of these checks exists already, in `parse_xml`,
`_catalogue_preview_paging` and `_catalogue_preview_record`.

**Nothing is persisted.** A discovery read writes no row, no file, no harvested
relation and no log row of record content. Harvesting (`registry.models.harvest`)
is the only path that stores records, it is scheduled separately, and a preview or
a client read may never trigger it; the `no-store` header keeps the answer out of
browser and proxy caches as well.

## Typed contract

The backend vocabulary is the one `registry.helper.preview` defines; the frontend
reads the same codes back as `PreviewFailure`. A new state needs a code here
before it can appear anywhere else.

```python
# backend: the shape the builder emits and the execution layer accepts
class CswRequest:
    operation: Literal["GetRecords", "GetRecordById", "GetDomain"]
    method: Literal["Get", "Post"]          # must be advertised by the capabilities
    url: str                                # the persisted CatalogueServiceOperationUrl
    params: dict[str, str]                  # KVP only
    body: bytes | None                      # POST XML only, built by CSWBuilder
    content_type: str | None                # "application/xml" with a body, else None

# backend: the shape the execution layer answers
class PreviewError(Exception):
    code: str      # discovery | malformed | ogc | limit | denied | unavailable |
                   # schema | format | extent | crs | operation | disabled | stale
    status: int    # 400 | 403 | 422 | 423 | 502
```

```ts
// frontend: the existing contract, extended only where a state has no code yet
interface PreviewLink {          // usePreview.ts - unchanged; a registry link, never a CSW one
  protocol: "WMS" | "WFS"; serviceId: string; selection: string; title: string;
}
interface LiveRecord {           // usePreview.ts - unchanged
  identifier: string; title?: string; abstract?: string;
  extent: number[] | null; previews: PreviewLink[];
}
interface PreviewResult {        // CSW fields of the preview answer
  source?: string; fetchedAt?: string; discovery?: "stored";
  records?: LiveRecord[]; start?: number; next?: number;
  matched?: number; pageSize?: number;
}
class PreviewFailure extends Error {   // one code per state, carried to the renderer
  constructor(public code: string) { super(code) }
}

// proposed additions - naming only, until an implementation needs them
interface CswQuery {              // what the builder is handed
  typeNames?: "gmd:MD_Metadata" | "csw:Record";
  anyText?: string;              // free text against the advertised text queryable
  constraint?: { property: string; op: "equalTo" | "anyOf"; value: string | string[] };
  sortBy?: string;
  resultType: "hits" | "results";
}
interface CswDomain { property: string; values: string[]; supported: boolean }
```

`usePreview` resolves the URL from the OpenAPI operation id
`preview_CatalogueService`, so a backend rename hides the panel silently; the id,
not the path string, is the contract the frontend depends on.

## States the viewer must cover

| State | Trigger | Answer |
| --- | --- | --- |
| loading | request in flight | spinner, previous page kept, no stale rows |
| cancelled | `AbortSignal` fires | nothing renders, no error, no retry |
| records | `results` with at least one `MD_Metadata` | list plus coverage of this page |
| counted | `hits` | `matched` only, never an empty list, and read by the count path rather than the page path |
| empty | `numberOfRecordsReturned = 0` | the "nothing found" message, distinct from an error |
| paging | `next > 0` | next/previous within the loaded page stack |
| oversized | more children than `PAGE_SIZE` | `limit`/502, the page is not rendered |
| refused - permission | no object `view` permission, or a cross-origin call | `denied`/403 |
| refused - inactive | `is_active` false | `disabled`/423 |
| refused - no discovery | no stored capabilities document, or the stored version is not the version of the document | `discovery` (`stored_client` refuses both, so nothing is ever sent on the strength of a document MrMap cannot match to the registered service) |
| refused - unsupported schema | unknown `outputSchema`, non-`MD_Metadata` root | `schema` |
| refused - paging | contradictory `nextRecord` / counts | `malformed` |
| refused - unsupported | the catalogue answers `OperationNotSupported`, or the stored document names no such operation | `operation`, plus a message naming the operation |
| refused - not registered | the `operation_urls` row for the operation and method is missing | today `CatalogueServiceOperationUrl.DoesNotExist` escapes the `except PreviewError` of the action and reaches the JSON:API exception handler as an unhandled error; the contract requires the `operation` refusal, naming the operation, before this row can be called covered |
| refused - transport | timeout, `limit`, connection refused by the SSRF policy | `unavailable`/502 |
| refused - OGC answer | `ows:ExceptionReport` | `ogc`, with `exceptionCode`/`locator` from the report |
| no coverage | record without `EX_GeographicBoundingBox` | `noCoverage`, the map shows no rectangle for it |
| no registered element | `previews` empty | `noRegistered`, no link offered |

The last two rows are the reason `hits.xml` and `get_records.xml` are separate
documents. `catalogue_preview` asks for `resultType="results"` and then refuses a
page whose `numberOfRecordsReturned` disagrees with the records it read - the right
refusal for a page, and one that would refuse every honest count, because a `hits`
answer names `numberOfRecordsMatched` and carries no children at all. A count is
therefore answered by a path which reads that attribute and compares nothing with
children; a page is answered by the existing path with its existing check. Neither
may be reached by asking the other to relax. Reading a `hits` answer that way is not
a new idea either: `HarvestingJob.probe_max_step_size` asks a catalogue how many
records it answers with exactly such a request (`result_type="hits"`,
`registry/models/harvest.py`) and believes only the attribute.

## Examples

Both KVP examples are one HTTP request line each, wrapped onto the indented lines
for readability only: a client sends them as one line. The parameter names of this
binding are case-insensitive; the examples spell them as the standard does.

**Count, then read.** A page answer carries the total in
`numberOfRecordsMatched`; the total of a catalogue of 447773 records is asked for
on its own with `resultType=hits`, never by paging. `maxRecords` is not part of
that request: `get_records_request` adds it only when it has a value, so
`maxRecords=0` is not a spelling this client has.

```http
GET https://gdk.geoportal.hessen.de/pycsw/csw.py?SERVICE=CSW&REQUEST=GetRecords&VERSION=2.0.2 HTTP/1.1
    &typeNames=gmd:MD_Metadata&resultType=hits
    &outputSchema=http://www.isotc211.org/2005/gmd
    &elementSetName=summary&NAMESPACE=xmlns(gmd=http://www.isotc211.org/2005/gmd),xmlns(csw=http://www.opengis.net/cat/csw/2.0.2)
```

`backend/tests/django/test_data/csw/hits.xml` is the answer the fixture set holds
for it, and it is a hits answer as a server actually spells it - the count is
there, the records are not, and the two sibling attributes still speak of a page:

```xml
<csw:SearchResults xmlns:csw="http://www.opengis.net/cat/csw/2.0.2"
                   numberOfRecordsMatched="447773" numberOfRecordsReturned="10"
                   elementSet="summary" nextRecord="11"/>
```

That document is why the count never travels the results path:
`_catalogue_preview_paging` refuses a `numberOfRecordsReturned` which disagrees
with the records it was given, and this honest count fails precisely that rule.

**One page over the XML binding.** The request document below is
`backend/tests/django/test_data/csw/get_records_post.xml`, byte for byte apart from
the comment: a builder which emits something else fails. The answer to it is
`csw:get_records.xml`, and the preview of a `CatalogueService` turns that answer
into the object the viewer renders - `catalogue_preview` returns everything but
`source`, which the action adds from the registered service:

```json
{
  "records": ["the 10 gmd:MD_Metadata documents of get_records.xml, in document order"],
  "start": 1,
  "next": 11,
  "matched": 447773,
  "pageSize": 25,
  "fetchedAt": "2026-12-16T09:00:00+01:00",
  "source": "<title of the registered CatalogueService>"
}
```

`next` and `matched` are the search result's own `nextRecord` and
`numberOfRecordsMatched`; `pageSize` is the page that was *asked for*, not the one
that was delivered, which is why the viewer pages by `next` and never by
`start + pageSize`.

```xml
<?xml version="1.0" encoding="UTF-8"?>
<csw:GetRecords xmlns:csw="http://www.opengis.net/cat/csw/2.0.2"
    xmlns:gmd="http://www.isotc211.org/2005/gmd"
    xmlns:ogc="http://www.opengis.net/ogc"
    xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
    xsi:schemaLocation="http://www.opengis.net/cat/csw/2.0.2 http://schemas.opengis.net/csw/2.0.2/CSW-discovery.xsd"
    service="CSW" version="2.0.2" resultType="results"
    outputSchema="http://www.isotc211.org/2005/gmd" maxRecords="25" startPosition="1">
    <csw:Query typeNames="gmd:MD_Metadata">
        <csw:ElementSetName>full</csw:ElementSetName>
        <csw:Constraint version="1.1.0">
            <ogc:Filter>
                <ogc:PropertyIsEqualTo>
                    <ogc:PropertyName>type</ogc:PropertyName>
                    <ogc:Literal>dataset</ogc:Literal>
                </ogc:PropertyIsEqualTo>
            </ogc:Filter>
        </csw:Constraint>
    </csw:Query>
</csw:GetRecords>
```

**Read one record.** The identifier is the one `md_metadata.xml` carries as its
`fileIdentifier`, and it is the only thing a `GetRecordById` may be built from:

```http
GET https://gdk.geoportal.hessen.de/pycsw/csw.py?SERVICE=CSW&REQUEST=GetRecordById&VERSION=2.0.2 HTTP/1.1
    &Id=2c4d65c8-b56c-445d-8374-d3492a7d959e
    &outputSchema=http://www.isotc211.org/2005/gmd&elementSetName=full
```

**Ask for the values of a property** - `get_domain.xml` is the answer of a
catalogue which implements the optional operation:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<csw:GetDomainResponse xmlns:csw="http://www.opengis.net/cat/csw/2.0.2"
    xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
    xsi:schemaLocation="http://www.opengis.net/cat/csw/2.0.2 http://schemas.opengis.net/csw/2.0.2/CSW-discovery.xsd">
    <csw:DomainValues type="csw:Record">
        <csw:PropertyName>type</csw:PropertyName>
        <csw:ListOfValues>
            <csw:Value>dataset</csw:Value>
            <csw:Value>series</csw:Value>
            <csw:Value>non-geographic dataset</csw:Value>
        </csw:ListOfValues>
    </csw:DomainValues>
</csw:GetDomainResponse>
```

**And ask a catalogue which does not give them.** MrMap's own `/csw` answers this
way; the report is `exception_operation_not_supported.xml`, and the refusal has to
be survivable:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<ows:ExceptionReport xmlns:ows="http://www.opengis.net/ows" version="1.2.0">
    <ows:Exception exceptionCode="OperationNotSupported" locator="GetDomain">
        <ows:ExceptionText>Operation GetDomain is not supported</ows:ExceptionText>
    </ows:Exception>
</ows:ExceptionReport>
```

`exceptionCode` values the client distinguishes are `OperationNotSupported`,
`InvalidParameterValue` (with `locator` naming the parameter, e.g. `outputSchema`
or `typeNames`), `MissingParameterValue` and `NoApplicableCode`; anything else is
still `ogc` with its text shown, never a crash.

## Mockup mapping

The viewer is the CSW branch of
`frontend/src/components/Resource/Generic/ServiceShow/LivePreview/LivePreview.tsx`
(`CataloguePreview`), extended
rather than replaced - the mockup maps onto it one to one:

| Mockup element | Implementation | Text key |
| --- | --- | --- |
| source title and refresh | `PreviewResult.source`, refresh button | `livePreview.source` |
| stored-discovery hint | `discovery === "stored"` | `livePreview.storedDiscovery` |
| page scope "records 1-25 of 447773" | `start` / `pageSize` / `matched` | `livePreview.pageScope` |
| record list, one entry per record | `records[]`, `title` else `identifier` else untitled | `livePreview.record`, `livePreview.untitled` |
| abstract | `abstract` as plain text (`<Typography>`), never as HTML | - |
| coverage map with rectangles of this page | `PreviewMap` with `extent` | `livePreview.coverage`, `livePreview.noCoverage` |
| open in data preview | `previews[]` → nested `DataPreview` | `livePreview.previewLinked`, `livePreview.noRegistered` |
| search field and property filter | `CswQuery` fed to the builder | `livePreview.search` |
| value list of a property | `CswDomain`, hidden when `supported` is false | - |
| error state | `PreviewFailure.code` | `livePreview.errors.<code>` |

Rendering rules are existing ones and are not re-opened here: no raw XML reaches
the DOM, there is no `dangerouslySetInnerHTML`, and an XML snippet is offered as a
download only, as
`frontend/src/components/Resource/Generic/RecordShow/RecordDocuments.tsx` does for
the stored backup of a record.

## Fixtures for independent implementation

These documents are the offline input the builder, the execution layer and the
viewer are tested against. They are real response shapes, taken from the fixtures
the repository already has.

| File | Carries | Used for |
| --- | --- | --- |
| `backend/tests/django/test_data/csw/get_records.xml` | a `results` answer: 10 `gmd:MD_Metadata` children, `numberOfRecordsMatched="447773"`, `numberOfRecordsReturned="10"`, `nextRecord="11"`, `elementSet="full"` | record list, extraction, paging |
| `backend/tests/django/test_data/csw/hits.xml` | the same answer as a count: `SearchResults` with `numberOfRecordsMatched` and no children | count state, "never render hits as empty" |
| `backend/tests/django/test_data/csw/md_metadata.xml` | one full ISO 19139 record with `fileIdentifier`, `title`, `abstract`, `hierarchyLevel` and a bounding box | `GetRecordById`, the four field XPaths and the hierarchy detection of `_catalogue_preview_record` |
| `backend/tests/django/test_data/csw/get_records_post.xml` | the POST XML request document the builder must emit, prefix bindings and the FES `1.1.0` constraint version included | builder |
| `backend/tests/django/test_data/csw/get_domain.xml` | a `GetDomainResponse` with `DomainValues` for the `type` property | the optional value lists, supported branch |
| `backend/tests/django/test_data/csw/exception_operation_not_supported.xml` | `OperationNotSupported` with `locator="GetDomain"`, the OWS Common `1.2.0` report | the same branch refused, unsupported-operation state |
| `backend/tests/django/test_data/capabilities/csw/2.0.2.xml` | a pycsw capabilities document: `GetRecords`, `GetRecordById` and `GetDomain` each advertising GET and Post, `GetRepositoryItem` Get only, `GetRecords` naming `CONSTRAINTLANGUAGE` (`CQL_TEXT`, `FILTER`), `ElementSetName` (`brief`, `summary`, `full`) and three queryable constraints, a fourth (`XPathQueryables`) plus `PostEncoding` and `MaxRecordDefault` on `OperationsMetadata`, and `GetDomain` advertising its answerable names as `ParameterName` values | binding decision, the tolerant queryable read, "the URL must come from the stored document", "what `GetDomain` answers is advertised, not assumed" |
| `backend/registry/fixtures/test_csw.json` | three `CatalogueService` rows (`CSW1`-`CSW3`, stored version `202`) whose `GetCapabilities` and `GetRecords` operation URLs all point at `http://example.com/wms?`, with no capabilities document stored | routes, permissions, the refusal when nothing is stored — a real read needs a fixture which stores `test_data/capabilities/csw/2.0.2.xml` and points the `GetRecords` row at the mock |

`backend/tests/django/registry/ows_lib/tests_csw_contract_fixtures.py` holds the
fixtures and this note together. It parses every document the note cites and checks
the namespace, root, attributes, identifiers and paging it is cited for; it checks
that the note's own examples carry exactly the parameters its tables promise and
that the fenced request and refusal documents are the fixtures; and it fails on a
path the note names which no longer exists. It needs no database, no network and no
schema location - the namespace URIs are compared as the strings they are.

This module is the guard of the note and has to be green at every revision which
touches the note or a fixture it cites. Run it from ``backend/`` with
`python manage.py test tests.django.registry.ows_lib.tests_csw_contract_fixtures`.

Nothing here asks a reader to take a sentence on trust: what decides is a named
check, not this paragraph. `scripts/test_docs_build.py` runs in the `repo-tooling`
job of `.github/workflows/script-tests.yml`, which runs every `scripts/test_*.py`
suite; the portal build, and with it the toctree entry of this note and the include
which renders it, runs in the `portal` job of `.github/workflows/docs.yml`, which
runs when a pull request to `master` or `develop` is opened, synchronized or
reopened; this module runs in the `unit-tests` job of
`.github/workflows/quality-assurance.yml`, which runs three shards and which
`.github/workflows/release-promotion.yml` calls with the merge commit it verified.
So the green to look for is what those jobs report for the commit under review:
the checks named `scripts/ suites`, `build the portal` and `unit-tests`, the last of
them once per shard. A claim of green inside this note is no substitute for them -
and one difference between the three needs saying. The first two work on the
runner's checkout; the third runs inside the ``django-tests`` container, to which
`docker-compose.dev.yml` gives `./backend` of the checkout. The guard opens its
subjects by path, so the checks which read this note skip there out loud rather than
passing quietly, which makes a shard no evidence about the note itself: every run
checks the fixtures, while the promises this note makes about them are checked by
the run made from a tree which carries `docs/` - the command above, which is what an
edit here owes before it is offered for review.

## Decisions this note leaves to a maintainer

`scripts/decisions request --issue <n> --spec <file> --write` posts these to GitHub
once the issue is picked up; they are recorded here so no implementation quietly
decides them.

1. **Where does the request go - browser or backend?** The transport section
   states the default this note recommends; the open part is whether it is
   adopted. Recommendation: keep the backend path of `registry.helper.preview` as
   the default and only required execution layer for registered services, since it
   already owns credentials, bounds and the SSRF policy, and add browser-direct
   calls only per catalogue where CORS is known to
   work. A browser-direct path must not gain a server fallback that takes a URL.
2. **Is a POST XML builder needed now, or is GET KVP enough?** Recommendation:
   build it, because an `ogc:Filter` is the discovery feature that GET cannot
   carry safely, and `CSWBuilder` already produces the envelope - this adds a
   client caller, not a second builder.
3. **Is `GetDomain` worth a UI at all?** Recommendation: advertise only, never
   require: a value list improves the filter but its absence must not cost the
   user the search.
4. **Does discovery get its own endpoint or reuse `preview_CatalogueService`?**
   Recommendation: reuse it; a new non-standard JSON:API action needs its own
   approval and would duplicate the bounds the preview action already enforces.
5. **Does discovery reuse the harvesting `maxRecords` probe?** Recommendation: no.
   Discovery reads one page of `PAGE_SIZE`; the probe belongs to bulk work
   (#694) and pulling it into a read path would make a browse click plan a harvest.

## Acceptance

A contribution against this contract is complete when:

- the operation and parameter tables are implemented with no request outside
  them, and every value comes from the stored capabilities or from a registered
  service, never from a caller;
- both bindings produce the documented documents - the fenced examples and the
  fixtures above are the expected bytes, checked offline against them;
- `GetDomain` is optional end to end and its refusal is one named state, not a
  broken panel;
- the execution path is `PreviewSession`/`OgcClient`/`GuardedSession`, so size,
  time, redirect, DNS, credential and parsing bounds cannot be bypassed;
- no record content is written anywhere, and no harvesting or background process
  is started by a discovery read;
- every state in the table renders, including `hits`, empty, oversized, cancelled
  and each refusal, with the `livePreview.errors.*` text;
- backend and frontend tests cover the permitted and the forbidden behaviour -
  including a caller-supplied URL, a second host in a redirect, an unknown
  `outputSchema` and a non-`MD_Metadata` root;
- the contract itself holds: the guard of this note and the documentation suite
  `python3 scripts/test_docs_build.py` pass. The guard is run from ``backend/`` of a
  checkout which carries `docs/`: the ``django-tests`` service of the development
  stack ({ref}`compose-profiles` in the portal) mounts only ``./backend``, so the
  checks which read this note skip there;
- the checks which run them are green for the commit under review: the checks named
  `scripts/ suites`, `build the portal` and `unit-tests`.
