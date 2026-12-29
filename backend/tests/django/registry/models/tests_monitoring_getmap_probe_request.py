"""The GetMap probe asks the service for what it was configured to check (#742).

``GetMapProbe.build_request`` is the one place where the configured extent,
reference system and image format of a probe become the parameters of a real
GetMap request - the UI suggestion is rendered from the very same builder. Be-
fore #742 it ignored its own configuration: it always took the extent from the
first scoped layer, sent the reference system as the literal ``"None"`` when
none was configured, hard coded ``image/png`` and swapped the axis order of
every 1.3.0 request regardless of the requested CRS.

A ``SimpleTestCase``: the builder only reads the probe's fields and the pars-
ed capabilities of the client it is handed by ``run_checks``; nothing touches
the database, so the probe, its layers and the few referenced rows are unsaved
instances, while the service is a real ``WebMapServiceClient`` over a capabili-
ties document.
"""
from types import MethodType, SimpleNamespace
from urllib.parse import parse_qs, urlparse

from unittest.mock import Mock

from django.contrib.gis.gdal import GDALException
from django.contrib.gis.geos import Polygon
from django.test import SimpleTestCase
from registry.models.metadata import MimeType, ReferenceSystem
from registry.models.monitoring import GetMapProbe, _valid_lat_lon_bbox
from registry.ows_lib.wms.wms import WebMapServiceClient
from tests.django.model_isolation import register_model, unregister_model


class _ScopedLayers:
    """The scoped layers of a probe without the database behind them.

    ``build_request`` reads the relation through the inherited attributes CTE
    exactly once; this hands out the same rows the CTE would have returned.
    """

    def __init__(self, *layers):
        self._layers = list(layers)

    def with_inherited_attributes_cte(self):
        return list(self._layers)


def _layer(identifier, bbox=None):
    """A scoped layer with its inherited extent, as the CTE annotates it."""
    return SimpleNamespace(identifier=identifier, bbox_lat_lon_inherited=bbox)


def _reference_system(name):
    """The reference system row a configured probe would point at."""
    prefix, _, code = name.partition(":")
    return ReferenceSystem(prefix=prefix, code=code)


def _mime_type(mime_type):
    """The mime type row a configured probe would point at."""
    return MimeType(mime_type=mime_type)


class ConfigurableGetMapProbe:
    """A GetMap probe whose scoped layers are given instead of queried.

    Deliberately no model subclass: ``GetMapProbe`` is a concrete model, so a
    subclass of it registers an own database table in the app registry. That
    makes the model state of a test run differ from the migrated state and lets
    the autodetector plan ``CreateModel`` operations for the test doubles in
    unrelated migration tests. A probe instance built from the same field
    values provides the real fields with their real defaults; only the scoped
    relation is answered from memory.
    """

    def __init__(self, layers=(), **fields):
        self.probe = GetMapProbe(**fields)
        self.layers = _ScopedLayers(*layers)

    def __getattr__(self, name):
        value = getattr(self.probe, name)
        if isinstance(value, MethodType):
            # bind methods of the production model to this double: they must
            # read the scoped relation of this instance, not the inner probe
            return MethodType(value.__func__, self)
        return value

    def build_request(self, service):
        return GetMapProbe.build_request(self, service)


# defining the class already registered it in the global app registry, where a
# model which is missing from the migration graph haunts the autodetector as a
# pending CreateModel for the whole test run; the test classes which build
# probes of it register it again while they run
unregister_model(ConfigurableGetMapProbe)


def _client(version="1.3.0", formats=("image/png", "image/jpeg"),
            crs_names=("CRS:84", "EPSG:4326", "EPSG:3857"), layers=""):
    """A web map service client over a minimal capabilities document.

    ``crs_names`` are advertised in the GetMap request section, spelled the way
    the given protocol version requires it (``SRS`` for 1.1.1, ``CRS`` for
    1.3.0).
    """
    namespace = 'xmlns="http://www.opengis.net/wms"' if version == "1.3.0" else ""
    root = "WMS_Capabilities" if version == "1.3.0" else "WMT_MS_Capabilities"
    crs_tag = "CRS" if version == "1.3.0" else "SRS"
    exception = "XML" if version == "1.3.0" else "application/vnd.ogc.se_xml"
    capabilities = f"""
        <{root} version="{version}" {namespace} xmlns:xlink="http://www.w3.org/1999/xlink">
            <Service><Name>WMS</Name></Service>
            <Capability>
                <Request>
                    <GetMap>
                        {''.join(f'<Format>{value}</Format>' for value in formats)}
                        {''.join(f'<{crs_tag}>{value}</{crs_tag}>' for value in crs_names)}
                        <DCPType><HTTP><Get>
                            <OnlineResource xlink:href="https://example.test/wms"/>
                        </Get></HTTP></DCPType>
                    </GetMap>
                </Request>
                <Exception><Format>{exception}</Format></Exception>
                {layers}
            </Capability>
        </{root}>
    """.encode()
    return WebMapServiceClient(capabilities)


