"""Both wire bindings of every request the CSW builder presets seed (#1538).

The request builder of ``frontend/src/components/Resource/CswRequestBuilder``
seeds one editable starting query per discovery task and emits it in both
bindings of CSW 2.0.2: the KVP url of ``kvp.ts`` and the POST document of
``postXml.ts``. The endpoint answers both through the same analysis,
``registry.ows_lib.request.OGCRequest`` -- the KVP binding from its whitelisted
query parameters, the XML binding from the attributes and children of the
posted request element (OGC 07-006r1, Table 65 and Table 67). Nothing pinned
that the two spellings of one preset arrive at the same request: a renamed
parameter on one binding only, a dropped ``csw:ElementSetName`` or a
constraint which only one binding carries would leave the other binding
answering a different query from the same preset.

The payloads below are the verbatim output of the two builders for the seeded
query of each preset of ``presets.ts`` (the frontend specs pin their exact
bytes against these modules); this suite feeds them to the request analysis
and pins that both bindings answer the same operation, the same paging, the
same element set, schema and identifiers, and -- for the filtered presets --
the same query: the same constraint document and the same ``Q``.

The presets which seed a constraint do so from a queryable the catalogue
advertises (``dc:type``, ``csw:AnyText``, as the spec's capabilities fixture
does); the unadvertised fallback of those presets carries no constraint and
is the unfiltered ``allRecords`` mapping then.

Nothing here touches the database, the network or an XML schema location.
"""
from django.db.models import Q
from django.test import SimpleTestCase
from lxml import etree

from registry.helper.xml import parse_untrusted
from registry.ows_lib.request.ogc_request import OGCRequest

ENDPOINT = "https://catalog.example.org/csw"

CSW_NS = "http://www.opengis.net/cat/csw/2.0.2"
GMD_NS = "http://www.isotc211.org/2005/gmd"  # NOSONAR S5332 - XML namespace identifier, not a URL to fetch
OGC_NS = "http://www.opengis.net/ogc"
XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"
SCHEMA_LOCATION = f"{CSW_NS} http://schemas.opengis.net/csw/2.0.2/CSW-discovery.xsd"
CORE_OUTPUT_SCHEMA = CSW_NS
ISO_OUTPUT_SCHEMA = GMD_NS

NS = {"csw": CSW_NS}

# the NAMESPACE parameter the KVP binding carries for the QNames of the request
KVP_NAMESPACE = f"xmlns(gmd={GMD_NS}),xmlns(csw={CSW_NS})"

# the ogc:Filter documents buildOgcFilter answers for the constraint filters
# the presets seed from an advertised queryable; the KVP binding binds the ogc
# prefix on the fragment itself, the POST document binds it on the request
# element, which is why the POST spellings below carry no declaration
FILTER_DATASET = (
    f'<ogc:Filter xmlns:ogc="{OGC_NS}">'
    "<ogc:PropertyIsEqualTo><ogc:PropertyName>dc:type</ogc:PropertyName>"
    "<ogc:Literal>dataset</ogc:Literal></ogc:PropertyIsEqualTo>"
    "</ogc:Filter>"
)
FILTER_SERVICE = FILTER_DATASET.replace(
    "<ogc:Literal>dataset</ogc:Literal>",
    "<ogc:Literal>service</ogc:Literal>")
FILTER_KEYWORD = (
    f'<ogc:Filter xmlns:ogc="{OGC_NS}">'
    '<ogc:PropertyIsLike wildCard="%" singleChar="_" escapeChar="\\">'
    "<ogc:PropertyName>csw:AnyText</ogc:PropertyName>"
    "<ogc:Literal>keyword</ogc:Literal></ogc:PropertyIsLike>"
    "</ogc:Filter>"
)

XML_DECL = '<?xml version="1.0" encoding="UTF-8"?>'


def _post_document(operation, prefixes, attributes, children):
    """The POST document ``postXml.ts`` assembles: one xmlns declaration per
    prefix the query uses, the schemaLocation of the discovery profile, the
    operation attributes on the declaration's own line and two-space
    indented children."""
    # the schemaLocation attribute needs its prefix bound, as boundPrefixes
    # of the builder does with the xsi prefix on every document
    declarations = "\n".join(
        f'    xmlns:{prefix}="{ns}"'
        for prefix, ns in [*prefixes, ("xsi", XSI_NS)]
    ) + f'\n    xsi:schemaLocation="{SCHEMA_LOCATION}"'
    head = f"<csw:{operation}\n{declarations}\n    {attributes.lstrip()}"
    if not children:
        return f"{XML_DECL}\n{head}/>"
    body = "\n".join(f"  {child}" for child in children)
    return f"{XML_DECL}\n{head}>\n{body}\n</csw:{operation}>"


