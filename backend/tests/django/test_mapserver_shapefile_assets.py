"""The checked-in mapserver data ships no executable foreign content (#2027).

Code scanning reported ``js/functionality-from-untrusted-source`` for
``docker/mapserver/shapefiles/countries/ne_110m_admin_0_countries.README.html``:
the Natural Earth download page which the vendor archive delivered inside the
download, with its JavaScript, stylesheets and inline emoji loader pointed at
third-party hosts over plain HTTP. Nothing read that page - the map file of the
directory names the shapefile, the compose mount exposes the directory to
MapServer's CGI and no location serves it - but a checked-in asset is scanned
as first-party code and travels with the checkout into the volume the mapserver
service bind-mounts, so the answer is to stop shipping it and to keep the
provenance it carried in a form which cannot execute.

What is pinned here, so the deletion cannot be undone by the next vendor
re-download and cannot take the data with it:

* no HTML document ships beside the map files,
* no shipped mapserver asset loads a script from another file,
* the layer of ``wfs_test_data.map`` still finds every file MapServer needs to
  read it,
* the source, version and public-domain license of the data are still answered
  next to the files.
"""

import pathlib
import re

from django.test import SimpleTestCase

MAPSERVER = pathlib.Path(__file__).resolve().parents[3] / "docker" / "mapserver"
SHAPEFILE_DIR = MAPSERVER / "shapefiles" / "countries"
MAPFILE = MAPSERVER / "mapfiles" / "wfs_test_data.map"
ATTRIBUTION = SHAPEFILE_DIR / "ATTRIBUTION.txt"

# the files MapServer opens together for one SHAPEPATH plus DATA name
REQUIRED_FILES = (".shp", ".shx", ".dbf", ".prj")

HTML_SUFFIXES = (".html", ".htm", ".xhtml")

# what js/functionality-from-untrusted-source answers on: a script element
# whose code arrives from outside the file which asks for it
SCRIPT_LOAD = re.compile(r"<script\b[^>]*\bsrc\s*=", re.IGNORECASE)


class MapserverShapefileAssetTests(SimpleTestCase):
    """The asset contract of the directory mounted into the mapserver."""

    def setUp(self):
        if not MAPSERVER.is_dir():
            # the QA container binds ./backend only, so the mapserver assets of
            # the stack are not inside the image which runs this suite; on a
            # checkout they are there and the checks are real
            self.skipTest(f"no {MAPSERVER} on this runner")

    def _text_assets(self):
        """The shipped assets which can carry markup, not the shapefile blobs."""
        for path in sorted(p for p in MAPSERVER.rglob("*") if p.is_file()):
            if b"\x00" in path.read_bytes()[:512]:
                continue
            yield path

    def test_no_html_document_ships_beside_the_map_files(self):
        """The vendor page stays deleted and is not replaced by another page.

        A re-download of a vendor archive drops its README.html next to the
        data, so the shape of the finding - a web page inside a data directory -
        is what is forbidden here, not only the one file of the alert.
        """
        shipped = [
            path.relative_to(MAPSERVER)
            for path in sorted(MAPSERVER.rglob("*"))
            if path.is_file() and path.suffix.lower() in HTML_SUFFIXES
        ]
        self.assertEqual(shipped, [], "HTML documents shipped as mapserver assets")

    def test_no_shipped_asset_loads_a_script(self):
        """No asset of the mapserver tree executes code it does not own."""
        offenders = [
            path.relative_to(MAPSERVER)
            for path in self._text_assets()
            if SCRIPT_LOAD.search(path.read_text(encoding="utf-8", errors="ignore"))
        ]
        self.assertEqual(offenders, [], "assets loading a script from another file")

    def test_the_map_still_reads_its_shapefile(self):
        """The data of the layer is complete after the asset was removed.

        The check follows the map file's own answer rather than a list kept
        twice: SHAPEPATH names the mounted directory, DATA names the base name
        inside it, and the side files are the ones MapServer opens together
        with the geometry.
        """
        mapfile = MAPFILE.read_text(encoding="utf-8")

        shapepath = re.search(r'SHAPEPATH\s+"([^"]+)"', mapfile)
        data = re.search(r'\bDATA\s+"([^"]+)"', mapfile)
        self.assertIsNotNone(shapepath, "the map file names no SHAPEPATH")
        self.assertIsNotNone(data, "the map file names no DATA")

        # the mount of docker-compose.dev.yml maps this repository directory to
        # the container path the map file was written for
        self.assertEqual(
            shapepath.group(1),
            f"/etc/mapserver/shapefiles/{SHAPEFILE_DIR.name}",
            f"the map file reads {shapepath.group(1)}, which is not mounted",
        )

        base = data.group(1)
        missing = [
            f"{base}{suffix}"
            for suffix in REQUIRED_FILES
            if not (SHAPEFILE_DIR / f"{base}{suffix}").is_file()
        ]
        self.assertEqual(missing, [], "the layer of the map file cannot be read")

    def test_the_provenance_of_the_data_is_still_answered(self):
        """Licensing and source survive the removal of the vendor page.

        Natural Earth data is public domain, so attribution is not a legal
        obligation - but the source and the exact version are what a human
        needs to re-fetch or replace the data, and the deleted page was the
        only place which answered them.
        """
        self.assertTrue(ATTRIBUTION.is_file(), f"no provenance in {SHAPEFILE_DIR}")
        attribution = ATTRIBUTION.read_text(encoding="utf-8")

        version = (SHAPEFILE_DIR / "ne_110m_admin_0_countries.VERSION.txt").read_text(
            encoding="utf-8"
        ).strip()
        self.assertIn(version, attribution, "the shipped version is not named")
        self.assertIn("naturalearthdata.com", attribution, "the source is not named")
        self.assertIn("Public Domain", attribution, "the license is not named")
        self.assertIsNone(
            SCRIPT_LOAD.search(attribution),
            "the provenance note itself loads foreign code",
        )
