"""Console host selection and polling contracts. All observers are mocked."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from console.server import ConsoleServer, sync_loop
from console.setup import Setup


class ConsoleHostTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.server = ConsoleServer.__new__(ConsoleServer)
        self.server.project = self.root
        self.server.setup = Setup(self.root)
        self.server.clock = lambda: 1800000000
        self.server.control = Mock(return_value={"missions": []})
        self.server.evidence = Mock()
        self.server.evidence.state.return_value = {"available": False}

    def snapshot(self, live=None, profiles=None):
        def read(path, default):
            if str(path).endswith(".local/coordinator/live.json"):
                return live if live is not None else default
            return default

        with (
            patch("console.server.json_file", side_effect=read),
            patch("deploy.servers.snapshots", return_value=profiles or []) as snapshots,
            patch("console.server.rehearsal.proposal", return_value={}),
            patch("coordinator.reliability.summary", return_value={}),
        ):
            value = self.server.snapshot()
        snapshots.assert_called_once_with(self.root)
        return value

    def test_existing_coordinator_precedes_other_local_profiles(self):
        live = {"health": "healthy", "samples": [{"at": 1800000000}], "id": "wrong"}
        profile = {
            "id": "demo-host",
            "hostname": "Demo host",
            "system_name": "macos",
            "coordinator": False,
        }
        value = self.snapshot(live, [profile])
        self.assertEqual([host["id"] for host in value["hosts"]], ["coordinator", "demo-host"])
        host = value["hosts"][0]
        self.assertEqual(host["hostname"], "Coordinator")
        self.assertEqual(host["system_name"], "Ubuntu")
        self.assertTrue(host["coordinator"])
        self.assertEqual(value["host"], host)
        self.assertEqual(live["id"], "wrong")
        self.assertNotIn("coordinator", live)

    def test_existing_display_name_is_preserved(self):
        value = self.snapshot({"hostname": "Existing host display name", "health": "healthy"})
        self.assertEqual(value["host"]["hostname"], "Existing host display name")
        self.assertEqual(value["hosts"][0]["id"], "coordinator")

    def test_paired_devices_can_coexist_with_ssh_and_coordinator(self):
        paired = {"id": "server-node-" + "7" * 32, "hostname": "Test node", "source": "paired"}
        with patch.object(self.server.setup.channel, "hosts", return_value=[paired]):
            value = self.snapshot({"health": "healthy"}, [{"id": "server-sample-a"}])
        self.assertEqual(
            [x["id"] for x in value["hosts"]], ["coordinator", "server-sample-a", paired["id"]]
        )

    def test_bad_profile_store_preserves_existing_observations(self):
        with (
            patch("console.server.json_file", return_value={"health": "healthy"}),
            patch("deploy.servers.snapshots", side_effect=ValueError("broken profile")),
            patch("console.server.rehearsal.proposal", return_value={}),
            patch("coordinator.reliability.summary", return_value={}),
        ):
            value = self.server.snapshot()
        self.assertFalse(value["profiles_available"])
        self.assertEqual(value["host"]["id"], "coordinator")

    def test_clean_install_uses_first_profile_without_inventing_coordinator(self):
        profile = {"id": "local", "hostname": "This computer", "coordinator": False}
        value = self.snapshot(profiles=[profile])
        self.assertEqual(value["hosts"], [profile])
        self.assertEqual(value["host"], profile)
        value = self.snapshot()
        self.assertEqual(value["hosts"], [])
        self.assertEqual(value["host"], {"available": False, "status": "No live host observation"})

    def test_unavailable_or_invalid_legacy_record_does_not_create_a_host(self):
        for record in ({"available": False, "status": "Unavailable"}, [], "invalid", {}):
            value = self.snapshot(record)
            self.assertEqual(value["hosts"], [])
            self.assertFalse(value["host"]["available"])


class ConsoleHostPollingTests(unittest.TestCase):
    def setUp(self):
        self.server = Mock(project=Path("/fixed/operator/project"))
        self.stop = Mock()
        self.stop.is_set.side_effect = [False, True]

    def test_clean_install_never_contacts_legacy_coordinator_target(self):
        with (
            patch.dict("os.environ", {"EDEN_SYNC_ENABLED": "1"}),
            patch("console.server.bounded", side_effect=FileNotFoundError()),
            patch("deploy.sync.refresh") as legacy,
            patch("deploy.servers.refresh_all", return_value=[]) as profiles,
        ):
            sync_loop(self.server, self.stop)
        legacy.assert_not_called()
        profiles.assert_called_once_with(self.server.project)
        self.assertAlmostEqual(self.stop.wait.call_args.args[0], 300, delta=1)
        self.assertEqual(self.server.sync_status["coordinator"], "not-configured")
        self.assertEqual(self.server.sync_status["profiles"], "current")

    def test_installed_legacy_host_and_profiles_refresh_independently(self):
        with (
            patch.dict("os.environ", {"EDEN_SYNC_ENABLED": "1"}),
            patch("console.server.bounded", return_value=b"{}") as marker,
            patch("deploy.sync.refresh", side_effect=OSError("fixed failure")) as legacy,
            patch("deploy.servers.refresh_all", return_value=[]) as profiles,
        ):
            sync_loop(self.server, self.stop)
        marker.assert_called_once_with(
            self.server.project / ".local/coordinator/installed/release.json", 128 * 1024
        )
        legacy.assert_called_once_with(self.server.project)
        profiles.assert_called_once_with(self.server.project)
        self.assertEqual(self.server.sync_status["coordinator"], "unavailable")
        self.assertEqual(self.server.sync_status["profiles"], "current")

    def test_slow_profile_does_not_extend_coordinator_period(self):
        with (
            patch.dict("os.environ", {"EDEN_SYNC_ENABLED": "1"}),
            patch("console.server.time.monotonic", side_effect=[100, 260]),
            patch("console.server.bounded", return_value=b"{}"),
            patch("deploy.sync.refresh", return_value={}),
            patch("deploy.servers.refresh_all", return_value=[{"health": "unavailable", "source": "ssh"}]),
        ):
            sync_loop(self.server, self.stop)
        self.stop.wait.assert_called_once_with(140)
        self.assertEqual(self.server.sync_status["profiles"], "unavailable")

    def test_profile_failure_does_not_skip_installed_host_observation(self):
        with (
            patch.dict("os.environ", {"EDEN_SYNC_ENABLED": "1"}),
            patch("console.server.bounded", return_value=b"{}"),
            patch("deploy.sync.refresh", return_value={}) as legacy,
            patch("deploy.servers.refresh_all", side_effect=ValueError("profile invalid")),
        ):
            sync_loop(self.server, self.stop)
        legacy.assert_called_once_with(self.server.project)
        self.assertEqual(self.server.sync_status["coordinator"], "current")
        self.assertEqual(self.server.sync_status["profiles"], "unavailable")

    def test_disabled_sync_performs_no_observation_or_sleep(self):
        with (
            patch.dict("os.environ", {"EDEN_SYNC_ENABLED": "0"}),
            patch("deploy.sync.refresh") as legacy,
            patch("deploy.servers.refresh_all") as profiles,
            patch("console.server.bounded") as marker,
        ):
            sync_loop(self.server, self.stop)
        legacy.assert_not_called()
        profiles.assert_not_called()
        marker.assert_not_called()
        self.stop.wait.assert_not_called()


if __name__ == "__main__":
    unittest.main()
