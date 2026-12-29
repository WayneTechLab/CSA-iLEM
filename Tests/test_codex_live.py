"""No real ports, Codex profile, app processes, files, or device queries."""
import ctypes
import importlib.util
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("csa_clone", Path(__file__).resolve().parents[1] / "csa_clone.py")
engine = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = engine
spec.loader.exec_module(engine)
live = engine.live

BASIC = dict(workflow="files", running=True, stopping=False, workspaceBusy=False,
             physicalReplicationAvailable=False)
EVIDENCE = dict(phase="filesystem-failed", integrity="failed", verifiedFiles=0,
                gitIndependence="unverified", cleanupAllowed=False, copyExit=0)
INVENTORY = dict(localProjects=12, codexProjects=6, splitProjects=2, boundedSnapshots=1, incidents=3)
COVERAGE = dict(codexRoots=6, matchesCode=2, matchesRuntime=3, unmatched=1)
EXAMPLES = {1: BASIC, 2: EVIDENCE, 3: INVENTORY, 4: COVERAGE}


def approve(request, _timeout):
    return dict(**request, approved=True, summary=EXAMPLES[request["op"]])


class Gate(unittest.TestCase):
    def setUp(self):
        self.elapsed = 100
        self.wall = 200
        self.ask = Mock(side_effect=approve)
        self.session = live.Session(self.ask, clock=lambda: self.elapsed, wall=lambda: self.wall)

    def test_unknown_local_caller_even_with_valid_address_is_never_trusted(self):
        self.assertTrue(live.address("1234.56789"))
        self.ask.side_effect = lambda r, t: dict(approve(r, t), approved=False)
        self.assertIsNone(self.session.receive(1, 0))
        self.ask.assert_called_once()
        self.assertEqual(self.ask.call_args.args[0], {"op": 1, "id": 1})
        self.assertEqual(self.ask.call_args.args[1], 30)

    def test_default_scope_blocks_evidence_and_counts_before_prompt(self):
        for op in (2, 3, 4):
            self.assertIsNone(self.session.receive(op, 0))
        self.ask.assert_not_called()
        self.assertEqual(json.loads(self.session.receive(1, 0)), BASIC)

    def test_invalid_ids_and_payloads(self):
        for op in (-1, 0, 5, 2**31, 1.0, True, None, [], "status"):
            self.assertIsNone(self.session.receive(op, 0))
        for length in (1, -1, 2**22, False, None, b"copy"):
            self.assertIsNone(self.session.receive(1, length))
        self.ask.assert_not_called()

    def test_disabled_or_expired_port_rejects_even_valid_operation(self):
        self.session.close()
        self.assertIsNone(self.session.receive(1, 0))
        for ends in ("elapsed", "wall"):
            session = live.Session(self.ask, clock=lambda: self.elapsed, wall=lambda: self.wall)
            setattr(self, ends, getattr(self, ends) + 600)
            self.assertIsNone(session.receive(1, 0))
            setattr(self, ends, getattr(self, ends) - 600)
            self.assertFalse(session.active())
        self.ask.assert_not_called()

    def test_no_reusable_approval_after_rejection_or_session_end(self):
        for effect in ("closed", "expired", "timed-out", "clock-jump"):
            session = live.Session(self.ask, clock=lambda: self.elapsed, wall=lambda: self.wall)

            def delayed(request, timeout):
                if effect == "closed":
                    session.close()
                elif effect == "expired":
                    self.elapsed += 600
                elif effect == "timed-out":
                    self.elapsed += timeout
                else:
                    self.wall += timeout
                return approve(request, timeout)

            self.ask.side_effect = delayed
            self.assertIsNone(session.receive(1, 0))

    def test_queued_or_spoofed_decisions_rejected(self):
        allowed = approve(dict(op=1, id=1), 0)
        self.ask.side_effect = [
            allowed, allowed, dict(allowed, id=3, op=2), dict(allowed, id=4, approved=1),
            dict(allowed, id=5, caller="codex"), None, OSError(), dict(allowed, id=8, op=True)
        ]
        self.assertEqual(json.loads(self.session.receive(1, 0)), BASIC)
        for _ in range(7):
            self.assertIsNone(self.session.receive(1, 0))

    def test_one_in_flight_only(self):
        def interleave(request, timeout):
            self.assertIsNone(self.session.receive(1, 0))
            return approve(request, timeout)
        self.ask.side_effect = interleave
        self.assertEqual(json.loads(self.session.receive(1, 0)), BASIC)
        self.ask.assert_called_once()

    def test_additional_scopes_independent_and_explicit(self):
        for evidence, counts in ((True, False), (False, True), (True, True)):
            session = live.Session(self.ask, evidence=evidence, counts=counts)
            for op in (2, 3, 4):
                reply = session.receive(op, 0)
                if (op == 2 and evidence) or (op in (3, 4) and counts):
                    self.assertEqual(json.loads(reply), EXAMPLES[op])
                else:
                    self.assertIsNone(reply)

    def test_private_and_malformed_data_never_returned(self):
        for op, base in EXAMPLES.items():
            for key in ("target", "path", "confirmation", "message", "token", "plan", "contentSHA256"):
                with self.assertRaises(live.Unavailable):
                    live.checked_summary(op, dict(base, **{key: "private"}))
        for op, data in [(1, dict(BASIC, physicalReplicationAvailable=True)),
                         (2, dict(EVIDENCE, cleanupAllowed=True)),
                         (2, dict(EVIDENCE, phase="private")),
                         (2, dict(EVIDENCE, verifiedFiles=True)),
                         (3, dict(INVENTORY, codexProjects="private")),
                         (4, dict(COVERAGE, unmatched=-1))]:
            with self.assertRaises(live.Unavailable):
                live.checked_summary(op, data)


