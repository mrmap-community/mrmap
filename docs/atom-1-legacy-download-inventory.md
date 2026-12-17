# ATOM-1 — Legacy download variants in productive use, and their reference fixtures

Evidence record for #1886 (epic #1885, slug `atom`). It answers one question: **which
`generateFrom` variants of the legacy GeoPortal.rlp download feed are actually used, and what
exactly do they emit** — so that the ATOM implementation issues of the epic can decide what to
reproduce, what to ignore, and what a maintainer still has to rule on. It changes no code, no
model and no migration. Everything below describes responses observed from the public production
system on **2026-12-17**; nothing describes MrMap behavior.

Sanitized captures live in `docs/fixtures/atom/`, each described in
`docs/fixtures/atom/provenance.json`. The 147 MB stress case is not checked in;
`scripts/gen_atom_stress_fixture.py` rebuilds it from the manifest in that directory.

## Method, and its limits

The legacy endpoint is
`https://www.geoportal.rlp.de/mapbender/php/mod_inspireDownloadFeed.php` (Mapbender 3 PHP, no
source available). Evidence was gathered with 49 bounded read-only requests — `curl` with
`--range` caps, `HEAD` where a body was not needed, one size-capped TIFF sample, no crawling, no
write requests, no credentials, no session reuse beyond the cookies the application set itself —
plus one bounded CSW enumeration of the publisher's catalogue (117 `GetRecords` requests, plus 36
capped feed reads — 12 for the per-variant verification, 24 for the path-spelling probes, see
[Catalogue-wide enumeration](#catalogue-wide-enumeration-published-vs-verified)). The
request scripts and the raw captures were kept outside the repository; only the derived fixtures
and their provenance record are checked in.

Two limits of this method must be read together with every statement below:

- **Range support on the legacy host is inconsistent.** Twenty bounded requests were answered
  correctly with `206` and `Content-Range` — including the feed generator's own selection feeds
  (e.g. `Content-Range: bytes 0-3327/3328`) and `opensearch-description-61681.xml`
  (`bytes 0-3316/3317`). But the two data feeds answered `200` with the whole body although
  `Range: bytes=0-524287` was sent, as did the ISO 19139 generators. Total unintended transfer
  was ~320 MB (147,074,363 B + 143,137,275 B + one 30,000,000 B TIFF sample). Those two
  bodies exist only in the capture directory and are deliberately **not** part of the repository.
- **"Productive use" here means "observable from the public system".** The legacy installation is
  not documented publicly and its database is not accessible. A variant can therefore be
  *evidenced as used*, *evidenced as broken*, or *unverified* — the last case is explicitly not
  "unused"; those variants are listed in [Open questions](#open-questions-for-maintainers).

## Reference dataset

All primary evidence uses one dataset because the epic names it:

| Identity slot | Value | Where observed |
| --- | --- | --- |
| legacy metadata UUID (feed `id` parameter) | `07e8a679-31b4-ae8c-eaee-6ac56ecb7439` | every feed URL, the feed `<id>`, `inspire_dls:spatial_dataset_identifier_code` |
| dataset title | `Hauskoordinaten` | feed `<title>`, entry `<title>`, `alt`/`title` of every section link |
| responsible body | `Landesamt für Vermessung und Geobasisinformationen` (LVermGeo, code `de.rp.vermkv`) | feed `<subtitle>` and `<author><name>`, `gmd:contact` in the ISO fixtures |
| WMS layer id (primary) | `61681`, tile layer name `Hintergrund`, `EPSG:25832` | `layerid=`, entry title `… im CRS EPSG:25832 und Format image/tiff`, tile URLs |
| WMS layer id (second grid of same dataset) | `61689` | `layerid=`, same shape, 143 MB |
| WFS feature type (protected sites example) | `wfsid=344`, `featuretypeid=1412`, `EPSG:3035` | the WFS fixtures and their `rel="related"` GetCapabilities link |
| ISO `fileIdentifier` of the download service document | `532e1e10-8518-0002-eaee-6ac56ecb7439` | `iso19139-atom-service-source-wmslayer-61681.xml` **and** `iso19139-geonetwork-stored-atom-service.xml` |
| GDI-DE registry namespace | `https://registry.gdi-de.org/id/de.rp.vermkv/` | `inspire_dls:spatial_dataset_identifier_namespace` in the feeds and in the OpenSearch `Query role="example"` |
| GDI-DE registry code of the dataset | `https://registry.gdi-de.org/id/de.rp.vermkv/07e8a679-31b4-ae8c-eaee-6ac56ecb7439` | `srv:operatesOn/@uuidref` in the ISO fixtures (namespace and code are stored separately in the feeds and in OpenSearch) |
| pointer to the source dataset record | `…/mapbender/php/mod_dataISOMetadata.php?outputFormat=iso19139&id=07e8a679-31b4-ae8c-eaee-6ac56ecb7439` | `srv:operatesOn/@xlink:href`, the `describedby` link of the working `wmslayer` feed |

The `532e1e10-…` identifier shares the tail `eaee-6ac56ecb7439` with the dataset UUID, and the
generated document and the record already stored in the legacy GeoNetwork carry the **same**
`fileIdentifier`: the legacy generator derives the document identifier of the feed from the
dataset identifier instead of minting a fresh UUID. That is the identity mapping ATOM-1 has to
carry forward, and it is the reason the document-vs-dataset distinction of
[`metadata-identity.md`](metadata-identity.md) matters here.

A second, WFS-backed dataset is used only where the WFS branch needs a resolvable example:
service `14bd842d-c9d4-64e1-68c8-f3007d004ae3` (*Inspire protected sites*), `wfsid=344`,
`featuretypeid=1412`, `EPSG:3035`, four GML result formats.

## Variants, as observed

`generateFrom` is validated against a fixed enumeration; the rejection message quotes it verbatim
(`feed-service-unknown-variant-error.txt`):

```
Parameter <b>GENERATEFROM</b> is not valid (wmslayer,dataurl,wfs,metadata,all,remotelist).<br/>
```

`type` is mandatory (`feed-service-missing-type-error.txt`):

```
<b>Mandatory parameter type is not set!</b><br>Please set type to <b>DATASET</b> or <b>SERVICE</b>
```

| `generateFrom` | `type` | HTTP | Response `Content-Type` | Bytes | Verdict |
| --- | --- | --- | --- | --- | --- |
| `wmslayer` (61681) | `DATASET` | 200 | `application/xhtml+xml; charset=UTF-8` | 147,074,363 | **in use** — the 246,068-link stress case |
| `wmslayer` (61689) | `DATASET` | 200 | `application/xhtml+xml; charset=UTF-8` | 143,137,275 | **in use** — second tile grid |
| `wmslayer` (61681) | `SERVICE` | 206 | `application/xhtml+xml; charset=UTF-8` | 3,328 | **in use** |
| `wmslayer` (61689) | `SERVICE` | 206 | `application/xhtml+xml; charset=UTF-8` | 3,328 | **in use** — same shape as 61681; it differs in the `layerid` carried by its `id`, `self`, `describedby` and `search` references |
| `wfs` (`wfsid=344`, protected sites) | `SERVICE` | 206 | `application/xhtml+xml; charset=UTF-8` | 3,533 | **in use** — `alternate`, `related`, `search`, two `describedby` |
| `wfs` (`wfsid=344`, protected sites) | `DATASET` | 206 | `application/xhtml+xml; charset=UTF-8` | 4,108 | **in use** — four GML format entries, no download link (below) |
| `wfs` (foreign `wfsid=344` on the Hauskoordinaten id) | `SERVICE` | 206 | `application/xhtml+xml; charset=UTF-8` | 3,104 | shape only — placeholder fields |
| `wfs` (foreign `wfsid=344` on the Hauskoordinaten id) | `DATASET` | 206 | `application/xhtml+xml; charset=UTF-8` | 1,580 | shape only — placeholder fields |
| `wfs` (no `wfsid`) | `SERVICE` | 206 | `text/html; charset=UTF-8` | 124 | error body — the `WFSID` message below |
| `dataurl` | `SERVICE` / `DATASET` | 206 | `application/xhtml+xml; charset=UTF-8` | 2,848 / 1,602 | **unverified** — placeholder fields |
| `metadata` | `SERVICE` / `DATASET` | 206 | `application/xhtml+xml; charset=UTF-8` | 2,936 / 1,688 | **unverified** — placeholder fields |
| `all` | `SERVICE` / `DATASET` | **HTTP/1.0 500** | `text/html; charset=UTF-8` | 0 | **broken** — empty body, all three request shapes |
| `remotelist` | `SERVICE` / `DATASET` | 206 | `text/html;charset=UTF-8` | 122 | **unverified** — refuses without a remote list |
| `nosuchvariant` | `SERVICE` | 206 | `text/html; charset=UTF-8` | 95 | the enumeration message above |
| (no parameters) | — | 206 | `text/html; charset=UTF-8` | 98 | the `type` message above |

**No response of the feed endpoint ever carried `application/atom+xml`.** Every feed body — the
tile-grid document included — arrived as `application/xhtml+xml; charset=UTF-8`. The ATOM media
type exists in this system only as a *declared* value: in the `type` attribute of the `rel="self"`
link and in the OpenSearch `rel="results"` template. The two discovery documents that do have a
dedicated media type are the OpenSearch description
(`application/opensearchdescription+xml; charset=UTF-8`) and the record the legacy catalogue serves
for the feed (`application/xml`, with
`Content-Disposition: inline; filename="532e1e10-8518-0002-eaee-6ac56ecb7439.xml"`); the feed's own
ISO 19139 generator `mod_inspireAtomFeedISOMetadata.php` answers `200` with
`application/xhtml+xml; charset=UTF-8` like the feeds do.

Verbatim degradation strings, as they appear in the checked-in error fixtures:

```
ATOM-Feed based on remote link list could not be generated, cause there is no available
information about the remote list!
```

`dataurl` and `metadata` are the reason the table distinguishes *shape* from *content*. Both
return a well-formed feed, but every descriptive slot falls back to a placeholder. At `DATASET`
level (`feed-dataset-dataurl.xml`, `feed-dataset-metadata.xml`):

```
<title>INSPIRE Datensatz Feed für Title of dataset cannot be found!</title>
<subtitle>INSPIRE Download Service von: UNKNOWN ORGANIZATION zur Bereitstellung des Datensatzes: Title of dataset cannot be found!</subtitle>
<link href="https://www.google.com/search?q=+spatial" rel="describedby" type="text/html"/>
<name>No responsible department found!</name>        <!-- metadata: <name>dummy organisation</name> -->
<rights></rights>                                    <!-- metadata: No information about conditions/fees found in original metadata -->
<title> im CRS  und Format </title>                  <!-- the entry -->
<georss:polygon>         </georss:polygon>
<category term="http://www.opengis.net/def/crs/EPSG/" label="EPSG/0/"/>
```

At `SERVICE` level the same two branches keep the feed structure but empty the identifier slots
(`feed-service-dataurl.xml`, `feed-service-metadata.xml`):

```
<inspire_dls:spatial_dataset_identifier_code></inspire_dls:spatial_dataset_identifier_code>
<inspire_dls:spatial_dataset_identifier_namespace>http://www.geoportal.rlp.de/registry/spatial/dataset/</inspire_dls:spatial_dataset_identifier_namespace>
<link href="…/mapbender/php/mod_dataISOMetadata.php?outputFormat=iso19139&amp;id=" rel="describedby" type="application/xml"/>
```

against the working `wmslayer` branch, which fills both with the registry values and points
`describedby` at the record (`feed-service-wmslayer-61681.xml`). Independently, the legacy metadata
endpoint that would resolve such a record refuses this dataset with a self-reference error
(`metadata-source-iso-recursion-error.txt`):

```
Recursion exception - metadata has self reference in mapbender database!
```

Consequence for the epic: **these two fixtures prove URL and element shape, they prove nothing
about productive content**, and they must not be used as an oracle.

## Catalogue-wide enumeration (published vs verified)

Everything above rests on URLs this inventory constructed itself. A constructed URL that answers
`206` proves the endpoint works; it does not prove the catalogue publishes such feeds or how many.
This section therefore enumerates the publisher's own catalogue through its public CSW and counts
the feed URLs its records actually carry.

**Interface** — `CSW 2.0.2 GetRecords`, HTTP `POST`, exactly one request shape for the whole walk
(it is stated once, in `REQUEST_SHAPE` of `scripts/atom_catalogue_inventory.py`, and written into
every evidence file the script produces, so the two cannot drift apart):

| Request part | Value |
| --- | --- |
| endpoint | `https://vocabulary.geoportal.rlp.de/geonetwork/srv/eng/csw` (GeoNetwork, `GetCapabilities` → `csw:GetCapabilities`) |
| `csw:Query typeNames` / `elementTypeNames` | `gmd:MD_Metadata` |
| `elementSetName` | `summary` — the summary set already carries `gmd:distributionInfo/gmd:transferOptions`, which is where the feed URLs live |
| `outputSchema` | `http://www.isotc211.org/2005/gmd` |
| `csw:Constraint version` | `1.1.0`, holding `ogc:PropertyIsLike` on `title` with `wildCard="*" singleChar="?" escapeChar="!"` and the literal `*INSPIRE Download Service*` |
| `resultType` / paging | `results`, `maxRecords` = page size, `startPosition` advanced by the returned `nextRecord` |

The filter bounds the walk to the publisher's own download-service record family instead of the
whole catalogue, which is what makes a complete walk affordable: at ~10.6 kB per record a full
enumeration of this population costs ~124 MB and 117 requests.

**Stop conditions and bounds** — the walk ends on the first of: the server reporting that this page
hands back the last matching record (`start + returned − 1 ≥ numberOfRecordsMatched`, which prints as
`all matching records handed back`), an empty page or a missing `nextRecord` when no total is
reported, a CSW `ServiceExceptionReport`, a failed request, `--max-pages` (default 200), or the byte
budget (default 200,000,000). The first two end the walk normally; any other one sets `truncated:
true` and records `stopCondition` plus the error, so partial coverage can never read as a census.
The progress counters are taken from the server's own numbers (`numberOfRecordsReturned`,
`nextRecord`, `numberOfRecordsMatched`), never from how many records the parser happened to pick up,
and a shortfall is reported as `recordsMatchedButNotReturned`. Asking one page too far is not
harmless here: this GeoNetwork answers an out-of-range `startPosition` with a `ServiceExceptionReport`
(`InvalidParameterValue`), which is exactly how a complete walk used to be misread as truncated.
Request pacing is 0.2 s between pages and the whole walk uses one user agent
(`mrmap-atom1-inventory/1.0 (issue #1886; read-only enumeration)`), no credentials, no cookies.

**Coverage, as measured on 2026-12-17** (`docs/fixtures/atom/catalogue-inventory.json`, produced by
`scripts/atom_catalogue_inventory.py fetch`; two independent runs produced the same link set,
`sha256PublishedLinks 7b5d0932…dae52e`):

| Measure | Value | Meaning |
| --- | --- | --- |
| `numberOfRecordsMatched` | 11,656 | what the catalogue reports for this filter |
| `recordsReturned` | 11,656 | records handed back over 117 pages (`stopCondition: all matching records handed back`, `truncated: false`, `errors: []`) |
| `recordsMatchedButNotReturned` | 0 | nothing the server counted was left out, so this run is a census of the filtered population |
| `recordsScanned` | 11,390 | returned records that carry at least one legacy feed URL |
| `recordsWithoutFeedLinks` | 266 | returned records whose summary carries no feed URL |
| `publishedLinks` | 11,389 | distinct feeds after deduplication, digest `7b5d0932747084e66e3b044dfa9dbeb90d0fa59fdae471c1142dd6b906dae52e` |
| transfer volume | 124,080,616 B in 117 requests | inside both bounds, which is what makes the completeness claim above possible |

**Deduplication key** — two publications are the same feed when their URLs are equal after
normalising to `scheme://host/path?sorted(query)` with parameter names and values lower-cased,
duplicate path slashes folded, `PHPSESSID` dropped and the fragment removed. Differences in
`layerid` / `wfsid` stay distinct, because those really are different feeds. The stored link list is
that canonical form, so every URL in it is requestable as written; the spellings as published survive
separately in the walk's `publishedPaths` and in `publishedPathVariants`. The path folding is a
measured decision, not a guess: the catalogue publishes the same generator under two spellings —

| published path | distinct feeds published under it |
| --- | --- |
| `/mapbender/php/mod_inspireDownloadFeed.php` | 10,957 |
| `/mapbender//php/mod_inspireDownloadFeed.php` (double slash) | 432 |

— and the host answers the two spellings identically. That is not asserted here, it is in the
evidence file: `fetch` samples feeds from each published spelling (up to `--verify` per variant) and
requests every spelling of that path family capped, storing the result in `pathFoldingProbes` —
12 sampled feeds, 24 capped requests, all `206`, all `application/xhtml+xml; charset=UTF-8`, all
`identicalBodies: true`. So the double slash is a typo in the metadata editor, not a second endpoint.
This is the only case where the key erases a difference; without it the same 432 feeds would be
counted twice whenever a record happens to publish both spellings.

**Published vs verified, per `generateFrom`** — published is counted from the catalogue; verified is
what this enumeration actually re-fetched, bounded:

| `generateFrom` | published feeds | published at `SERVICE` | published at `DATASET` | verified (`206` + feed root, 3 per variant) | spelling probe pairs (`identicalBodies`) |
| --- | --- | --- | --- | --- | --- |
| `wmslayer` | 10,905 | 10,905 | 0 | 3 of 3 | 3 |
| `wfs` | 375 | 375 | 0 | 3 of 3 | 3 |
| `metadata` | 57 | 57 | 0 | 3 of 3 | 3 |
| `dataurl` | 52 | 52 | 0 | 3 of 3 | 3 |

Verification is deliberately narrow: up to three distinct published links per variant, only
`type=SERVICE`, `Range: bytes=0-16383` requested and the response read capped at 64 KiB. All twelve
came back `206`, `application/xhtml+xml; charset=UTF-8`, with an `<feed>` root, 3,272–6,164 bytes
each, and are recorded with their URL, status, content type and bytes read in the evidence file.
`type=DATASET` is never (re)fetched here — neither in verification nor in the spelling probes —
because the host ignores `Range` on those and streams the whole 147 MB tile grid.
Note the fourth column is not a gap in the method but a fact about the catalogue: **among these
11,389 published feeds none is a `DATASET` feed** — the catalogue links the service-level documents
only, while the 147 MB dataset feeds are reachable solely by constructing the URL
([Variants, as observed](#variants-as-observed)). Whether that is by design is
[open question 9](#open-questions-for-maintainers).

**What this enumeration does not prove**, and must not be quoted as proving:

- It counts what is **published**, not what is **used**: no request log, no download statistics, no
  referring application was available.
- It is a census of the **download-service population**, not of the catalogue: the publisher holds
  55,134–55,135 records in total (unfiltered `GetRecords`, measured twice on the same day — the
  catalogue is live and its counts move), and the walk is bounded to the 11,656 whose title matches
  `*INSPIRE Download Service*`, which is the population ATOM-1 asks about. A feed published under a
  record with another title would not appear here.
- It sees only URLs present in the `summary` element set. Records whose feed links live in a deeper
  element set are counted as `recordsWithoutFeedLinks` (266), not as feed-less records.
- The catalogue's own search API narrows this question further. `csw:FullText` inside an
  `ogc:Filter` is rejected outright (`ows:ExceptionReport`, `NoApplicableCode`: the schema does not
  accept that element), `GetDomain` for `title` or `keyword` answers an **empty**
  `csw:GetDomainResponse` — so no value list can be pulled to define the population exactly — and
  the `CQL_TEXT` constraint language that `GetCapabilities` advertises is accepted but **ignored**:
  `title CONTAINS 'INSPIRE Download Service'` and `title LIKE 'INSPIRE Download Service%'` both
  answer the unfiltered total, which is worse than an error because it looks like a filtered result.
  The GeoNetwork-style `/srv/api/records` path answers `303` and then `400` on the redirected `GET`.
  `ogc:PropertyIsLike` is therefore the only filter this catalogue honours, and the walk above is
  the widest population it can be asked for in one request shape.
- Records behind a login are outside a CSW `GetRecords` response, so a variant that exists only in
  authenticated records stays unobserved rather than absent.

**Counting it yourself, offline** — no network needed, the shipped code recomputes every published
number from the checked-in evidence:

```
python3 scripts/atom_catalogue_inventory.py count \
  docs/fixtures/atom/catalogue-inventory.json                                # the whole walk
python3 scripts/atom_catalogue_inventory.py count \
  docs/fixtures/atom/csw-getrecords-download-service-sample.xml               # one saved response
python3 scripts/test_atom_catalogue_inventory.py                             # 68 checks, offline
```

`count` refuses to stay silent if the saved table does not follow from the saved link list — it
recomputes the per-variant counts and aborts with the disagreeing column instead of reprinting a
number the evidence does not support. It never rewrites the measurements of a run (pages, bytes,
coverage, stop condition, verification); those are observations, and only `fetch` produces them.

## Response semantics that a loader depends on

| Aspect | Observation | Fixture |
| --- | --- | --- |
| Feed content type | `application/xhtml+xml; charset=UTF-8` for **every** `SERVICE` and `DATASET` feed, the 147 MB tile-grid document included; `application/atom+xml` occurs only as a declared value (`type` of `rel="self"`, OpenSearch `rel="results"` template) | provenance records `feed_service_wmslayer_61681`, `dataset_wmslayer_61681` |
| OpenSearch description | `application/opensearchdescription+xml; charset=UTF-8`, answered `206` with `Content-Range: bytes 0-3316/3317` | `opensearch-description-61681.xml` |
| ISO 19139 of the feed | `mod_inspireAtomFeedISOMetadata.php` answers `application/xhtml+xml; charset=UTF-8` like the feeds; the copy stored in the legacy catalogue answers `application/xml` with `Content-Disposition: inline; filename="532e1e10-8518-0002-eaee-6ac56ecb7439.xml"` | `iso19139-atom-service-source-*.xml`, provenance `gn_accept_atom` |
| Redirects | **none**: no capture carries a `Location` header; the host answers directly | all 49 captures |
| Chunking / cache | feeds are `Transfer-Encoding: chunked` and `Cache-Control: no-store, no-cache, must-revalidate`, and set `PHPSESSID` on every response | header captures |
| Language | `xmlns:lang="de"`, `<Language>de</Language>`, `hreflang="de"` on every section link, German `<title>`/`<subtitle>`, tile titles `… - image/tiff - Teil n von 246068` | head/tail/sample fixtures |
| Error signalling | application errors come back as `200`/`206` with a short `text/html` fragment body — **not** as HTTP error codes. Only `all` produces a real `500`, with an empty body | the `*-error.txt` fixtures |
| OpenSearch operation templates | the description advertises `request=DescribeSpatialDataset` (`rel="describedby"`) and `request=GetSpatialDataset` twice (`type="image/tiff"` and `type="text/html"`), all on the same `mod_inspireDownloadFeed.php` URL with `getopensearch=true&OPENSEARCH=true` | `opensearch-description-61681.xml` |
| `GetCapabilities` | not offered by the feed endpoint at all; the only capabilities link in the evidence set is the WFS branch's `rel="related"` "Service implementing Direct Access operations" pointer to `wfs.php?INSPIRE=1&FEATURETYPE_ID=1412&request=GetCapabilities&VERSION=2.0.0&SERVICE=WFS` | `feed-service-wfs-example.xml` |

Extent provenance is worth its own line: the reference feed's `georss:polygon` is
`48.9 6 51 6 51 8.6 48.9 8.6 48.9 6`, i.e. a coarse box that does **not** match the ISO record's
`EX_GeographicBoundingBox` (`5.728136`/`9.284756`/`48.845311`/`50.956612`). The feed extent comes
from the legacy tiling extent, not from the metadata bbox, while each tile link carries a
per-tile `bbox="lat lon lat lon"` WGS 84 attribute computed from the tile corners.

## Consumers of the feeds

`mb_downloadFeedClient.php` is the legacy client page; it pre-fills the Hauskoordinaten feed URL
and ships a "Beispiel Feeds" menu of 14 feeds (`download-feed-client-page.html`). Four are
generated by this very endpoint, which is the clearest possible statement of which variants the
operators run:

| Example | Host | Variant |
| --- | --- | --- |
| Orthofotos Rheinland-Pfalz (WMS Datenquelle) | `www.geoportal.rlp.de` | `type=SERVICE&generateFrom=wmslayer&layerid=30694` on service `2b009ae4-aa3e-ff21-870b-49846d9561b2` |
| INSPIRE Protected Sites Rheinland-Pfalz (WFS Datenquelle) | `www.geoportal.rlp.de` | `type=SERVICE&generateFrom=wfs&wfsid=344` on service `14bd842d-c9d4-64e1-68c8-f3007d004ae3` |
| Bodenkarte Saarland (WFS Datenquelle) | `geoportal.saarland.de` | `type=SERVICE&generateFrom=wfs&wfsid=245` |
| Abflussgebiete HQ100 Hessen (WFS Datenquelle) | `www.geoportal.hessen.de` | `type=SERVICE&generateFrom=wfs&wfsid=264` |

The remaining ten are third-party INSPIRE download feeds (Niederösterreich, Ireland, Freiburg,
Destatis, BKG, Bayern, two Netherlands, Poland, Scotland). They matter differently: they are the
**input shape a MrMap loader must accept** — external ATOM files with their own enclosures and
language suffixes, e.g.
`https://www.geoportal.ie/geoportal/download/ProtectedSites_SPA/npws-inspire-protected-sites-special-protection-areas.atom.en.xml`
and `http://sg.geodatenzentrum.de/web_download/downloadservice.atom.xml`.

WMS tile URLs inside the reference feed point at a second host (`https://geo5.service24.rlp.de/wms/liegenschaften_rp.fcgi`),
so a loader that follows section links leaves the metadata host. One representative tile was
fetched as the acceptance criteria asked for (TG class 1 "at least one enclosure must be
retrievable"):

| Check | Result |
| --- | --- |
| `HEAD` on the first section link | `403`, `text/html; charset=iso-8859-1` — **HEAD is refused** |
| `GET` on the same URL, stopped after 30,000,000 bytes | `200`, `image/tiff`, `Transfer-Encoding: chunked`, 30,000,000 B transferred |
| Content actually TIFF | `file(1)`: `TIFF image data, little-endian, … height=5000 … PhotometricInterpretation=RGB, width=5000`, matching the feed's `WIDTH=5000&HEIGHT=5000&FORMAT=image/tiff` |
| Size of the full object | not observable — the chunked response carried no `Content-Length` and no `Content-Range` |

The TIFF itself is not checked in, and the probe result is recorded in `provenance.json` under
`additionalEvidence`.

## TG class 1 and GDI-DE mapping

Paraphrased requirements of the INSPIRE Download Services ATOM encoding (class 1 / mandatory),
against the reference fixtures. The clause-by-clause citation is ATOM-2's job; this table only
states what the legacy system demonstrably does, so that no ATOM issue re-investigates it.

| Requirement (paraphrase) | Legacy behavior | Evidence |
| --- | --- | --- |
| Feed served as ATOM with the ATOM media type | **no** — every feed body, `SERVICE` and `DATASET` alike, is served as `application/xhtml+xml; charset=UTF-8`, while the feed itself declares `type="application/atom+xml"` for its own `rel="self"` URL | `feed-service-wmslayer-61681.xml`, provenance `dataset_wmslayer_61681` |
| `atom:id`, `atom:title`, `atom:updated`, `atom:author/name` | present; `updated` is emitted twice (once at the feed, once at the entry); the capture held two instants seconds apart, normalised to one in the fixtures (see §7), and the cause of the difference is not observable from outside | head/tail fixtures |
| `atom:link rel="alternate"`/`"self"` | both present; `self` always carries `type="application/atom+xml" hreflang="de" title="Selbstreferenz"`, `alternate` carries the dataset title plus an empty `type` in the placeholder branches | head fixture, `feed-service-wmslayer-61681.xml` |
| `atom:link rel="enclosure"` with `type` | **absent in every observed feed.** The WMS branch exposes its tiles as `rel="section"` links with `type="image/tiff"` instead; the WFS branch offers its four GML result formats as four `<entry>` elements whose only content is a title naming the format — they carry **no `link` element at all**, so nothing is machine-readable downloadable from them | `feed-dataset-wmslayer-61681.sections.sample.xml`, `feed-dataset-wfs-example.xml` |
| `atom:link rel="describedby"` to the ISO record | present — but resolves to a placeholder URL when the metadata branch cannot resolve the record | `feed-dataset-dataurl.xml` |
| `atom:link rel="section"` for tiled downloads | present, 246,068 of them, with `hreflang`, `type` and a WGS 84 `bbox` | sections sample, generator |
| `inspire_dls:spatial_dataset_identifier_code` / `_namespace` | present and registry-shaped in the working branches; empty / `http://www.geoportal.rlp.de/registry/spatial/dataset/` in the placeholder branches | `feed-dataset-wmslayer-61681.*`, `feed-dataset-dataurl.xml` |
| `inspire_dls:language` | `de` throughout | head fixture, OpenSearch `<Language>` |
| `atom:category` for the CRS | `term="http://www.opengis.net/def/crs/EPSG/25832" label="EPSG/0/25832"` | tail fixture |
| `georss` geometry | `georss:polygon` per entry; empty in the placeholder branches | tail fixture |
| `atom:rights` | `NONE` for the Hauskoordinaten WMS branch, `license odbl Version 3.0` for the protected-sites WFS branch, a prose fallback or empty element in the placeholder branches | tail fixture, `feed-dataset-wfs-example.xml`, `feed-dataset-metadata.xml` |
| OpenSearch description document | present, with `inspire_dls:*` query parameters and a `Query role="example"` carrying the registry code | `opensearch-description-61681.xml` |
| ISO 19139 record for the download service itself | present, `fileIdentifier` derived from the dataset UUID | `iso19139-atom-service-source-wmslayer-61681.xml` |
| GDI-DE registry publication | the registry code/namespace is the GDI-DE pattern; the legacy catalogue additionally serves a record whose `fileIdentifier` equals the generated feed document's, as `532e1e10-8518-0002-eaee-6ac56ecb7439.xml` | `iso19139-geonetwork-stored-atom-service.xml` |
| GDI-DE test suite availability | **not assessable from this system**: the GDI-DE validation service is not reachable anonymously from here, and no TG test result for these feeds was obtainable. Must be requested from the GDI-DE/ZGG operator or reproduced with ETSATOM in ATOM-2 | — |

## Stress fixture: 246,068 section links without a 147 MB file

The single most important number of this issue: `layerid=61681` renders **246,068**
`<link rel="section">` elements inside **one** `<entry>` — a 454 × 542 tile grid, 1270/3 m tiles,
`EPSG:25832`, extent `280147.02912804 5420678.5222933 … 472340.36246137 5650125.1889599`, each
tile a 5000 × 5000 px `image/tiff` GetMap against `Hintergrund`. That is a loader memory and
timeout problem, not a metadata problem, and it must stay testable.

Checked in instead of the payload:

- `hauskoordinaten.sections.json` — the 455 column and 543 row edge strings **verbatim** from the
  production links, the link/title templates, the feed constants, the normalisations, and the
  pinned expected digest.
- `feed-dataset-wmslayer-61681.head.xml` / `.tail.xml` — the captured document head (through the
  opening `<entry>`) and tail.
- `feed-dataset-wmslayer-61681.sections.sample.xml` — first three and last three section links
  exactly as produced, including their `bbox` attribute, plus a comment marking the elision.

Regenerate and verify:

```
python3 scripts/gen_atom_stress_fixture.py --check
python3 scripts/gen_atom_stress_fixture.py --out /tmp/hauskoordinaten.atom.xml   # ~127 MB
python3 scripts/test_gen_atom_stress_fixture.py
```

`--check` rebuilds the document streaming and compares bytes and SHA-256 with the pinned manifest
value; the suite additionally verifies that the generated link sequence equals the captured
production links, that head, tail and timestamp pinning behave, that `--limit` bounds the output,
and that no fixture contains a production e-mail address.

Two disclosed deviations from the captured original, both recorded in the manifest:

- the per-link `bbox` attribute is **not** regenerated — it requires the legacy PROJ transformation;
  the real lines are in the sections sample. Consequently the regenerated document is 127,599,840 B
  against 147,074,363 B for the captured original (`expected.productionBytesWithBboxAttr`).
- both `<updated>` stamps are normalised to one instant (`2026-12-17T01:06:47+01:00`), because the
  captured pair differs by seconds and would make the digest unreviewable.

The generator is deterministic and offline: same manifest, same bytes. It is covered by
`scripts/test_gen_atom_stress_fixture.py`, which `scripts/check_repo_tooling.sh` picks up by glob.

## Sanitization

Fixtures are byte-faithful except for three normalisations, all recorded under `sanitization` in
`provenance.json`: every e-mail address is replaced by `contact@example.invalid`, CRLF
responses are stored as LF so that any checkout hashes to the recorded `sha256Fixture` — the
repository carries no `.gitattributes`, therefore the stored bytes are what a clone reads back —
and a response that ended in a blank line is stored with exactly one final newline, which is what
`git diff --check` in the pre-push whitespace gate requires. `sha256Captured` and `bytesCaptured`
keep describing the received body, so the difference against `sha256Fixture` is the normalisation.
`sanitized: true` names the files that were touched.
Public identifiers — UUIDs, layer ids, hosts, organisation names, registry codes — are kept
deliberately: they are public data and they are the subject of the inventory. Fixture file names
are ASCII; each record in `provenance.json` gives the probe, request URL, method, request headers,
requested and honoured `Range`, status, response content type, captured and fixture byte size and
SHA-256, and a note. The two 143 MB/147 MB bodies and the sample TIFF are named there as
`additionalEvidence` without being present.

## Fixture inventory

`docs/fixtures/atom/` holds 31 response fixtures plus `provenance.json`, grouped by role:

| Group | Files | Role |
| --- | --- | --- |
| Tiled reference feed | `feed-dataset-wmslayer-61681.head.xml`, `.tail.xml`, `.sections.sample.xml`, `hauskoordinaten.sections.json` | the 246,068-link stress case, rebuilt by the generator |
| Service-level feeds | `feed-service-wmslayer-61681.xml`, `feed-service-wmslayer-61689.xml` | the `SERVICE` shape, incl. `rel="search"` |
| WFS branch | `feed-service-wfs-example.xml`, `feed-dataset-wfs-example.xml`, `feed-dataset-wfs-foreign-wfsid.xml` | working pair plus the foreign-`wfsid` degradation |
| Placeholder branches | `feed-service-dataurl.xml`, `feed-dataset-dataurl.xml`, `feed-service-metadata.xml`, `feed-dataset-metadata.xml` | shape-only evidence, content-free |
| Broken / invalid input | `feed-service-all-empty-http500.txt`, `feed-dataset-all-empty-http500.txt`, `feed-dataset-all-61681-empty-http500.txt`, `feed-service-remotelist-error.txt`, `feed-dataset-remotelist-error.txt`, `feed-service-unknown-variant-error.txt`, `feed-service-missing-type-error.txt`, `feed-service-wfs-missing-wfsid-error.txt` | the negative cases, empty bodies included |
| Discovery documents | `opensearch-description-61681.xml` | OpenSearch description with the `inspire_dls` query templates |
| ISO 19139 | `iso19139-atom-service-source-wmslayer-61681.xml`, `iso19139-atom-service-source-wfs-example.xml`, `iso19139-geonetwork-stored-atom-service.xml` | the identity mapping |
| Consumer | `download-feed-client-page.html` | the legacy client page and its 14 example feeds |
| Metadata endpoint errors | `metadata-source-iso-recursion-error.txt`, `metadata-source-iso-invalid-outputformat-error.txt` | the access limitations below |
| Catalogue enumeration | `catalogue-inventory.json`, `csw-getrecords-download-service-sample.xml`, `csw-getcapabilities.xml` | the published-vs-verified counts and the CSW request shape they rest on, recomputed offline by `scripts/atom_catalogue_inventory.py count` |

## Production access limitations

What this inventory could **not** establish anonymously, so that no later issue mistakes silence
for absence:

- The ISO 19139 record **of the Hauskoordinaten dataset itself** is not retrievable:
  `mod_dataISOMetadata.php?outputFormat=iso19139&id=…` answers the self-reference recursion error,
  `outputFormat=xml100` answers `Parameter outputFormat is not set or valid (iso19139 | rdf | html).`,
  the GeoNetwork dataset record answers `404`, and `/srv/en/csw` `GetRecordById` answers `404`. The
  checked-in ISO fixtures are the *download service* documents plus the stored GeoNetwork source
  record of the ATOM service — not the dataset record.
- **No resolvable `wfsid` for Hauskoordinaten** was found: the legacy search interface behind
  `vocabulary.geoportal.rlp.de/geonetwork/srv/api/…` needs a POST JSON body (a `GET` answers `400`)
  and the dataset's own record is not exposed. The WFS branch is therefore evidenced with the
  protected-sites example published by the client page, not with the reference dataset.
- **Nothing behind a login was probed** — no credentials exist for this work — so records that
  require authentication, plausibly including `remotelist`, are unobserved rather than absent.
- **No TG/GDI-DE validation run** was possible from here, and the legacy endpoint has no upstream
  documentation beyond its own response bodies.
- Everything was observed from **one network location on one day**; the legacy system publishes no
  SLA and offers no test installation to compare against.

## Open questions for maintainers

These are flagged, **not** decided. Nothing in this issue implements or drops a variant.

1. **`all` returns HTTP 500 with an empty body** on both `SERVICE` and `DATASET`, reproduced four
   times. It is in the documented enumeration. Is it dead (drop from ATOM scope) or is a fix in
   scope for a later ATOM issue?
2. **`remotelist` cannot be reached anonymously** — the response says no remote list information is
   available. It may be configured for records that require login. Evidence of productive use is
   missing, absence is not proven.
3. **`dataurl` and `metadata` only ever produce placeholder content** in every reachable combination
   (`SERVICE` and `DATASET`, both dataset ids), and the `metadata` branch hits a self-reference
   recursion. Are they legacy leftovers? A loader must not rely on them, and ATOM-2 should not
   treat their output as an oracle.
4. **The one productive WFS feed offers nothing to download.** Its four entries name a GML format in
   the `<title>` and contain no `<link>` element, and no observed feed uses `rel="enclosure"` at all.
   Either the WFS branch is incomplete upstream, or a client is expected to reconstruct the GetFeature
   URL from the entry `id`. Which may MrMap assume?
5. **The tiled `DATASET` feed is served as `application/xhtml+xml`.** Any ATOM-side consumer that
   requires `application/atom+xml` would reject the very document the legacy system is best known
   for — and the legacy OpenSearch description contradicts it by announcing that same URL as
   `application/atom+xml`. Confirm whether the content type is to be reproduced or treated as a
   legacy defect.
6. **Application errors are signalled with `200`/`206` bodies**, not HTTP error codes. Deciding how
   MrMap reports equivalent failures is an API decision, not an inventory finding.
7. **Extent provenance** (feed polygon vs ISO bbox vs per-tile `bbox`) needs one authoritative rule
   before any extent is persisted — see the mismatch documented above.
8. **GDI-DE/TG validation results** for these feeds are not obtainable from here; somebody with
   access has to supply them or ATOM-2 has to run ETSATOM itself.
9. **The catalogue publishes no `DATASET` feed at all.** Across 11,389 distinct published feeds from
   the CSW enumeration not one carries `type=DATASET` — the records link the service-level documents
   only, and the 147 MB dataset feeds exist solely as URLs a client constructs by switching `type`.
   Is constructing that URL the intended integration point (then ATOM has to derive it, and the
   inventory's `SERVICE` rows are the only catalogue-facing contract), or are dataset-level links
   supposed to be published in the metadata and are missing upstream?

## Reproducing the evidence

Every checked-in fact traces back to the probe manifest, and each fixture's `provenance.json`
entry names the exact URL and request. To re-run a single observation (read-only, bounded):

```
curl -sS --range 0-524287 \
  'https://www.geoportal.rlp.de/mapbender/php/mod_inspireDownloadFeed.php?id=07e8a679-31b4-ae8c-eaee-6ac56ecb7439&type=SERVICE&generateFrom=wmslayer&layerid=61681'
curl -sS 'https://www.geoportal.rlp.de/mapbender/php/mod_inspireDownloadFeed.php?id=07e8a679-31b4-ae8c-eaee-6ac56ecb7439&type=SERVICE&generateFrom=wmslayer&layerid=61681&getopensearch=true'
curl -sS -o /dev/null -w '%{http_code} %{content_type} %{size_download}\n' \
  'https://www.geoportal.rlp.de/mapbender/plugins/mb_downloadFeedClient.php?url=https%3A%2F%2Fwww.geoportal.rlp.de%2Fmapbender%2Fphp%2Fmod_inspireDownloadFeed.php%3Fid%3D07e8a679-31b4-ae8c-eaee-6ac56ecb7439%26type%3DSERVICE%26generateFrom%3Dwmslayer%26layerid%3D61681'
```

Do **not** re-request `type=DATASET&generateFrom=wmslayer` without a hard cap: the server ignores
`Range` there and transfers the whole feed.

The catalogue enumeration is reproducible the same way, and is the only part of this inventory that
needs the catalogue at all:

```
python3 scripts/atom_catalogue_inventory.py fetch \
  --out /tmp/catalogue-inventory.json --verify 3      # ~117 CSW requests, ~124 MB, inside the caps
```

It writes the same evidence file that is checked in, so a re-run is comparable field by field; the
published counts come out of that file, never out of a hand-edited table. `--page-size`,
`--max-pages`, `--byte-budget` and `--delay` are the bounds, and `--verify K` is the only thing that
touches the legacy host: it reads capped `type=SERVICE` feeds for the verification and samples K
feeds per published path spelling for `pathFoldingProbes`, never a `DATASET` feed (see
[Catalogue-wide enumeration](#catalogue-wide-enumeration-published-vs-verified)). Counting does not
need the network:

```
python3 scripts/atom_catalogue_inventory.py count docs/fixtures/atom/catalogue-inventory.json
python3 scripts/test_atom_catalogue_inventory.py
```

## Related documents

- [`metadata-identity.md`](metadata-identity.md) — document identity vs dataset identity, which the
  derived `fileIdentifier` above depends on.
- [`live-service-previews.md`](live-service-previews.md) — how MrMap already proxies external
  services, the closest existing analogue to a feed loader.
- [`ows-context.md`](ows-context.md) / [`ows-context-interoperability.md`](ows-context-interoperability.md)
  — the map-context layer a download feed is not part of, but which owns the "extent" question.
