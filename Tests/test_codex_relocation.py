"""No filesystem fixtures. Everything after loading the module uses model data."""
import ast
from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import unittest

path = Path(__file__).parent.parent / "csa_relocation.py"
tree = ast.parse(path.read_text())
spec = importlib.util.spec_from_file_location("csa_relocation", path)
r = importlib.util.module_from_spec(spec)
spec.loader.exec_module(r)


class Rehearsal(unittest.TestCase):
    def exercise(self, scope="both", scenario="complete"):
        sample = r.fixture(scope, scenario)
        before = deepcopy(sample.source)
        result = r.run(sample)
        self.assertEqual(sample.destination, {} if scenario != "partial" else {"prior/partial": b"retain"})
        if result["phase"] == "review":
            result = r.run(sample, result["plan"])
        self.assertTrue(result["simulated"])
        self.assertFalse(result["migrationAllowed"] or result["cleanupAllowed"])
        self.assertIsNone(result["plan"])
        self.assertEqual(before, sample.source)
        if result["phase"] != "rehearsed":
            self.assertEqual(result["rollback"], "not rehearsed")
        return sample, result

    def test_three_scopes_preserve_originals_and_rollback_lookup(self):
        for scope in r.SCOPES:
            with self.subTest(scope=scope):
                sample, report = self.exercise(scope)
                self.assertEqual(report["phase"], "rehearsed", report["message"])
                self.assertEqual(report["checked"], report["staged"])
                self.assertEqual(report["checked"], sum(len(tree) for tree in sample.source.values()))
                self.assertEqual(report["readback"], "matched")
                self.assertEqual(report["sourceCheck"], "stable")
                self.assertIn("restored", report["rollback"])
                self.assertEqual(report["history"], 0 if scope == "projects" else 2)
                for root, files in sample.source.items():
                    for name, data in files.items():
                        self.assertEqual(data, sample.destination[r.target_name(root, name)])

    def test_preserved_checkout_depends_on_original_even_after_projection(self):
        sample, report = self.exercise("projects")
        self.assertIn("projection", report["git"])
        files = {name: sample.destination[r.target_name(r.PROJECTS, name)]
                 for name in sample.source[r.PROJECTS]}
        with self.assertRaises(r.Refused):
            r.git_links(files, r.FRESH + "/Projects")
        self.assertEqual(files["review/node_modules/sample/LICENSE 2"], b"nested")

    def test_lookup_does_not_rewrite_sessions_archives_or_history(self):
        sample, report = self.exercise()
        self.assertEqual(report["sessions"], 2)
        mapped, count = r.project_links(sample.destination, sample)
        self.assertEqual(count, 2)
        self.assertEqual(mapped, {"one": r.FRESH + "/Projects/main/src", "two": r.FRESH + "/Projects/review"})
        for name in (r.SESSION, r.ARCHIVED, r.HISTORY, r.INDEX, r.REGISTRY, r.DATABASE):
            self.assertEqual(sample.destination[r.target_name(r.HOME, name)], sample.source[r.HOME][name])
        home, _ = self.exercise("home")
        self.assertEqual(r.project_links(home.destination, home)[0]["two"], r.PROJECTS + "/review")

    def test_exact_component_mapping(self):
        for name in (r.PROJECTS + "-old", "/else" + r.PROJECTS):
            self.assertEqual(r.project_path(name, r.PROJECTS, r.FRESH), name)
        for name in (r.PROJECTS + "/../outside", "relative", "/", "/a//b", "/a\n"):
            with self.assertRaises(r.Refused):
                r.project_path(name, r.PROJECTS, r.FRESH)

    def test_external_stale_and_inverse_git_references(self):
        for case in r.GIT:
            with self.subTest(case=case):
                sample, report = self.exercise("projects", case)
                self.assertEqual(report["phase"], "blocked")
                self.assertFalse(sample.destination)

    def test_git_malformed_and_unmodeled_storage(self):
        for key, value in ((r.GITFILE, b"gitdir: ../bad\n"), (r.ADMIN + "/commondir", b"../../..\n"),
                           ("main/.git/objects/fixture", b""), ("child/.git", b"gitdir: elsewhere\n"),
                           ("main/.git/config", b"[core]\n worktree = external")):
            sample = r.fixture("projects", "complete")
            sample.source[r.PROJECTS][key] = value
            self.assertEqual(r.run(sample)["phase"], "blocked")

    def test_names_and_case_collisions_fail_before_stage(self):
        for pair in (("folder", "folder/file"), ("café", "cafe\u0301"),
                     ("README", "Readme"), ("file", "../file"), ("/absolute", "file")):
            with self.assertRaises(r.Refused):
                r.preflight_names(dict.fromkeys(pair, b""))

    def test_active_writers_missing_archives_index_or_unknown_state(self):
        for case in ("writer", "wal", "index", "missing", "unknown", "separate-wal"):
            with self.subTest(case=case):
                sample, report = self.exercise("home", case)
                self.assertEqual(report["phase"], "blocked")
                self.assertFalse(sample.destination)

    def test_wal_journal_and_shm_all_hold(self):
        for suffix in ("-wal", "-shm", "-journal"):
            sample = r.fixture("both", "complete")
            sample.source[r.HOME][r.DATABASE + suffix] = b""
            self.assertIn("sidecars", r.run(sample)["message"])

    def test_unresolved_history_registry_and_database(self):
        for key, value in ((r.HISTORY, b'{"session_id":"missing"}'), (r.REGISTRY, b"{}"),
                           (r.SESSION, b"bad"), (r.DATABASE, b"unexpected")):
            sample = r.fixture("home", "complete")
            sample.source[r.HOME][key] = value
            self.assertEqual(r.run(sample)["phase"], "blocked")

    def test_missing_project_directory_blocks_combined_lookup(self):
        sample = r.fixture("both", "complete")
        del sample.source[r.PROJECTS]["main/src/example"]
        review = r.run(sample)
        outcome = r.run(sample, review["plan"])
        self.assertEqual(outcome["readback"], "matched")
        self.assertIn("session folder", outcome["message"])
        self.assertEqual(outcome["phase"], "unverified")

    def test_replacement_capacity_and_existing_partial(self):
        for case in ("replaced", "capacity", "partial"):
            sample, report = self.exercise("both", case)
            self.assertEqual(report["phase"], "blocked")
            self.assertEqual(report["staged"], 0)
            self.assertEqual(sample.destination, {"prior/partial": b"retain"} if case == "partial" else {})

    def test_alias_missing_identity_and_unencrypted(self):
        for field, value in (("source_id", ""), ("target_id", "synthetic-A"), ("encrypted", False)):
            sample = r.fixture("both", "complete")
            setattr(sample, field, value)
            self.assertEqual(r.run(sample)["phase"], "blocked")

    def test_changed_selection_or_entry_cannot_reuse_plan(self):
        sample = r.fixture("both", "complete")
        plan = r.run(sample)["plan"]
        sample.source[r.PROJECTS]["review/.hidden"] = b"later edit"
        self.assertEqual(r.run(sample, plan)["phase"], "blocked")
        for other in (["projects", "complete"], ["both", "stopped"]):
            self.assertEqual(r.request(other + [plan])["phase"], "blocked")
        self.assertFalse(sample.destination)

    def test_replay_against_an_existing_candidate_keeps_every_byte(self):
        sample = r.fixture("both", "complete")
        plan = r.run(sample)["plan"]
        self.assertEqual(r.run(sample, plan)["phase"], "rehearsed")
        earlier = deepcopy(sample.destination)
        self.assertEqual(r.run(sample, plan)["phase"], "blocked")
        self.assertEqual(earlier, sample.destination)

    def test_stop_retains_partial_without_claiming_verification(self):
        sample, result = self.exercise("both", "stopped")
        self.assertEqual(result["phase"], "stopped")
        self.assertEqual(len(sample.destination), 2)
        self.assertLess(result["staged"], result["entries"])
        self.assertEqual(result["checked"], 0)

    def test_all_staged_stale_handle_means_zero_checked(self):
        _, result = self.exercise("both", "stale")
        self.assertEqual(result["staged"], result["entries"])
        self.assertEqual(result["checked"], 0)
        self.assertEqual(result["readback"], "stale handle")
        self.assertEqual(result["phase"], "unverified")

    def test_digest_source_and_filesystem_are_separate(self):
        for case, match, stable in (("mismatch", "mismatch", "pending"),
                                    ("changed", "matched", "changed"), ("damaged", "matched", "stable")):
            sample, report = self.exercise("both", case)
            self.assertEqual(report["phase"], "unverified")
            self.assertEqual((report["readback"], report["sourceCheck"]), (match, stable))
            self.assertEqual(len(sample.destination), report["entries"])

    def test_no_arbitrary_arguments_or_effectful_adapters(self):
        for args in ([], ["both", "complete", "--apply"], ["both", "/input"], ["home", "external"],
                     ["projects", "writer"], ["both", "complete", "1" * 64, "delete"], [None, "complete"]):
            with self.assertRaises(r.Refused):
                r.request(args)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                self.assertTrue({a.name for a in node.names} <= {"json", "posixpath", "re", "sys", "unicodedata"})
            if isinstance(node, ast.ImportFrom):
                self.assertIn(node.module, ("dataclasses", "hashlib"))
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                self.assertNotIn(node.func.id, ("open", "exec", "eval", "__import__"))

    def test_results_never_return_private_inventory_or_trace(self):
        sample = r.fixture("home", "complete")
        sample.source[r.HOME]["auth.json"] = b"synthetic-private-marker"
        output = json.dumps([r.run(sample), r.request(["both", "complete"])])
        for term in ("auth.json", "synthetic-private-marker", "/fixture/", "rollout-one", "session_id"):
            self.assertNotIn(term, output)

    def test_all_supported_request_response_pairs(self):
        pairs = 0
        for scope in r.SCOPES:
            for scenario in r.COMMON + r.GIT + r.STATE:
                if scope == "home" and scenario in r.GIT or scope == "projects" and scenario in r.STATE:
                    continue
                pairs += 1
                with self.subTest(scope=scope, scenario=scenario):
                    args = [scope, scenario]
                    review = json.loads(r.encode(r.request(args)))
                    if review["phase"] == "review":
                        self.assertRegex(review["plan"], r"^[0-9a-f]{64}$")
                        reply = r.request(args + [review["plan"]])
                    else:
                        reply = review
                    self.assertLess(len(r.encode(reply)), 8192)
                    self.assertTrue(reply["simulated"])
                    self.assertFalse(reply["migrationAllowed"] or reply["cleanupAllowed"])
                    self.assertEqual(reply["scope"], scope)
                    self.assertEqual(reply["scenario"], scenario)
                    expected = {"complete": "rehearsed", "separate": "rehearsed", "relative": "rehearsed",
                                "stopped": "stopped", "stale": "unverified",
                                "changed": "unverified", "mismatch": "unverified", "damaged": "unverified"}
                    self.assertEqual(reply["phase"], expected.get(scenario, "blocked"))
        self.assertEqual(pairs, 62)