class Wire(unittest.TestCase):
    """Pass MCP messages through production encoders and policy, faking only OS and GUI."""
    def setUp(self):
        self.framework = Mock()
        self.lib = self.framework.lib
        self.framework.port.return_value = 42
        self.lib.CFMessagePortSendRequest.side_effect = self.exchange
        self.session = live.Session(approve, evidence=True, counts=True)
        self.session_data = None
        with patch.object(live, "CoreFoundation", return_value=self.framework):
            self.client = live.LiveClient("1234.56789")
        self.addCleanup(self.client.close)
        self.mcp = engine.Connector(client=self.client)

    def exchange(self, port, op, payload, send, receive, mode, result):
        self.assertEqual(port, 42)
        self.assertIsNone(payload)
        data = self.session.receive(op, 0)
        if data is None:
            return -2
        self.session_data = ctypes.create_string_buffer(data)
        ctypes.cast(result, ctypes.POINTER(ctypes.c_void_p))[0] = 101
        self.lib.CFDataGetLength.return_value = len(data)
        self.lib.CFDataGetBytePtr.return_value = ctypes.addressof(self.session_data)
        return 0

    def test_stdio_live_tools_end_to_end_with_simulated_endpoint(self):
        messages = [
            dict(jsonrpc="2.0", id=1, method="initialize", params={"protocolVersion": "2025-06-18"}),
            dict(jsonrpc="2.0", method="notifications/initialized"),
            dict(jsonrpc="2.0", id=2, method="tools/list")
        ]
        for idx, name in enumerate(live.OPERATIONS, start=3):
            messages.append(dict(jsonrpc="2.0", id=idx, method="tools/call", params={"name": name}))
        replies = []
        engine.serve(self.mcp, io.BytesIO(("\n".join(map(json.dumps, messages))+"\n").encode()), replies.append)
        self.assertEqual([tool["name"] for tool in replies[1]["result"]["tools"]], list(live.OPERATIONS))
        for idx, response in enumerate(replies[2:], start=1):
            content = json.loads(response["result"]["content"][0]["text"])
            self.assertFalse(content["peerAuthenticated"])
            self.assertEqual(content["summary"], EXAMPLES[idx])
        self.assertEqual(self.session.serial, 4)

    def test_no_static_fallback_or_reconnection(self):
        self.assertEqual(self.mcp.call("csa_live_status", {})["summary"], BASIC)
        self.session.close()
        for name in [*live.OPERATIONS, "csa_app_info", "csa_clone_preview", "csa_clone_assess"]:
            with self.assertRaises(engine.Blocked):
                self.mcp.call(name, {})
        self.framework.port.assert_called_once()
        self.assertFalse(engine.Connector().call("csa_app_info", {})["connectedToRunningApp"])

    def test_mcp_cannot_supply_options_or_bypass_gates(self):
        with self.assertRaises(engine.Blocked):
            engine.Connector(scope=("src", "dst", "id"), client=self.client)
        for name in live.OPERATIONS:
            for key in ["source", "confirmation", "approval", "id", "op", "command", "inventory", "caller"]:
                with self.assertRaises(engine.Blocked):
                    self.mcp.call(name, {key: True})
        for name in ("copy", "erase", "launch", "csa_live_transfer", "csa_clone_start", "csa_live_refresh"):
            with self.assertRaises(engine.Blocked):
                self.mcp.call(name, {})
        self.lib.CFMessagePortSendRequest.assert_not_called()

    def test_ambiguous_stdio_request_never_reaches_a_prompt(self):
        self.mcp.ready = True
        wire = (b'{"jsonrpc":"2.0","id":3,"method":"tools/call","params":'
                b'{"name":"csa_live_status","arguments":{"id":10},"arguments":{}}}\n')
        replies = []
        engine.serve(self.mcp, io.BytesIO(wire), replies.append)
        self.assertEqual(replies[0]["error"]["code"], -32600)
        self.lib.CFMessagePortSendRequest.assert_not_called()

    def test_response_bounds_duplicate_keys_and_wrong_schema(self):
        for data in (b'{}', b'{"op":1,"op":2}', b'{"path":"private"}', b"a"*2200, b"bad json"):
            self.session.receive = Mock(return_value=data)
            with self.assertRaises(engine.Blocked):
                self.mcp.call("csa_live_status", {})

    def test_invalid_endpoint_labels_blocked_without_opening_ports(self):
        with patch.object(live, "CoreFoundation", side_effect=AssertionError("no real port")):
            for label in ["", ".", "1.2\n", "0.1", "1.0", "1.2.3", "1.*", "1.2 --native", "/tmp", "9"*80, None]:
                with self.assertRaises(live.Unavailable):
                    live.LiveClient(label)

    def test_codex_per_process_only(self):
        config = engine.codex_command(["1234.56789"], app=True)
        self.assertEqual(config[0], "codex")
        self.assertEqual(json.loads(config[4].split("=", 1)[1])[-2:], ["--mcp-app", "1234.56789"])
        self.assertNotIn("add", config)
        self.assertNotIn("--native", str(config))
        self.assertNotIn("token", str(config))


if __name__ == "__main__":
    unittest.main(verbosity=2)
