import re
from copy import copy

from lxml import etree
from registry.enums.service import HttpMethodEnum, OGCOperationEnum
from registry.helper.xml import parse_untrusted
from registry.ows_lib.client.core import OgcClient
from registry.ows_lib.csw.builder import CSWBuilder
from registry.ows_lib.request.utils import update_queryparams
from registry.ows_lib.xml.consts import NAMESPACE_LOOKUP
from requests import Request, Response
from requests.exceptions import ChunkedEncodingError, ContentDecodingError
from requests.structures import CaseInsensitiveDict

# the application profile the client asks answers in: the ISO 19139 schema of
# the CSW-ISO-AP profile, the one outputSchema our records are stored under
GMD_OUTPUT_SCHEMA = 'http://www.isotc211.org/2005/gmd'  # NOSONAR normative ISO 19139 gmd outputSchema identifier sent as an OGC parameter value - not a network endpoint


def parse_filter_constraint(xml_constraint):
    """The parsed root of a constraint document meant for the ``FILTER`` language.

    The document must be a wellformed ``ogc:Filter`` without a document type
    declaration; entities a document declares are never expanded by the safe
    parser and a DOCTYPE has no place in a constraint at all.

    :raises ValueError: if the document is none of these.
    """
    try:
        parsed = parse_untrusted(xml_constraint)
    except etree.XMLSyntaxError as err:
        raise ValueError(f'Constraint is not wellformed XML: {err}') from err
    if parsed.getroottree().docinfo.doctype:
        raise ValueError('Constraint must not declare a document type.')
    if parsed.tag != f'{{{NAMESPACE_LOOKUP["ogc"]}}}Filter':
        raise ValueError(
            'Constraint must be an ogc:Filter element.')
    return parsed