CSW_PREFIXES = [("csw", CSW_NS)]
CSW_GMD_PREFIXES = [("csw", CSW_NS), ("gmd", GMD_NS)]
CSW_OGC_PREFIXES = [("csw", CSW_NS), ("ogc", OGC_NS)]


def _query(type_names, element_set=None, constraint_inner=None):
    """The ``children`` array ``getRecordsDocument`` assembles for a query:
    the query open tag, each query child with the two spaces of its own
    ``  ${line}`` indent (before its first line only, exactly as the string
    concat of the builder does) and the query close. The constraint sits
    inside the query with the version of the Filter 1.1.0 profile
    (10.2.5.1.8)."""
    query_children = []
    if element_set is not None:
        query_children.append(
            f"<csw:ElementSetName>{element_set}</csw:ElementSetName>")
    if constraint_inner is not None:
        query_children.append(
            '<csw:Constraint version="1.1.0">\n'
            f"  {constraint_inner}\n"
            "</csw:Constraint>")
    if not query_children:
        return [f'<csw:Query typeNames="{type_names}"/>']
    return (
        [f'<csw:Query typeNames="{type_names}">']
        + [f"  {child}" for child in query_children]
        + ["</csw:Query>"]
    )


def _filter_of(binding_filter):
    """The ``ogc:Filter`` without its own declaration, as the POST document
    spells it within the constraint."""
    return binding_filter.replace(f' xmlns:ogc="{OGC_NS}"', "", 1)


def _get_records(attributes, query_children, prefixes=CSW_PREFIXES):
    return _post_document("GetRecords", prefixes, attributes, query_children)


def _get_records_attributes(result_type, output_schema, max_records=None,
                            start_position=None):
    attributes = (
        f'service="CSW" version="2.0.2" resultType="{result_type}"'
        f' outputSchema="{output_schema}"'
    )
    if max_records is not None:
        attributes += f' maxRecords="{max_records}"'
    if start_position is not None:
        attributes += f' startPosition="{start_position}"'
    return attributes


