"""Typed extraction of advertised access links and coupling hints (#670).

`registry.mappers.access` reads the access evidence of an ISO 19139 document
through the single XPath interpretation of the #981 configs and answers it as
frozen typed values. This module is the contract of that reading, derived from
the acceptance criteria of the issue:

* the epic fixtures answer their advertised evidence: the WMS
  GetCapabilities and the WFS GetFeature link of ``dataset.xml``, the distinct
  operation endpoints of ``service.xml``, the operatesOn uuidref/href and the
  SV_CoupledResource coupling data of ``wms-service-metadata.xml``,
* links are classified from the values the document itself carries, while the
  original URLs, protocols and operation names are kept unchanged and every
  item names the XML path it was found at,
* classification reads structured evidence before free text: the OGC
  ``SERVICE`` and ``REQUEST`` parameters of the advertised URL decide, an
  unrelated substring in a host name, description or protocol names neither
  an operation nor a service, and a capabilities request which names no
  service is reported unqualified instead of guessing one,
* the plain ``onLine`` of a contact is no access point,
* a link without a URL is ignored visibly instead of rejecting the otherwise
  readable record, and optional evidence which is absent answers empty,
* an unreadable document is a visible structured outcome, not an exception,
* nothing goes online and no declared entity is expanded: extraction only
  reads the bytes it was given.

Extraction needs no database, so these run as SimpleTestCase - which also
makes any database access during an extraction an error.
"""

import socket
from dataclasses import FrozenInstanceError
from pathlib import Path
from unittest import mock

from django.test import SimpleTestCase
from lxml import etree

from registry.enums.metadata import (
    AccessExtractionFailureEnum,
    AdvertisedLinkKindEnum,
)
from registry.mappers.access import (
    AccessExtraction,
    extract_access_links,
    extract_access_links_from_document,
)

ISO_DATA = Path(__file__).parent / '../../test_data/iso_metadata'
WMS_SERVICE_XML = ISO_DATA / '../wms-service-metadata.xml'

GMD_NS = 'http://www.isotc211.org/2005/gmd'
GCO_NS = 'http://www.isotc211.org/2005/gco'


def document(body, hierarchy='dataset'):
    """A minimal readable record of ``hierarchy`` carrying ``body``."""
    return f'''<gmd:MD_Metadata
        xmlns:gmd="{GMD_NS}" xmlns:gco="{GCO_NS}">
      <gmd:hierarchyLevel>
        <gmd:MD_ScopeCode codeListValue="{hierarchy}"/>
      </gmd:hierarchyLevel>
      {body}
    </gmd:MD_Metadata>'''.encode()


def distribution(*online_resources, prefix='gmd'):
    """The distributionInfo transfer options carrying ``online_resources``
    as one ``gmd:onLine`` element each."""
    links = ''.join(
        f'<{prefix}:onLine><{prefix}:CI_OnlineResource>{item}'
        f'</{prefix}:CI_OnlineResource></{prefix}:onLine>'
        for item in online_resources)
    return (f'<{prefix}:distributionInfo><{prefix}:MD_Distribution>'
            f'<{prefix}:transferOptions>'
            f'<{prefix}:MD_DigitalTransferOptions>{links}'
            f'</{prefix}:MD_DigitalTransferOptions></{prefix}:transferOptions>'
            f'</{prefix}:MD_Distribution></{prefix}:distributionInfo>')


def linkage(url, prefix='gmd'):
    return (f'<{prefix}:linkage><{prefix}:URL>{url}</{prefix}:URL>'
            f'</{prefix}:linkage>')


