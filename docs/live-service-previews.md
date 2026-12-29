# Live service previews

WMS, WFS and CSW overview pages have an expandable **Live preview** card. Expansion
activates it; collapsing or leaving the page cancels pending browser requests.
Stored service information remains visible. Each preview has its own context;
only explicitly opening the standalone viewer transfers a selection and view.
Existing viewer layers are retained.

Select a registered layer or feature type, then pan, zoom, refresh or use **Zoom to
selection**. Every WMS/WFS preview request is built in the browser from the element's
own capabilities document, so the operations, versions and parameters it sends are the
ones that document advertises. Missing or invalid extents leave the default viewport
usable; the viewport extent comes from the document first, then the stored record,
then the world. The first increment uses WGS84 (EPSG:4326) and the advertised GeoJSON
answer for WFS. Other formats/CRS have an explicit unsupported state; the browser does
not convert GML, which remains a follow-up. WFS responses are always labelled as a
bounded preview whose completeness is not established. Identify uses the
document's own `GetFeatureInfo` operation; results are read into attributes or shown
as text, and markup from upstream is never rendered. Queryable WMS layers provide a
GetFeatureInfo result link and a keyboard accessible identify-at-centre action, as
well as a map context-menu action. Queryability is read from the document, with the
stored value as fallback.

CSW pages show fresh ISO dataset/service records rather than the harvested
Records tab. Their mapped rectangles are **metadata coverage, current page
only**, not features or the catalogue's coverage. Records without coverage are
still readable. Data-preview links require the same file identifier in a record
harvested through this registered CSW and an existing registry metadata relation
to an active, accessible layer or feature type. Distribution URLs are never
registered or requested automatically.

## Read-only API

WMS and WFS previews need no backend preview operation: the browser reads the
element document and calls the service (or its mrmap security proxy) directly.
The only backend preview left is the CSW record search, because its paginated
XML answer cannot be rendered by the browser:
`GET /api/registry/csw/{id}/preview`, exposed in OpenAPI as
`preview_CatalogueService`. It uses ordinary MrMap authentication and requires
the service's object `view` permission. Successful and preview-error responses
are ordinary JSON, with `Cache-Control: no-store`; they are not new JSON:API
resources. It never runs persistence, harvesting, update jobs or general proxy
response logging. No migration is needed. Service thumbnails are drawn by the browser
out of the service's own capabilities document since #2311: a web map service
from its GetMap, a web feature service from a bounded GeoJSON GetFeature. The
api renders no image for a service anymore and hands out no `preview_url`; it
only delivers the capabilities document behind its security proxy.

CSW accepts a one-based `start` position (default 1, at most 1,000,000).
GetRecords requests use ISO 19139 full results and at most 25 records.
Responses contain `records: [{identifier, title, abstract, extent, previews}]`,
`start`, `next` (0 at the end), `matched`, `pageSize`, `source`, and `fetchedAt`.
Verified links are `{protocol, serviceId, selection, title}`. The browser keeps
previous positions for navigation; the map shows only the current page.
Unsupported response schemas, invalid pagination and excess records are rejected.
ISO mapping is reused only for field parsing, without the persistence handler.
CSW discovery as a whole - which operations and parameters a request may carry,
which binding sends it, who sends it and which bounds hold it - is contracted in
[the CSW client contract](csw-client.md); the bounds named here, the page size of
25 records included, are bounds of the preview as a whole and hold for that
contract too, which is why they are not restated there.

Preview errors contain `{"error": "code"}`. Codes include `denied`, `disabled`,
`unavailable`, `ogc`, `malformed`, `format`, `crs`, `schema`, `extent`, `limit`,
`stale`, `discovery`, `operation`, and `spatialVersion`. Authentication
and object-permission failures also use DRF's ordinary error responses. Invalid
request parameters return 400, unsupported responses 422, disabled services 423,
upstream failures/limits 502, and denied access 403. Browser-built requests
report their own failures in place: an exception report or a refused answer
states what could not be read, and an element whose document advertises no
renderable operation — or no document at all — states that the viewer cannot
draw it. Both languages explain these states and offer retry where appropriate.

## Request bounds and access

Browser preview requests go to the service's registered endpoints, so unsecured
services must allow cross-origin reads (CORS) from MrMap. Secured services are
asked over the mrmap security proxy: the document is loaded from the proxy, the
browser keeps its session cookie, and the map, feature and identify requests
follow the same path, so the proxy's permission decision governs the preview.
The backend preview reads limit decoded responses to 8 MiB, use 3-second
connect/read timeouts and a 15-second elapsed download budget (checked between
reads); redirects are refused. Browser requests debounce by 250 ms; query keys
isolate service, selection, page and viewport, and obsolete requests receive an
abort signal.

Registered operation-specific endpoints and stored upstream credentials are
used for the backend reads; caller MrMap tokens and browser cookies are not
copied upstream by them. Preview requests reuse proxy authorization and WMS
spatial masks. WFS spatial filters combine the viewport with **only the
caller's** allowed areas. Unsupported versions/geometry definitions fail
closed. GetFeatureInfo goes to `/mrmap-proxy/wms/{id}` with the browser's
session cookie, so it follows the general proxy rule for GetFeatureInfo: an
allowed area must cover the requested viewport or contain the returned
features, otherwise the proxy answers 403. Those identify requests are
ordinary proxy requests and are subject to general proxy logging and limits,
unlike the backend preview reads, which stay free of response logging and keep
their own 8 MiB/15 second budget.

The shared proxy dispatch now selects the requested operation/method, and OWS
clients prepare requests through their sessions so stored authentication applies.
WFS XML query namespaces, count, output format and combined spatial filters are
retained. Coordinates at zero are valid ISO extent boundaries; invalid or
reversed extents are omitted. GeoJSON CRS and geometries are checked before
rendering. These shared corrections are covered by backend regressions.

Protocol references: [OGC WMS](https://www.ogc.org/standards/wms/),
[WFS request parameters](https://docs.geoserver.org/main/en/user/services/wfs/reference/).
