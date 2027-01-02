# the profile resource of the metadata editor (#1240, #1243): the seeded
# `iso19139-generic` row with its sections and its structural rules. The
# model arrived with the initial schema; this is the data every database of
# the instance is expected to hold. Rules are data, evaluated on save
# (#1243) and client-side by the editor (#1245) from the profile resource;
# the rule shape is defined by registry/mappers/rules.py. GDI-DE and INSPIRE
# are later rule SETS - they join as further data with their own families,
# not as code branches (decision 3 of the #1238 review keeps v1 ISO only).

import uuid

from django.db import migrations

#: the fixed pk of the generic profile; `registry.models.metadata` holds the
#: same constant as the model default of a record's `profile` — change one,
#: change the other
GENERIC_ISO19139_PROFILE_PK = uuid.UUID("0180721f-bf34-4281-b367-648a74dd8ff9")

#: the sections of the generic profile, in the order the editor's section
#: rail renders them (#1245). The field names are the names the record
#: resource answers them under — the editor matches them against the
#: OpenAPI properties, so they are camelCased like those. `requirement`
#: follows the ISO 19139 schema on its unconditional mandatory elements
#: (title, abstract, keyword, contact, language, characterSet); everything
#: the schema leaves free and GDI-DE-style profiles commonly ask for is
#: `recommended`, the rest `optional`. Read-only fields have no place here:
#: the editor takes them from the schema's readOnly marker, not from a
#: section. This grouping is the v1 generic view of the fields the mapper
#: configs map; `iso19139-gdi-de` will carry its own as data.
GENERIC_ISO19139_SECTIONS = [
    {
        "id": "identification",
        "label": "Identification",
        "fields": [
            {"field": "title", "requirement": "mandatory"},
            {"field": "abstract", "requirement": "mandatory"},
            {"field": "keywords", "requirement": "mandatory"},
            {"field": "metadataContact", "requirement": "mandatory"},
            {"field": "languages", "requirement": "mandatory"},
            {"field": "categories", "requirement": "recommended"},
            {"field": "datasetContact", "requirement": "recommended"},
            {"field": "applicationContact", "requirement": "recommended"},
            {"field": "code", "requirement": "recommended"},
            {"field": "codeSpace", "requirement": "recommended"},
            {"field": "updateFrequencyCode", "requirement": "recommended"},
            {"field": "equivalentScale", "requirement": "optional"},
            {"field": "groundRes", "requirement": "optional"},
        ],
    },
    {
        "id": "extent",
        "label": "Spatial and temporal extent",
        "fields": [
            {"field": "boundingGeometry", "requirement": "recommended"},
            {"field": "referenceSystems", "requirement": "recommended"},
            {"field": "timeExtents", "requirement": "optional"},
        ],
    },
    {
        "id": "distribution",
        "label": "Distribution and use",
        "fields": [
            {"field": "accessConstraints", "requirement": "recommended"},
            {"field": "useLimitation", "requirement": "recommended"},
            {"field": "fees", "requirement": "optional"},
            {"field": "licence", "requirement": "optional"},
            {"field": "licenseSourceNote", "requirement": "optional"},
        ],
    },
    {
        "id": "quality",
        "label": "Data quality",
        "fields": [
            {"field": "charset", "requirement": "mandatory"},
            {"field": "lineageStatement", "requirement": "optional"},
        ],
    },
]