def distributor_distribution(*online_resources, prefix='gmd'):
    """The distributionInfo distributor transfer options carrying
    ``online_resources``.

    A distributor block is the second place a record advertises an access
    point; it sits one level deeper than ``distribution`` and is read by its
    own mapping spec (#670 review)."""
    links = ''.join(
        f'<{prefix}:onLine><{prefix}:CI_OnlineResource>{item}'
        f'</{prefix}:CI_OnlineResource></{prefix}:onLine>'
        for item in online_resources)
    return (f'<{prefix}:distributionInfo><{prefix}:MD_Distribution>'
            f'<{prefix}:distributor><{prefix}:MD_Distributor>'
            f'<{prefix}:distributorTransferOptions>'
            f'<{prefix}:MD_DigitalTransferOptions>{links}'
            f'</{prefix}:MD_DigitalTransferOptions>'
            f'</{prefix}:distributorTransferOptions></{prefix}:MD_Distributor>'
            f'</{prefix}:distributor></{prefix}:MD_Distribution>'
            f'</{prefix}:distributionInfo>')


def record_of(result):
    """The single record of an extraction which had to succeed."""
    assert result.ok, result.failure_detail
    assert len(result.records) == 1
    return result.records[0]


class FixtureEvidenceTest(SimpleTestCase):
    """What the three fixtures of the epic advertise (#670)."""

    def extract(self, path, **kwargs):
        return extract_access_links(path.read_bytes(), **kwargs)

    def test_the_dataset_links_are_the_wms_and_wfs_candidates(self):
        result = self.extract(
            ISO_DATA / "dataset.xml",
            source_url='https://dwd.example.org/record.xml')
        record = record_of(result)
        self.assertEqual(
            record.file_identifier, 'de.dwd.geoserver.fach.RBSN_FF')
        self.assertEqual(record.model, 'registry.DatasetMetadataRecord')
        self.assertEqual(len(record.access_links), 2)

        wms, wfs = record.access_links
        self.assertEqual(wms.kind, AdvertisedLinkKindEnum.WMS_GET_CAPABILITIES)
        self.assertEqual(
            wms.url,
            'https://maps.dwd.de/geoserver/dwd/RBSN_FF/ows?service=wms'
            '&version=1.3.0&request=GetCapabilities')
        self.assertEqual(wms.protocol,
                         'OGC:WMS-1.3.0-http-get-capabilities')
        self.assertEqual(wms.name, 'WMS Capabilities für RBSN_FF')
        self.assertEqual(wfs.kind, AdvertisedLinkKindEnum.WFS_GET_FEATURE)
        # the advertised URL is kept verbatim, typeNames hint included
        self.assertIn('typeNames=RBSN_FF', wfs.url)
        self.assertEqual(wfs.function, 'download')
        self.assertEqual(record.ignored_link_paths, ())

        for link in record.access_links:
            self.assertEqual(link.source_url,
                             'https://dwd.example.org/record.xml')
            self.assertTrue(link.xml_path.startswith(
                '/gmd:MD_Metadata/gmd:distributionInfo'))

    def test_the_dataset_names_its_resource_identifier_pair(self):
        """The dataset identity is the MD_Identifier pair, not the
        fileIdentifier of the document (docs D1)."""
        record = record_of(self.extract(ISO_DATA / "dataset.xml"))
        self.assertEqual(record.resource_identifier.code,
                         'de.dwd.geoserver.fach.RBSN_FF')
        self.assertEqual(
            record.resource_identifier.code_space,
            'https://registry.gdi-de.org/id/de.bund.dwd/')
        self.assertEqual(
            record.file_identifier, 'de.dwd.geoserver.fach.RBSN_FF')

    def test_the_service_keeps_its_operations_as_distinct_endpoints(self):
        record = record_of(self.extract(ISO_DATA / "service.xml"))
        self.assertEqual(
            [(op.name, op.dcp, op.url) for op in record.advertised_operations],
            [
                ('GetCapabilities', 'WebServices',
                 'https://www.lfu.bayern.de/gdi/wms/geologie/'
                 'rohstoff_gewinnungsstellen?REQUEST=GetCapabilities&SERVICE=WMS'),
                ('GetFeatureInfo', 'WebServices',
                 'https://www.lfu.bayern.de/gdi/wms/geologie/'
                 'rohstoff_gewinnungsstellen?'),
                ('GetMap', 'WebServices',
                 'https://www.lfu.bayern.de/gdi/wms/geologie/'
                 'rohstoff_gewinnungsstellen?'),
            ])
        for position, operation in enumerate(record.advertised_operations):
            self.assertTrue(operation.xml_path.endswith(
                f'/srv:containsOperations[{position + 1}]'
                '/srv:SV_OperationMetadata'))
        self.assertEqual(
            [link.kind for link in record.access_links],
            [AdvertisedLinkKindEnum.WMS,
             AdvertisedLinkKindEnum.WMS_GET_CAPABILITIES])

    def test_the_wms_service_record_retains_its_coupling_data(self):
        record = record_of(self.extract(WMS_SERVICE_XML))
        self.assertEqual(len(record.access_links), 1)
        self.assertEqual(
            record.access_links[0].kind,
            AdvertisedLinkKindEnum.WMS_GET_CAPABILITIES)
        self.assertEqual(
            record.access_links[0].protocol,
            'http://www.opengis.net/def/serviceType/ogc/wms')
        self.assertEqual(
            [op.name for op in record.advertised_operations],
            ['GetCapabilities', 'GetMap', 'GetFeatureInfo'])

        # the operatesOn uuidref and href are distinct evidence of one
        # reference, and the coupled resources are a kind of their own (D4)
        self.assertEqual(len(record.operates_on), 1)
        operates_on = record.operates_on[0]
        self.assertEqual(
            operates_on.uuidref, '19A39B3A-2D9E-4805-A5E6-56A5CA3EC8CB')
        self.assertEqual(
            operates_on.href,
            'https://registry.gdi-de.org/id/de.hh/'
            '72796D51-86BC-4343-AE77-85ECAFFACF15')
        self.assertEqual(
            [(coupling.identifier, coupling.operation_name,
              coupling.scoped_name)
             for coupling in record.coupled_resources],
            [('https://registry.gdi-de.org/id/de.hh/'
              '72796D51-86BC-4343-AE77-85ECAFFACF15', name, None)
             for name in ('GetCapabilities', 'GetMap', 'GetFeatureInfo')])

    def test_the_records_of_a_wrapped_document_stay_apart(self):
        """One MD_Metadata node per record, the flat view keeps document
        order (#981 shape)."""
        wrapper = etree.Element('wrapper')
        for path in (ISO_DATA / "dataset.xml", WMS_SERVICE_XML):
            root = etree.fromstring(path.read_bytes())
            for md in root.xpath("//*[local-name()='MD_Metadata']"):
                wrapper.append(etree.fromstring(etree.tostring(md)))
        result = extract_access_links(etree.tostring(wrapper))
        self.assertTrue(result.ok)
        self.assertEqual(
            [record.model for record in result.records],
            ['registry.DatasetMetadataRecord',
             'registry.ServiceMetadataRecord'])
        self.assertEqual(
            [link.kind for link in result.access_links],
            [AdvertisedLinkKindEnum.WMS_GET_CAPABILITIES,
             AdvertisedLinkKindEnum.WFS_GET_FEATURE,
             AdvertisedLinkKindEnum.WMS_GET_CAPABILITIES])


