"""The dataset download resolver of the ATOM epic (#1887, ATOM-2 of #1885).

The resolver is the single answer to "which download resources does this
dataset publish for this user" - for the ATOM feed, the metadata detail and
the map viewer. These tests hold the boundaries the issue names:

* a link is a download only when the document says so - an
  ``information`` or ``GetCapabilities`` link describes a service and never
  answers a download,
* only the record's own node of that document answers: an aggregated document
  carries one node per member, so the node is asked for by the identity rule
  of the publish - model and ``file_identifier`` of the row - and a document
  which names the record not at all, or more than once, answers nothing,
* distinct urls stay distinct sources: the legacy feed answered one entry for
  layer 61681 and 61689 because it identified sources by name; identity here
  is the normalized url, so the collapse is not repeatable,
* nothing is invented: no rights statement means no descriptor, no geometry
  means ``NONE``, and the feed polygon, the curated geometry and the ISO
  bounding box are reported with their provenance instead of being merged,
* access is the authoritative decision of ``extras.permissions`` - a record
  the user may not read is not answered, an assigned grant answers it, a
  revoked one does not, and anonymous sees the public grant only,
* the resolver reads and never fetches: no request to a linkage, no service
  registration as a side effect, no query per record.

The documents are the ones the resolver reads: ``xml_backup`` of the record
mapped by ``MDMetadataXmlMapper.extract_mapped_values``, which is the only
authority for a link because links are not persisted.
"""
import hashlib
from tempfile import TemporaryDirectory
from unittest.mock import patch
from xml.sax.saxutils import escape

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.contrib.gis.geos import MultiPolygon, Polygon
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import connection
from django.test import SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext, override_settings

from guardian.shortcuts import assign_perm, remove_perm

from accounts.utils import ensure_anonymous_viewer
from extras.permissions import set_public
from registry.atom import (DatasetDownloadResolver, Enumeration,
                           ExtentProvenance, classify_online_link,
                           resolve_downloads)
from registry.enums.metadata import MetadataOriginEnum
from registry.models.metadata import (DatasetMetadataRecord, Licence,
                                      MetadataContact, MetadataRelation)
from registry.models.service import Layer, WebMapService

User = get_user_model()

#: the custom permission the resolver's read decision asks for
VIEW_DATASET = 'registry.view_datasetmetadatarecord'

#: the fixture rows of the wms the service identity test couples a dataset to
TEMPLATE_WMS = "cd16cc1f-3abb-4625-bb96-fbe80dbe23e3"

WFS_GET_FEATURE = ('https://gdi.example.org/wfs?'
                   'service=WFS&version=2.0.0&request=GetFeature'
                   '&typename=de_example_fluren')

#: the two layers of the legacy collapse: same service, same operation,
#: different name parameter - two sources, never one
LAYER_61681 = ('https://gdi.example.org/wfs?service=WFS&version=2.0.0'
               '&request=GetFeature&typename=de_example%3A61681')
LAYER_61689 = ('https://gdi.example.org/wfs?service=WFS&version=2.0.0'
               '&request=GetFeature&typename=de_example%3A61689')

#: the three urls above in the form the resolver answers them: the url of a
#: source is its identity, which lower cases scheme and host, drops the
#: fragment and sorts the query parameters, so it is not the linkage of the
#: document character for character
WFS_GET_FEATURE_IDENTITY = (
    'https://gdi.example.org/wfs?request=GetFeature&service=WFS'
    '&typename=de_example_fluren&version=2.0.0')
LAYER_61681_IDENTITY = (
    'https://gdi.example.org/wfs?request=GetFeature&service=WFS'
    '&typename=de_example%3A61681&version=2.0.0')
LAYER_61689_IDENTITY = (
    'https://gdi.example.org/wfs?request=GetFeature&service=WFS'
    '&typename=de_example%3A61689&version=2.0.0')

GMD_NAMESPACES = (
    'xmlns:gmd="http://www.isotc211.org/2005/gmd"'
    ' xmlns:gco="http://www.isotc211.org/2005/gco"'
    ' xmlns:gmx="http://www.isotc211.org/2005/gmx"'
    ' xmlns:xlink="http://www.w3.org/1999/xlink"')

_CODE_LIST = ('http://www.isotc211.org/2005/resources/Codelist/'
              'gmxCodelists.xml')


def _xml(value):
    """A value as the text of an xml element of the documents below.

    The builders paste urls into a document the way an import does, and a
    query string carries ``&`` (``...?service=WFS&version=2.0.0``): unescaped
    it is an unterminated entity reference, which makes the whole document
    ill-formed for ``parse_untrusted`` and answers no link at all.
    """
    return escape(str(value), {'"': '&quot;', "'": '&apos;'})


