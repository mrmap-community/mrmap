"""Mapping spike for issue #1896 (DCAT-1): how much of a DCAT-AP.de dataset
profile can be derived from what MrMap actually persists.

Run with the repo checkouts lxml only (no rdflib on the runner):

    python3 docs/source/development/evidence/dcat-spike-1896.py \
        > docs/source/development/evidence/dcat-spike-1896-results.json

Method: for each stored dataset ISO 19139 fixture, probe the *authoritative*
normalisation XPaths from registry/mappers/configs/dataset.py (the mapper that
created the persisted model fields) plus raw XPaths for DCAT-relevant elements
the mapper does NOT persist. A property is
  persisted      -> the mapper stores its source, so the model can feed RDF output
  raw-only       -> the element is in the stored XML but no model field keeps it
  absent         -> not present in this record at all
"""
import glob
import json
import os

from lxml import etree

NS = {
    "gmd": "http://www.isotc211.org/2005/gmd",
    "gml": "http://www.opengis.net/gml/3.2",
    "gco": "http://www.isotc211.org/2005/gco",
    "gmx": "http://www.isotc211.org/2005/gmx",
    "srv": "http://www.isotc211.org/2005/srv",
    "xlink": "http://www.w3.org/1999/xlink",
}

ID = "./gmd:identificationInfo/gmd:MD_DataIdentification"

# dcat-ap.de property -> (probe xpath, persisted) ; persisted mirrors
# registry/mappers/configs/dataset.py ("_model" entries / plain xpath strings)
PROBES = {
    # --- core properties, required by dcat-ap.de 3.0 ---------------------
    "dcterms:title": (f"{ID}/gmd:citation/gmd:CI_Citation/gmd:title", True),
    "dcterms:description": (f"{ID}/gmd:abstract", True),
    "dcat:keyword": (f"{ID}/gmd:descriptiveKeywords/gmd:MD_Keywords/gmd:keyword", True),
    "dcat:theme": (f"{ID}/gmd:topicCategory/gmd:MD_TopicCategoryCode", True),
    "dcterms:publisher": (
        f"{ID}/gmd:pointOfContact/gmd:CI_ResponsibleParty[gmd:role/"
        "gmd:CI_RoleCode[@codeListValue='publisher']]/gmd:organisationName", False),
    "foaf/organization via dataset_contact (no role distinction)": (
        f"{ID}/gmd:pointOfContact/gmd:CI_ResponsibleParty/gmd:organisationName", True),
    # --- distributions ----------------------------------------------------
    "dcat:distribution (transferOptions onLine)": (
        "./gmd:distributionInfo/gmd:MD_Distribution/gmd:transferOptions/"
        "gmd:MD_DigitalTransferOptions/gmd:onLine/gmd:CI_OnlineResource", True),
    "dcat:distribution (distributor onLine)": (
        "./gmd:distributionInfo/gmd:MD_Distribution/gmd:distributor/"
        "gmd:MD_Distributor/gmd:distributorTransferOptions/gmd:MD_DigitalTransferOptions/"
        "gmd:onLine/gmd:CI_OnlineResource", True),
    "distribution/protocol": (
        "./gmd:distributionInfo//gmd:CI_OnlineResource/gmd:protocol", True),
    "distribution/function": (
        "./gmd:distributionInfo//gmd:CI_OnlineResource/gmd:function", True),
    "dcat:mediaType / dcat:format (MD_Format)": (
        "./gmd:distributionInfo/gmd:MD_Distribution/gmd:format/gmd:MD_Format", False),
    "dcat:byteSize": (
        "./gmd:distributionInfo//gmd:MD_DigitalTransferOptions/gmd:sizes", False),
    # --- legal / licence ---------------------------------------------------
    "dcterms:license (machine-readable URL)": (
        "./gmd:distributionInfo//gmd:MD_LegalConstraints/gmd:useConstraints/"
        "gmd:MD_RestrictionCode[@codeListValue='license']", False),
    "dcterms:rights (otherConstraints free text)": (
        f"{ID}/gmd:resourceConstraints/gmd:MD_LegalConstraints/gmd:otherConstraints", True),
    "useLimitation": (
        f"{ID}/gmd:resourceConstraints/gmd:MD_LegalConstraints/gmd:useLimitation", False),
    "accessConstraints (restriction code)": (
        f"{ID}/gmd:resourceConstraints/gmd:MD_LegalConstraints/gmd:accessConstraints/"
        "gmd:MD_RestrictionCode", False),
    "securityConstraints": (
        f"{ID}/gmd:resourceConstraints/gmd:MD_SecurityConstraints", False),
    # --- temporal / spatial -----------------------------------------------
    "dcterms:temporal (EX_TemporalExtent)": (
        f"{ID}/gmd:extent/gmd:EX_Extent/gmd:temporalElement/gmd:EX_TemporalExtent", True),
    "locn:boundingBox (EX_GeographicBoundingBox)": (
        f"{ID}/gmd:extent/gmd:EX_Extent/gmd:geographicElement/gmd:EX_GeographicBoundingBox",
        True),
    "dcat:geoGeometry (EX_BoundingPolygon)": (
        f"{ID}/gmd:extent/gmd:EX_Extent/gmd:geographicElement/gmd:EX_BoundingPolygon", True),
    "dcat:spatialResolutionInMeters (ground_res)": (
        f"{ID}/gmd:spatialResolution/gmd:MD_Resolution/gmd:distance", True),
    "dcterms:spatial (gml:EX_GeographicDescription/placeName code)": (
        f"{ID}/gmd:extent/gmd:EX_Extent/gmd:geographicElement/gmd:EX_GeographicDescription",
        False),
    # --- identity / lifecycle ---------------------------------------------
    "dcterms:identifier (fileIdentifier)": ("./gmd:fileIdentifier", True),
    "dcterms:modified (dateStamp)": ("./gmd:dateStamp", True),
    "dcterms:issued (CI_Citation date 'revision'/'publication'/'creation')": (
        f"{ID}/gmd:citation/gmd:CI_Citation/gmd:date/gmd:CI_Date", False),
    "dcat:contactPoint (CI_ResponsibleParty contactInfo)": (
        f"{ID}/gmd:pointOfContact/gmd:CI_ResponsibleParty/gmd:contactInfo", True),
    "dcterms:language": ("./gmd:language/gmd:LanguageCode", True),
    "dcat:accrualPeriodicity (maintenance frequency)": (
        f"{ID}/gmd:resourceMaintenance/gmd:MD_MaintenanceInformation/"
        "gmd:maintenanceAndUpdateFrequency", True),
    "dcat:landingPage (overview/onlineResource to portal)": (
        "./gmd:distributionInfo//gmd:CI_OnlineResource[gmd:function/"
        "gmd:CI_OnLineFunctionCode[@codeListValue='information']]", True),
    "dcat:theme crosswalk needed (ISO topicCategory code count)": (
        f"{ID}/gmd:topicCategory/gmd:MD_TopicCategoryCode", True),
    # --- not persisted, needed by DCAT-AP.de extensions --------------------
    "dcat:Dataset series/type (MD_DataIdentification/gmd:spatialRepresentationType)": (
        f"{ID}/gmd:spatialRepresentationType", False),
    "dcat:inSeries (citation series)": (
        f"{ID}/gmd:citation/gmd:CI_Citation/gmd:series", False),
    "lineage (prov:qualifiedDerivation candidate)": (f"{ID}/gmd:lineage", False),
    "graphicOverview (dcat:thumbnail candidate)": (f"{ID}/gmd:graphicOverview", False),
    "hierarchyLevel / qualifiedRelation": ("./gmd:hierarchyLevel", True),
    "referenceSystemInfo (dcat:spatialResolution/CRS)": (
        "./gmd:referenceSystemInfo/gmd:MD_ReferenceSystem", True),
}