#: the v1 rules. Every `assert` is an XPath 1.0 boolean over the whole
#: document in the prefix-independent local-name() form (#1242 documents
#: that a document may bind the ISO namespaces to any prefix; the browser
#: evaluates the very same string for #1245). The mandatory presence family
#: mirrors the `mandatory` markers of the sections above - one reading of
#: the ISO 19139 obligations, not two. `dateStamp` grades as a warning: it
#: is readOnly on the record (#1240), so a curator can not fix its absence
#: through the editor and a blocker would lock the record out of every save.
#: The contact-name rule states the ISO 19115 constraint on
#: CI_ResponsibleParty - at least one of organisation, individual or
#: position name - which a mapped contact write can repair.
GENERIC_ISO19139_RULES = [
    {
        "id": "iso19139-title",
        "family": "iso19139",
        "severity": "error",
        "field": "title",
        "assert": ("count(//*[local-name()='MD_Metadata']"
                   "/*[local-name()='identificationInfo']"
                   "//*[local-name()='title'][normalize-space()]) > 0"),
        "message": ("The identification section must carry a title "
                    "(gmd:citation/gmd:title)."),
    },
    {
        "id": "iso19139-abstract",
        "family": "iso19139",
        "severity": "error",
        "field": "abstract",
        "assert": ("count(//*[local-name()='MD_Metadata']"
                   "/*[local-name()='identificationInfo']"
                   "//*[local-name()='abstract'][normalize-space()]) > 0"),
        "message": ("The identification section must carry an abstract "
                    "(gmd:abstract)."),
    },
    {
        "id": "iso19139-keyword",
        "family": "iso19139",
        "severity": "error",
        "field": "keywords",
        "assert": ("count(//*[local-name()='MD_Metadata']"
                   "/*[local-name()='identificationInfo']"
                   "//*[local-name()='keyword'][normalize-space()]) > 0"),
        "message": ("The identification section must name at least one "
                    "keyword (gmd:descriptiveKeywords/gmd:keyword)."),
    },
    {
        "id": "iso19139-metadata-contact",
        "family": "iso19139",
        "severity": "error",
        "field": "metadata_contact",
        "assert": ("count(//*[local-name()='MD_Metadata']"
                   "/*[local-name()='contact']"
                   "/*[local-name()='CI_ResponsibleParty']) > 0"),
        "message": ("The metadata must name a responsible party "
                    "(gmd:contact/gmd:CI_ResponsibleParty)."),
    },
    {
        "id": "iso19139-language",
        "family": "iso19139",
        "severity": "error",
        "field": "languages",
        "assert": ("count(//*[local-name()='MD_Metadata']"
                   "/*[local-name()='language']"
                   "[*[@codeListValue or normalize-space()]]) > 0"),
        "message": ("The metadata must state its language "
                    "(gmd:language with a language code)."),
    },
    {
        "id": "iso19139-characterset",
        "family": "iso19139",
        "severity": "error",
        "field": "charset",
        "assert": ("count(//*[local-name()='MD_Metadata']"
                   "/*[local-name()='characterSet']"
                   "[*[@codeListValue or normalize-space()]]) > 0"),
        "message": ("The metadata must state its character encoding "
                    "(gmd:characterSet)."),
    },
    {
        "id": "iso19139-contact-name",
        "family": "iso19139",
        "severity": "error",
        "field": "metadata_contact",
        "assert": (
            "count(//*[local-name()='MD_Metadata']"
            "/*[local-name()='contact']"
            "/*[local-name()='CI_ResponsibleParty']"
            "[not(*[local-name()='organisationName'][normalize-space()])"
            " and not(*[local-name()='individualName'][normalize-space()])"
            " and not(*[local-name()='positionName'][normalize-space()])])"
            " = 0"),
        "message": ("A named responsible party must carry at least one of "
                    "organisation, individual or position name (ISO 19115 "
                    "constraint on CI_ResponsibleParty)."),
    },
    {
        "id": "iso19139-date-stamp",
        "family": "iso19139",
        "severity": "warning",
        "field": "date_stamp",
        "assert": ("count(//*[local-name()='MD_Metadata']"
                   "/*[local-name()='dateStamp'][normalize-space() or *])"
                   " > 0"),
        "message": ("The metadata header should carry a date stamp "
                    "(gmd:dateStamp); a record without one can not be "
                    "dated against a re-harvest."),
    },
]


def seed_generic_profile(apps, schema_editor):
    MetadataProfile = apps.get_model("registry", "MetadataProfile")
    # nothing to update on a re-run: the row is seeded once per database, its
    # content belongs to this migration; later profile content arrives in
    # later migrations or over the api
    MetadataProfile.objects.get_or_create(
        pk=GENERIC_ISO19139_PROFILE_PK,
        defaults={
            "name": "iso19139-generic",
            "label": "Generic",
            "sections": GENERIC_ISO19139_SECTIONS,
            "rules": GENERIC_ISO19139_RULES,
        },
    )


def unseed_generic_profile(apps, schema_editor):
    MetadataProfile = apps.get_model("registry", "MetadataProfile")
    MetadataProfile.objects.filter(pk=GENERIC_ISO19139_PROFILE_PK).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('registry', '0003_history_records_know_their_own_diff_size'),
    ]

    operations = [
        migrations.RunPython(
            seed_generic_profile,
            unseed_generic_profile,
        ),
    ]