def online_link(url, function=None, protocol=None, profile=None, name=None,
                description=None):
    """One ``CI_OnlineResource`` as ``ONLINE_LINKS`` of the mapper reads it.

    The fields are the ones the mapping keeps - everything a document leaves
    out stays absent here, which is what the classification is tested against.
    """
    parts = [f'<gmd:linkage><gmd:URL>{_xml(url)}</gmd:URL></gmd:linkage>']
    for element, value in (('protocol', protocol),
                           ('applicationProfile', profile),
                           ('name', name),
                           ('description', description)):
        if value is not None:
            parts.append(f'<gmd:{element}><gco:CharacterString>{_xml(value)}'
                         f'</gco:CharacterString></gmd:{element}>')
    if function is not None:
        parts.append(
            '<gmd:function><gmd:CI_OnLineFunctionCode'
            f' codeList="{_CODE_LIST}#CI_OnLineFunctionCode"'
            f' codeListValue="{_xml(function)}">{_xml(function)}'
            '</gmd:CI_OnLineFunctionCode></gmd:function>')
    return ('<gmd:onLine><gmd:CI_OnlineResource>' + ''.join(parts)
            + '</gmd:CI_OnlineResource></gmd:onLine>')


def _responsible_party(organisation):
    return ('<gmd:CI_ResponsibleParty><gmd:organisationName>'
            f'<gco:CharacterString>{_xml(organisation)}</gco:CharacterString>'
            '</gmd:organisationName></gmd:CI_ResponsibleParty>')


def _geographic_bbox(bbox):
    west, south, east, north = bbox
    bounds = ''.join(
        f'<gmd:{name}><gco:Decimal>{value}</gco:Decimal></gmd:{name}>'
        for name, value in (
            ('westBoundLongitude', west), ('eastBoundLongitude', east),
            ('southBoundLatitude', south), ('northBoundLatitude', north)))
    return ('<gmd:extent><gmd:EX_Extent><gmd:geographicElement>'
            f'<gmd:EX_GeographicBoundingBox>{bounds}'
            '</gmd:EX_GeographicBoundingBox></gmd:geographicElement>'
            '</gmd:EX_Extent></gmd:extent>')


def dataset_document(identifier, links=(), distributor_links=(), bbox=None):
    """The stored ISO 19139 document of a dataset record.

    Only the branches the resolver reads are there; the document is the
    record's own node (``hierarchyLevel`` is ``dataset``), which is the node
    the resolver is allowed to answer links from.
    """
    distribution = ''
    if links:
        distribution += (
            '<gmd:distributionInfo><gmd:MD_Distribution>'
            '<gmd:transferOptions><gmd:MD_DigitalTransferOptions>'
            + ''.join(links)
            + '</gmd:MD_DigitalTransferOptions></gmd:transferOptions>'
            '</gmd:MD_Distribution></gmd:distributionInfo>')
    if distributor_links:
        distribution += (
            '<gmd:distributionInfo><gmd:MD_Distribution>'
            '<gmd:distributor><gmd:MD_Distributor>'
            '<gmd:distributorTransferOptions>'
            '<gmd:MD_DigitalTransferOptions>'
            + ''.join(distributor_links)
            + '</gmd:MD_DigitalTransferOptions></gmd:distributorTransferOptions>'
            '</gmd:MD_Distributor></gmd:distributor>'
            '</gmd:MD_Distribution></gmd:distributionInfo>')
    text = _xml(identifier)
    return (
        f'<gmd:MD_Metadata {GMD_NAMESPACES}>'
        '<gmd:fileIdentifier>'
        f'<gco:CharacterString>{text}</gco:CharacterString>'
        '</gmd:fileIdentifier>'
        '<gmd:hierarchyLevel><gmd:MD_ScopeCode'
        f' codeList="{_CODE_LIST}#MD_ScopeCode" codeListValue="dataset">'
        'dataset</gmd:MD_ScopeCode></gmd:hierarchyLevel>'
        f'<gmd:contact>{_responsible_party("Herausgeber")}</gmd:contact>'
        '<gmd:identificationInfo><gmd:MD_DataIdentification>'
        '<gmd:citation><gmd:CI_Citation>'
        f'<gmd:title><gco:CharacterString>{text}</gco:CharacterString>'
        '</gmd:title>'
        '<gmd:identifier><gmd:MD_Identifier><gmd:code>'
        f'<gco:CharacterString>{text}</gco:CharacterString></gmd:code>'
        '</gmd:MD_Identifier></gmd:identifier>'
        '</gmd:CI_Citation></gmd:citation>'
        f'<gmd:pointOfContact>{_responsible_party("Stelle")}'
        '</gmd:pointOfContact>'
        + (_geographic_bbox(bbox) if bbox else '')
        + '</gmd:MD_DataIdentification></gmd:identificationInfo>'
        + distribution
        + '</gmd:MD_Metadata>').encode('utf-8')


def aggregated_document(*nodes):
    """Several ``MD_Metadata`` nodes as one stored aggregate document.

    The shape a harvesting leaves behind when a catalogue response carried
    more than one member: the nodes are stored side by side in one file, so
    the record's own node has to be found by its identity, not by its place.
    """
    return (f'<records {GMD_NAMESPACES}>' + ''.join(nodes)
            + '</records>').encode('utf-8')