DATASET_FIXTURES = sorted(
    f for f in glob.glob(
        os.path.join(os.path.dirname(__file__),
                     "../../../../backend/tests/django/test_data/iso_metadata/*.xml"))
    if "service" not in os.path.basename(f))


def probe(tree, xpath):
    try:
        return len(tree.xpath(xpath, namespaces=NS))
    except etree.XPathEvalError as exc:  # pragma: no cover - fixture guard
        return {"error": str(exc)}


def main():
    results = {"fixtures": [], "per_property": {}}
    for path in DATASET_FIXTURES:
        name = os.path.basename(path)
        tree = etree.parse(path)
        row = {"record": name, "properties": {}}
        for prop, (xp, persisted) in PROBES.items():
            n = probe(tree, xp)
            if isinstance(n, dict):
                state = n
            elif n == 0:
                state = "absent"
            elif persisted:
                state = "persisted"
            else:
                state = "raw-only"
            row["properties"][prop] = {"nodes": n, "state": state}
            agg = results["per_property"].setdefault(
                prop, {"persisted_records": 0, "raw_only_records": 0,
                       "absent_records": 0, "persisted_by_mapper": persisted})
            if state == "persisted":
                agg["persisted_records"] += 1
            elif state == "raw-only":
                agg["raw_only_records"] += 1
            elif state == "absent":
                agg["absent_records"] += 1
        results["fixtures"].append(row)
    results["dataset_fixture_count"] = len(DATASET_FIXTURES)
    results["note"] = (
        "persisted = source element is mapped by registry/mappers/configs/"
        "dataset.py into the Django model; raw-only = present in stored XML "
        "but no model field; absent = no such element in any probed record.")
    print(json.dumps(results, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
