import importlib.machinery
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

agents = Path(__file__).resolve().parents[1] / "agents" / "linux"
sys.path.insert(0, str(agents))
import patchplan_inventory as inventory

runner = importlib.machinery.SourceFileLoader("runner", str(agents / "patchplan-runner.py")).load_module()


class PackageManagers(unittest.TestCase):
    def test_patch_result_is_bounded_for_agent_report_transport(self):
        value = runner.result("installed", "m" * 10000, "x" * 30000)
        self.assertLessEqual(len(value["message"].encode()), 5000)
        self.assertLessEqual(len(value["installed"].encode()), 15020)
        self.assertTrue(value["installed"].endswith("... (truncated)"))

    def test_selects_manager_from_distribution(self):
        for distro, executable in (("alpine", "apk"), ("opensuse-leap", "zypper"), ("opensuse-tumbleweed", None)):
            with patch.object(inventory, "os_release", return_value={"ID": distro}), patch.object(inventory.shutil, "which", side_effect=lambda binary: "/usr/bin/" + binary):
                self.assertEqual(inventory.package_manager(), "/usr/bin/" + executable if executable else None)

    def test_apk_version_parser_preserves_package_name_and_revision(self):
        versions, skipped = inventory.apk_versions(
            "Installed: Available:\nlib-test-42-1.0-r2 < 1.1-r0\nunreadable",
            {"lib-test-42": "1.0-r2"})
        self.assertEqual(versions, {"lib-test-42": ("<", "1.1-r0")})
        self.assertTrue(skipped)

    def test_leap_xml_updates_and_repository_origin(self):
        available = ET.fromstring('<stream><update-status><update-list><update name="curl" edition="2-1" edition-old="1-1" arch="x86_64"><source alias="updates"/></update></update-list></update-status></stream>')
        sources = ET.fromstring('<stream><repo-list><repo alias="updates" enabled="1"><url>https://example.test/updates</url></repo></repo-list></stream>')
        with patch.object(inventory, "rpm_installed", return_value=({"curl.x86_64": ["1-1"]}, True)), patch.object(inventory, "zypper_xml", side_effect=[available, sources]):
            updates, repos, state, _, _, installed = inventory.scan_zypper("/usr/bin/zypper", True)
        self.assertEqual(state, "ok")
        self.assertEqual(updates[0]["candidate"], "2-1")
        self.assertEqual(repos[0]["address"], "https://example.test")
        self.assertEqual(installed["rows"][0]["comparison"], "different")

    def test_selected_apk_upgrade_does_not_upgrade_everything_after_refresh_failure(self):
        with patch.object(inventory, "package_manager", return_value="/sbin/apk"), patch.object(inventory, "apk_installed", return_value={"curl": "1"}), patch.object(runner, "run", return_value=(1, "failed")) as command:
            self.assertEqual(runner.patch(["curl"])["state"], "failed")
        command.assert_called_once_with(["/sbin/apk", "update"])

    def test_apk_and_zypper_preserve_targeted_package_selection(self):
        for manager, package_db, before, arguments in (
            ("/sbin/apk", "apk_installed", {"curl": "1"}, ["/sbin/apk", "upgrade", "--", "curl"]),
            ("/usr/bin/zypper", "installed_packages", {"curl.x86_64": "1"},
             ["/usr/bin/zypper", "--non-interactive", "--no-refresh", "update", "--", "curl"]),
        ):
            owner = inventory if package_db == "apk_installed" else runner
            with patch.object(inventory, "package_manager", return_value=manager), patch.object(owner, package_db, return_value=before), patch.object(runner, "run", return_value=(0, "")) as command:
                self.assertEqual(runner.patch(["curl"])["state"], "noop")
            self.assertEqual(command.call_args.args[0], arguments)


class TrivyEvidence(unittest.TestCase):
    def test_debian_carries_source_epoch_and_revision(self):
        row = "installed\tlibcurl4\t1:8.1-3+deb12u1\tamd64\tcurl\t1:8.1-3+deb12u1"
        with patch.object(inventory, "os_release", return_value={"ID":"debian","VERSION_ID":"12"}), patch.object(runner,"output",return_value=row):
            evidence = runner.os_package_evidence()
        self.assertEqual(evidence["state"],"complete")
        self.assertEqual(evidence["packages"],[["libcurl4","1:8.1-3+deb12u1","amd64","curl","8.1","3+deb12u1","1"]])

    def test_unsupported_system_is_not_given_an_empty_clean_report(self):
        with patch.object(inventory,"os_release",return_value={"ID":"linuxmint","VERSION_ID":"22"}):
            self.assertEqual(runner.os_package_evidence()["state"],"unsupported")


if __name__ == "__main__":
    unittest.main()
