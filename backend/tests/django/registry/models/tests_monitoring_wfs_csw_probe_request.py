"""The WFS and CSW probes ask the service only for what they are bounded to (#742).

``WebFeatureServiceGetFeatureProbe.build_request`` and
``CatalogueServiceGetRecordsProbe.build_request`` turn the configured bound of
a probe into the count parameter of a real GetFeature respectively GetRecords
request - the UI suggestion of a probe is rendered from the very same builder.
Both ows clients forward the number they are given as they get it, so a bound
which is no positive amount at all answered a request without any bound: the
WFS client only refuses a missing count and the CSW client omits ``maxRecords``
for a falsy one, which asks the monitored service for all features or all
records it has.

A ``SimpleTestCase``: the builders only read the probe's fields and the pars-
ed capabilities of the client they are handed by ``run_checks``; nothing touch-
es the database, so the probes and the few referenced rows are unsaved instances
while the services are the real clients over a capabilities document.
"""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import parse_qs, urlparse

from django.apps import apps
from django.test import SimpleTestCase
from registry.models.metadata import ReferenceSystem
from registry.models.monitoring import (
    CatalogueServiceGetRecordsProbe,
    WebFeatureServiceGetFeatureProbe,
)
from registry.ows_lib.csw.csw import CatalogueServiceClient
from registry.ows_lib.wfs.wfs import WebFeatureServiceClient
from requests import Session

CAPABILITIES = Path("tests/django/test_data/capabilities")


def _wfs_client(version="2.0.0"):
    """A web feature service client over the capabilities of a real service."""
    files = {
        "2.0.0": "wfs/2.0.0.xml",
        "1.1.0": "wfs/hamburg_1.1.0.xml"}
    return WebFeatureServiceClient(
        (CAPABILITIES / files[version]).read_bytes(), session=Mock(spec=Session))


def _csw_client():
    """A catalogue service client over the capabilities of a real one, which
    offers a GetRecords operation."""
    return CatalogueServiceClient(
        (CAPABILITIES / "csw/2.0.2.xml").read_bytes(), session=Mock(spec=Session))


def _params(request):
    """The query parameters of a built request, single valued."""
    return {
        key: values[0] if len(values) == 1 else values
        for key, values in parse_qs(urlparse(request.url).query).items()}


class _ScopedFeatureTypes:
    """The scoped feature types of a probe without the database behind them."""

    def __init__(self, *feature_types):
        self._feature_types = list(feature_types)

    def all(self):
        return list(self._feature_types)


class ConfigurableGetFeatureProbe(WebFeatureServiceGetFeatureProbe):
    """A get feature probe whose scoped feature types are given instead of
    queried, like the scoped layers of a get map probe."""

    class Meta:
        # a concrete subclass outside any installed app must say who owns it,
        # or importing this module raises and the whole module is skipped by
        # test discovery
        app_label = "registry"

    # a plain attribute instead of a property: a property would clash with the
    # accessor of the inherited m2m field (fields.E025), while this shadows the
    # m2m descriptor in the subclass and lets the instance value below answer
    # ``probe.feature_types`` without a database
    feature_types = None

    def __init__(self, feature_types=(), **kwargs):
        super().__init__(**kwargs)
        self.feature_types = _ScopedFeatureTypes(*(
            SimpleNamespace(identifier=identifier)
            for identifier in feature_types))


def _set_double_registered(registered):
    """Keep the double out of the app registry except while running.

    ``ConfigurableGetFeatureProbe`` only feeds prepared values into
    ``WebFeatureServiceGetFeatureProbe.get_request`` and is never queried.
    Django registers a model at class creation, so while the double stays in
    the registry the migration autodetector sees a new registry model
    carrying the triggers inherited from its base and reports them as pending
    operations - which breaks every migration plan assertion in the suite,
    not just this module's. Hence it is dropped from the registry at import
    and put back only for the duration of this module's tests, where the
    instances are built.
    """
    model_name = ConfigurableGetFeatureProbe._meta.model_name
    app_models = apps.all_models[ConfigurableGetFeatureProbe._meta.app_label]
    if registered:
        app_models[model_name] = ConfigurableGetFeatureProbe
    else:
        app_models.pop(model_name, None)
    apps.clear_cache()


_set_double_registered(False)


def setUpModule():
    _set_double_registered(True)


def tearDownModule():
    _set_double_registered(False)