def _params(request):
    """The query parameters of a built request, single valued."""
    return {
        key: values[0] if len(values) == 1 else values
        for key, values in parse_qs(urlparse(request.url).query).items()}


def _rectangle(west, south, east, north):
    """A geographic polygon which spans the given degrees."""
    return Polygon(
        ((west, south), (east, south), (east, north), (west, north), (west, south)),
        srid=4326)


class _UnreadableExtent:
    """A stored geometry whose extent cannot even be read."""

    def __init__(self, error):
        self._error = error

    @property
    def extent(self):
        raise self._error


class GetMapProbeRequestTest(SimpleTestCase):
    """What the probe actually asks the service for."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        register_model(ConfigurableGetMapProbe)

    @classmethod
    def tearDownClass(cls):
        unregister_model(ConfigurableGetMapProbe)
        super().tearDownClass()

    #: the configured extent of the probes under test
    CONFIGURED = _rectangle(4.0, 1.0, 6.0, 3.0)
    #: an inherited extent differing from the configured one in every ordinate
    INHERITED = _rectangle(8.0, 5.0, 10.0, 7.0)

    def _probe(self, layers=None, **fields):
        return ConfigurableGetMapProbe(
            layers=layers if layers is not None
            # by default one scoped layer which inherits an extent
            else (_layer("layer-1", self.INHERITED),),
            width=512,
            height=256,
            **fields)

    def test_the_configured_extent_is_requested_in_the_configured_crs(self):
        """Configuration wins over what the layers inherit."""
        probe = self._probe(
            bbox_lat_lon=self.CONFIGURED,
            reference_system=_reference_system("EPSG:3857"),
            format=_mime_type("image/jpeg"))

        params = _params(probe.build_request(_client()))

        self.assertEqual(params["BBOX"], "4.0,1.0,6.0,3.0")
        self.assertEqual(params["CRS"], "EPSG:3857")
        self.assertEqual(params["FORMAT"], "image/jpeg")
        self.assertEqual(params["LAYERS"], "layer-1")
        self.assertEqual(params["WIDTH"], "512")
        self.assertEqual(params["HEIGHT"], "256")

    def test_all_scoped_layers_are_requested_with_one_style_each(self):
        probe = self._probe(
            layers=(_layer("a", self.CONFIGURED), _layer("b"), _layer("c")),
            bbox_lat_lon=self.CONFIGURED,
            reference_system=_reference_system("EPSG:3857"))

        params = _params(probe.build_request(_client()))

        self.assertEqual(params["LAYERS"], "a,b,c")
        self.assertEqual(params["STYLES"], ",,")

    def test_a_geographic_crs_asks_1_3_0_for_lat_lon_order(self):
        """1.3.0 expects the axis order of the CRS; EPSG:4326 is lat/lon."""
        probe = self._probe(
            bbox_lat_lon=self.CONFIGURED,
            reference_system=_reference_system("EPSG:4326"))

        params = _params(probe.build_request(_client(version="1.3.0")))

        self.assertEqual(params["BBOX"], "1.0,4.0,3.0,6.0")

    def test_a_projected_crs_asks_1_3_0_for_x_y_order(self):
        probe = self._probe(
            bbox_lat_lon=self.CONFIGURED,
            reference_system=_reference_system("EPSG:3857"))

        params = _params(probe.build_request(_client(version="1.3.0")))

        self.assertEqual(params["BBOX"], "4.0,1.0,6.0,3.0")

    def test_1_1_1_always_gets_the_extent_in_x_y_order(self):
        """For 1.1.1 the version, not the CRS, decides the axis order."""
        probe = self._probe(
            bbox_lat_lon=self.CONFIGURED,
            reference_system=_reference_system("EPSG:4326"))

        params = _params(probe.build_request(
            _client(version="1.1.1", crs_names=("EPSG:4326",))))

        self.assertEqual(params["BBOX"], "4.0,1.0,6.0,3.0")
        self.assertEqual(params["VERSION"], "1.1.1")

    def test_without_configuration_the_advertised_crs_and_format_are_used(self):
        """Nothing configured: a system and a format the service really has."""
        probe = self._probe(bbox_lat_lon=self.CONFIGURED)

        request = probe.build_request(_client(
            formats=("image/gif", "image/jpeg", "application/pdf"),
            crs_names=("EPSG:25832", "EPSG:4326", "CRS:84")))

        params = _params(request)
        self.assertEqual(params["CRS"], "CRS:84")
        self.assertEqual(params["FORMAT"], "image/jpeg")
        self.assertNotIn("None", request.url)

    def test_fallback_prefers_an_advertised_image_format(self):
        """A format which is no image is never suggested for an image."""
        probe = self._probe(bbox_lat_lon=self.CONFIGURED)

        params = _params(probe.build_request(_client(
            formats=("application/pdf", "image/gif"),
            crs_names=("EPSG:4326",))))

        self.assertEqual(params["FORMAT"], "image/gif")
        self.assertEqual(params["CRS"], "EPSG:4326")

    def test_a_service_without_any_preferred_crs_uses_an_advertised_one(self):
        """None of the preferred systems advertised: still a real advertised CRS."""
        probe = self._probe(bbox_lat_lon=self.CONFIGURED)

        params = _params(probe.build_request(_client(
            crs_names=("EPSG:25832", "EPSG:31467"))))

        self.assertEqual(params["CRS"], "EPSG:25832")

    def test_a_service_without_any_preferred_format_uses_an_advertised_one(self):
        """None of the preferred formats advertised: any other image is used."""
        probe = self._probe(bbox_lat_lon=self.CONFIGURED)

        params = _params(probe.build_request(_client(
            formats=("application/pdf", "image/webp"))))

        self.assertEqual(params["FORMAT"], "image/webp")

    def test_the_extent_falls_back_on_the_inherited_extent_of_the_layers(self):
        """The first scoped layer may inherit nothing; a later one supplies it."""
        probe = self._probe(layers=(
            _layer("no-extent"), _layer("has-extent", self.INHERITED)))

        params = _params(probe.build_request(_client(crs_names=("EPSG:3857",))))

        self.assertEqual(params["BBOX"], "8.0,5.0,10.0,7.0")
        self.assertEqual(params["CRS"], "EPSG:3857")

    def test_an_unusable_configured_extent_falls_back_on_the_layers(self):
        """A stored geometry without an area is not sent as if it were valid."""
        probe = self._probe(bbox_lat_lon=_rectangle(4.0, 1.0, 4.0, 3.0))

        params = _params(probe.build_request(_client(crs_names=("EPSG:3857",))))

        self.assertEqual(params["BBOX"], "8.0,5.0,10.0,7.0")

    def test_a_probe_without_any_extent_fails_instead_of_asking_for_all(self):
        probe = self._probe(layers=(_layer("no-extent"), _layer("neither")))

        with self.assertRaises(ValueError):
            probe.build_request(_client(crs_names=("EPSG:3857",)))

    def test_an_unparsable_configured_crs_fails_instead_of_being_suggested(self):
        """A reference system which names no system must not reach the wire."""
        for prefix, code in (
                ("", ""), ("None", ""), ("", "4326"),
                ("EPSG", "abc"), ("not a crs", "1")):
            with self.subTest(prefix=prefix, code=code):
                probe = self._probe(
                    bbox_lat_lon=self.CONFIGURED,
                    reference_system=ReferenceSystem(prefix=prefix, code=code))

                with self.assertRaises(ValueError):
                    probe.build_request(_client())

    def test_a_probe_without_advertised_fallbacks_fails(self):
        """Without a configured value there must be something to fall back on."""
        cases = (
            (_client(formats=("image/png",), crs_names=()),
             "no system advertised"),
            (_client(formats=("application/pdf", "text/plain")),
             "no image format advertised"),
        )
        for client, why in cases:
            with self.subTest(why=why):
                probe = self._probe(bbox_lat_lon=self.CONFIGURED)

                with self.assertRaises(ValueError):
                    probe.build_request(client)

    def test_a_probe_without_layers_fails(self):
        probe = self._probe(layers=(), bbox_lat_lon=self.CONFIGURED)

        with self.assertRaises(ValueError):
            probe.build_request(_client())

    def test_a_configured_system_is_used_even_if_the_service_advertises_none(self):
        """The configuration names a system, so nothing needs to be advertised."""
        probe = self._probe(
            bbox_lat_lon=self.CONFIGURED,
            reference_system=_reference_system("EPSG:25832"))

        params = _params(probe.build_request(
            _client(crs_names=(), layers=_layer_xml("layer-1"))))

        self.assertEqual(params["CRS"], "EPSG:25832")

    def test_a_configured_system_is_refused_when_it_names_no_known_one(self):
        """A system the authority registry does not know cannot be requested."""
        for authority, code in (
                ("", "4326"),             # without a prefix nothing names an authority
                ("EPSG", "not-a-code")):  # a code which is no number at all
            with self.subTest(authority=authority, code=code):
                probe = self._probe(
                    bbox_lat_lon=self.CONFIGURED,
                    reference_system=ReferenceSystem(
                        prefix=authority, code=code))

                with self.assertRaises(ValueError):
                    probe.build_request(_client())

    def test_a_service_without_any_advertised_system_fails(self):
        """Nothing configured and nothing advertised: there is nothing to ask."""
        probe = self._probe(bbox_lat_lon=self.CONFIGURED)

        with self.assertRaisesRegex(ValueError, "advertises none"):
            probe.build_request(_client(crs_names=()))

    def test_a_service_advertising_only_unpreferred_systems_still_answers(self):
        """With no preferred system advertised, the lowest advertised is asked."""
        probe = self._probe(bbox_lat_lon=self.CONFIGURED)

        params = _params(probe.build_request(
            _client(crs_names=("EPSG:31467", "EPSG:25832"))))

        self.assertEqual(params["CRS"], "EPSG:25832")

    def test_the_configured_format_is_used_as_it_is(self):
        """A configured format wins, whatever the service advertises."""
        probe = self._probe(
            bbox_lat_lon=self.CONFIGURED,
            reference_system=_reference_system("EPSG:3857"),
            format=_mime_type("image/tiff"))

        params = _params(probe.build_request(
            _client(formats=("application/pdf", "text/plain"))))

        self.assertEqual(params["FORMAT"], "image/tiff")

    def test_a_service_advertising_only_unpreferred_formats_still_answers(self):
        """With no preferred format advertised, the lowest advertised is asked."""
        probe = self._probe(bbox_lat_lon=self.CONFIGURED)

        params = _params(probe.build_request(
            _client(formats=("image/webp", "image/svg+xml"))))

        self.assertEqual(params["FORMAT"], "image/svg+xml")

    def test_a_service_without_any_advertised_image_format_fails(self):
        """Nothing configured and only non images advertised: no format to ask."""
        probe = self._probe(bbox_lat_lon=self.CONFIGURED)

        with self.assertRaisesRegex(ValueError, "advertises none"):
            probe.build_request(_client(formats=("application/pdf", "text/xml")))


def _layer_xml(identifier, bbox=None):
    """A layer of the capabilities which the scoped layers mirror.

    A client without any layer in its document refuses to build a request at
    all, so the tests which get that far need one; the probe reads its own
    scoped rows, not these.
    """
    extent = (f'<EX_GeographicBoundingBox>'
              f'<westBoundLongitude>{bbox[0]}</westBoundLongitude>'
              f'<eastBoundLongitude>{bbox[2]}</eastBoundLongitude>'
              f'<southBoundLatitude>{bbox[1]}</southBoundLatitude>'
              f'<northBoundLatitude>{bbox[3]}</northBoundLatitude>'
              f'</EX_GeographicBoundingBox>') if bbox else ""
    return (
        f"<Layer><Name>{identifier}</Name>{extent}"
        f"<Style><Name>default</Name></Style></Layer>")


class RequestedCrsFallbackTest(SimpleTestCase):
    """The fallback which reads the advertised systems must not depend on
    the dictionary the ows client parses them into.

    The client hands out its advertised names in insertion order; a service
    which advertised more than one system was never exercised by the request
    tests, which all let the client see exactly one at a time.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        register_model(ConfigurableGetMapProbe)

    @classmethod
    def tearDownClass(cls):
        unregister_model(ConfigurableGetMapProbe)
        super().tearDownClass()

    def _probe(self, **fields):
        return ConfigurableGetMapProbe(
            layers=(_layer("layer-1"),), width=256, height=256, **fields)

    def _client_advertising(self, *names):
        client = Mock(spec=WebMapServiceClient)
        client.is_yx_order.return_value = False
        # the client hands its names out as the set it parsed them into; none
        # of them is preferred, so the fallback has to choose between them
        client.advertised_crs_names.return_value = set(names)
        return client

    def test_the_lowest_of_several_advertised_systems_is_asked(self):
        probe = self._probe(bbox_lat_lon=GetMapProbeRequestTest.CONFIGURED)

        crs = probe._requested_crs(
            self._client_advertising("EPSG:31467", "EPSG:25832", "EPSG:31468"))

        self.assertEqual(crs, "EPSG:25832")

    def test_the_lowest_of_several_advertised_formats_is_asked(self):
        probe = self._probe(bbox_lat_lon=GetMapProbeRequestTest.CONFIGURED)
        client = self._client_advertising()
        client.advertised_get_map_formats.return_value = [
            "image/webp", "image/svg+xml", "application/pdf"]

        self.assertEqual(
            probe._requested_format(client), "image/svg+xml")


