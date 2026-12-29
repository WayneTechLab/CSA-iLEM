"""Pure in-memory path tests. Run under an OS write and network denial.
No native toolchain, filesystem fixture, real path, installer or Darwin rename.
"""
import importlib.util
import os
from pathlib import Path
import stat
from types import SimpleNamespace
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("csa_paths", Path(__file__).parent.parent / "csa_paths.py")
boundary = importlib.util.module_from_spec(spec)
spec.loader.exec_module(boundary)


class MemoryDirectories:
    """Directory handles refer to objects even if their names are rebound."""
    path = os.path
    fsencode = staticmethod(os.fsencode)

    def __init__(self):
        self.nodes = {1: {}}
        self.meta = {}
        self.handles = {}
        self.calls = []
        self.next_handle = 20
        self.before_mkdir = None
        self.environ = {}

    def add(self, parent, name):
        assert name not in self.nodes[parent]
        ident = len(self.nodes) + 1
        self.nodes[parent][name] = ident
        self.nodes[ident] = {}
        return ident

    def open(self, name, flags, dir_fd=None):
        assert flags == boundary.FLAGS and flags & os.O_NOFOLLOW and flags & os.O_DIRECTORY
        if dir_fd is None:
            assert name == "/"
            ident = 1
        else:
            assert "/" not in name and name not in ("", "..", ".")
            ident = self.nodes[self.handles[dir_fd]].get(name)
            if ident == "link":
                raise OSError("no-follow")
            if ident is None:
                raise FileNotFoundError()
        self.next_handle += 1
        self.handles[self.next_handle] = ident
        return self.next_handle

    def close(self, fd):
        del self.handles[fd]

    def fstat(self, fd):
        ident = self.handles[fd]
        return SimpleNamespace(st_dev=self.meta.get(ident, 2), st_ino=ident,
                               st_mode=stat.S_IFDIR | 0o700, st_uid=501)

    def geteuid(self):
        return 501

    def listdir(self, fd):
        return list(self.nodes[self.handles[fd]])

    def mkdir(self, leaf, mode, dir_fd):
        assert "/" not in leaf and mode == 0o700
        if self.before_mkdir:
            self.before_mkdir()
        parent = self.handles[dir_fd]
        self.calls.append(("mkdir", parent, leaf))
        if leaf in self.nodes[parent]:
            raise FileExistsError()
        self.add(parent, leaf)

    def rename(self, source, dest, name):
        # Model RENAME_EXCL only. This is not an invocation of the native API.
        src, dst = self.handles[source], self.handles[dest]
        self.calls.append(("rename", src, dst))
        if name in self.nodes[dst]:
            raise FileExistsError()
        self.nodes[dst][name] = self.nodes[src].pop(name)


