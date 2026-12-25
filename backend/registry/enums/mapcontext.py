"""Persisted choices of the generic map context entries (#1283).

The offering types are the named GeoJSON profiles of OGC 14-055r2. A row of
an unrecognized profile or of an extension is stored as ``EXTENSION`` and
keeps its exact identifier in the offering's own ``offering_type_token``; the
persisted integer is an index for queries, never the exchanged value.
"""
from extras.enums import SmartIntegerChoices

OWC_GEOJSON_REQ = "http://www.opengis.net/spec/owc-geojson/1.0/req"


class OWSOfferingTypeEnum(SmartIntegerChoices):
    """The offering type codes of the OWS Context GeoJSON profile.

    Every offering additionally carries the ``offering_type_token`` it was
    stored with, so the original protocol or extension identifier survives
    save/reopen even for a code this list does not know.
    """
    WMS = 1, f"{OWC_GEOJSON_REQ}/wms"
    WFS = 2, f"{OWC_GEOJSON_REQ}/wfs"
    WCS = 3, f"{OWC_GEOJSON_REQ}/wcs"
    WPS = 4, f"{OWC_GEOJSON_REQ}/wps"
    WMTS = 5, f"{OWC_GEOJSON_REQ}/wmts"
    CSW = 6, f"{OWC_GEOJSON_REQ}/csw"
    GML = 7, f"{OWC_GEOJSON_REQ}/gml"
    KML = 8, f"{OWC_GEOJSON_REQ}/kml"
    GEOTIFF = 9, f"{OWC_GEOJSON_REQ}/geotiff"
    GMLJP2 = 10, f"{OWC_GEOJSON_REQ}/gmljp2"
    GMLCOV = 11, f"{OWC_GEOJSON_REQ}/gmlcov"
    #: any offering whose code is a valid extension outside the named profiles
    EXTENSION = 99, "extension"