PRESETS = [
    {
        "id": "getCapabilities",
        "operation": "GetCapabilities",
        "kvp": [
            ("SERVICE", "CSW"),
            ("REQUEST", "GetCapabilities"),
            ("VERSION", "2.0.2"),
        ],
        # the XML binding is posted to the catalogue's endpoint, so its
        # GetCapabilities document carries no service and version attribute at
        # all (OGC 05-008, 7.6); this endpoint answers that operation with its
        # own capabilities document, the identity of the service it describes
        # is the endpoint's -- there is nothing in the payload to map
        "post": _post_document("GetCapabilities", CSW_PREFIXES, "", []),
        "kvp_service_type": "CSW",
        "kvp_service_version": "2.0.2",
        "mapped": {
            "operation": "GetCapabilities",
        },
    },
    {
        "id": "describeRecord",
        "operation": "DescribeRecord",
        "kvp": [
            ("SERVICE", "CSW"),
            ("REQUEST", "DescribeRecord"),
            ("VERSION", "2.0.2"),
            ("TypeName", "csw:Record"),
            ("OutputFormat", "application/xml"),
            ("SchemaLanguage", "http://www.w3.org/2001/XMLSchema"),
        ],
        # the KVP binding names the profile "TypeName", the XML binding spells
        # the attribute "typeName" (OGC 07-006r1, Table 72 and 10.2.5.4.6)
        "post": _post_document(
            "DescribeRecord",
            CSW_PREFIXES,
            'service="CSW" version="2.0.2"'
            ' outputFormat="application/xml"'
            ' schemaLanguage="http://www.w3.org/2001/XMLSchema"'
            ' typeName="csw:Record"',
            [],
        ),
        "kvp_service_type": "CSW",
        "kvp_service_version": "2.0.2",
        "kvp_analysis": {
            "TypeName": "csw:Record",
            "outputFormat": "application/xml",
            "schemaLanguage": "http://www.w3.org/2001/XMLSchema",
        },
        "post_attrs": {
            "output_format": "application/xml",
            "schema_language": "http://www.w3.org/2001/XMLSchema",
            "type_name": "csw:Record",
        },
        "mapped": {
            "operation": "DescribeRecord",
            "service_type": "CSW",
            "service_version": "2.0.2",
            "output_format": "application/xml",
            "schema_language": "http://www.w3.org/2001/XMLSchema",
            "type_name": "csw:Record",
        },
    },
    {
        "id": "countRecords",
        "operation": "GetRecords",
        "kvp": [
            ("SERVICE", "CSW"),
            ("REQUEST", "GetRecords"),
            ("VERSION", "2.0.2"),
            ("typeNames", "gmd:MD_Metadata"),
            ("NAMESPACE", KVP_NAMESPACE),
            ("resultType", "hits"),
            ("outputSchema", ISO_OUTPUT_SCHEMA),
            ("maxRecords", "10"),
        ],
        # a hit count names no element set: the KVP binding drops the
        # elementSetName parameter, the XML binding drops the csw:ElementSetName
        # child of the query
        "post": _get_records(
            _get_records_attributes("hits", ISO_OUTPUT_SCHEMA, max_records=10),
            _query("gmd:MD_Metadata"),
            prefixes=CSW_GMD_PREFIXES,
        ),
        "kvp_service_type": "CSW",
        "kvp_service_version": "2.0.2",
        "kvp_analysis": {
            "typeNames": "gmd:MD_Metadata",
            "NAMESPACE": KVP_NAMESPACE,
            "resultType": "hits",
            "outputSchema": ISO_OUTPUT_SCHEMA,
            "maxRecords": "10",
        },
        "kvp_absent": ["ElementSetName", "startPosition"],
        "post_attrs": {
            "result_type": "hits",
            "output_schema": ISO_OUTPUT_SCHEMA,
            "max_records": "10",
            "start_position": None,
        },
        "post_type_names": "gmd:MD_Metadata",
        "post_element_set": None,
        "mapped": {
            "operation": "GetRecords",
            "service_type": "CSW",
            "service_version": "2.0.2",
            "type_names": "gmd:MD_Metadata",
            "output_schema": ISO_OUTPUT_SCHEMA,
            "result_type": "hits",
            "max_records": "10",
            "start_position": None,
        },
    },
    {
        "id": "allRecords",
        "operation": "GetRecords",
        "kvp": [
            ("SERVICE", "CSW"),
            ("REQUEST", "GetRecords"),
            ("VERSION", "2.0.2"),
            ("typeNames", "csw:Record"),
            ("NAMESPACE", KVP_NAMESPACE),
            ("resultType", "results"),
            ("outputSchema", CORE_OUTPUT_SCHEMA),
            ("elementSetName", "summary"),
            ("maxRecords", "10"),
            ("startPosition", "1"),
        ],
        "post": _get_records(
            _get_records_attributes(
                "results", CORE_OUTPUT_SCHEMA, max_records=10,
                start_position=1),
            _query("csw:Record", element_set="summary"),
        ),
        "kvp_service_type": "CSW",
        "kvp_service_version": "2.0.2",
        "kvp_analysis": {
            "typeNames": "csw:Record",
            "NAMESPACE": KVP_NAMESPACE,
            "resultType": "results",
            "outputSchema": CORE_OUTPUT_SCHEMA,
            "ElementSetName": "summary",
            "maxRecords": "10",
            "startPosition": "1",
        },
        "post_attrs": {
            "result_type": "results",
            "output_schema": CORE_OUTPUT_SCHEMA,
            "max_records": "10",
            "start_position": "1",
        },
        "post_type_names": "csw:Record",
        "post_element_set": "summary",
        "mapped": {
            "operation": "GetRecords",
            "service_type": "CSW",
            "service_version": "2.0.2",
            "type_names": "csw:Record",
            "output_schema": CORE_OUTPUT_SCHEMA,
            "result_type": "results",
            "element_set": "summary",
            "max_records": "10",
            "start_position": "1",
        },
    },
    {
        "id": "datasets",
        "operation": "GetRecords",
        "kvp": [
            ("SERVICE", "CSW"),
            ("REQUEST", "GetRecords"),
            ("VERSION", "2.0.2"),
            ("typeNames", "csw:Record"),
            ("NAMESPACE", KVP_NAMESPACE),
            ("resultType", "results"),
            ("outputSchema", CORE_OUTPUT_SCHEMA),
            ("elementSetName", "summary"),
            ("maxRecords", "10"),
            ("constraintLanguage", "FILTER"),
            ("CONSTRAINT_LANGUAGE_VERSION", "1.1.0"),
            ("Constraint", FILTER_DATASET),
        ],
        "post": _get_records(
            _get_records_attributes("results", CORE_OUTPUT_SCHEMA,
                                    max_records=10),
            _query("csw:Record", element_set="summary",
                   constraint_inner=_filter_of(FILTER_DATASET)),
            prefixes=CSW_OGC_PREFIXES,
        ),
        "kvp_service_type": "CSW",
        "kvp_service_version": "2.0.2",
        "kvp_analysis": {
            "typeNames": "csw:Record",
            "resultType": "results",
            "outputSchema": CORE_OUTPUT_SCHEMA,
            "ElementSetName": "summary",
            "maxRecords": "10",
            "CONSTRAINTLANGUAGE": "FILTER",
            "Constraint": FILTER_DATASET,
        },
        "post_attrs": {
            "result_type": "results",
            "output_schema": CORE_OUTPUT_SCHEMA,
            "max_records": "10",
        },
        "post_type_names": "csw:Record",
        "post_element_set": "summary",
        "post_constraint_version": "1.1.0",
        "filter": FILTER_DATASET,
        "mapped": {
            "operation": "GetRecords",
            "service_type": "CSW",
            "service_version": "2.0.2",
            "type_names": "csw:Record",
            "output_schema": CORE_OUTPUT_SCHEMA,
            "result_type": "results",
            "element_set": "summary",
            "max_records": "10",
        },
    },
    {
        "id": "services",
        "operation": "GetRecords",
        "kvp": [
            ("SERVICE", "CSW"),
            ("REQUEST", "GetRecords"),
            ("VERSION", "2.0.2"),
            ("typeNames", "csw:Record"),
            ("NAMESPACE", KVP_NAMESPACE),
            ("resultType", "results"),
            ("outputSchema", CORE_OUTPUT_SCHEMA),
            ("elementSetName", "summary"),
            ("maxRecords", "10"),
            ("constraintLanguage", "FILTER"),
            ("CONSTRAINT_LANGUAGE_VERSION", "1.1.0"),
            ("Constraint", FILTER_SERVICE),
        ],
        "post": _get_records(
            _get_records_attributes("results", CORE_OUTPUT_SCHEMA,
                                    max_records=10),
            _query("csw:Record", element_set="summary",
                   constraint_inner=_filter_of(FILTER_SERVICE)),
            prefixes=CSW_OGC_PREFIXES,
        ),
        "kvp_service_type": "CSW",
        "kvp_service_version": "2.0.2",
        "kvp_analysis": {
            "typeNames": "csw:Record",
            "resultType": "results",
            "ElementSetName": "summary",
            "maxRecords": "10",
            "CONSTRAINTLANGUAGE": "FILTER",
            "Constraint": FILTER_SERVICE,
        },
        "mapped": {
            "operation": "GetRecords",
            "type_names": "csw:Record",
            "result_type": "results",
            "element_set": "summary",
            "max_records": "10",
        },
    },
    {
        "id": "searchByKeyword",
        "operation": "GetRecords",
        "kvp": [
            ("SERVICE", "CSW"),
            ("REQUEST", "GetRecords"),
            ("VERSION", "2.0.2"),
            ("typeNames", "csw:Record"),
            ("NAMESPACE", KVP_NAMESPACE),
            ("resultType", "results"),
            ("outputSchema", CORE_OUTPUT_SCHEMA),
            ("elementSetName", "brief"),
            ("maxRecords", "10"),
            ("constraintLanguage", "FILTER"),
            ("CONSTRAINT_LANGUAGE_VERSION", "1.1.0"),
            ("Constraint", FILTER_KEYWORD),
        ],
        "post": _get_records(
            _get_records_attributes("results", CORE_OUTPUT_SCHEMA,
                                    max_records=10),
            _query("csw:Record", element_set="brief",
                   constraint_inner=_filter_of(FILTER_KEYWORD)),
            prefixes=CSW_OGC_PREFIXES,
        ),
        "kvp_service_type": "CSW",
        "kvp_service_version": "2.0.2",
        "kvp_analysis": {
            "typeNames": "csw:Record",
            "resultType": "results",
            "ElementSetName": "brief",
            "maxRecords": "10",
            "CONSTRAINTLANGUAGE": "FILTER",
            "Constraint": FILTER_KEYWORD,
        },
        "mapped": {
            "operation": "GetRecords",
            "type_names": "csw:Record",
            "result_type": "results",
            "element_set": "brief",
            "max_records": "10",
        },
    },
    {
        "id": "getRecordById",
        "operation": "GetRecordById",
        # the preset seeds the id list empty for the user to fill; the mapping
        # is pinned with the identifiers of the specs' by-id request
        "kvp": [
            ("SERVICE", "CSW"),
            ("REQUEST", "GetRecordById"),
            ("VERSION", "2.0.2"),
            ("id", "rec-1,rec-2"),
            ("outputSchema", ISO_OUTPUT_SCHEMA),
            ("elementSetName", "full"),
        ],
        # the KVP binding carries the comma separated list of Table 67, the
        # XML binding one csw:Id child per identifier (OGC 07-006r1, 10.2.5.1.8)
        "post": _post_document(
            "GetRecordById",
            # the ISO output schema binds the gmd prefix, as boundPrefixes does
            # whenever outputSchema is the gmd schema
            CSW_GMD_PREFIXES,
            f'service="CSW" version="2.0.2" outputSchema="{ISO_OUTPUT_SCHEMA}"',
            [
                "<csw:Id>rec-1</csw:Id>",
                "<csw:Id>rec-2</csw:Id>",
                "<csw:ElementSetName>full</csw:ElementSetName>",
            ],
        ),
        "kvp_service_type": "CSW",
        "kvp_service_version": "2.0.2",
        "kvp_analysis": {
            # the Table 67 parameter is the canonical "Id"; the whitelist
            # answers the emitted "id" spelling with that name
            "Id": "rec-1,rec-2",
            "outputSchema": ISO_OUTPUT_SCHEMA,
            "ElementSetName": "full",
        },
        "post_attrs": {"output_schema": ISO_OUTPUT_SCHEMA},
        "post_ids": ["rec-1", "rec-2"],
        "post_element_set": "full",
        "mapped": {
            "operation": "GetRecordById",
            "service_type": "CSW",
            "service_version": "2.0.2",
            "ids": ["rec-1", "rec-2"],
            "output_schema": ISO_OUTPUT_SCHEMA,
            "element_set": "full",
        },
    },
    {
        "id": "getDomain",
        "operation": "GetDomain",
        "kvp": [
            ("SERVICE", "CSW"),
            ("REQUEST", "GetDomain"),
            ("VERSION", "2.0.2"),
            ("ParameterName", "GetRecords.typeNames"),
        ],
        "post": _post_document(
            "GetDomain",
            CSW_PREFIXES,
            'service="CSW" version="2.0.2"',
            ["<csw:ParameterName>GetRecords.typeNames</csw:ParameterName>"],
        ),
        "kvp_service_type": "CSW",
        "kvp_service_version": "2.0.2",
        "post_parameter_name": "GetRecords.typeNames",
        "mapped": {
            "operation": "GetDomain",
            "service_type": "CSW",
            "service_version": "2.0.2",
            "parameter_name": "GetRecords.typeNames",
        },
    },
    {
        "id": "custom",
        "operation": "GetRecords",
        # the custom preset seeds only the operation and the result type; both
        # bindings fall back to the profile defaults of the document
        "kvp": [
            ("SERVICE", "CSW"),
            ("REQUEST", "GetRecords"),
            ("VERSION", "2.0.2"),
            ("typeNames", "csw:Record"),
            ("NAMESPACE", KVP_NAMESPACE),
            ("resultType", "results"),
            ("outputSchema", CORE_OUTPUT_SCHEMA),
        ],
        "post": _get_records(
            _get_records_attributes("results", CORE_OUTPUT_SCHEMA),
            _query("csw:Record", element_set="summary"),
        ),
        "kvp_service_type": "CSW",
        "kvp_service_version": "2.0.2",
        "kvp_analysis": {
            "typeNames": "csw:Record",
            "resultType": "results",
            "outputSchema": CORE_OUTPUT_SCHEMA,
        },
        # the KVP binding names no element set; build_get_records_from_get
        # answers the absent parameter with "summary", the element set the XML
        # binding carries explicitly -- the endpoint therefore asks the same
        # element set from both
        "kvp_absent": ["ElementSetName", "maxRecords", "startPosition"],
        "post_attrs": {
            "result_type": "results",
            "output_schema": CORE_OUTPUT_SCHEMA,
        },
        "post_type_names": "csw:Record",
        "post_element_set": "summary",
        "mapped": {
            "operation": "GetRecords",
            "service_type": "CSW",
            "service_version": "2.0.2",
            "type_names": "csw:Record",
            "output_schema": CORE_OUTPUT_SCHEMA,
            "result_type": "results",
        },
    },
]


