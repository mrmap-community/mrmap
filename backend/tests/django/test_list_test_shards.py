"""The shard split has to be complete, stable and loud when it cannot be.

Three properties carry the CI job: every discovered test lands in exactly one
shard (a missing test would show up as coverage that quietly fell off, not as a
red job), the split is the same on every runner (otherwise the three jobs of one
run disagree about who owns which module and a test can run twice or never), and
a shard that would run nothing raises (a green job that executed no test is the
worst failure this file can produce).
"""

import sys
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import CommandError, call_command
from django.test import SimpleTestCase

from MrMap.management.commands.list_test_shards import module_of, shard_labels


class _Case:
    """Stand-in for a discovered TestCase method."""

    def __init__(self, module, name="test_it"):
        self.__class__ = type(name, (), {"__module__": module})
        self._id = f"{module}.{self.__class__.__name__}.{name}"

    def id(self):
        return self._id


class ShardLabelsTest(SimpleTestCase):
    def test_every_module_appears_exactly_once(self):
        counts = {f"tests.django.registry.test_{i}": (i % 7) + 1 for i in range(40)}

        buckets = [shard_labels(counts, shard, 4) for shard in range(4)]

        self.assertEqual(sorted(m for bucket in buckets for m in bucket), sorted(counts))
        self.assertTrue(all(buckets), "an empty shard would be a green job that ran nothing")

    def test_the_split_is_the_same_on_every_runner(self):
        counts = {f"tests.django.test_{i}": (i * 37) % 11 + 1 for i in range(60)}

        first = [shard_labels(counts, shard, 3) for shard in range(3)]
        second = [shard_labels(counts, shard, 3) for shard in range(3)]

        self.assertEqual(first, second)

    def test_the_heaviest_module_runs_alone(self):
        # Longest-processing-time packing puts the fat module by itself, which is
        # what keeps one 900-test file from sitting on top of a shard that already
        # carries the rest of its weight.
        counts = {"tests.django.test_fat": 900} | {
            f"tests.django.test_small_{i}": 3 for i in range(10)
        }

        buckets = [shard_labels(counts, shard, 3) for shard in range(3)]

        fat = next(bucket for bucket in buckets if "tests.django.test_fat" in bucket)
        self.assertEqual(fat, ["tests.django.test_fat"])

    def test_the_buckets_carry_similar_numbers_of_tests(self):
        # Balance, not just partitioning: a shard that carries half the suite makes
        # the matrix as slow as running it in one piece, and this is the assertion
        # that catches packing by module count instead of by test count.
        counts = {f"tests.django.registry.test_{i}": (i % 23) + 1 for i in range(60)}

        buckets = [shard_labels(counts, shard, 3) for shard in range(3)]
        loads = [sum(counts[module] for module in bucket) for bucket in buckets]

        self.assertLessEqual(max(loads) - min(loads), sum(loads) // 10,
                             f"shards carry {loads}")

    def test_more_shards_than_modules_refuses(self):
        with self.assertRaises(CommandError) as caught:
            shard_labels({"tests.django.test_only": 3}, 2, 3)
        self.assertIn("green job that ran nothing", str(caught.exception))

    def test_bad_numbers_refuse(self):
        counts = {"tests.django.test_a": 1, "tests.django.test_b": 2}

        with self.assertRaises(CommandError):
            shard_labels(counts, 0, 0)
        with self.assertRaises(CommandError):
            shard_labels(counts, 3, 2)


class ModuleOfTest(SimpleTestCase):
    def test_uses_the_class_module(self):
        self.assertEqual(module_of(_Case("tests.django.accounts.test_groups")),
                         "tests.django.accounts.test_groups")