def download_link(url, **kwargs):
    """A link which states its delivering function and names its format."""
    kwargs.setdefault('function', 'download')
    kwargs.setdefault('name', 'Download')
    return online_link(url, **kwargs)


def expected_source_id(record_pk, identity):
    """The per-source handle the descriptor contract promises (#1887).

    Derived from the record and the source identity alone - never from the
    position of the link in the document, which is what a consumer keying its
    per-source state on ``source_id`` depends on.
    """
    digest = hashlib.sha256(identity.encode('utf-8')).hexdigest()
    return f'{record_pk}:src:{digest[:16]}'


class ClassifyOnlineLinkTests(SimpleTestCase):
    """The one download rule, decided on the link the document carries."""

    def _link(self, **overrides):
        link = {'linkage': 'https://example.org/data.zip', 'function': None,
                'name': None, 'description': None, 'protocol': None,
                'application_profile': None}
        link.update(overrides)
        return link

    def test_a_stated_download_function_answers_a_representation(self):
        representation = classify_online_link(
            self._link(function='download'))
        self.assertIsNotNone(representation)
        self.assertEqual(representation.url, 'https://example.org/data.zip')
        self.assertEqual(representation.function, 'download')
        self.assertEqual(representation.format, 'archive')
        self.assertEqual(representation.enumeration, Enumeration.DIRECT)

    def test_a_function_which_is_not_a_download_answers_nothing(self):
        for function in ('information', 'view', 'search', 'order', 'offline'):
            with self.subTest(function=function):
                self.assertIsNone(
                    classify_online_link(self._link(function=function)))

    def test_a_capabilities_document_is_never_a_download(self):
        """Not even a capabilities url mislabelled as a download answers one."""
        self.assertIsNone(classify_online_link(self._link(
            function='download', protocol='OGC:WMS-1.3.0-http-get-capabilities',
            linkage='https://example.org/wms?REQUEST=GetCapabilities')))
        self.assertIsNone(classify_online_link(
            self._link(linkage='https://example.org/wms?'
                               'request=getcapabilities&service=WMS')))

    def test_without_a_function_only_a_delivering_operation_qualifies(self):
        self.assertIsNotNone(classify_online_link(
            self._link(protocol='OGC:WFS-2.0.0-http-get-feature',
                       linkage=WFS_GET_FEATURE)))
        self.assertIsNone(classify_online_link(
            self._link(linkage='https://example.org/map/viewer')))
        self.assertIsNone(classify_online_link(self._link()))

    def test_an_empty_linkage_answers_nothing(self):
        self.assertIsNone(classify_online_link(self._link(linkage='   ')))
        self.assertIsNone(classify_online_link(self._link(function='download',
                                                          linkage='')))

    def test_the_format_comes_from_the_link_alone(self):
        """The suffix names it; without one the operation token does."""
        self.assertEqual(
            classify_online_link(self._link(
                function='download',
                linkage='https://example.org/a/b/fluren.geojson')).format,
            'geojson')
        self.assertEqual(
            classify_online_link(self._link(
                function='download', protocol='OGC:WFS-2.0.0-http-get-feature',
                linkage=WFS_GET_FEATURE)).format,
            'features')
        self.assertIsNone(classify_online_link(
            self._link(function='download',
                       linkage='https://example.org/daten'))
            .format)

    def test_crs_and_language_come_from_the_query(self):
        representation = classify_online_link(self._link(
            function='download',
            linkage='https://example.org/wfs?SERVICE=WFS&REQUEST=GetFeature'
                    '&typename=x&SRS=EPSG:25832&LANGUAGE=de'))
        self.assertEqual(representation.crs, 'EPSG:25832')
        self.assertEqual(representation.language, 'de')

    def test_a_tile_link_defers_the_enumeration_of_its_parts(self):
        """The tiles of a GetMap are the consumer's to enumerate, never fetched."""
        representation = classify_online_link(self._link(
            function='download', protocol='OGC:WMS-1.3.0-http-get-map',
            linkage='https://example.org/wms?SERVICE=WMS&REQUEST=GetMap'
                    '&LAYERS=61681&CRS=EPSG:25832'))
        self.assertEqual(representation.enumeration, Enumeration.DEFERRED)
        self.assertEqual(representation.format, 'tiles')
        self.assertEqual(representation.crs, 'EPSG:25832')