class BuildPaths(unittest.TestCase):
    root = "/mock/review"
    out = root + "/out"
    stage = out + "/pending"
    app = stage + "/CSA-iEM.app"

    def setUp(self):
        self.fs = MemoryDirectories()
        # Never let the module see real OS operations or generate real IDs.
        for key, value in (("os", self.fs), ("uuid", SimpleNamespace(uuid4=lambda: SimpleNamespace(hex="abc"))),
                           ("rename_exclusive", self.fs.rename), ("ctypes", None)):
            p = patch.object(boundary, key, value)
            p.start()
            self.addCleanup(p.stop)
        self.mock = self.fs.add(1, "mock")
        self.workspace = self.fs.add(self.mock, "review")
        self.output = self.fs.add(self.workspace, "out")
        self.pending = self.fs.add(self.output, "pending")
        self.bundle = self.fs.add(self.pending, "CSA-iEM.app")
        self.env = {}
        for key in boundary.REVIEW_PATHS:
            self.fs.add(self.workspace, key)
            self.env[key] = self.root + "/" + key
        self.key = boundary.pin(self.root)
        self.out_key = boundary.pin(self.out)
        self.stage_key = boundary.pin(self.stage)
        self.app_key = boundary.pin(self.app)

    def tearDown(self):
        self.assertEqual(self.fs.handles, {})

    def promote(self):
        boundary.promote(self.stage, self.stage_key, self.out, self.out_key, self.app_key)

    def test_missing_prefix_is_never_created_by_inspection(self):
        unknown = self.root + "/missing/nested"
        with self.assertRaises(TypeError):
            with boundary.directory(unknown, create=True):
                self.fail("Inspection cannot opt into creation")
        for check in (boundary.pin, lambda p: boundary.main(["check", p])):
            with self.assertRaises(FileNotFoundError):
                check(unknown)
        boundary.check_prefix(unknown)
        self.assertEqual(self.fs.calls, [])
        self.assertNotIn("missing", self.fs.nodes[self.workspace])

    def test_separate_creation_simulates_exact_writes(self):
        boundary.main(["ensure", self.root + "/new/nested"])
        self.assertEqual([c[2] for c in self.fs.calls], ["new", "nested"])
        boundary.create_directories(self.root + "/new/nested")
        self.assertEqual(len(self.fs.calls), 2)

    def test_lexical_escapes_and_prefix_sibling(self):
        for path in (self.root, self.root + "-also/data", "../outside", "/", "", self.root + "/./data",
                     self.root + "/tmp/../out", self.root + "//a", self.root + "/name\n", self.root + "/a\0"):
            with self.subTest(path=path), self.assertRaises(boundary.Unsafe):
                boundary.beneath(self.root, path)

    def test_symlink_at_every_depth_blocks_read_and_create(self):
        for parent, name in ((1, "mock"), (self.mock, "review"), (self.workspace, "out"), (self.output, "pending")):
            original = self.fs.nodes[parent][name]
            self.fs.nodes[parent][name] = "link"
            for action in (boundary.pin, boundary.check_prefix, boundary.create_directories):
                with self.assertRaises(OSError):
                    action(self.stage + "/attempt")
            self.fs.nodes[parent][name] = original
        self.assertEqual(self.fs.calls, [])

    def test_all_cache_and_install_outputs_are_reviewed(self):
        result = boundary.review(self.root, self.key, self.env, [self.stage])
        self.assertEqual(len(result), len(boundary.REVIEW_PATHS) + 1)
        for key in boundary.REVIEW_PATHS:
            for value in ("/mock/sibling", self.root + "/../outside", ""):
                with self.subTest(key=key, value=value), self.assertRaises(boundary.Unsafe):
                    boundary.review(self.root, self.key, dict(self.env, **{key: value}), [])
            original = self.fs.nodes[self.workspace][key]
            self.fs.nodes[self.workspace][key] = "link"
            with self.assertRaises(OSError):
                boundary.review(self.root, self.key, self.env, [])
            self.fs.nodes[self.workspace][key] = original
        self.assertEqual(self.fs.calls, [])

    def test_nested_device_or_overlapping_destinations_refused(self):
        bad = dict(self.env, CSA_IEM_INSTALL_ROOT=self.env["CSA_IEM_DIST_DIR"])
        with self.assertRaises(boundary.Unsafe):
            boundary.review(self.root, self.key, bad, [])
        self.fs.meta[self.pending] = 3
        with self.assertRaises(boundary.Unsafe):
            boundary.review(self.root, self.key, self.env, [self.stage])
        self.assertEqual(self.fs.calls, [])

    def test_review_lane_refuses_write_commands_even_with_consistent_plan(self):
        self.fs.environ = dict(self.env, CSA_IEM_REVIEW_ROOT=self.root, CSA_IEM_REVIEW_IDENTITY=self.key)
        for args in (["ensure", self.stage], ["reserve", self.out, self.out_key, "stage"],
                     ["promote", self.stage, self.stage_key, self.out, self.out_key, self.app_key]):
            with self.assertRaisesRegex(boundary.Unsafe, "unvalidated"):
                boundary.main(args)
        self.assertEqual(self.fs.calls, [])

    def test_unavailable_review_identity_never_uses_another_root(self):
        for env in ({"CSA_IEM_REVIEW_ROOT": self.root}, {"CSA_IEM_REVIEW_IDENTITY": self.key},
                    {"CSA_IEM_REVIEW_ROOT": self.root, "CSA_IEM_REVIEW_IDENTITY": "wrong"}):
            with self.assertRaises(boundary.Unsafe):
                boundary.check_entry(env, [])
        self.assertEqual(self.fs.calls, [])

    def test_review_markers_block_direct_mutators_before_walking(self):
        self.fs.environ = {"CSA_IEM_REVIEW_ROOT": ""}
        with patch.object(self.fs, "open", side_effect=AssertionError("no path reads")):
            for operation in (lambda: boundary.create_directories(self.out + "/new"),
                              lambda: boundary.reserve(self.out, self.out_key, "work"), self.promote):
                with self.assertRaisesRegex(boundary.Unsafe, "unvalidated"):
                    operation()
        self.assertEqual(self.fs.calls, [])

    def replace_output(self):
        self.fs.nodes[self.workspace]["relocated"] = self.fs.nodes[self.workspace].pop("out")
        self.replacement = self.fs.add(self.workspace, "out")

    def test_changed_parent_before_operation_stops_before_write(self):
        self.replace_output()
        with self.assertRaises(boundary.Unsafe):
            boundary.reserve(self.out, self.out_key, "pending")
        with self.assertRaises(boundary.Unsafe):
            self.promote()
        self.assertEqual(self.fs.calls, [])

    def test_move_during_mkdir_detected_only_after_original_directory_changed(self):
        self.fs.before_mkdir = self.replace_output
        with self.assertRaises(FileNotFoundError):
            boundary.reserve(self.out, self.out_key, "build")
        self.assertIn(".csa-iem-build-abc", self.fs.nodes[self.output])
        self.assertEqual(self.fs.nodes[self.replacement], {})
        self.assertEqual(len(self.fs.calls), 1)

    def test_late_move_detected_after_descriptor_relative_promotion(self):
        def move_then_promote(src, dst, name):
            self.replace_output()
            self.fs.rename(src, dst, name)

        with patch.object(boundary, "rename_exclusive", move_then_promote), self.assertRaises(OSError):
            self.promote()
        self.assertEqual(self.fs.nodes[self.output]["CSA-iEM.app"], self.bundle)
        self.assertEqual(self.fs.nodes[self.replacement], {})
        self.assertEqual(len(self.fs.calls), 1)

    def test_preflight_cannot_control_later_path_based_reopen(self):
        # Illustrate the residual risk without running any child tool. A caller
        # that discards its descriptor can observe a different, valid tree.
        with self.assertRaises(boundary.Unsafe):
            with boundary.bound(self.out, self.out_key) as original:
                self.replace_output()
                with boundary.directory(self.out) as (fresh, _):
                    self.assertEqual(self.fs.handles[fresh], self.replacement)
                    self.assertNotEqual(self.fs.handles[fresh], self.fs.handles[original])
        self.assertEqual(self.fs.calls, [])

    def test_move_write_and_restore_between_checks_is_invisible(self):
        # Deliberately demonstrate a limitation. The object is outside the
        # reviewed root when the mocked mkdir happens. Both path checks pass.
        outside = self.fs.add(self.mock, "outside")
        def transient_move(leaf, mode, dir_fd):
            self.fs.nodes[outside]["out"] = self.fs.nodes[self.workspace].pop("out")
            self.assertEqual(self.fs.handles[dir_fd], self.fs.nodes[outside]["out"])
            MemoryDirectories.mkdir(self.fs, leaf, mode, dir_fd)
            self.assertIn(leaf, self.fs.nodes[self.fs.nodes[outside]["out"]])
            self.fs.nodes[self.workspace]["out"] = self.fs.nodes[outside].pop("out")

        with patch.object(self.fs, "mkdir", transient_move):
            boundary.reserve(self.out, self.out_key, "work")
        self.assertEqual(self.fs.calls, [("mkdir", self.output, ".csa-iem-work-abc")])
        self.assertEqual(boundary.pin(self.out), self.out_key)

    def test_sibling_swap_at_rename_is_exclusive(self):
        def occupy_then_promote(src, dst, name):
            self.existing = self.fs.add(self.output, name)
            self.fs.rename(src, dst, name)

        with patch.object(boundary, "rename_exclusive", occupy_then_promote), self.assertRaises(FileExistsError):
            self.promote()
        self.assertEqual(self.fs.nodes[self.output]["CSA-iEM.app"], self.existing)
        self.assertEqual(self.fs.nodes[self.pending]["CSA-iEM.app"], self.bundle)

    def test_output_collision_does_not_merge_or_replace(self):
        existing = self.fs.add(self.output, "CSA-iEM.app")
        with self.assertRaises(FileExistsError):
            self.promote()
        self.assertEqual(self.fs.nodes[self.output]["CSA-iEM.app"], existing)
        self.assertEqual(self.fs.nodes[self.pending]["CSA-iEM.app"], self.bundle)

    def test_unexpected_stage_or_bundle_is_not_promoted(self):
        self.fs.nodes[self.pending].pop("CSA-iEM.app")
        self.fs.add(self.pending, "CSA-iEM.app")
        with self.assertRaises(boundary.Unsafe):
            self.promote()
        self.assertEqual(self.fs.calls, [])

    def test_exclusive_private_session_name_collision(self):
        self.assertEqual(boundary.reserve(self.out, self.out_key, "work"), self.out + "/.csa-iem-work-abc")
        with self.assertRaises(FileExistsError):
            boundary.reserve(self.out, self.out_key, "work")
        self.assertEqual(len(self.fs.nodes[self.output]), 2)

    def test_mock_success_uses_two_directory_descriptors(self):
        self.promote()
        self.assertEqual(self.fs.calls, [("rename", self.pending, self.output)])
        self.assertEqual(self.fs.nodes[self.output]["CSA-iEM.app"], self.bundle)


if __name__ == "__main__":
    unittest.main(verbosity=2)