class LinkClassificationTest(SimpleTestCase):
    """The kind is read from the values of the link itself."""

    def link(self, online_resource, **kwargs):
        return record_of(extract_access_links(
            document(distribution(online_resource)), **kwargs)).access_links[0]

    def test_repeated_links_are_answered_in_document_order(self):
        record = record_of(extract_access_links(document(distribution(
            linkage('https://a.example.org/wms?request=GetCapabilities'),
            linkage('https://b.example.org/wfs?request=GetFeature'),
            linkage('https://c.example.org/svc'),
        ))))
        self.assertEqual(
            [link.url for link in record.access_links],
            ['https://a.example.org/wms?request=GetCapabilities',
             'https://b.example.org/wfs?request=GetFeature',
             'https://c.example.org/svc'])
        self.assertEqual(
            [link.kind for link in record.access_links],
            [AdvertisedLinkKindEnum.WMS_GET_CAPABILITIES,
             AdvertisedLinkKindEnum.WFS_GET_FEATURE,
             AdvertisedLinkKindEnum.LINK])
        # the mapper's own traversal names each item's node
        self.assertEqual(
            [link.xml_path for link in record.access_links],
            [f'/gmd:MD_Metadata/gmd:distributionInfo/gmd:MD_Distribution/'
             f'gmd:transferOptions/gmd:MD_DigitalTransferOptions/'
             f'gmd:onLine[{number}]/gmd:CI_OnlineResource'
             for number in (1, 2, 3)])

    def test_the_protocol_string_names_the_service_family(self):
        link = self.link(
            linkage('https://cat.example.org/csw')
            + '<gmd:protocol><gco:CharacterString>OGC:CSW-2.0.2-http-get-'
              'record_ids</gco:CharacterString></gmd:protocol>')
        self.assertEqual(link.kind, AdvertisedLinkKindEnum.CSW)
        self.assertEqual(link.protocol,
                         'OGC:CSW-2.0.2-http-get-record_ids')

    def test_the_request_in_the_url_names_the_operation(self):
        """The ``REQUEST`` parameter of the URL is the strongest statement of
        what the link answers; no name, description or protocol names a
        different operation in its place (#670 review). Only a link whose URL
        names no request reads one from its free text, where the longer
        operation name wins."""
        # the name names the WMS operation, but the URL advertises a WFS
        # GetFeature - the URL decides
        link = self.link(
            linkage('https://svc.example.org/ows?service=WFS&amp;request='
                    'GetFeature')
            + '<gmd:name><gco:CharacterString>WMS GetFeatureInfo'
              '</gco:CharacterString></gmd:name>')
        self.assertEqual(link.kind, AdvertisedLinkKindEnum.WFS_GET_FEATURE)

        # without URL evidence the name decides, and GetFeatureInfo is the
        # longer name of the WMS operation, not a WFS GetFeature
        link = self.link(
            linkage('https://svc.example.org/ows')
            + '<gmd:name><gco:CharacterString>WMS GetFeatureInfo'
              '</gco:CharacterString></gmd:name>')
        self.assertEqual(link.kind,
                         AdvertisedLinkKindEnum.WMS_GET_FEATURE_INFO)

        # the same precedence within one source
        link = self.link(
            linkage('https://svc.example.org/ows?request=GetFeatureInfo'))
        self.assertEqual(link.kind,
                         AdvertisedLinkKindEnum.WMS_GET_FEATURE_INFO)

    def test_a_csw_get_capabilities_link_is_not_read_as_get_records(self):
        """A CSW capabilities answer is a CSW capabilities answer; only a
        link which advertises GetRecords is an ingest route (#670 review).
        The original URL travels with the link unchanged."""
        url = 'https://cat.example.org/records?SERVICE=CSW&amp;REQUEST=' \
              'GetCapabilities'
        link = self.link(linkage(url))
        self.assertEqual(link.kind,
                         AdvertisedLinkKindEnum.CSW_GET_CAPABILITIES)
        self.assertEqual(link.url,
                         'https://cat.example.org/records?SERVICE=CSW'
                         '&REQUEST=GetCapabilities')

        link = self.link(
            linkage('https://cat.example.org/records?SERVICE=CSW&amp;REQUEST='
                    'GetRecords'))
        self.assertEqual(link.kind, AdvertisedLinkKindEnum.CSW_GET_RECORDS)

    def test_a_capabilities_link_is_qualified_only_by_service_evidence(self):
        """GetCapabilities is the one request every OGC service speaks: it
        stays unqualified unless the link names a service itself, and the
        ``SERVICE`` parameter wins over any other substring (#670 review)."""
        link = self.link(
            linkage('https://svc.example.org/ows?REQUEST=GetCapabilities'))
        self.assertEqual(link.kind, AdvertisedLinkKindEnum.GET_CAPABILITIES)

        for service, kind in (
                ('WMS', AdvertisedLinkKindEnum.WMS_GET_CAPABILITIES),
                ('WFS', AdvertisedLinkKindEnum.WFS_GET_CAPABILITIES),
                ('CSW', AdvertisedLinkKindEnum.CSW_GET_CAPABILITIES)):
            with self.subTest(service=service):
                link = self.link(linkage(
                    f'https://wfs.example.org/ows?SERVICE={service}'
                    '&amp;REQUEST=GetCapabilities'))
                self.assertEqual(link.kind, kind)

        # a host name spelling wfs is no service evidence
        link = self.link(
            linkage('https://wfs-inspect.example.org/ogc?REQUEST='
                    'GetCapabilities'))
        self.assertEqual(link.kind, AdvertisedLinkKindEnum.GET_CAPABILITIES)

        # the name and description of the link do qualify the request
        link = self.link(
            linkage('https://svc.example.org/ows?REQUEST=GetCapabilities')
            + '<gmd:description><gco:CharacterString>WMS der Stadt'
              '</gco:CharacterString></gmd:description>')
        self.assertEqual(link.kind,
                         AdvertisedLinkKindEnum.WMS_GET_CAPABILITIES)

    def test_an_unrelated_substring_invents_no_operation_or_service(self):
        """Operations and services come from the values which name them, not
        from an incidental substring of another value (#670 review)."""
        # a description mentioning other operations can not replace the
        # request the URL advertises
        link = self.link(
            linkage('https://svc.example.org/ows?SERVICE=WMS&amp;REQUEST='
                    'GetCapabilities')
            + '<gmd:description><gco:CharacterString>Liefert auch '
              'GetFeatureInfo und GetMap Angaben</gco:CharacterString>'
              '</gmd:description>')
        self.assertEqual(link.kind,
                         AdvertisedLinkKindEnum.WMS_GET_CAPABILITIES)

        # a host name spelling wms is no service evidence at all
        link = self.link(linkage('https://wms.example.org/info'))
        self.assertEqual(link.kind, AdvertisedLinkKindEnum.LINK)

        # the path of the URL is service evidence segment by segment
        link = self.link(
            linkage('https://svc.example.org/ogc/wfs/service'))
        self.assertEqual(link.kind, AdvertisedLinkKindEnum.WFS)

    def test_the_download_function_offers_a_download(self):
        link = self.link(
            linkage('https://dl.example.org/data.csv')
            + '<gmd:function><gmd:CI_OnLineFunctionCode '
              'codeListValue="download"/></gmd:function>')
        self.assertEqual(link.kind, AdvertisedLinkKindEnum.DOWNLOAD)

    def test_the_download_function_decides_alone(self):
        """A link whose function code names something else is no download,
        however often its own words say the word; only a link which codes no
        function at all may say "download" itself (#670 review)."""
        link = self.link(
            linkage('https://svc.example.org/DownloadCentre')
            + '<gmd:name><gco:CharacterString>Download Centre'
              '</gco:CharacterString></gmd:name>'
            + '<gmd:function><gmd:CI_OnLineFunctionCode '
              'codeListValue="information">Information'
              '</gmd:CI_OnLineFunctionCode></gmd:function>')
        self.assertEqual(link.kind, AdvertisedLinkKindEnum.LINK)

    def test_an_unnamed_link_is_a_plain_link_not_a_failure(self):
        link = self.link(linkage('https://more.example.org/info'))
        self.assertEqual(link.kind, AdvertisedLinkKindEnum.LINK)
        self.assertEqual(link.url, 'https://more.example.org/info')

    def test_the_namespace_prefixes_are_not_matched_by_spelling(self):
        # the same record as in the repeated links test, spelled ns0/ns1
        xml = document(distribution(
            '<ns0:linkage><ns0:URL>https://a.example.org/wms?request='
            'GetCapabilities</ns0:URL></ns0:linkage>', prefix='ns0'))
        xml = (xml.replace(b'xmlns:gmd=', b'xmlns:ns0=')
                  .replace(b'xmlns:gco=', b'xmlns:ns1=')
                  .replace(b'gmd:', b'ns0:')
                  .replace(b'gco:', b'ns1:'))
        record = record_of(extract_access_links(xml))
        self.assertEqual(
            record.access_links[0].kind,
            AdvertisedLinkKindEnum.WMS_GET_CAPABILITIES)

    def test_a_contact_online_resource_is_no_access_point(self):
        contact = (
            '<gmd:contact><gmd:CI_ResponsibleParty>'
            '<gmd:contactInfo><gmd:CI_Contact>'
            '<gmd:onlineResource><gmd:CI_OnlineResource>'
            f'{linkage("https://contact.example.org/home")}'
            '</gmd:CI_OnlineResource></gmd:onlineResource>'
            '</gmd:CI_Contact></gmd:contactInfo>'
            '</gmd:CI_ResponsibleParty></gmd:contact>')
        record = record_of(extract_access_links(document(
            contact + distribution(linkage('https://dl.example.org/data.csv')))))
        self.assertEqual([link.url for link in record.access_links],
                         ['https://dl.example.org/data.csv'])


