"""The schema document of the OGC API Records surface, wherever a run sees it.

``docs/ogcapi-records-schema.json`` is the machine-readable contract the
surface of #1907 is written against, and two test modules read it: the
definition test and the link test. Where the document is is decided once here,
and it is never skipped for not being found - a contract test which silently
does not read its contract says nothing.

Two answers, because the tests run from two roots. Inside the image the test
container of the stack mounts ``backend`` as its root and knows the docs of the
checkout through the read-only bind above it, named by
``MRMAP_OGCAPI_RECORDS_SCHEMA`` (docker-compose.dev.yml); outside a container
the checkout is searched upward from this file, since a developer runs the
suite from ``backend``, one level below the root.
"""

import json
import os
from pathlib import Path

#: the document relative to the root of the checkout
RELATIVE = ('docs', 'ogcapi-records-schema.json')


def schema_path():
    """The path of the schema document of the surface."""
    candidates = []
    named = os.environ.get('MRMAP_OGCAPI_RECORDS_SCHEMA')
    if named:
        candidates.append(Path(named))
    here = Path(__file__).resolve()
    for base in here.parents:
        candidates.append(base.joinpath(*RELATIVE))
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise AssertionError(
        'the schema of the surface is neither at %s nor above %s - inside the'
        ' test container it is mounted by docker-compose.dev.yml'
        % (candidates[0], here))


def load_schema():
    """The schema document of the surface, as python."""
    return json.loads(schema_path().read_text(encoding='utf-8'))