def _kvp_request(preset):
    return OGCRequest(method="GET", url=ENDPOINT, params=dict(preset["kvp"]))


def _post_request(preset):
    return OGCRequest(method="POST", url=ENDPOINT,
                      data=preset["post"].encode("utf-8"))


def _param_value(params, name):
    """The value of a parameter whatever spelling its name has. The whitelist
    of registry/ows_lib/request/ogc_request.py matches names case-insensitively
    and stores each one under the spelling of its own entry, so the spelling a
    name arrives in is no request contract and no assertion."""
    return next(
        (value for key, value in params.items()
         if key.lower() == name.lower()), None)


def _emitted_param(request, name):
    """The value of an emitted parameter, the parameter names of the KVP
    binding compared the case-insensitive way the endpoint reads them."""
    return _param_value(request.params, name)


def _kvp_value(request, label):
    params = request.ogc_query_params
    if label == "operation":
        return request.operation
    if label == "service_type":
        return request.service_type
    if label == "service_version":
        return request.service_version
    if label == "parameter_name":
        return _emitted_param(request, "ParameterName")
    if label == "ids":
        return request.requested_entities
    if label == "type_name":
        return _param_value(params, "TypeName")
    if label == "output_format":
        return _param_value(params, "outputFormat")
    if label == "schema_language":
        return _param_value(params, "schemaLanguage")
    key = {
        "type_names": "typeNames",
        "output_schema": "outputSchema",
        "result_type": "resultType",
        "element_set": "ElementSetName",
        "max_records": "maxRecords",
        "start_position": "startPosition",
    }[label]
    return _param_value(params, key)