class ServiceDistributorLinksTest(SimpleTestCase):
    """A service record may advertise its endpoint in its distributor block.

    ``gmd:distributionInfo`` is a child of ``MD_Metadata`` itself, so the
    distributor evidence a dataset carries is a service's evidence too; a
    service which named its endpoint only there would otherwise come back
    advertising nothing at all (#670 review)."""

    def test_a_service_advertises_its_endpoint_in_its_distributor(self):
        xml = document(
            distributor_distribution(
                linkage('https://svc.example.org/ogc/wms?service=WMS&amp;'
                        'request=GetCapabilities')),
            hierarchy='service')
        record = record_of(extract_access_links(xml))
        self.assertEqual(record.hierarchy_level, 'service')
        self.assertEqual(len(record.access_links), 1)
        link = record.access_links[0]
        self.assertEqual(
            link.url,
            'https://svc.example.org/ogc/wms?service=WMS&request='
            'GetCapabilities')
        self.assertEqual(link.kind,
                         AdvertisedLinkKindEnum.WMS_GET_CAPABILITIES)

    def test_a_distributor_link_without_a_url_is_ignored_visibly(self):
        """The provenance the traversal named reaches the ignored evidence of
        the distributor block too, not only the one of the plain block."""
        xml = document(
            distributor_distribution('<gmd:linkage gco:nilReason="missing"/>'),
            hierarchy='service')
        record = record_of(extract_access_links(xml))
        self.assertEqual(record.access_links, ())
        self.assertEqual(
            record.ignored_link_paths,
            ('/gmd:MD_Metadata/gmd:distributionInfo/gmd:MD_Distribution/'
             'gmd:distributor/gmd:MD_Distributor/'
             'gmd:distributorTransferOptions/gmd:MD_DigitalTransferOptions/'
             'gmd:onLine[1]/gmd:CI_OnlineResource',))