class GetFeatureProbeRequestTest(SimpleTestCase):
    """What the get feature probe actually asks the service for."""

    def _probe(self, feature_types=("example:roads",), **fields):
        return ConfigurableGetFeatureProbe(feature_types=feature_types, **fields)

    def test_asks_for_one_feature_only_by_default(self):
        probe = self._probe()

        params = _params(probe.build_request(_wfs_client()))

        self.assertEqual(params["REQUEST"], "GetFeature")
        self.assertEqual(params["SERVICE"], "WFS")
        self.assertEqual(params["TYPENAMES"], "example:roads")
        self.assertEqual(params["COUNT"], "1")

    def test_asks_for_the_configured_amount_of_features(self):
        probe = self._probe(max_features=25)

        params = _params(probe.build_request(_wfs_client()))

        self.assertEqual(params["COUNT"], "25")

    def test_names_the_identifiers_of_all_scoped_feature_types(self):
        probe = self._probe(feature_types=("a:roads", "b:rivers"))

        params = _params(probe.build_request(_wfs_client()))

        self.assertEqual(params["TYPENAMES"], "a:roads,b:rivers")

    def test_1_1_0_is_asked_with_its_own_count_and_type_name_parameter(self):
        probe = self._probe()

        params = _params(probe.build_request(_wfs_client(version="1.1.0")))

        self.assertEqual(params["VERSION"], "1.1.0")
        self.assertEqual(params["TYPENAME"], "example:roads")
        self.assertEqual(params["MAXFEATURES"], "1")
        self.assertNotIn("TYPENAMES", params)
        self.assertNotIn("COUNT", params)

    def test_asks_in_the_configured_reference_system(self):
        probe = self._probe(
            reference_system=ReferenceSystem(prefix="EPSG", code="25832"))

        params = _params(probe.build_request(_wfs_client()))

        self.assertEqual(params["SRSNAME"], "EPSG:25832")

    def test_leaves_the_reference_system_to_the_service_if_unconfigured(self):
        """An unconfigured system is left to the service, never sent as "None"."""
        probe = self._probe()

        request = probe.build_request(_wfs_client())

        params = _params(request)
        self.assertNotIn("SRSNAME", params)
        self.assertNotIn("None", request.url)

    def test_checks_the_answered_document_by_default(self):
        """A feature type which is gone answers with an exception report, which
        is well formed xml - so the feature collection is searched for too."""
        probe = self._probe()

        self.assertTrue(probe.check_response_is_valid_xml)
        self.assertEqual(probe.check_response_does_contain, "FeatureCollection")

    def test_fails_instead_of_asking_for_all_features(self):
        """A bound which bounds nothing would name all features of the service."""
        for bound in (None, 0, -1):
            with self.subTest(bound=bound):
                probe = self._probe(max_features=bound)

                with self.assertRaises(ValueError):
                    probe.build_request(_wfs_client())

    def test_fails_without_a_feature_type_with_an_identifier(self):
        """Without a named feature type the request would ask for everything."""
        for feature_types in ((), ("",), ("  ",), (None,)):
            with self.subTest(feature_types=feature_types):
                probe = self._probe(feature_types=feature_types)

                with self.assertRaises(ValueError):
                    probe.build_request(_wfs_client())


class GetRecordsProbeRequestTest(SimpleTestCase):
    """What the get records probe actually asks the service for."""

    def test_asks_for_one_record_only_by_default(self):
        probe = CatalogueServiceGetRecordsProbe()

        params = _params(probe.build_request(_csw_client()))

        self.assertEqual(params["REQUEST"], "GetRecords")
        self.assertEqual(params["SERVICE"], "CSW")
        self.assertEqual(params["typeNames"], "gmd:MD_Metadata")
        self.assertEqual(params["resultType"], "results")
        self.assertEqual(params["elementSetName"], "summary")
        self.assertEqual(params["maxRecords"], "1")

    def test_asks_for_the_configured_amount_of_records(self):
        probe = CatalogueServiceGetRecordsProbe(max_records=10)

        params = _params(probe.build_request(_csw_client()))

        self.assertEqual(params["maxRecords"], "10")

    def test_asks_for_what_it_was_configured_to_check(self):
        probe = CatalogueServiceGetRecordsProbe(
            type_names="csw:Record",
            result_type="hits",
            element_set_name="brief")

        params = _params(probe.build_request(_csw_client()))

        self.assertEqual(params["typeNames"], "csw:Record")
        self.assertEqual(params["resultType"], "hits")
        self.assertEqual(params["elementSetName"], "brief")

    def test_checks_the_answered_document_by_default(self):
        """A refused request answers with a well formed exception report, so
        the response element of a get records is searched for too."""
        probe = CatalogueServiceGetRecordsProbe()

        self.assertTrue(probe.check_response_is_valid_xml)
        self.assertEqual(probe.check_response_does_contain, "GetRecordsResponse")

    def test_fails_instead_of_asking_for_all_records(self):
        """The CSW client omits maxRecords for a falsy bound, which asks the
        catalogue for all records it has."""
        for bound in (None, 0, -1):
            with self.subTest(bound=bound):
                probe = CatalogueServiceGetRecordsProbe(
                    max_records=bound)

                with self.assertRaises(ValueError):
                    probe.build_request(_csw_client())