POST_ATTRS = {
    "output_schema": "outputSchema",
    "result_type": "resultType",
    "max_records": "maxRecords",
    "start_position": "startPosition",
    "output_format": "outputFormat",
    "schema_language": "schemaLanguage",
    "type_name": "typeName",
}


def _post_value(request, label, element_set_path="/csw:GetRecords/csw:Query/"
                "csw:ElementSetName"):
    if label == "operation":
        return request.operation
    if label == "service_type":
        return request.service_type or None
    if label == "service_version":
        return request.service_version or None
    document = request.xml_request
    if label == "type_names":
        # the XML binding carries the type names as an attribute of the query
        queries = document.xpath("/csw:GetRecords/csw:Query", namespaces=NS)
        return queries[0].get("typeNames") if queries else None
    if label == "ids":
        return request.requested_entities
    if label == "parameter_name":
        parameter = document.xpath(
            "/csw:GetDomain/csw:ParameterName", namespaces=NS)
        return parameter[0].text if parameter else None
    if label == "element_set":
        path = ("/csw:GetRecordById/csw:ElementSetName"
                if request.operation == "GetRecordById"
                else element_set_path)
        nodes = document.xpath(path, namespaces=NS)
        return nodes[0].text if nodes else None
    return document.get(POST_ATTRS[label])