class IgnoredEvidenceTest(SimpleTestCase):
    """Nothing readable is rejected by an unusable part (#670)."""

    def test_a_link_without_a_url_is_ignored_visibly(self):
        record = record_of(extract_access_links(document(distribution(
            linkage(''),
            '<gmd:linkage gco:nilReason="missing"/>',
            linkage('https://dl.example.org/a.zip'),
        ))))
        self.assertEqual([link.url for link in record.access_links],
                         ['https://dl.example.org/a.zip'])
        self.assertEqual(
            record.ignored_link_paths,
            tuple(
                '/gmd:MD_Metadata/gmd:distributionInfo/'
                'gmd:MD_Distribution/gmd:transferOptions/'
                'gmd:MD_DigitalTransferOptions/'
                f'gmd:onLine[{number}]/gmd:CI_OnlineResource'
                for number in ('1', '2')))

    def test_absent_optional_evidence_is_empty_not_missing(self):
        record = record_of(extract_access_links(document('')))
        self.assertEqual(record.access_links, ())
        self.assertEqual(record.advertised_operations, ())
        self.assertEqual(record.operates_on, ())
        self.assertEqual(record.coupled_resources, ())
        self.assertEqual(record.ignored_link_paths, ())
        self.assertIsNone(record.resource_identifier)
        self.assertIsNone(record.file_identifier)