class ValidLatLonBboxTest(SimpleTestCase):
    """What counts as a usable extent for the probe and its layers.

    The geometries behind the probe's own extent and the inherited ones of the
    layers come from the database and are only as trustworthy as the import
    which wrote them; every shape the helper cannot turn into a finite, non
    degenerate rectangle must be refused, not forwarded to the service.
    """

    def test_a_missing_polygon_is_no_extent(self):
        self.assertIsNone(_valid_lat_lon_bbox(None))

    def test_a_usable_polygon_gives_its_extent(self):
        self.assertEqual(
            _valid_lat_lon_bbox(_rectangle(4.0, 1.0, 6.0, 3.0)),
            (4.0, 1.0, 6.0, 3.0))

    def test_an_extent_through_the_origin_is_usable(self):
        """0.0 is a coordinate, not a missing value."""
        self.assertEqual(
            _valid_lat_lon_bbox(SimpleNamespace(extent=(0.0, 0.0, 1.0, 2.0))),
            (0.0, 0.0, 1.0, 2.0))

    def test_a_polygon_without_a_readable_extent_is_no_extent(self):
        """A geometry whose extent cannot even be read is refused."""
        for error in (AttributeError, TypeError, ValueError, GDALException):
            with self.subTest(error=error.__name__):
                self.assertIsNone(
                    _valid_lat_lon_bbox(_UnreadableExtent(error())))

    def test_an_extent_with_a_non_numeric_ordinate_is_no_extent(self):
        for extent in ((4.0, 1.0, 6.0, "east"), (None, 1.0, 6.0, 3.0)):
            with self.subTest(extent=extent):
                self.assertIsNone(
                    _valid_lat_lon_bbox(SimpleNamespace(extent=extent)))

    def test_an_extent_which_is_not_a_rectangle_is_no_extent(self):
        for extent in ((), (4.0, 1.0, 6.0), (4.0, 1.0, 6.0, 3.0, 0.0)):
            with self.subTest(extent=extent):
                self.assertIsNone(
                    _valid_lat_lon_bbox(SimpleNamespace(extent=extent)))

    def test_an_extent_with_a_non_finite_ordinate_is_no_extent(self):
        nan = float("nan")
        infinity = float("inf")
        for extent in (
                (nan, 1.0, 6.0, 3.0), (4.0, nan, 6.0, 3.0),
                (-infinity, 1.0, 6.0, 3.0), (4.0, 1.0, 6.0, infinity)):
            with self.subTest(extent=extent):
                self.assertIsNone(
                    _valid_lat_lon_bbox(SimpleNamespace(extent=extent)))

    def test_a_degenerate_or_inverted_rectangle_is_no_extent(self):
        for extent in (
                (4.0, 1.0, 4.0, 3.0),  # one and the same meridian twice
                (4.0, 1.0, 6.0, 1.0),  # one and the same parallel twice
                (6.0, 1.0, 4.0, 3.0),  # the east bound west of the west one
                (4.0, 3.0, 6.0, 1.0)):  # the north bound south of the south one
            with self.subTest(extent=extent):
                self.assertIsNone(
                    _valid_lat_lon_bbox(SimpleNamespace(extent=extent)))