def _canonical(element):
    # exclusive canonicalization: the POST filter inherits its declarations
    # from the request element while the KVP fragment binds them itself --
    # only the exclusive form compares the two spellings of one filter
    return etree.tostring(element, method="c14n", exclusive=True)


class CswPresetKvpBindingTests(SimpleTestCase):
    """The KVP url of each preset, analyzed by the query parameter whitelist."""

    def test_emits_the_preset_parameters(self):
        for preset in PRESETS:
            with self.subTest(preset=preset["id"]):
                request = _kvp_request(preset)
                self.assertTrue(request.is_get)
                self.assertEqual(request.operation, preset["operation"])
                self.assertEqual(request.service_type,
                                 preset["kvp_service_type"])
                self.assertEqual(request.service_version,
                                 preset["kvp_service_version"])
                for name, value in preset["kvp"]:
                    self.assertEqual(
                        _emitted_param(request, name), value,
                        f"{name} of the {preset['id']} KVP url")

    def test_whitelist_reads_the_preset_parameters(self):
        for preset in PRESETS:
            with self.subTest(preset=preset["id"]):
                params = _kvp_request(preset).ogc_query_params
                # the whitelist answers a parameter under the spelling of its own
                # entry, which is its internal decision, not the presets'
                analyzed = {key.lower(): value for key, value in params.items()}
                for key, value in preset.get("kvp_analysis", {}).items():
                    self.assertEqual(analyzed.get(key.lower()), value,
                                     f"{key} of the {preset['id']} KVP url")
                for key in preset.get("kvp_absent", []):
                    self.assertNotIn(key.lower(), analyzed,
                                     f"{key} of the {preset['id']} KVP url")