class StructuredFailureTest(SimpleTestCase):
    """An unreadable document is an answer, not a crash."""

    def test_malformed_xml_reports_invalid_xml(self):
        result = extract_access_links(b'<gmd:MD_Metadata <broken')
        self.assertFalse(result.ok)
        self.assertEqual(result.records, ())
        self.assertEqual(result.failure_reason,
                         AccessExtractionFailureEnum.INVALID_XML)
        self.assertTrue(result.failure_detail)

    def test_readable_xml_without_a_record_reports_no_record(self):
        result = extract_access_links(
            b'<Root xmlns="http://www.isotc211.org/2005/gmd"/>')
        self.assertFalse(result.ok)
        self.assertEqual(result.failure_reason,
                         AccessExtractionFailureEnum.NO_RECORD)
        self.assertTrue(result.failure_detail)

    def test_a_document_without_a_hierarchy_level_reports_no_record(self):
        result = extract_access_links(
            b'<gmd:MD_Metadata xmlns:gmd="http://www.isotc211.org/2005/gmd"/>')
        self.assertFalse(result.ok)
        self.assertEqual(result.failure_reason,
                         AccessExtractionFailureEnum.NO_RECORD)

    def test_an_unmapped_kind_reports_unsupported_kind(self):
        result = extract_access_links(
            (ISO_DATA / "dataset.xml").read_bytes(), hierarchy_level='series')
        self.assertFalse(result.ok)
        self.assertEqual(result.failure_reason,
                         AccessExtractionFailureEnum.UNSUPPORTED_KIND)
        self.assertTrue(result.failure_detail)

    def test_a_defect_of_the_mapper_is_not_reported_as_an_answer(self):
        """A ``ValueError`` the mapper did not name for the document itself is
        a defect of MrMap; it travels to the caller instead of hiding behind a
        plausible failure reason (#670 review)."""
        with mock.patch(
                'registry.mappers.xml_mapper.XmlMapper.mapped_values',
                side_effect=ValueError('a config parser broke')):
            with self.assertRaisesRegex(ValueError, 'config parser broke'):
                extract_access_links(
                    (ISO_DATA / "dataset.xml").read_bytes())

    def test_extraction_never_goes_online(self):
        # a URL is evidence to report, never something to request
        with mock.patch.object(
                socket, 'socket',
                side_effect=AssertionError('extraction went online')):
            result = extract_access_links(
                (ISO_DATA / "dataset.xml").read_bytes())
        self.assertTrue(result.ok)
        self.assertTrue(result.access_links)

    def test_a_declared_external_entity_is_never_expanded(self):
        xml = document(distribution(
            '<gmd:linkage><gmd:URL>https://a.example.org/&secret;'
            '</gmd:URL></gmd:linkage>')).decode()
        xxe = (
            '<?xml version="1.0"?>'
            '<!DOCTYPE gmd:MD_Metadata [<!ENTITY secret SYSTEM '
            '"file:///etc/passwd">]>'
            + xml).encode()
        with mock.patch.object(
                socket, 'socket',
                side_effect=AssertionError('extraction went online')):
            result = extract_access_links(xxe)
        # either the document was read - and then no link carries the file -
        # or lxml refused it outright; the file content never arrives either way
        if result.ok:
            self.assertTrue(all(
                'root:' not in link.url for link in result.access_links))
        else:
            self.assertEqual(result.failure_reason,
                             AccessExtractionFailureEnum.INVALID_XML)


