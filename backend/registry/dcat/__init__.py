"""The DCAT-AP.de graph layer of the registry.

The one model-to-graph serialisation of dataset metadata records (D2 of
docs/source/development/dcat-consumer-standards-decision.rst): the rdflib
graph built here is the single semantic answer for every DCAT content
negotiation format, not a string template beside the database. The
selection which records enter the graph is the policy of
:mod:`registry.querys.dcat` (#1897); the term mapping follows the profile
of DCAT-AP.de 3.0 on DCAT-AP 3.0.1 / DCAT 3 and GeoDCAT-AP 3.1.0 and is
documented term by term in docs/source/development/dcat-ap-de-mapping.rst.
"""
from registry.dcat.distribution import (  # noqa: F401
    DcatDataService,
    DcatDistribution,
    DcatDistributionBuilder,
    DcatDistributionError,
)
from registry.dcat.graph import (  # noqa: F401
    DcatGraphBuilder,
    DcatMappingError,
    DcatTermDiagnostic,
    assert_mapper_inventory,
    build_catalog_graph,
    build_record_graph,
)
