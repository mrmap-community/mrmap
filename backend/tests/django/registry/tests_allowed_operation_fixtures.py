"""The fixtures which secure a service grant an operation to *groups*, and the
proxy answers a request only when the groups of its user hold one of these
operations (``registry.proxy.mixins``). So these fixtures have to say *which*
group they mean.

The built-in role catalogue is seeded by the migration history and owns the low
primary keys of ``auth_group`` (#732, #1849). A fixture which would name a group
by primary key would either grant the operation to a seeded platform group -
leaving the intended user without any relevant operation, so that the proxy
refuses with ``Forbidden`` - or, since ``loaddata`` writes a row with an explicit
key over the row which already holds it, would rename the seeded group of a
role. Both are answered here: the group references of these fixtures are natural
keys, which ``loaddata`` resolves by name.

A group which a fixture *creates* is the other side of the same collision: a row
without a key is appended to the first free one, which lies above the catalogue
and is therefore unknowable to a scenario - yet the API does filter groups by
key. So a fixture writes an explicit key of its own for a group it creates,
outside the band of the catalogue.
"""

import json
from pathlib import Path

from accounts.models.roles import PLATFORM_GROUP_PREFIX, ROLE_GROUP_SEPARATOR
from django.apps import apps
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.test import TestCase
from registry.models.security import (AllowedWebFeatureServiceOperation,
                                      AllowedWebMapServiceOperation)

#: the models of the fixtures which grant an operation to groups
ALLOWED_OPERATION_MODELS = (
    "registry.allowedwebmapserviceoperation",
    "registry.allowedwebfeatureserviceoperation",
)

#: the fixtures which grant an operation to a group; each of them has to be
#: covered by the binding tests below
GRANTING_FIXTURES = (
    "test_allowed_wms_operation.json",
    "test_allowed_wfs_operation.json",
    "test_allowed_wfs_operation_scoping.json",
)

#: the groups of ``accounts/fixtures/test_users.json`` which the fixtures grant
#: access to; a reference to any other group would be a typo of a name
GRANTED_GROUP_NAMES = ("Group1", "Group2")

FIXTURES_DIR = Path(apps.get_app_config("registry").path) / "fixtures"

#: the apps whose fixtures write groups or grant an operation to one; the
#: fixtures of these apps are the ones which meet the seeded role catalogue
GROUP_FIXTURE_APPS = ("accounts", "registry")


def group_rows(fixture):
    """The ``auth.group`` rows of a fixture, as declared key to group name."""
    return {
        entry.get("pk"): entry["fields"]["name"]
        for entry in json.loads(fixture.read_text())
        if entry["model"] == "auth.group"
    }


def seeded_group_pks():
    """The primary keys of ``auth_group`` which the seeded catalogue owns."""
    return list(Group.objects.filter(
        name__startswith=f"{PLATFORM_GROUP_PREFIX}{ROLE_GROUP_SEPARATOR}")
        .values_list("pk", flat=True))


def allowed_group_references(fixture):
    """The ``allowed_groups`` references of a fixture, by primary key.

    A row without the key grants its operation to no group at all, which is the
    way the fixtures express "everybody": ``user_entitled_q`` of
    ``registry.managers.security`` matches such a rule for every caller.
    """
    references = {}
    for entry in json.loads(fixture.read_text()):
        if entry["model"] not in ALLOWED_OPERATION_MODELS:
            continue
        references[str(entry["pk"])] = entry["fields"].get("allowed_groups", [])
    return references


class AllowedOperationFixturesNameTheirGroupsTestCase(TestCase):
    """The group references of the allowed operation fixtures are names."""

    def test_every_granted_group_is_referenced_by_name(self):
        """A primary key of a group is not a stable reference (#1849)."""
        granted = set()
        for fixture in sorted(FIXTURES_DIR.glob("*.json")):
            references = allowed_group_references(fixture)
            if fixture.name in GRANTING_FIXTURES:
                self.assertTrue(references, f"{fixture.name} is empty")
            for pk, groups in references.items():
                for reference in groups:
                    with self.subTest(fixture=fixture.name, pk=pk,
                                      reference=reference):
                        # a natural key reference is a list of the natural key
                        # fields of the group; a primary key reference would be
                        # a bare number, which the seeded catalogue owns
                        self.assertIsInstance(reference, list)
                        self.assertEqual(len(reference), 1)
                        self.assertIsInstance(reference[0], str)
                        granted.add(reference[0])
        # a name which is not a group of the user fixture would make loaddata
        # fail, but only after the fixture was committed
        unknown = granted - set(GRANTED_GROUP_NAMES)
        self.assertFalse(unknown, f"unknown group names: {sorted(unknown)}")