class DocumentExtractionTest(SimpleTestCase):
    """The stored document entry point reads the backup and nothing else."""

    class StoredDocument:
        """The two attributes of a stored Document the extraction reads."""

        def __init__(self, content, origin_url=None):
            self._content = content
            self.origin_url = origin_url

        @property
        def xml_backup(self):
            return self._content

    class BrokenBackupDocument:
        """A stored document whose backup can not be read at all.

        `Document.xml_backup` opens the stored file and only answers b"" for
        a field which has no name; a backup whose file is gone from disk
        raises, which is the state the publish reads the property against
        too (`publish._stored_document`)."""

        def __init__(self, error):
            self._error = error
            self.origin_url = 'https://csw.example.org/records/1.xml'

        @property
        def xml_backup(self):
            raise self._error

    def test_the_backup_and_its_origin_are_extracted(self):
        result = extract_access_links_from_document(self.StoredDocument(
            (ISO_DATA / "dataset.xml").read_bytes(),
            origin_url='https://csw.example.org/records/1.xml'))
        self.assertTrue(result.ok)
        self.assertTrue(result.access_links)
        self.assertTrue(all(
            link.source_url == 'https://csw.example.org/records/1.xml'
            for link in result.access_links))

    def test_a_document_without_an_origin_url_needs_none(self):
        document = self.StoredDocument(
            (ISO_DATA / "dataset.xml").read_bytes())
        del document.origin_url
        result = extract_access_links_from_document(document)
        self.assertTrue(result.ok)
        self.assertIsNone(result.access_links[0].source_url)

    def test_an_unreadable_backup_fails_visibly(self):
        # Document.xml_backup answers b"" for a backup field without a name
        result = extract_access_links_from_document(self.StoredDocument(b''))
        self.assertFalse(result.ok)
        self.assertEqual(result.failure_reason,
                         AccessExtractionFailureEnum.INVALID_XML)
        self.assertTrue(result.failure_detail)

    def test_a_backup_that_can_not_be_opened_fails_visibly(self):
        """A stored document whose backup file is gone has no backup to read:
        that is INVALID_XML with the reason, not a record which advertised
        nothing and not a crash of the harvest (#670 review)."""
        for error in (
                FileNotFoundError(2, 'No such file or directory: xml_backup'),
                OSError(5, 'Input/output error'),
                ValueError('This document cannot have an associated file.')):
            with self.subTest(error=type(error).__name__):
                result = extract_access_links_from_document(
                    self.BrokenBackupDocument(error))
                self.assertFalse(result.ok)
                self.assertEqual(
                    result.failure_reason,
                    AccessExtractionFailureEnum.INVALID_XML)
                self.assertIn(str(error), result.failure_detail)
                self.assertEqual(result.records, ())


class AccessExtractionShapeTest(SimpleTestCase):
    """The result itself is inert and inspectable."""

    def test_an_empty_extraction_is_not_ok(self):
        empty = AccessExtraction()
        self.assertFalse(empty.ok)
        self.assertIsNone(empty.failure_reason)
        self.assertEqual(empty.access_links, ())

    def test_the_answered_values_cannot_be_changed(self):
        result = extract_access_links((ISO_DATA / "dataset.xml").read_bytes())
        link = result.access_links[0]
        with self.assertRaises(FrozenInstanceError):
            link.url = 'https://evil.example.org/'