class SeparateState(unittest.TestCase):
    def test_unverified_absence_is_never_an_environment_fallback(self):
        for locations in (r.StateLocations(), r.StateLocations(environment=r.SQLITE),
                          r.StateLocations(False, r.SQLITE, r.HOME)):
            with self.assertRaises(r.Refused):
                locations.roots()
        self.assertEqual(r.StateLocations(True).roots(), (r.HOME,))

    def test_configuration_wins_and_invalid_configuration_does_not_fall_back(self):
        self.assertEqual(r.StateLocations(True, r.SQLITE, r.PROJECTS).roots(), (r.HOME, r.SQLITE))
        for invalid in ("", "relative", " ", "/x/../path", "//x", "/", "/x/.", "/x\n", 1):
            with self.assertRaises(r.Refused):
                r.StateLocations(True, invalid, r.SQLITE).roots()

    def test_absolute_environment_or_verified_launcher_cwd(self):
        self.assertEqual(r.StateLocations(True, environment=r.SQLITE).roots(), (r.HOME, r.SQLITE))
        self.assertEqual(r.StateLocations(True, environment="Database", cwd="/fixture/separate").roots(),
                         (r.HOME, r.SQLITE))
        for hint, cwd in (("data", None), ("data", "relative"), ("../escape", "/fixture"),
                          ("~/sqlite", "/fixture"), ("", "/fixture"), ("x\0y", "/fixture")):
            with self.assertRaises(r.Refused):
                r.StateLocations(True, environment=hint, cwd=cwd).roots()

    def test_database_and_home_equality_ancestors_descendants_and_prefix_siblings(self):
        state = r.StateLocations(True, r.SQLITE)
        for root in state.roots():
            for blocked in (root, root + "/file", root.rsplit("/", 1)[0]):
                with self.assertRaises(r.Refused):
                    state.check_project(blocked)
            state.check_project(root + "-not-same")

    def test_combined_and_home_scopes_keep_separate_database_independent(self):
        for scope in ("both", "home"):
            for case in ("separate", "relative"):
                sample = r.fixture(scope, case)
                plan = r.run(sample)["plan"]
                outcome = r.run(sample, plan)
                self.assertEqual(outcome["phase"], "rehearsed")
                self.assertIn("separate", outcome["state"])
                self.assertIn(r.target_name(r.SQLITE, r.DATABASE), sample.destination)
                self.assertNotIn(r.target_name(r.HOME, r.DATABASE), sample.destination)
                self.assertFalse(outcome["cleanupAllowed"])

    def test_missing_or_duplicate_database_and_unverified_separate_wal(self):
        for case in ("missing", "duplicate", "separate-wal"):
            sample = r.fixture("home", "separate-wal" if case == "separate-wal" else "separate")
            if case == "missing":
                del sample.source[r.SQLITE]
            if case == "duplicate":
                sample.source[r.HOME][r.DATABASE] = b"different"
            self.assertEqual(r.run(sample)["phase"], "blocked")
            self.assertFalse(sample.destination)

    def test_new_configuration_invalidates_previous_review(self):
        sample = r.fixture("both", "separate")
        plan = r.run(sample)["plan"]
        sample.locations = r.StateLocations(True, environment=r.SQLITE)
        self.assertIn("changed", r.run(sample, plan)["message"])
        self.assertFalse(sample.destination)

    def test_overlap_and_unknown_configuration_stop_before_staging_even_projects_only(self):
        for case in ("state-overlap", "unknown-settings", "relative-unknown"):
            sample = r.fixture("projects", case)
            report = r.run(sample)
            self.assertIsNone(report["plan"])
            self.assertFalse(report["cleanupAllowed"])
            self.assertEqual(report["phase"], "blocked")
            self.assertFalse(sample.destination)


if __name__ == "__main__":
    unittest.main(verbosity=2)