class FixtureGroupsCarryTheirOwnKeyTestCase(TestCase):
    """A fixture which writes a group declares a primary key of its own."""

    def test_every_fixture_group_declares_a_primary_key(self):
        """The low keys of ``auth_group`` belong to the seeded catalogue (#1849).

        ``loaddata`` appends a row which has no key, so such a group takes the
        first free key above the seeded catalogue - a key no test can know. The
        key of a group is a filter value of the API, since
        ``AllowedWebMapServiceOperationFilterSet.filter_access_group`` reads one,
        so the scenario which filters by it has to name the key the fixture of
        the group writes down.
        """
        declared = {}
        for app_label in GROUP_FIXTURE_APPS:
            fixtures_dir = Path(apps.get_app_config(app_label).path) / "fixtures"
            for fixture in sorted(fixtures_dir.glob("*.json")):
                for pk, name in group_rows(fixture).items():
                    with self.subTest(fixture=fixture.name, group=name):
                        self.assertIsNotNone(
                            pk,
                            f"{fixture.name} writes the group {name} without a "
                            "primary key, so it would take the first free one "
                            "after the seeded role catalogue")
                    if pk is not None:
                        declared.setdefault(pk, []).append(
                            f"{name} of {fixture.name}")
        seeded = seeded_group_pks()
        self.assertTrue(
            seeded,
            "the groups of the seeded role catalogue are missing")
        taken = set(seeded) & set(declared)
        self.assertFalse(
            taken,
            "a fixture would write a group over a group of the catalogue: "
            + ", ".join(f"{pk} holds {' and '.join(declared[pk])}"
                        for pk in sorted(taken)))


class AllowedOperationFixturesBindNamedGroupsTestCase(TestCase):
    """Loading the fixtures grants the operations to the named groups."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # the same load order as the wfs proxy test: the users and their groups
        # exist before the natural keys of the operations are resolved
        call_command("loaddata", "test_users.json", verbosity=0)
        call_command("loaddata", "test_keywords.json", verbosity=0)
        call_command("loaddata", "test_crs.json", verbosity=0)
        call_command("loaddata", "test_wfs_proxy.json", verbosity=0)
        call_command("loaddata", "test_allowed_wfs_operation.json", verbosity=0)
        call_command("loaddata", "test_allowed_wfs_operation_scoping.json",
                     verbosity=0)

    def test_the_wfs_operations_are_granted_to_the_named_groups(self):
        """Each row holds the groups its fixture names."""
        expected = {
            "1235": ("Group1",),
            "1236": ("Group2",),
            "1237": ("Group2",),
            "1238": ("Group2",),
            "1239": (),
        }
        operations = AllowedWebFeatureServiceOperation.objects.all()
        self.assertEqual(
            sorted(str(pk) for pk in operations.values_list("pk", flat=True)),
            sorted(expected))
        for pk, group_names in expected.items():
            with self.subTest(pk=pk):
                self.assertEqual(
                    sorted(group.name for group in
                           operations.get(pk=pk).allowed_groups.all()),
                    sorted(group_names))

    def test_no_operation_is_granted_to_a_group_of_the_catalogue(self):
        """A seeded group of the role catalogue is never a grantee of a fixture."""
        seeded = seeded_group_pks()
        self.assertTrue(
            seeded,
            "the groups of the seeded role catalogue are missing")
        self.assertFalse(
            AllowedWebFeatureServiceOperation.objects.filter(
                allowed_groups__in=seeded).exists(),
            "a fixture granted an operation to a group of a role")


class AllowedWmsOperationFixtureBindsNamedGroupTestCase(TestCase):
    """The wms fixture grants its operations to the group it names."""

    #: the operation of the fixture which is granted to nobody, so that it is
    #: relevant for any user, including the anonymous one
    ANONYMOUS_OPERATION_PK = "1237"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # the same load order as the wms proxy test
        call_command("loaddata", "test_users.json", verbosity=0)
        call_command("loaddata", "test_keywords.json", verbosity=0)
        call_command("loaddata", "test_wms.json", verbosity=0)
        call_command("loaddata", "test_allowed_wms_operation.json", verbosity=0)

    def test_the_wms_operations_are_granted_to_group1(self):
        operations = AllowedWebMapServiceOperation.objects.all()
        self.assertEqual(
            sorted(str(pk) for pk in operations.values_list("pk", flat=True)),
            ["1235", "1236", self.ANONYMOUS_OPERATION_PK])
        for operation in operations.exclude(pk=self.ANONYMOUS_OPERATION_PK):
            with self.subTest(pk=operation.pk):
                self.assertEqual(
                    [group.name for group in operation.allowed_groups.all()],
                    ["Group1"])
        self.assertFalse(
            operations.get(pk=self.ANONYMOUS_OPERATION_PK)
            .allowed_groups.exists(),
            "the operation for everybody holds a group, so nobody but its "
            "groups may use it")

    def test_no_operation_is_granted_to_a_group_of_the_catalogue(self):
        seeded = seeded_group_pks()
        self.assertTrue(
            seeded,
            "the groups of the seeded role catalogue are missing")
        self.assertFalse(
            AllowedWebMapServiceOperation.objects.filter(
                allowed_groups__in=seeded).exists(),
            "a fixture granted an operation to a group of a role")