class CatalogueServiceClient(OgcClient):

    def send_request(self, request: Request, timeout: int = 10, *args, **kwargs) -> Response:
        try:
            return super().send_request(request=request, timeout=timeout, *args, **kwargs)
        except (ChunkedEncodingError, ContentDecodingError):
            headers = CaseInsensitiveDict(self.session.headers)
            headers.update(request.headers or {})
            if request.method.upper() != "GET" or headers.get("Accept-Encoding", "").lower() == "identity":
                raise
            # Some catalogues advertise the uncompressed length for a gzip body.
            # Retry once without compression; never accept the incomplete body.
            retry_request = copy(request)
            retry_request.headers = CaseInsensitiveDict(request.headers or {})
            retry_request.headers["Accept-Encoding"] = "identity"
            return super().send_request(request=retry_request, timeout=timeout, *args, **kwargs)

    @property
    def get_records_constraints(self):
        return self._capabilities_etree.xpath(
            "./ows:OperationsMetadata/ows:Operation[@name='GetRecords']/ows:Constraint/ows:Value",
            namespaces=self._capabilities_etree.nsmap,
        )

    def queryable_type_name(self):
        """Returns the first matching string of the constraints list which matches the name 'type'"""
        prog = re.compile(r'(\w+:type$)|(^type$)')
        if any((_match := prog.match(item.text)) for item in self.get_records_constraints):
            return _match.group(0)
        else:
            return "type"

    def advertised_max_records(self):
        """The maxRecords limit which the GetRecords constraints of the capabilities name, if the
        service names one.

        This is a hint and never a guarantee: implementations spell the constraint differently, so
        the name is matched case-insensitively with an optional namespace prefix, and harvesting
        asks the service itself before it believes any number (#694).
        """
        prog = re.compile(r"^(\w+:)?maxrecords$", re.IGNORECASE)
        for constraint in self._capabilities_etree.xpath(
            ".//*[local-name()='OperationsMetadata']"
            "/*[local-name()='Operation'][@name='GetRecords']"
            "/*[local-name()='Constraint']"
        ):
            if not prog.match(constraint.get("name") or ""):
                continue
            for value in constraint:
                if (etree.QName(value).localname == "Value"
                        and value.text and value.text.strip().isdigit()):
                    return int(value.text)
        return None

    def get_constraint(self, record_types: list[str]):
        type_name = self.queryable_type_name()
        record_types_filters = [
            f"<ogc:PropertyIsEqualTo><ogc:PropertyName>{type_name}</ogc:PropertyName><ogc:Literal>{record_type}</ogc:Literal></ogc:PropertyIsEqualTo>" for record_type in record_types]

        return f'<ogc:Filter xmlns:ogc="http://www.opengis.net/ogc">{"<ogc:Or>" if record_types_filters.__len__() > 1 else ""}{"".join(record_types_filters)}{"</ogc:Or>" if record_types_filters.__len__() > 1 else ""}</ogc:Filter>'

    def get_records_request(
        self,
        type_names: str = "gmd:MD_Metadata",
        result_type: str = "hits",
        output_schema: str = "http://www.isotc211.org/2005/gmd",  # NOSONAR normative ISO 19139 gmd outputSchema identifier sent as an OGC parameter value - not a network endpoint
        element_set_name: str = "full",
        xml_constraint: str = None,
        cql_constraint: str = None,
        max_records: int = None,
        start_position: int = None,
    ) -> Request:

        params = {
            "VERSION": self.service_version,
            "REQUEST": "GetRecords",
            "SERVICE": "CSW",
            "typeNames": type_names,
            # KVP requests must bind the QName prefixes used by typeNames.
            "NAMESPACE": (
                f"xmlns(gmd={NAMESPACE_LOOKUP['gmd']}),"
                f"xmlns(csw={NAMESPACE_LOOKUP['csw_2_0_2']})"
            ),
            "resultType": result_type,
            "outputSchema": output_schema,
            "elementSetName": element_set_name,
        }

        if xml_constraint:
            params.update({
                "constraintLanguage": "FILTER",
                "CONSTRAINT_LANGUAGE_VERSION": "1.1.0",
                "Constraint": xml_constraint
            })
        elif cql_constraint:
            params.update({
                "constraintLanguage": "CQL_TEXT",
                "CONSTRAINT_LANGUAGE_VERSION": "1.1.0",
                "Constraint": cql_constraint
            })
        if max_records:
            params.update({
                "maxRecords": max_records
            })

        if start_position:
            params.update({
                "startPosition": start_position
            })

        url = update_queryparams(
            url=self.get_operation_url_by_name_and_method(
                OGCOperationEnum.GET_RECORDS, HttpMethodEnum.GET),
            params=params)

        return Request(method="GET", url=url)

    def get_record_by_id_request(
        self,
        id: str,
        output_schema: str = "http://www.isotc211.org/2005/gmd",  # NOSONAR normative ISO 19139 gmd outputSchema identifier sent as an OGC parameter value - not a network endpoint
        element_set_name: str = "full",
    ) -> Request:

        params = {
            "VERSION": self.service_version,
            "SERVICE": "CSW",
            "REQUEST": "GetRecordById",
            "outputSchema": output_schema,
            "elementSetName": element_set_name,
            "id": id,
        }

        url = update_queryparams(
            url=self.get_operation_url_by_name_and_method(
                OGCOperationEnum.GET_RECORD_BY_ID, HttpMethodEnum.GET),
            params=params)

        return Request(method="GET", url=url)

    def get_records_post_request(
        self,
        type_names: str = "gmd:MD_Metadata",
        xml_constraint: str = None,
        max_records: int = None,
        start_position: int = None,
    ) -> Request:
        """The XML binding of ``GetRecords`` for a caller given as a parsed
        ``ogc:Filter``.

        Only a filter can be carried this way: the request document is built by
        ``CSWBuilder`` below the text-escaping form of the server side
        ``OGCRequest``, so the constraint's elements arrive as structured XML, and
        the body is only ever sent with the ``application/xml`` content type. The
        operation is refused before the document is built unless the stored
        capabilities advertise ``Post`` for ``GetRecords``; which persisted url the
        document is sent to is the execution layer's decision, so no url is
        produced here. An unparsable constraint or a document which is not an
        ``ogc:Filter`` is a caller fault and raises ``ValueError``.
        """
        # raises InitialError when the document does not advertise the verb
        self.get_operation_url_by_name_and_method(
            OGCOperationEnum.GET_RECORDS, HttpMethodEnum.POST)

        builder = CSWBuilder(service_version=self.service_version)
        root = builder.build_get_records(
            type_names=type_names,
            result_type="results",
            element_set="full",
            output_schema=GMD_OUTPUT_SCHEMA,
            max_records=max_records,
            start_position=start_position,
        )
        if xml_constraint:
            # the Constraint is a child of the Query and keeps its ogc:Filter
            # element, the shape of tests/django/test_data/csw/get_records_post.xml
            query = root.find(f'{{{NAMESPACE_LOOKUP["csw_2_0_2"]}}}Query')
            constraint = builder.add_foreign_child(
                query, NAMESPACE_LOOKUP['csw_2_0_2'], 'Constraint', version='1.1.0')
            constraint.append(parse_filter_constraint(xml_constraint))

        return Request(
            method="POST",
            url='',
            data=etree.tostring(root, encoding='utf-8', xml_declaration=True),
            headers={'Content-Type': 'application/xml'})

    def advertised_domain_parameters(self) -> list:
        """The ``ParameterName`` values the capabilities advertise for
        ``GetDomain``.

        These are the only properties a ``GetDomain`` may ask for: a catalogue
        which does not name one rejects the request, and asking only what is
        named is what keeps an exploratory UI query from being answered with an
        exception report. An empty list means the service does not implement the
        operation; the search must not depend on it.
        """
        nsmap = self._capabilities_etree.nsmap.copy()
        if None in nsmap:
            # the normalization of get_operation_url_by_name_and_method: a
            # document which spells OWS as its default namespace is addressed
            # by the same prefix
            nsmap["ows"] = nsmap.pop(None)
        return [
            value.text for value in self._capabilities_etree.xpath(
                "./ows:OperationsMetadata/ows:Operation[@name='GetDomain']"
                "/ows:Parameter[@name='ParameterName']/ows:Value",
                namespaces=nsmap,
            ) if value.text
        ]

    def get_domain_request(self, parameter_name: str) -> Request:
        """The KVP request which asks the catalogue for the values of one
        property.

        A property the capabilities do not name is a caller fault and raises
        ``ValueError``; the operation not being advertised at all raises
        ``InitialError`` before anything is built.
        """
        # raises InitialError when the document does not name the operation;
        # its advertised url is the one the request is built on
        url = self.get_operation_url_by_name_and_method(
            OGCOperationEnum.GET_DOMAIN, HttpMethodEnum.GET)
        if parameter_name not in self.advertised_domain_parameters():
            raise ValueError(
                f'The service does not advertise {parameter_name} as a GetDomain '
                'ParameterName.')

        url = update_queryparams(
            url=url,
            params={
                "VERSION": self.service_version,
                "SERVICE": "CSW",
                "REQUEST": "GetDomain",
                "ParameterName": parameter_name,
            })

        return Request(method="GET", url=url)