class CswPresetPostBindingTests(SimpleTestCase):
    """The POST document of each preset, analyzed by its attributes and
    children (OGC 07-006r1, Table 65)."""

    def test_is_analyzed_as_the_preset(self):
        for preset in PRESETS:
            with self.subTest(preset=preset["id"]):
                request = _post_request(preset)
                self.assertTrue(request.is_post)
                self.assertEqual(request.operation, preset["operation"])
                document = request.xml_request
                self.assertIsNotNone(document)
                posted_service = document.get("service")
                if posted_service is None:
                    # only the OWS Common GetCapabilities carries no service
                    self.assertEqual(request.service_type, "")
                else:
                    self.assertTrue(request.is_csw)
                    self.assertEqual(request.service_version,
                                     preset["kvp_service_version"])
                for label, value in preset.get("post_attrs", {}).items():
                    self.assertEqual(
                        _post_value(request, label), value,
                        f"{label} of the {preset['id']} POST document")
                if "post_type_names" in preset:
                    self.assertEqual(
                        _post_value(request, "type_names"),
                        preset["post_type_names"])
                if "post_element_set" in preset:
                    self.assertEqual(
                        _post_value(request, "element_set"),
                        preset["post_element_set"])
                if "post_ids" in preset:
                    self.assertEqual(
                        _post_value(request, "ids"), preset["post_ids"])
                if "post_parameter_name" in preset:
                    self.assertEqual(
                        _post_value(request, "parameter_name"),
                        preset["post_parameter_name"])
                if "post_constraint_version" in preset:
                    constraints = document.xpath(
                        "/csw:GetRecords/csw:Query/csw:Constraint",
                        namespaces=NS)
                    self.assertEqual(len(constraints), 1)
                    self.assertEqual(
                        constraints[0].get("version"),
                        preset["post_constraint_version"])


class CswPresetBindingsMapToTheSameRequestTests(SimpleTestCase):
    """The value both bindings of one preset arrive at, through the same
    request analysis the endpoint answers from."""

    def test_both_bindings_answer_the_same_values(self):
        for preset in PRESETS:
            with self.subTest(preset=preset["id"]):
                kvp = _kvp_request(preset)
                post = _post_request(preset)
                for label, expected in preset["mapped"].items():
                    self.assertEqual(
                        _kvp_value(kvp, label), expected,
                        f"{label} of the {preset['id']} KVP binding")
                    self.assertEqual(
                        _post_value(post, label), expected,
                        f"{label} of the {preset['id']} POST binding")

    def test_filtered_presets_ask_the_same_constraint(self):
        for preset in PRESETS:
            if "filter" not in preset:
                continue
            with self.subTest(preset=preset["id"]):
                kvp = _kvp_request(preset)
                post = _post_request(preset)
                self.assertTrue(kvp.is_csw)
                self.assertTrue(post.is_csw)
                posted_filter = post.fes_filter
                self.assertIsNotNone(posted_filter)
                self.assertEqual(
                    _canonical(parse_untrusted(
                        preset["filter"].encode("utf-8"))),
                    _canonical(posted_filter),
                    f"the constraint of the {preset['id']} preset differs "
                    "between the bindings")
                kvp_query = kvp.filter_constraint()
                post_query = post.filter_constraint()
                self.assertIsInstance(kvp_query, Q)
                self.assertIsInstance(post_query, Q)
                self.assertEqual(
                    kvp_query, post_query,
                    f"the {preset['id']} preset filters differently per "
                    "binding")
