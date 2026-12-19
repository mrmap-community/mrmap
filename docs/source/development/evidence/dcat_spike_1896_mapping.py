# SPDX-FileCopyrightText: 2026 mrmap <mrmap@planetonde.be>
#
# SPDX-License-Identifier: MIT
"""Semantic DCAT-AP mapping spike for issue #1896 (DCAT-1, epic #1895).

What this spike measures
------------------------
The presence-inventory spike ``dcat_spike_1896.py`` only counted XPath hits in
ISO documents. Review 6397442138 on PR #2016 demanded a *semantic* comparison:
build real RDF with rdflib and compare the resulting graphs and their SHACL
validation. This script does that in three paired layers:

1. **Reference oracle** - SEMIC's own ``iso-19139-to-dcat-ap.xsl`` executed
   with SaxonC (``saxonche``, the same library SEMIC's ``tests/run_tests.py``
   pins) against every MrMap dataset fixture and against SEMIC's own
   ``basic_dataset`` test case. The control case must be graph-isomorphic to
   upstream's ``expected_output.ttl`` (rdflib ``compare.isomorphic``), which
   proves the harness before any MrMap-side number is trusted.
2. **Model-driven graph** - each fixture is read through the *authoritative*
   XPaths of ``registry/mappers/configs/dataset.py`` (imported, not copied),
   producing exactly the field values MrMap would persist. Those model values
   are then encoded to DCAT-AP Turtle with mapping rules independently encoded
   from SEMIC's ``Mappings.md`` (rule ids cited inline). Comparing layer 1 and
   layer 2 per fixture answers: *can everything SEMIC would publish be derived
   from what the MrMap model actually stores?*
3. **SHACL gate probe** - both graphs are validated with pySHACL against the
   candidate shape sets (SEMICeu/dcat-ap_shacl 2.x executable set; the
   published DCAT-AP 3.0.1 release TTLs; the DCAT-AP.de v3.0 override set),
   recording conformance, violation counts and whether each candidate is
   executable at all.

Toolchain evidence
------------------
The script also measures the XSLT-processor requirement: it scans the SEMIC
stylesheet for XSLT 2.0/3.0 constructs and attempts to compile it with
libxslt (via lxml), recording the real error. This is measured evidence for
the "needs a Saxon-class XSLT 2.0+ processor" claim, not an assertion.

Reproduce
---------
    python3 -m venv /tmp/dcat-spike-venv
    /tmp/dcat-spike-venv/bin/pip install rdflib==7.6.0 pyshacl==0.40.2 \
        saxonche==13.1.1 lxml
    /tmp/dcat-spike-venv/bin/python \
        docs/source/development/evidence/dcat_spike_1896_mapping.py \
        [--repo ROOT] [--cache DIR] [--out FILE]

All upstream artifacts are fetched by pinned commit and verified against
sha256 (see ``UPSTREAM``); they are cached, never committed (SEMIC XSLT is
EUPL-1.2, shapes are CC-BY - only this script, its JSON output and generated
graphs are evidence in this repository).
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path

# ---------------------------------------------------------------------------
# upstream pins (verified with sha256sum on 2026-12-17)
# ---------------------------------------------------------------------------

COMMIT_ISO = "affe07b60ce263362c66f3879ce45b8d77189574"  # 2026-11-17
COMMIT_DCATAP = "4470b8ea907b7eb9ec55ab22befd1ecd2210ff32"  # 2026-06-16
COMMIT_DEVAL = "c93d3ea83c78a5ec4b9a8fe4cfab81fde9270faf"  # 2026-10-06
COMMIT_SHACL2 = "07a19dde14ca162a8396172538dc7dbc00aab07e"  # 2021-03-16 (stale repo)

RAW = "https://raw.githubusercontent.com/{repo}/{sha}/{path}"

UPSTREAM: dict[str, dict] = {
    "semic_xsl": {
        "repo": "SEMICeu/iso-19139-to-dcat-ap", "sha": COMMIT_ISO,
        "path": "iso-19139-to-dcat-ap.xsl",
        "sha256": "c146e19b700761dcd1e95471dd737e3602124e999f5dc6d0e4577c59d9879d7c",
        "license": "EUPL-1.2",
    },
    "semic_run_tests": {
        "repo": "SEMICeu/iso-19139-to-dcat-ap", "sha": COMMIT_ISO,
        "path": "tests/run_tests.py",
        "sha256": "5aeeddf97bdd968e66c1325ace7f443005184f71ffe5b6ab03f6d3717153892e",
    },
    "semic_basic_input": {
        "repo": "SEMICeu/iso-19139-to-dcat-ap", "sha": COMMIT_ISO,
        "path": "tests/test-cases/basic_dataset/input.xml",
        "sha256": "e3da1840368c426297dc1bdf22432200de66ccf55d29053150da95758f838731",
    },
    "semic_basic_expected": {
        "repo": "SEMICeu/iso-19139-to-dcat-ap", "sha": COMMIT_ISO,
        "path": "tests/test-cases/basic_dataset/expected_output.ttl",
        "sha256": "e08f6f6dc48645b64afca40c578a20c9c01fb5f0c36b2e614bf0686eaa65b86e",
    },
    "semic_basic_config": {
        "repo": "SEMICeu/iso-19139-to-dcat-ap", "sha": COMMIT_ISO,
        "path": "tests/test-cases/basic_dataset/config.json",
        "sha256": "aab8d560bd0e95cbd7186e4a5c44a95bded118f132377b39e6f0a2b91d80202a",
    },
    "align_iso_insprise": {
        "repo": "SEMICeu/iso-19139-to-dcat-ap", "sha": COMMIT_ISO,
        "path": "alignments/iso-topic-categories-to-inspire-themes.rdf",
        "sha256": "0ce082a11ecb70edf2e866c9b2a1e7e3f5eae9f0dc076a1e593a663f8a111cfb",
    },
    "align_inspire_mdr": {
        "repo": "SEMICeu/iso-19139-to-dcat-ap", "sha": COMMIT_ISO,
        "path": "alignments/inspire-themes-to-mdr-data-themes.rdf",
        "sha256": "859fc77ea0dee30f08faeccb9a00612f1afbd8a4b0dd64554ff142dd5180d244",
    },
    "shacl_dcatap2_exec": {
        "repo": "SEMICeu/dcat-ap_shacl", "sha": COMMIT_SHACL2,
        "path": "dev/xslt/dcat-ap.shacl.rdf",
        "sha256": "c6fe296f8102fe0332300b01362c2a1c85a4ebbf1d601a949c5b484e990d5a20",
        "note": "only fully executable SHACL set found (78 PropertyShapes); "
                "repo is stale (last push 2021) -> DCAT-AP 2.x era",
    },
    "shacl_dcatap301": {
        "repo": "SEMICeu/DCAT-AP", "sha": COMMIT_DCATAP,
        "path": "releases/3.0.1/shacl/dcat-ap-SHACL.ttl",
        "sha256": "990d3e42721de6a4be8cc338a7171559f195e62dea89c0b56531356b78cc026f",
    },
    "shacl_dcatap301_ranges": {
        "repo": "SEMICeu/DCAT-AP", "sha": COMMIT_DCATAP,
        "path": "releases/3.0.1/shacl/ranges.ttl",
        "sha256": "a6eed0fae8d0f5ca977fe2098ca12081ac60b0efe1ddce802d5c08e49505ebcc",
    },
    "shacl_de30": {
        "repo": "GovDataOfficial/DCAT-AP.de-SHACL-Validation", "sha": COMMIT_DEVAL,
        "path": "validator/resources/v3.0/shapes/dcat-ap-SHACL-DE.ttl",
        "sha256": "f37caba134234963a0555b05ae84c26163b5493a366b154a2b5688320d67f7a0",
    },
    "shacl_de30_imports": {
        "repo": "GovDataOfficial/DCAT-AP.de-SHACL-Validation", "sha": COMMIT_DEVAL,
        "path": "validator/resources/v3.0/shapes/dcat-ap-de-imports.ttl",
        "sha256": "83a171feda8438e9661445ae167a70a7318422a99ba2294c0829a00abcb9e77c",
    },
}

# same parameters SEMIC's basic_dataset config.json requests; "extended" is
# also the profile their documentation presents as the full mapping
SEMIC_PARAMS = {
    "profile": "extended",
    "CoupledResourceLookup": "disabled",
    "include-deprecated": "no",
}

# ---------------------------------------------------------------------------
# fetching
# ---------------------------------------------------------------------------


def fetch(key: str, cache: Path) -> Path:
    art = UPSTREAM[key]
    target = cache / key / Path(art["path"]).name
    if target.exists():
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        if digest == art["sha256"]:
            return target
        target.unlink()
    target.parent.mkdir(parents=True, exist_ok=True)
    url = RAW.format(**art)
    with urllib.request.urlopen(url, timeout=60) as response:  # noqa: S310 (pinned https hosts)
        data = response.read()
    digest = hashlib.sha256(data).hexdigest()
    if digest != art["sha256"]:
        raise RuntimeError(f"sha256 mismatch for {key}: {digest} != {art['sha256']}")
    target.write_bytes(data)
    return target


# ---------------------------------------------------------------------------
# layer 1: SEMIC oracle (real Saxon, real XSLT)
# ---------------------------------------------------------------------------


def semic_oracle(xsl: Path, xml: Path) -> "rdflib.Graph | None":
    from saxonche import PySaxonProcessor

    with PySaxonProcessor() as proc:
        xslt = proc.new_xslt30_processor()
        executable = xslt.compile_stylesheet(stylesheet_file=str(xsl))
        for k, v in SEMIC_PARAMS.items():
            executable.set_parameter(k, proc.make_string_value(v))
        out = executable.transform_to_string(source_file=str(xml))
    if not out or not out.strip():
        return None
    from rdflib import Graph

    graph = Graph()
    graph.parse(data=out, format="xml")
    return graph


def xslt_processor_evidence(xsl: Path) -> dict:
    """Measured evidence for the XSLT-processor requirement (no assertion)."""
    text = xsl.read_text(encoding="utf-8", errors="replace")
    features = {
        "xsl_version_attribute": sorted(set(re.findall(
            r'<xsl:(?:stylesheet|transform)\b[^>]*?version="([^"]+)"',
            text, flags=re.S))),
        "xsl_sequence": text.count("xsl:sequence"),
        "matches_function": text.count("matches("),
        "string_join_function": text.count("string-join("),
        "as_attribute": text.count('as="'),
    }
    from lxml import etree

    libxslt = {}
    try:
        etree.XSLT(etree.parse(str(xsl)))
        libxslt["compile"] = "success"
    except Exception as exc:  # lxml raises XSLTCompileError/ETError
        libxslt["compile"] = "failure"
        libxslt["error"] = str(exc).strip().splitlines()[0][:300]
    return {"xslt_features": features, "libxslt": libxslt}


# ---------------------------------------------------------------------------
# layer 2: model view through the authoritative mapper XPaths
# ---------------------------------------------------------------------------


def load_mapper_config(repo: Path):
    backend = repo / "backend"
    if str(backend) not in sys.path:
        sys.path.insert(0, str(backend))
    from registry.mappers.configs.dataset import XPATH_MAP

    return XPATH_MAP[("ISO", "dataset")]


def _values(node, expr: str) -> list[str]:
    """Evaluate one mapper XPath the way the XmlMapper traversal would:
    element steps yield text content, ``@attr`` steps yield the attribute."""
    from lxml import etree

    result = node.xpath(expr, namespaces=NSMAP)
    if isinstance(result, str):
        return [result] if result.strip() else []
    if isinstance(result, list):
        out = []
        for item in result:
            if isinstance(item, str):
                out.append(item)
            elif isinstance(item, etree._Element):
                text = "".join(item.itertext()).strip()
                if text:
                    out.append(text)
        return out
    return [str(result)] if result is not None else []


NSMAP: dict[str, str] = {}


def model_view(root, cfg: dict) -> dict:
    """Extract, with the mapper's own XPaths, exactly the values the MrMap
    model would persist for one dataset record (stringified). `root` is the
    gmd:MD_Metadata (or profile variant, e.g. Swiss CHE_MD_Metadata) node the
    mapper would use as record root; the config's field XPaths are relative
    to it."""
    global NSMAP
    NSMAP = cfg["_namespaces"]
    base = cfg["dataset"]
    fields = base["fields"]

    def text_of(name: str) -> list[str]:
        spec = fields[name]
        exprs = spec["_inputs"] if isinstance(spec, dict) else (spec,)
        vals: list[str] = []
        for expr in exprs:
            vals.extend(_values(root, expr))
        return vals

    def collection(name: str) -> list[dict]:
        spec = fields[name]
        bases = [spec["_base_xpath"]] + list(spec.get("_fallback_xpaths", ()))
        for bxpath in bases:
            nodes = root.xpath(bxpath, namespaces=NSMAP)
            if nodes:
                rows = []
                for node in nodes:
                    row = {}
                    for fname, fexpr in spec["fields"].items():
                        if isinstance(fexpr, dict):
                            exprs = fexpr["_inputs"]
                        else:
                            exprs = (fexpr,)
                        if exprs == ("./.",):
                            # the collection node itself carries the value
                            text = "".join(node.itertext()).strip()
                            if text:
                                row[fname] = [text]
                            continue
                        vals: list[str] = []
                        for expr in exprs:
                            vals.extend(_values(node, expr))
                        if vals:
                            row[fname] = vals
                    rows.append(row)
                return rows
        return []

    view: dict = {
        "title": text_of("title"),
        "abstract": text_of("abstract"),
        "file_identifier": text_of("file_identifier"),
        "code": text_of("code"),
        "access_constraints": text_of("access_constraints"),
        "update_frequency_code": text_of("update_frequency_code"),
        "keywords": [r["keyword"][0] for r in collection("keywords") if "keyword" in r],
        "languages": [r["value"][0] for r in collection("languages") if "value" in r],
        "dataset_contact": collection("dataset_contact"),
        "metadata_contact": collection("metadata_contact"),
        "online_links": collection("online_links"),
        "distributor_online_links": collection("distributor_online_links"),
    }
    # categories: plain-text lookup rows (MD_TopicCategoryCode textContent)
    view["categories"] = []
    for node in root.xpath(
        fields["categories"]["_base_xpath"], namespaces=NSMAP
    ):
        text = "".join(node.itertext()).strip()
        if text:
            view["categories"].append(text)
    # time extents: gml begin/end positions below the temporal extent element
    view["time_extents"] = []
    for node in root.xpath(fields["time_extents"]["_base_xpath"], namespaces=NSMAP):
        begins = [b for b in _values(node, ".//*[local-name()='beginPosition']") if b]
        ends = [e for e in _values(node, ".//*[local-name()='endPosition']") if e]
        if not begins:
            # TimeGrid encoding: the ordered timePosition list bounds the extent
            positions = _values(node, ".//*[local-name()='timePosition']")
            if positions:
                begins, ends = [positions[0]], [positions[-1]]
        if begins:
            view["time_extents"].append({"begin": begins[0], "end": (ends or [""])[0]})
    # bounding: geographic bounding box corners (the model stores these as a
    # GEOS multipolygon, model-side serialization = GeoJSON)
    view["bounding_boxes"] = []
    for node in root.xpath(
        fields["bounding_geometry"]["_inputs"][0], namespaces=NSMAP
    ):
        def corner(name: str) -> str | None:
            vals = _values(node, f".//*[local-name()='{name}']")
            return vals[0] if vals else None

        box = {k: corner(k) for k in (
            "westBoundLongitude", "eastBoundLongitude",
            "southBoundLatitude", "northBoundLatitude")}
        if all(box.values()):
            view["bounding_boxes"].append(box)
    return view


# ---------------------------------------------------------------------------
# layer 2b: model -> DCAT-AP Turtle (rules independently encoded from
# SEMIC Mappings.md at pinned commit; rule sources cited per block)
# ---------------------------------------------------------------------------


def theme_crosswalk(align1: Path, align2: Path) -> dict:
    """Compose the two pinned SKOS alignment files:
    ISO TopicCategory -> INSPIRE theme -> MDR data-theme."""
    from rdflib import Graph, Namespace, SKOS

    INSPIRE = "http://inspire.ec.europa.eu/metadata-codelist/TopicCategory/"
    g1, g2 = Graph(), Graph()
    g1.parse(align1, format="xml")
    g2.parse(align2, format="xml")
    inspire_to_mdr: dict[str, set[str]] = {}
    for s, o in g2.subject_objects(SKOS.broadMatch):
        inspire_to_mdr.setdefault(str(s), set()).add(str(o))
    crosswalk: dict[str, set[str]] = {}
    for s, o in g1.subject_objects(SKOS.narrowMatch | SKOS.closeMatch):
        if not str(s).startswith(INSPIRE):
            continue
        for mdr in inspire_to_mdr.get(str(o), ()):
            crosswalk.setdefault(str(s).removeprefix(INSPIRE), set()).add(mdr)
    return {k: sorted(v) for k, v in crosswalk.items()}


def encode_model_dcat(view: dict, fixture: str, crosswalk: dict) -> "rdflib.Graph":
    from rdflib import BNode, Graph, Literal, Namespace, RDF, URIRef
    from rdflib.namespace import DCTERMS, RDFS, SKOS, XSD

    DCAT = Namespace("http://www.w3.org/ns/dcat#")
    VCARD = Namespace("http://www.w3.org/2006/vcard/ns#")
    ADMS = Namespace("http://www.w3.org/ns/adms#")
    LOCN = Namespace("http://www.w3.org/ns/locn#")
    GEO = Namespace("http://www.opengis.net/ont/geosparql#")
    MDR_LANG = Namespace("http://publications.europa.eu/resource/authority/language/")
    MDR_FREQ = Namespace("http://publications.europa.eu/resource/authority/frequency/")

    g = Graph()
    dataset = URIRef(f"urn:mrmap-spike:{fixture}")
    g.add((dataset, RDF.type, DCAT.Dataset))

    # Mappings.md 3.3: gmd:citation title -> dcterms:title. The model stores no
    # language, so the literal goes out WITHOUT @lang - measured gap.
    for title in view["title"]:
        g.add((dataset, DCTERMS.title, Literal(title)))
    # Mappings.md 3.3: abstract -> dcterms:description (same lang gap)
    for abstract in view["abstract"]:
        g.add((dataset, DCTERMS.description, Literal(abstract)))
    # Mappings.md 3.3: citation identifier code -> dcterms:identifier
    for code in view["code"]:
        g.add((dataset, DCTERMS.identifier, Literal(code)))
    # Mappings.md 3.3: fileIdentifier -> adms:identifier (schemaAgency DDI)
    for fid in view["file_identifier"]:
        node = BNode()
        g.add((dataset, ADMS.identifier, node))
        g.add((node, RDF.type, ADMS.Identifier))
        g.add((node, SKOS.notation, Literal(fid)))

    # Mappings.md 3.6: descriptiveKeywords -> skos:Concept + dcat:theme
    # (dcterms:subject split needs Keyword.keyword_typ - set outside the
    # mapper, flagged as an open policy point in the decision record)
    for keyword in view["keywords"]:
        concept = URIRef("urn:mrmap-spike:keyword:"
                         + urllib.parse.quote(keyword.strip().lower()))
        g.add((dataset, DCAT.theme, concept))
        g.add((concept, RDF.type, SKOS.Concept))
        g.add((concept, SKOS.prefLabel, Literal(keyword)))
    # Mappings.md 3.3: topicCategory -> dcat:theme via the pinned
    # ISO->INSPIRE->MDR alignment composition (SEMIC alignments/ folder)
    for category in view["categories"]:
        for mdr in crosswalk.get(category.strip(), ()):
            g.add((dataset, DCAT.theme, URIRef(mdr)))

    # Mappings.md 3.3: language LanguageCode -> dcterms:Language (MDR URI)
    for language in view["languages"]:
        g.add((dataset, DCTERMS.language, MDR_LANG[language.strip().upper()]))
    # Mappings.md 3.3: maintenanceAndUpdateFrequency -> dcterms:frequency
    for frequency in view["update_frequency_code"]:
        g.add((dataset, DCTERMS.accrualPeriodicity,
               MDR_FREQ[frequency.strip().upper()]))
    # Mappings.md 3.5: otherConstraints (via accessConstraints=otherRestrictions)
    # -> dcterms:accessRights (literal form; vocabulary URIs would need the
    # access-right codelist, which the model does not store - measured gap)
    for constraint in view["access_constraints"]:
        g.add((dataset, DCTERMS.accessRights, Literal(constraint)))

    # Mappings.md 3.4: pointOfContact CI_ResponsibleParty -> dcat:contactPoint
    for contact in view["dataset_contact"]:
        org = BNode()
        g.add((dataset, DCAT.contactPoint, org))
        g.add((org, RDF.type, VCARD.Organization))
        name = (contact.get("name") or contact.get("person_name") or [""])[0]
        if name:
            g.add((org, VCARD.fn, Literal(name)))
        for email in contact.get("email", ()):
            g.add((org, VCARD.hasEmail, URIRef("mailto:" + email.strip())))

    # Mappings.md 3.8: extent temporalElement -> dcterms:temporal PeriodOfTime
    # with dcat:startDate/endDate
    for extent in view["time_extents"]:
        period = BNode()
        g.add((dataset, DCTERMS.temporal, period))
        g.add((period, RDF.type, DCTERMS.PeriodOfTime))
        if extent["begin"]:
            g.add((period, DCAT.startDate, Literal(extent["begin"][:10], datatype=XSD.date)))
        if extent["end"]:
            g.add((period, DCAT.endDate, Literal(extent["end"][:10], datatype=XSD.date)))
    # Mappings.md 3.8: geographicBoundingBox -> dcterms:spatial locn:geometry
    # GeoJSON (model stores GEOS geometry, serializable the same way)
    for box in view["bounding_boxes"]:
        location = BNode()
        g.add((dataset, DCTERMS.spatial, location))
        g.add((location, RDF.type, DCTERMS.Location))
        w, e = float(box["westBoundLongitude"]), float(box["eastBoundLongitude"])
        s, n = float(box["southBoundLatitude"]), float(box["northBoundLatitude"])
        geojson = json.dumps({
            "type": "Feature",
            "geometry": {"type": "Polygon", "coordinates": [[
                [w, s], [w, n], [e, n], [e, s], [w, s]]]},
        }, separators=(",", ":"))
        g.add((location, LOCN.geometry, Literal(geojson, datatype=GEO.asGeoJSON)))

    # Mappings.md 3.10: onLine CI_OnlineResource -> dcat:Distribution
    # (accessURL always; downloadURL additionally for function=download)
    for source in ("online_links", "distributor_online_links"):
        for link in view[source]:
            linkages = [u.strip() for u in link.get("linkage", ()) if u.strip()]
            if not linkages:
                continue
            distribution = BNode()
            g.add((dataset, DCAT.distribution, distribution))
            g.add((distribution, RDF.type, DCAT.Distribution))
            g.add((distribution, DCAT.accessURL, URIRef(linkages[0])))
            functions = [f.lower() for f in link.get("function", ())]
            if any(f == "download" for f in functions):
                g.add((distribution, DCAT.downloadURL, URIRef(linkages[0])))
            for name in link.get("name", ()):
                g.add((distribution, DCTERMS.title, Literal(name)))
            for description in link.get("description", ()):
                g.add((distribution, DCTERMS.description, Literal(description)))
    return g


# ---------------------------------------------------------------------------
# comparison + SHACL probe
# ---------------------------------------------------------------------------


def dataset_focus(graph):
    from rdflib import RDF, URIRef
    from rdflib.namespace import DCTERMS

    DCAT_URI = "http://www.w3.org/ns/dcat#Dataset"
    for subject in graph.subjects(RDF.type, URIRef(DCAT_URI)):
        return subject
    return None


def _norm(value) -> str:
    return " ".join(str(value).split())


def _norm_obj(graph, term, _seen=None) -> str:
    """Canonical string for a graph value; blank nodes are expanded into
    their (recursively canonicalized) subgraph so value comparison across
    graphs is meaningful and not just a label mismatch."""
    from rdflib import BNode

    if not isinstance(term, BNode):
        return _norm(term)
    seen = _seen or set()
    if term in seen:
        return "bnode:cycle"
    seen = seen | {term}
    parts = sorted(
        f"{_local(pr)}={_norm_obj(graph, ob, seen)}"
        for _, pr, ob in graph.triples((term, None, None)))
    return "bnode[" + ";".join(parts) + "]"


def _local(predicate) -> str:
    return str(predicate).split("#")[-1].split("/")[-1]


def compare_graphs(oracle, model) -> dict:
    from rdflib import RDF, URIRef

    focus_o = dataset_focus(oracle) if oracle is not None else None
    focus_m = dataset_focus(model)
    result: dict = {"oracle_dataset": str(focus_o) if focus_o else None,
                    "model_dataset": str(focus_m) if focus_m else None}
    if focus_o is None or focus_m is None:
        # measured: the repo "dataset" fixtures except dataset.xml declare
        # hierarchyLevel MD_ScopeCode/@codeListValue="application"; SEMIC's
        # extended profile then emits no dcat:Dataset at all. Record the type
        # histogram as evidence instead of only an error string.
        from collections import Counter

        result["error"] = "dcat:Dataset subject missing in " + (
            "oracle" if focus_o is None else "model") + " graph"
        for label, graph in (("oracle", oracle), ("model", model)):
            if graph is not None:
                result[label + "_rdf_types"] = dict(Counter(
                    str(o) for _, _, o in graph.triples((None, RDF.type, None))))
        return result

    def props(graph, focus):
        out: dict[str, set[str]] = {}
        for _, p, o in graph.triples((focus, None, None)):
            out.setdefault(_local(p), set()).add(_norm_obj(graph, o))
        return out

    props_o, props_m = props(oracle, focus_o), props(model, focus_m)
    shared = sorted(set(props_o) & set(props_m))
    result["predicates"] = {
        "oracle_only": sorted(set(props_o) - set(props_m)),
        "model_only": sorted(set(props_m) - set(props_o)),
        "shared": shared,
    }
    # value agreement on shared predicates: language tags of the oracle are
    # dropped for the comparison (the model cannot carry them - measured gap,
    # counted separately)
    mismatches = {}
    for predicate in shared:
        values_o = {_norm(v) for v in props_o[predicate]}
        values_m = {_norm(v) for v in props_m[predicate]}
        if values_o != values_m:
            mismatches[predicate] = {
                "oracle_values_sample": sorted(values_o)[:3],
                "model_values_sample": sorted(values_m)[:3],
            }
    result["value_mismatches"] = mismatches
    # language coverage of the oracle's dataset literals
    tagged = total = 0
    for _, p, o in oracle.triples((focus_o, None, None)):
        if isinstance(o, URIRef):
            continue
        total += 1
        if getattr(o, "language", None):
            tagged += 1
    result["oracle_language_tagged_literals"] = f"{tagged}/{total}"

    def count(graph, cls):
        return sum(1 for _ in graph.subjects(RDF.type, URIRef(cls)))

    result["class_counts"] = {
        name: {"oracle": count(oracle, cls) if oracle else 0, "model": count(model, cls)}
        for name, cls in {
            "dcat:Dataset": "http://www.w3.org/ns/dcat#Dataset",
            "dcat:Distribution": "http://www.w3.org/ns/dcat#Distribution",
            "skos:Concept": "http://www.w3.org/2004/02/skos/core#Concept",
        }.items()
    }
    return result


def count_violations(report_graph) -> tuple[int, list[str]]:
    from rdflib import RDF, URIRef

    SH_RESULT = URIRef("http://www.w3.org/ns/shacl#ValidationResult")
    SH_MESSAGE = URIRef("http://www.w3.org/ns/shacl#resultMessage")
    results = list(report_graph.subjects(RDF.type, SH_RESULT))
    messages = []
    for result in results[:5]:
        for _, _, message in report_graph.triples((result, SH_MESSAGE, None)):
            messages.append(_norm(message))
            break
    return len(results), messages


def shacl_probe(graphs: dict[dict], cache: Path) -> dict:
    """Run each candidate shape set against every graph; record conformance
    for executable sets, the tool error for non-executable ones."""
    from rdflib import Graph, Literal, RDF, URIRef
    from pyshacl import validate

    probe: dict = {}
    shape_sets = {
        "dcat_ap_2x_semic_shacl_repo": [("shacl_dcatap2_exec", "xml")],
        "dcat_ap_3.0.1_release": [("shacl_dcatap301", "turtle"),
                                  ("shacl_dcatap301_ranges", "turtle")],
        "dcat_ap_de_3.0_release": [("shacl_de30", "turtle"),
                                   ("shacl_de30_imports", "turtle")],
    }
    for set_name, entries in shape_sets.items():
        shapes = Graph()
        try:
            for key, fmt in entries:
                shapes.parse(str(fetch(key, cache)), format=fmt)
        except Exception as exc:
            probe[set_name] = {"parse_error": str(exc)[:200]}
            continue
        from collections import Counter

        SH = "http://www.w3.org/ns/shacl#"
        entry: dict = {
            "shapes_triples": len(shapes),
            "shape_metrics": {
                "sh_NodeShape": sum(1 for _ in shapes.subjects(
                    RDF.type, URIRef(SH + "NodeShape"))),
                "sh_PropertyShape": sum(1 for _ in shapes.subjects(
                    RDF.type, URIRef(SH + "PropertyShape"))),
                "shacl_path": sum(1 for _ in shapes.subjects(
                    URIRef("http://www.w3.org/ns/shacl#path"))),
                "owl_imports": sum(1 for _ in shapes.subjects(
                    URIRef("http://www.w3.org/2002/07/owl#imports"))),
            },
        }
        # The SEMICeu/dcat-ap_shacl file states sh:minCount as a plain
        # literal; pySHACL's loader rejects that, so coerce to xsd:integer in
        # a copy (recorded, measured tool adaptation).
        coerced = 0
        for term in (SH + "minCount", SH + "maxCount"):
            predicate = URIRef(term)
            for subject, obj in list(shapes.subject_objects(predicate)):
                if obj.datatype is None:
                    shapes.remove((subject, predicate, obj))
                    shapes.add((subject, predicate, Literal(
                        str(obj), datatype=URIRef(
                            "http://www.w3.org/2001/XMLSchema#integer"))))
                    coerced += 1
        if coerced:
            entry["coerced_minmax_literals"] = coerced
        runnable = True
        for fixture, graphs_of_fixture in graphs.items():
            for layer, graph in graphs_of_fixture.items():
                if graph is None:
                    continue
                try:
                    conforms, report_graph, _ = validate(
                        graph, shacl_graph=shapes, inference="rdfs", advanced=True)
                    violations, messages = count_violations(report_graph)
                    entry.setdefault(fixture, {})[layer] = {
                        "conforms": bool(conforms), "violations": violations,
                        "sample_messages": messages,
                    }
                except Exception as exc:
                    runnable = False
                    entry.setdefault("run_error", {})[fixture] = \
                        f"{type(exc).__name__}: {str(exc)[:200]}"
                    break
            if not runnable:
                break
        entry["runnable_by_pyshacl"] = runnable
        probe[set_name] = entry
    return probe


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------


def _serializable(graph):
    """Copy of `graph` with percent-encoding applied to the malformed URIs
    SEMIC's XSLT emits verbatim (spaces / '!' in TopicCategory values), so the
    evidence dump can be serialized; the original graph is untouched."""
    from rdflib import Graph, URIRef

    def fix(term):
        if isinstance(term, URIRef):
            raw = str(term)
            if " " in raw or "!" in raw:
                return URIRef(urllib.parse.quote(raw, safe=":/#?&=%,;+"))
        return term

    copy = Graph()
    for prefix, ns in graph.namespaces():
        copy.bind(prefix, ns)
    for subject, predicate, obj in graph:
        copy.add((fix(subject), fix(predicate), fix(obj)))
    return copy


def _dump_turtle(graph, destination: Path) -> None:
    """Write `graph` as Turtle ending in exactly one newline.

    rdflib's Turtle serializer pads its output with a blank line, which the
    repository whitespace gate rejects, so the evidence dumps are written from
    the serialized text instead of `serialize(destination=...)`."""
    destination.write_text(graph.serialize(format="turtle").rstrip() + "\n",
                           encoding="utf-8")


def main() -> int:
    here = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=here.parents[3])
    parser.add_argument("--cache", type=Path, default=Path("/tmp/dcat-spike-cache"))
    parser.add_argument("--out", type=Path, default=here / "dcat_spike_1896_mapping_results.json")
    args = parser.parse_args()
    repo: Path = args.repo

    for key in UPSTREAM:
        fetch(key, args.cache)

    xsl = fetch("semic_xsl", args.cache)
    results: dict = {
        "spike": "dcat_spike_1896_mapping",
        "issue": "#1896 (DCAT-1 of epic #1895), review 6397442138 on PR #2016",
        "generated": dt.datetime.now(dt.UTC).isoformat(),
        "upstream": {k: {kk: vv for kk, vv in v.items() if kk != "sha256"}
                     | {"sha256": v["sha256"]} for k, v in UPSTREAM.items()},
    }

    # --- toolchain evidence -------------------------------------------------
    from rdflib import Graph, compare

    control_oracle = semic_oracle(xsl, fetch("semic_basic_input", args.cache))
    expected = Graph()
    expected.parse(str(fetch("semic_basic_expected", args.cache)), format="turtle")
    results["control"] = {
        "case": "SEMIC basic_dataset through this harness vs upstream expected_output.ttl",
        "oracle_triples": len(control_oracle),
        "expected_triples": len(expected),
        "isomorphic": bool(compare.isomorphic(control_oracle, expected)),
        "semic_params": SEMIC_PARAMS,
    }
    results["xslt_processor_evidence"] = xslt_processor_evidence(xsl)

    # --- model-driven mapping per fixture -----------------------------------
    cfg = load_mapper_config(repo)
    crosswalk = theme_crosswalk(fetch("align_iso_insprise", args.cache),
                                fetch("align_inspire_mdr", args.cache))
    from lxml import etree

    fixture_dir = repo / "backend/tests/django/test_data/iso_metadata"
    fixtures = sorted(
        f for f in fixture_dir.glob("*.xml") if "service" not in f.name
    )
    graphs: dict[str, dict] = {}
    fixtures_out: dict[str, dict] = {}
    dump_dir = here / "dcat-mapping"
    dump_dir.mkdir(exist_ok=True)
    def model_view_of(tree):
        # fixtures may be raw MD_Metadata documents or CSW GetRecordsResponse
        # wrappers with several records nested; harvesting would split those
        # into one record each - the spike merges them into one model view
        roots = tree.xpath(
            "//*[local-name()='MD_Metadata' or "
            "substring(local-name(),string-length(local-name())-10)='MD_Metadata']")
        view: dict | None = None
        for node in roots:
            part = model_view(node, cfg)
            if view is None:
                view = {k: list(v) for k, v in part.items()}
            else:
                for k, v in part.items():
                    view[k].extend(v)
        return view

    def process(name: str, xml_path: Path, tree, note: str | None = None):
        view = model_view_of(tree)
        oracle = semic_oracle(xsl, xml_path)
        model = encode_model_dcat(view, name, crosswalk) if view else None
        graphs[name] = {"oracle": oracle, "model": model}
        fixtures_out[name] = {
            "note": note,
            "hierarchy_levels": sorted({
                node.get("{http://www.isotc211.org/2005/gmd}codeListValue")
                or node.get("codeListValue") or "?"
                for node in tree.xpath(
                    "//*[local-name()='hierarchyLevel']"
                    "//*[local-name()='MD_ScopeCode']")}),
            "model_view": ("no record root (foreign profile)" if view is None
                           else {k: len(v) for k, v in view.items()}),
            "oracle_triples": len(oracle) if oracle is not None else 0,
            "model_triples": len(model) if model is not None else 0,
            "comparison": compare_graphs(oracle, model) if model is not None else None,
        }
        if oracle is not None:
            try:
                _dump_turtle(oracle, dump_dir / f"{name}-oracle.ttl")
            except Exception:
                # SEMIC's XSLT passes some malformed TopicCategory URIs
                # through verbatim (measured in the hessen fixtures); rdflib
                # refuses to serialize those, dump a sanitized copy instead
                _dump_turtle(_serializable(oracle),
                             dump_dir / f"{name}-oracle.ttl")
        if model is not None:
            _dump_turtle(model, dump_dir / f"{name}-model.ttl")

    norm_dir = dump_dir / "normalized"
    norm_dir.mkdir(exist_ok=True)
    for fixture in fixtures:
        tree = etree.parse(str(fixture))
        process(fixture.name, fixture, tree)
        # Paired semantic comparison needs dataset-scope records; every repo
        # "dataset" fixture except dataset.xml is hierarchyLevel=application
        # (measured), so also run a variant with the scope code normalized to
        # dataset - this is the "representative sanitized source record" the
        # review asked for, derived from a real ingest fixture.
        scope_nodes = tree.xpath(
            "//*[local-name()='hierarchyLevel']//*[local-name()='MD_ScopeCode']")
        levels = {node.get("{http://www.isotc211.org/2005/gmd}codeListValue")
                  or node.get("codeListValue") for node in scope_nodes}
        if levels and levels <= {"application"}:
            for node in scope_nodes:
                for attr in list(node.attrib):
                    if attr.endswith("}codeListValue") or attr == "codeListValue":
                        node.set(attr, "dataset")
            variant = norm_dir / (fixture.stem + ".dataset-scope.xml")
            tree.write(str(variant), xml_declaration=True, encoding="utf-8")
            process(variant.name, variant,
                    etree.parse(str(variant)),
                    note="hierarchyLevel normalized application->dataset "
                         "(paired comparison only; not a repository fixture)")
    results["fixtures"] = fixtures_out

    # --- SHACL gate probe ----------------------------------------------------
    results["shacl_probe"] = shacl_probe(graphs, args.cache)

    args.out.write_text(json.dumps(results, indent=2, sort_keys=True) + "\n",
                        encoding="utf-8")
    print(f"wrote {args.out}")
    print(f"control isomorphic: {results['control']['isomorphic']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