class CommandTest(SimpleTestCase):
    """End to end against real discovery, on one package instead of the whole suite.

    The whole suite would be the honest scope, and it is what CI discovers anyway,
    but this runs *inside* a test run: naming every module here means importing
    every test module a second time to prove a property the shard jobs already
    measure. The package below is wide enough to catch the failure that matters -
    a command that answers with something the runner would not accept.
    """

    TOP = "tests.django.accounts"

    def test_one_shard_names_the_whole_package(self):
        # The default of a single shard must be everything below --top, because that
        # is what every local `docker compose run django-tests` still does.
        out = StringIO()
        call_command("list_test_shards", of=1, shard=0, top=self.TOP, stdout=out)

        labels = [line for line in out.getvalue().splitlines() if line.strip()]
        self.assertGreater(len(labels), 5)
        self.assertTrue(all(label.startswith(self.TOP + ".") for label in labels), labels)

    def test_the_file_holds_the_labels_and_nothing_else(self):
        # A shell capture of stdout is what the first CI run used, and it handed the
        # words of a printed warning to the test runner as labels. The file is the
        # fix, so the file has to be exactly the labels and stdout, if used at all,
        # has to stay empty when the file is asked for.
        with TemporaryDirectory(prefix="mrmap-shard-") as tmp:
            path = Path(tmp) / "labels"
            out = StringIO()
            call_command("list_test_shards", of=2, shard=1, top=self.TOP,
                         output=str(path), stdout=out)

            self.assertEqual(out.getvalue(), "", "stdout must stay empty when --output is used")
            written = [line for line in path.read_text().splitlines() if line.strip()]

        self.assertTrue(written, "an empty label file would run a shard of nothing")
        self.assertTrue(all(label.startswith(self.TOP + ".") for label in written), written)
        self.assertEqual(written, sorted(set(written)), "a label twice would run its tests twice")

    def test_the_balance_is_said_where_ci_keeps_the_log(self):
        # Reviewing a matrix afterwards means knowing what each runner carried, and
        # the shard jobs are the only place that number is ever computed. It goes to
        # stderr so stdout remains the labels alone.
        out, err = StringIO(), StringIO()
        call_command("list_test_shards", of=2, shard=0, top=self.TOP, stdout=out, stderr=err)

        self.assertIn(f"list_test_shards: shard 0 of 2 under {self.TOP!r} carries",
                      err.getvalue())
        self.assertNotIn("list_test_shards:", out.getvalue())

    def test_a_label_a_shell_cannot_split_refuses(self):
        # The labels become shell words by unquoted expansion, so a module name that
        # contains whitespace would arrive as two labels. Discovery cannot produce
        # one today; the refusal is here so that it stays that way.
        with patch("MrMap.management.commands.list_test_shards.module_of",
                   return_value="tests.django.test a"):
            with self.assertRaises(CommandError) as caught:
                call_command("list_test_shards", of=1, shard=0, top=self.TOP)
        self.assertIn("whitespace", str(caught.exception))


class FailedImportTest(SimpleTestCase):
    """A module which cannot be imported must not be packable as a shard.

    This is the failure the shard jobs actually produced: a test module whose
    import raised became a ``_FailedTest`` leaf, which discovery counts, which
    then runs and passes. The shard job went green, the module reached no shard,
    and the code it was written for stayed uncovered - the worst kind of green,
    because nothing downstream can tell it apart from a module that passed.
    """

    TOP = "tests.django.accounts"

    def test_a_module_that_fails_to_import_refuses(self):
        # Real discovery of a real broken module, not a stand-in: what has to be
        # caught is what unittest.loader does on its own, not what this test
        # chooses to hand the command. A directory label is the documented form
        # for pointing discovery below a directory.
        with TemporaryDirectory(prefix="mrmap-shard-") as tmp:
            package = Path(tmp) / "shard_probe_import_failure"
            package.mkdir()
            (package / "__init__.py").write_text("")
            (package / "test_broken.py").write_text(
                "import a_module_which_does_not_exist\n")
            with patch.object(sys, "path", [tmp, *sys.path]):
                with self.assertRaises(CommandError) as caught:
                    call_command("list_test_shards", of=1, shard=0,
                                 top=str(package))

        self.assertIn("failed to import", str(caught.exception))

    def test_the_refusal_names_the_module_behind_the_placeholder(self):
        # The leaf is owned by unittest.loader, so the only thing which still says
        # which file died is its id; an operator reading the shard log has to be
        # told that name, otherwise the refusal is a riddle.
        with patch("MrMap.management.commands.list_test_shards.module_of",
                   return_value="unittest.loader"):
            with self.assertRaises(CommandError) as caught:
                call_command("list_test_shards", of=1, shard=0, top=self.TOP)

        message = str(caught.exception)
        self.assertIn("failed to import", message)
        self.assertIn(self.TOP, message,
                      "the refusal has to name the module which failed")

    def test_a_healthy_package_is_not_called_a_failure(self):
        # The guard reads every leaf, so it must not mistake an ordinary suite for
        # a broken one; a false positive here stops the whole matrix.
        out = StringIO()
        call_command("list_test_shards", of=1, shard=0, top=self.TOP, stdout=out)

        self.assertTrue([line for line in out.getvalue().splitlines() if line.strip()])