class DatasetDownloadResolverTests(TestCase):
    """The resolver over stored documents, grants and relations."""

    #: the history rows of test_wms.json name their user by natural key and
    #: loaddata resolves that while it loads, so the users must be loaded
    #: first; the wms rows name their keywords by natural key too, so the
    #: keyword rows must exist before loaddata fills the m2m, which dies in
    #: setUpClass with "Keyword matching query does not exist" otherwise
    fixtures = ["test_users.json", "test_keywords.json", "test_wms.json"]

    @classmethod
    def setUpTestData(cls):
        call_command('sync_role_definitions', verbosity=0)
        ensure_anonymous_viewer()
        cls.contact = MetadataContact.objects.create(name='Atom contact')
        cls.open_data = Licence.objects.create(
            name='CC BY 4.0', identifier='cc-by-4.0',
            symbol_url='https://example.org/cc-by.png',
            description='Namensnennung erforderlich.',
            description_url='https://example.org/cc-by',
            is_open_data=True)
        cls.user = User.objects.create_user(username='atom_reader',
                                            password='x')

    def setUp(self):
        # the backup of a record is a media file; keep it out of the checkout
        media = TemporaryDirectory()
        self.addCleanup(media.cleanup)
        overridden = override_settings(MEDIA_ROOT=media.name)
        overridden.enable()
        self.addCleanup(overridden.disable)
        self.resolver = DatasetDownloadResolver()

    def record(self, code, document=None, **overrides):
        """One dataset record, its document stored the way an import stores it."""
        identifier = f'de.mrmap.{code}'
        fields = {
            'metadata_contact': self.contact,
            'dataset_contact': self.contact,
            'code_space': 'de.mrmap.',
            'code': code,
            'file_identifier': identifier,
            'title': f'{code} dataset',
            'access_constraints': 'Zugriffseinschränkungen: keine.',
        }
        fields.update(overrides)
        if document is not None:
            fields['xml_backup_file'] = SimpleUploadedFile(
                f'{identifier}.xml', document, content_type='text/xml')
        return DatasetMetadataRecord.objects.create(**fields)

    def visible(self, code, document=None, **overrides):
        """A record the test user may read, answered by the resolver."""
        record = self.record(code, document=document, **overrides)
        assign_perm(VIEW_DATASET, self.user, record)
        return record

    def descriptors(self, user=None, pks=None):
        return self.resolver.for_user(user or self.user, pks=pks)

    # -- the document is the authority for a link --------------------------

    def test_a_direct_link_is_answered_as_one_source(self):
        record = self.visible('rr', document=dataset_document(
            'de.mrmap.rr',
            links=[download_link('https://example.org/rr/fluren.zip')]))
        descriptor, = self.descriptors()
        self.assertEqual(descriptor.dataset_uuid, str(record.pk))
        self.assertEqual(descriptor.code, 'rr')
        self.assertEqual(descriptor.code_space, 'de.mrmap.')
        self.assertEqual(descriptor.file_identifier, 'de.mrmap.rr')
        self.assertEqual(descriptor.title, 'rr dataset')
        source, = descriptor.sources
        self.assertEqual(source.url, 'https://example.org/rr/fluren.zip')
        self.assertEqual(source.origin, 'online_link')
        self.assertEqual(source.enumeration, Enumeration.DIRECT)
        self.assertEqual(
            source.source_id,
            expected_source_id(record.pk, 'https://example.org/rr/fluren.zip'))
        representation, = source.representations
        self.assertEqual(representation.function, 'download')
        self.assertEqual(representation.name, 'Download')
        self.assertEqual(representation.format, 'archive')

    def test_links_of_both_distribution_branches_are_sources(self):
        """The distributor's links are as eligible as the distribution's own."""
        self.visible('rr', document=dataset_document(
            'de.mrmap.rr',
            links=[download_link('https://example.org/rr/fluren.zip')],
            distributor_links=[download_link(
                'https://example.org/rr/alt.zip', name='Vertretung')]))
        descriptor, = self.descriptors()
        self.assertEqual(
            [source.origin for source in descriptor.sources],
            ['online_link', 'distributor_online_link'])

    def test_distinct_urls_stay_distinct_sources(self):
        """The collapse of layer 61681 and 61689 must not be repeatable.

        The two links differ in their ``typename`` only - same service, same
        operation, same name - and are therefore two sources.
        """
        record = self.visible('rr', document=dataset_document(
            'de.mrmap.rr',
            links=[download_link(LAYER_61681, name='same name'),
                   download_link(LAYER_61689, name='same name')]))
        descriptor, = self.descriptors()
        self.assertEqual(len(descriptor.sources), 2)
        self.assertEqual(
            [source.url for source in descriptor.sources],
            [LAYER_61681_IDENTITY, LAYER_61689_IDENTITY])
        self.assertEqual(
            [source.source_id for source in descriptor.sources],
            [expected_source_id(record.pk, LAYER_61681_IDENTITY),
             expected_source_id(record.pk, LAYER_61689_IDENTITY)])
        # nothing but the url identifies a source: the shared name is no merge
        self.assertEqual({source.representations[0].name
                          for source in descriptor.sources}, {'same name'})

    def test_a_source_keeps_its_id_when_another_link_is_removed(self):
        """The handle a consumer keys on is the source, not its place.

        ``source_id`` is derived from the record and the normalized url, so a
        curator removing the link which used to be answered before it must not
        move the id of the source which stayed: an enumeration or a selection
        a consumer kept across resolutions would name another source.
        """
        first = 'https://example.org/rr/fluren.zip'
        second = 'https://example.org/rr/alt.zip'
        record = self.visible('rr', document=dataset_document(
            'de.mrmap.rr',
            links=[download_link(first), download_link(second)]))
        descriptor, = self.descriptors()
        ids_before = {source.url: source.source_id
                      for source in descriptor.sources}
        self.assertEqual(len(ids_before), 2)

        # the document loses the link which was answered before this one
        record.xml_backup_file = SimpleUploadedFile(
            'de.mrmap.rr.xml',
            dataset_document('de.mrmap.rr', links=[download_link(second)]),
            content_type='text/xml')
        record.save()

        descriptor, = self.descriptors()
        source, = descriptor.sources
        self.assertEqual(source.url, second)
        self.assertEqual(source.source_id, ids_before[second])

    def test_identical_urls_answer_one_source_with_every_representation(self):
        """Multiple representations of one source: exact duplicates collapse."""
        self.visible('rr', document=dataset_document(
            'de.mrmap.rr',
            links=[download_link('https://example.org/rr/fluren', name='ZIP'),
                   download_link('https://example.org/rr/fluren',
                                 name='Archiv', function='distribution'),
                   download_link('https://example.org/rr/fluren',
                                 name='Archiv', function='distribution')],
            distributor_links=[download_link('https://example.org/rr/fluren',
                                             name='Vertretung')]))
        descriptor, = self.descriptors()
        source, = descriptor.sources
        self.assertEqual(source.origin, 'online_link+distributor_online_link')
        self.assertEqual(
            [representation.name for representation in source.representations],
            ['ZIP', 'Archiv', 'Vertretung'])
        self.assertEqual(
            {representation.function for representation in source.representations},
            {'download', 'distribution'})

    def test_the_identity_of_a_source_is_its_normalized_url(self):
        """Scheme and host case, fragment and query order do not identify."""
        self.visible('rr', document=dataset_document(
            'de.mrmap.rr',
            links=[download_link('HTTPS://Example.ORG/rr/wfs?b=2&a=1#frag'),
                   download_link('https://example.org/rr/wfs?a=1&b=2')]))
        descriptor, = self.descriptors()
        source, = descriptor.sources
        self.assertEqual(source.url, 'https://example.org/rr/wfs?a=1&b=2')

    def test_a_non_download_link_is_not_a_source(self):
        """An ``information`` capabilities link describes the service only."""
        record = self.visible('rr', document=dataset_document(
            'de.mrmap.rr',
            links=[online_link(
                'https://example.org/wms?service=WMS&request=GetCapabilities',
                function='information', name='WMS',
                protocol='OGC:WMS-1.3.0-http-get-capabilities'),
                download_link(WFS_GET_FEATURE, name='WFS',
                              protocol='OGC:WFS-2.0.0-http-get-feature')]))
        descriptor, = self.descriptors()
        source, = descriptor.sources
        self.assertEqual(source.url, WFS_GET_FEATURE_IDENTITY)
        self.assertEqual(descriptor.sources[0].representations[0].name, 'WFS')
        self.assertEqual(descriptor.dataset_uuid, str(record.pk))

    def test_a_record_without_links_is_answered_without_sources(self):
        self.visible('rr', document=dataset_document('de.mrmap.rr'))
        descriptor, = self.descriptors()
        self.assertEqual(descriptor.sources, ())

    def test_missing_or_broken_metadata_is_answered_without_sources(self):
        """A lost or unreadable document must not break a feed request."""
        without_document = self.visible('rr')
        broken = self.visible('rh', document=b'<gmd:MD_Metadata not-xml')
        lost = self.visible('sh', document=dataset_document(
            'de.mrmap.sh',
            links=[download_link('https://example.org/sh/strom.zip')]))
        lost.xml_backup_file.delete()

        descriptors = {descriptor.dataset_uuid: descriptor
                       for descriptor in self.descriptors()}
        self.assertEqual(len(descriptors), 3)
        self.assertEqual(descriptors[str(without_document.pk)].sources, ())
        self.assertEqual(descriptors[str(broken.pk)].sources, ())
        self.assertEqual(descriptors[str(lost.pk)].sources, ())

    def test_only_the_dataset_node_of_a_document_answers_links(self):
        """An aggregated document keeps the links of its other nodes out.

        A harvested aggregate carries one node per member; only the record's
        own ``dataset`` node may answer links - merging the service node's
        links into the dataset would publish another member's sources.
        """
        service_node = (
            f'<gmd:MD_Metadata {GMD_NAMESPACES}>'
            '<gmd:hierarchyLevel><gmd:MD_ScopeCode'
            f' codeList="{_CODE_LIST}#MD_ScopeCode"'
            ' codeListValue="service">service</gmd:MD_ScopeCode>'
            '</gmd:hierarchyLevel>'
            '<gmd:distributionInfo><gmd:MD_Distribution>'
            '<gmd:transferOptions><gmd:MD_DigitalTransferOptions>'
            + download_link('https://other.example.org/aggregated.zip')
            + '</gmd:MD_DigitalTransferOptions></gmd:transferOptions>'
            '</gmd:MD_Distribution></gmd:distributionInfo>'
            '</gmd:MD_Metadata>')
        self.visible('rr', document=aggregated_document(
            dataset_document(
                'de.mrmap.rr',
                links=[download_link(
                    'https://example.org/rr/fluren.zip')]).decode('utf-8'),
            service_node))
        descriptor, = self.descriptors()
        self.assertEqual(
            [source.url for source in descriptor.sources],
            ['https://example.org/rr/fluren.zip'])

    def test_the_node_naming_the_records_file_identifier_is_the_answer(self):
        """A foreign member of the same kind is never the record's node.

        Which node describes the record is decided by the authoritative
        identity rule of the publish (#1244): model and ``fileIdentifier`` of
        the row. The first dataset node of this aggregate is another record's
        - its links and its bounding box belong to that record, and answering
        them under this record's identity is the collapse the issue forbids.
        """
        foreign_node = dataset_document(
            'de.mrmap.fremd',
            links=[download_link('https://foreign.example.org/other.zip')],
            bbox=(1.0, 1.0, 2.0, 2.0)).decode('utf-8')
        own_node = dataset_document(
            'de.mrmap.rr',
            links=[download_link(
                'https://example.org/rr/fluren.zip')]).decode('utf-8')
        self.visible('rr', document=aggregated_document(
            foreign_node, own_node))
        descriptor, = self.descriptors()
        self.assertEqual(
            [source.url for source in descriptor.sources],
            ['https://example.org/rr/fluren.zip'])
        # the foreign node's box is no extent of this record either
        self.assertIsNone(descriptor.extent)
        self.assertEqual(descriptor.extent_provenance, ExtentProvenance.NONE)

    def test_a_document_without_the_records_own_node_answers_no_sources(self):
        """No node of the file names this record: nothing may be attributed to it.

        The resolver mirrors the refusal of the publish instead of guessing a
        node: what it can not identify as this record's document answers no
        sources and no extent, and says so in the log.
        """
        document = aggregated_document(
            dataset_document(
                'de.mrmap.eins',
                links=[download_link(
                    'https://one.example.org/eins.zip')],
                bbox=(1.0, 1.0, 2.0, 2.0)).decode('utf-8'),
            dataset_document(
                'de.mrmap.zwei',
                links=[download_link(
                    'https://two.example.org/zwei.zip')]).decode('utf-8'))
        record = self.visible('rr', document=document)
        with self.assertLogs('MrMap.root', level='WARNING') as logged:
            descriptor, = self.descriptors()
        self.assertEqual(descriptor.sources, ())
        self.assertIsNone(descriptor.extent)
        self.assertEqual(descriptor.extent_provenance, ExtentProvenance.NONE)
        # the refusal is named, with the record it belongs to
        self.assertTrue(any(str(record.pk) in message
                            for message in logged.output), logged.output)

    def test_a_document_naming_the_record_twice_answers_no_sources(self):
        """Two own nodes are not decidable either: the resolver answers nothing."""
        own_node = dataset_document(
            'de.mrmap.rr',
            links=[download_link(
                'https://example.org/rr/fluren.zip')]).decode('utf-8')
        record = self.visible('rrdup', document=aggregated_document(
            own_node, own_node), file_identifier='de.mrmap.rr')
        with self.assertLogs('MrMap.root', level='WARNING') as logged:
            descriptor, = self.descriptors()
        self.assertEqual(str(record.file_identifier), 'de.mrmap.rr')
        self.assertEqual(descriptor.sources, ())
        self.assertIsNone(descriptor.extent)
        self.assertEqual(descriptor.extent_provenance, ExtentProvenance.NONE)
        self.assertTrue(any(str(record.pk) in message
                            for message in logged.output), logged.output)

    # -- extent and rights are never invented -----------------------------

    def test_without_any_geometry_the_extent_is_none(self):
        self.visible('rr', document=dataset_document('de.mrmap.rr'))
        descriptor, = self.descriptors()
        self.assertIsNone(descriptor.extent)
        self.assertEqual(descriptor.extent_provenance, ExtentProvenance.NONE)

    def test_the_bounding_box_of_the_document_is_reported_as_iso_bbox(self):
        self.visible('rr', document=dataset_document(
            'de.mrmap.rr', bbox=(5.9, 52.1, 13.4, 54.9)))
        descriptor, = self.descriptors()
        self.assertEqual(descriptor.extent_provenance,
                         ExtentProvenance.ISO_BBOX)
        self.assertEqual(descriptor.extent['srid'], 4326)
        self.assertTrue(descriptor.extent['wkt'].startswith('MULTIPOLYGON'))
        self.assertIn('13.4', descriptor.extent['wkt'])

    def test_the_curated_geometry_wins_and_is_never_merged_with_the_bbox(self):
        curated = MultiPolygon(Polygon.from_bbox((1.0, 1.0, 2.0, 2.0)))
        curated.srid = 4326
        self.visible('rr', document=dataset_document(
            'de.mrmap.rr', bbox=(5.9, 52.1, 13.4, 54.9)),
            bounding_geometry=curated)
        descriptor, = self.descriptors()
        curated_db_wkt = (
            DatasetMetadataRecord.objects.get(code='rr')
            .bounding_geometry.wkt)
        self.assertEqual(descriptor.extent_provenance,
                         ExtentProvenance.EXTERNAL_GEOMETRY)
        self.assertEqual(descriptor.extent['srid'], 4326)
        # the document's box stays out of the answer: one shape, with its
        # provenance, instead of a blend a consumer could not trace back
        self.assertEqual(descriptor.extent['wkt'], curated_db_wkt)
        self.assertNotIn('13.4', descriptor.extent['wkt'])

    def test_a_record_without_any_rights_statement_is_not_answered(self):
        """A linked layer's capabilities are no consent to publish a download."""
        self.visible('rr', document=dataset_document(
            'de.mrmap.rr',
            links=[download_link('https://example.org/rr/fluren.zip')]),
            access_constraints='', use_limitation='', licence=None)
        self.assertEqual(self.descriptors(), [])

        record = DatasetMetadataRecord.objects.get(code='rr')
        record.access_constraints = 'Zugriffseinschränkungen: keine.'
        record.save()
        descriptor, = self.descriptors()
        self.assertEqual(descriptor.rights.access_constraints,
                         'Zugriffseinschränkungen: keine.')
        self.assertIsNone(descriptor.rights.licence)
        self.assertEqual(len(descriptor.sources), 1)

    def test_the_licence_of_the_record_is_carried_without_placeholders(self):
        self.visible('rr', document=dataset_document(
            'de.mrmap.rr',
            links=[download_link('https://example.org/rr/fluren.zip')]),
            access_constraints='', licence=self.open_data)
        descriptor, = self.descriptors()
        licence = descriptor.rights.licence
        self.assertEqual(licence.name, 'CC BY 4.0')
        self.assertEqual(licence.identifier, 'cc-by-4.0')
        self.assertEqual(licence.symbol_url, 'https://example.org/cc-by.png')
        self.assertEqual(licence.description_url, 'https://example.org/cc-by')
        self.assertTrue(licence.is_open_data)
        self.assertIsNone(descriptor.rights.access_constraints)
        self.assertIsNone(descriptor.rights.use_limitation)

    # -- access is the authoritative decision -----------------------------

    def test_only_an_explicit_grant_answers_the_descriptor(self):
        """Assign, resolve, revoke, resolve: the record follows the grant."""
        record = self.record('rr', document=dataset_document(
            'de.mrmap.rr',
            links=[download_link('https://example.org/rr/fluren.zip')]))

        self.assertEqual(self.descriptors(), [])

        assign_perm(VIEW_DATASET, self.user, record)
        self.assertEqual([descriptor.dataset_uuid
                          for descriptor in self.descriptors()],
                         [str(record.pk)])

        remove_perm(VIEW_DATASET, self.user, record)
        self.assertEqual(self.descriptors(), [])

    def test_anonymous_sees_the_publicly_published_record_only(self):
        public = self.record('rr', document=dataset_document(
            'de.mrmap.rr',
            links=[download_link('https://example.org/rr/fluren.zip')]))
        restricted = self.record('rh', document=dataset_document(
            'de.mrmap.rh',
            links=[download_link('https://example.org/rh/wasser.zip')]))

        self.assertEqual(self.descriptors(user=AnonymousUser()), [])

        set_public(public, True)
        self.assertEqual([descriptor.dataset_uuid
                          for descriptor in self.descriptors(user=AnonymousUser())],
                         [str(public.pk)])
        # an authenticated caller with no grant sees the public row too
        self.assertEqual([descriptor.dataset_uuid
                          for descriptor in self.descriptors()],
                         [str(public.pk)])

        set_public(public, False)
        self.assertEqual(self.descriptors(user=AnonymousUser()), [])
        assign_perm(VIEW_DATASET, self.user, restricted)
        self.assertEqual([descriptor.dataset_uuid
                          for descriptor in self.descriptors()],
                         [str(restricted.pk)])

    def test_the_primary_keys_of_a_page_narrow_the_answer(self):
        first = self.visible('rr', document=dataset_document(
            'de.mrmap.rr',
            links=[download_link('https://example.org/rr/fluren.zip')]))
        self.visible('rh', document=dataset_document(
            'de.mrmap.rh',
            links=[download_link('https://example.org/rh/wasser.zip')]))
        self.assertEqual([descriptor.dataset_uuid
                          for descriptor in self.descriptors(pks=[first.pk])],
                         [str(first.pk)])

    def test_the_module_entry_point_answers_the_resolver(self):
        record = self.visible('rr', document=dataset_document('de.mrmap.rr'))
        self.assertEqual(resolve_downloads(self.user),
                         self.descriptors())
        self.assertEqual(resolve_downloads(self.user, pks=[record.pk]),
                         self.descriptors(pks=[record.pk]))

    # -- the service identity stays separate ------------------------------

    def test_only_a_curated_relation_answers_a_service_identity(self):
        """An imported hint is not a curator's statement about publication."""
        record = self.visible('rr', document=dataset_document(
            'de.mrmap.rr',
            links=[download_link('https://example.org/rr/fluren.zip')]))
        wms = WebMapService.objects.get(pk=TEMPLATE_WMS)
        layer = Layer.objects.get(service=wms, identifier='node1.1.1')

        MetadataRelation.objects.create(
            dataset_metadata=record, layer=layer, is_internal=False,
            origin=MetadataOriginEnum.CATALOGUE.value)
        descriptor, = self.descriptors()
        self.assertEqual(descriptor.service_identities, ())

        MetadataRelation.objects.create(
            dataset_metadata=record, layer=layer, is_internal=True,
            origin=MetadataOriginEnum.EDITOR.value)
        descriptor, = self.descriptors()
        identity, = descriptor.service_identities
        self.assertEqual(identity.service_uuid, str(wms.pk))
        self.assertEqual(identity.service_type, 'wms')
        self.assertEqual(identity.version, '1.3.0')
        self.assertEqual(identity.element_identifier, 'node1.1.1')
        # the dataset identity and the service identity stay apart
        self.assertEqual(descriptor.dataset_uuid, str(record.pk))
        self.assertNotEqual(identity.service_uuid, descriptor.dataset_uuid)

    def test_a_relation_without_a_service_element_answers_no_identity(self):
        record = self.visible('rr', document=dataset_document('de.mrmap.rr'))
        MetadataRelation.objects.create(
            dataset_metadata=record, is_internal=True,
            origin=MetadataOriginEnum.EDITOR.value)
        descriptor, = self.descriptors()
        self.assertEqual(descriptor.service_identities, ())

    # -- bounded work -----------------------------------------------------

    def test_resolution_does_not_query_per_record(self):
        """Records and relations are read in bulk, documents are files."""
        pks = []
        for code in ('rr', 'rh', 'sh'):
            record = self.visible(code, document=dataset_document(
                f'de.mrmap.{code}',
                links=[download_link(f'https://example.org/{code}.zip'),
                       download_link(f'https://other.example.org/{code}.zip')]))
            pks.append(record.pk)

        with CaptureQueriesContext(connection) as page:
            self.assertEqual(len(self.descriptors(pks=pks[:1])), 1)
        with CaptureQueriesContext(connection) as whole:
            self.assertEqual(len(self.descriptors(pks=pks)), 3)
        # one statement for the records, one for the publishable relations:
        # the number is the same whether one record is answered or three
        self.assertGreater(len(page.captured_queries), 0)
        self.assertEqual(len(page.captured_queries),
                         len(whole.captured_queries))

    # -- reads only -------------------------------------------------------

    def test_answering_fetches_nothing_and_writes_nothing(self):
        """A linkage is somebody else's url: the resolver never connects to it.

        The links of a document are handed over as they are stored, so a link
        to a link-local address is answered as a source too - deciding whether
        to follow it is the consumer's, and on the server side that is the host
        policy of ``extras.ssrf`` (#1474), never this resolver's. The two
        layers a fetch of Mr.Map always goes through are therefore blocked
        here: ``requests.Session.request``, which the ``GuardedSession`` of
        that module inherits, and ``HTTPConnection._new_conn``, the socket
        layer its ``HostPolicyMixin`` wraps. Blocking them blocks any fetch
        this feature could grow, while the answer has to stay the same - and
        stays a read: no service is registered, no relation is created.
        """
        self.visible('rr', document=dataset_document(
            'de.mrmap.rr',
            links=[download_link('https://169.254.169.254/latest/meta-data/'),
                   download_link('https://example.org/rr/fluren.zip')]))
        services = WebMapService.objects.count()
        layers = Layer.objects.count()
        relations = MetadataRelation.objects.count()

        fetch = AssertionError('a download link was connected to')
        with patch('requests.Session.request', side_effect=fetch), \
                patch('urllib3.connectionpool.HTTPConnection._new_conn',
                      side_effect=fetch):
            descriptors = self.descriptors()

        self.assertEqual(len(descriptors), 1)
        self.assertEqual(len(descriptors[0].sources), 2)
        # answering is a read: no registration, no edit, no relation
        self.assertEqual(WebMapService.objects.count(), services)
        self.assertEqual(Layer.objects.count(), layers)
        self.assertEqual(MetadataRelation.objects.count(), relations)
