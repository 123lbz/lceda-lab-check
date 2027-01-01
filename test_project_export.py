"""磁盘路径导出的无 EDA 单元测试。

这些测试不要求安装/启动嘉立创 EDA：用 mock 替代官方 CLI 调用，只验证
labcheck 自己负责的路径解析、临时复制、状态判断、超时、资源清理、CLI
分派和清单记录。真实官方后台取数另用集成命令验证，不在这里假装完成。

运行：python -m unittest discover -s tests -v
"""

import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from labcheck import eda_cli, exporter, project_export

# __main__.py 目前是可直接执行的脚本风格，导入时会读 sys.argv；测试用空命令
# 数组避免 unittest 自己的参数被 argparse 当成 labcheck 的参数。
with mock.patch.object(sys, "argv", ["labcheck"]):
    from labcheck import __main__ as cli


def _success_state():
    return {
        "state": "ready",
        "schematics": 1,
        "pages": [{"uuid": "page-1", "name": "P1"}],
    }


def _export_result(*, source=False):
    netlist = b"PROTEL NETLIST 2.0\n"
    bom = b"\xff\xfeB\x00O\x00M\x00"
    result = {
        "session": {"sessionId": "new-session", "title": "临时副本标题"},
        "netlist": {
            "data": netlist,
            "bytes": len(netlist),
            "sha256": "a" * 64,
            "officialName": "LabCheck_Export_NET.net",
        },
        "bom": {
            "data": bom,
            "bytes": len(bom),
            "sha256": "b" * 64,
            "officialName": "LabCheck_Export_BOM.csv",
        },
    }
    if source:
        result["source"] = {
            "mode": "diskSnapshot",
            "projectPath": r"D:\示例工程\测试工程2.eprj3",
        }
    return result


class ResolveProjectEntryTests(unittest.TestCase):
    def test_file_and_directory_forms_resolve_to_same_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "工程 A"
            root.mkdir()
            entry = root / "测试工程2.eprj3"
            entry.write_text("{}", encoding="utf-8")
            (root / "sch").mkdir()

            from_file = project_export.resolve_project_entry(entry)
            from_dir = project_export.resolve_project_entry(root)

            self.assertEqual(from_file, (root.resolve(), entry.resolve()))
            self.assertEqual(from_dir, (root.resolve(), entry.resolve()))

    def test_missing_empty_or_wrong_extension_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wrong = root / "旧测试项目.eprj2"
            wrong.write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(eda_cli.EdaCliError, "不能为空"):
                project_export.resolve_project_entry("   ")
            with self.assertRaisesRegex(eda_cli.EdaCliError, "找不到工程路径"):
                project_export.resolve_project_entry(root / "不存在.eprj3")
            with self.assertRaisesRegex(eda_cli.EdaCliError, r"必须是 \.eprj3"):
                project_export.resolve_project_entry(wrong)

    def test_directory_zero_or_multiple_entries_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaisesRegex(eda_cli.EdaCliError, "没有找到"):
                project_export.resolve_project_entry(root)
            (root / "A.eprj3").write_text("{}", encoding="utf-8")
            (root / "B.eprj3").write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(eda_cli.EdaCliError, "有 2 个"):
                project_export.resolve_project_entry(root)
            # 目录模式有歧义时必须给入口文件，不能从两个里任选一个。
            self.assertEqual(
                project_export.resolve_project_entry(root / "B.eprj3")[1],
                (root / "B.eprj3").resolve(),
            )


class ReadinessAndNavigationTests(unittest.TestCase):
    def test_project_ready_requires_true_ready_positive_count_and_nonempty_pages(self):
        self.assertTrue(project_export._is_project_ready(_success_state()))
        bad_states = [
            None,
            "ready",
            {"state": "notLoaded", "schematics": 1, "pages": [{"uuid": "p"}]},
            {"state": "loading", "schematics": 1, "pages": [{"uuid": "p"}]},
            {"state": "ready", "schematics": 0, "pages": [{"uuid": "p"}]},
            {"state": "ready", "schematics": True, "pages": [{"uuid": "p"}]},
            {"state": "ready", "schematics": 1.0, "pages": [{"uuid": "p"}]},
            {"state": "ready", "schematics": 1, "pages": []},
            {"state": "ready", "schematics": 1, "pages": None},
        ]
        for state in bad_states:
            with self.subTest(state=state):
                self.assertFalse(project_export._is_project_ready(state))

    def test_wait_polls_until_ready(self):
        states = [
            {"state": "notLoaded", "schematics": "undefined", "pages": None},
            {"state": "loading", "schematics": None, "pages": None},
            _success_state(),
        ]
        sleeps = []
        with (
            mock.patch.object(project_export.eda_cli, "invoke", side_effect=states) as invoke,
            mock.patch.object(project_export.time, "sleep", side_effect=sleeps.append),
        ):
            result = project_export._wait_for_project(
                "sid", ready_timeout=10, poll_interval=0.25
            )
        self.assertEqual(result["state"], "ready")
        self.assertEqual(invoke.call_count, 3)
        self.assertEqual(sleeps, [0.25, 0.25])
        first_call = invoke.call_args_list[0]
        self.assertEqual(first_call.args[0], "sid")
        self.assertEqual(first_call.kwargs["timeout_ms"], 15000)

    def test_wait_retries_after_invoke_error_then_succeeds(self):
        with (
            mock.patch.object(
                project_export.eda_cli,
                "invoke",
                side_effect=[eda_cli.EdaCliError("暂时不可用"), _success_state()],
            ) as invoke,
            mock.patch.object(project_export.time, "sleep"),
        ):
            result = project_export._wait_for_project(
                "sid", ready_timeout=10, poll_interval=0.1
            )
        self.assertTrue(project_export._is_project_ready(result))
        self.assertEqual(invoke.call_count, 2)

    def test_wait_timeout_uses_fake_clock_and_reports_last_error(self):
        now = [0.0]
        sleeps = []

        def fake_sleep(seconds):
            sleeps.append(seconds)
            now[0] += seconds

        with (
            mock.patch.object(
                project_export.eda_cli,
                "invoke",
                side_effect=eda_cli.EdaCliError("初始化中"),
            ),
            mock.patch.object(project_export.time, "monotonic", side_effect=lambda: now[0]),
            mock.patch.object(project_export.time, "sleep", side_effect=fake_sleep),
        ):
            with self.assertRaisesRegex(eda_cli.EdaCliError, "0.25 秒；最后状态：初始化中"):
                project_export._wait_for_project(
                    "sid", ready_timeout=0.25, poll_interval=0.1
                )
        self.assertEqual(len(sleeps), 3)
        for actual, expected in zip(sleeps, [0.1, 0.1, 0.05]):
            self.assertAlmostEqual(actual, expected)

    def test_wait_stops_immediately_when_official_state_is_failed(self):
        with (
            mock.patch.object(
                project_export.eda_cli,
                "invoke",
                return_value={"state": "failed"},
            ) as invoke,
            mock.patch.object(project_export.time, "sleep") as sleep,
        ):
            with self.assertRaisesRegex(eda_cli.EdaCliError, "初始化失败"):
                project_export._wait_for_project("sid", ready_timeout=100)
        self.assertEqual(invoke.call_count, 1)
        sleep.assert_not_called()

    def test_activate_accepts_only_strict_true_document_ready(self):
        with mock.patch.object(
            project_export.eda_cli,
            "invoke",
            return_value={"docReady": True, "tabId": "tab-1"},
        ) as invoke:
            value = project_export._activate_first_schematic_page("sid")
        self.assertTrue(value["docReady"])
        invoke.assert_called_once()
        self.assertEqual(invoke.call_args.kwargs["timeout_ms"], 110000)

        for bad in (
            {"docReady": False},
            {"docReady": 1},
            {"docReady": True, "error": "等待超时"},
            ["not", "dict"],
        ):
            with self.subTest(bad=bad), mock.patch.object(
                project_export.eda_cli, "invoke", return_value=bad
            ):
                with self.assertRaises(eda_cli.EdaCliError):
                    project_export._activate_first_schematic_page("sid")


class SnapshotAndCleanupTests(unittest.TestCase):
    def test_copy_is_complete_and_cleanup_removes_only_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            original = Path(tmp) / "测试工程2"
            (original / "sch").mkdir(parents=True)
            (original / "测试工程2.eprj3").write_text("{}", encoding="utf-8")
            (original / "sch" / "P1.esch2").write_bytes(b"\x00\x01symbols")
            temp_parent, snapshot = project_export._copy_project_to_snapshot(original)
            try:
                self.assertNotEqual(snapshot.resolve(), original.resolve())
                self.assertEqual((snapshot / "测试工程2.eprj3").read_text("utf-8"), "{}")
                self.assertEqual((snapshot / "sch" / "P1.esch2").read_bytes(), b"\x00\x01symbols")
                self.assertTrue((original / "sch" / "P1.esch2").exists())
            finally:
                project_export._remove_snapshot_tree(temp_parent)
            self.assertFalse(temp_parent.exists())
            self.assertTrue((original / "sch" / "P1.esch2").exists())

    def test_remove_missing_directory_is_already_clean(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "never-created"
            project_export._remove_snapshot_tree(missing)
            self.assertFalse(missing.exists())

    def test_close_requires_official_closed_status(self):
        with mock.patch.object(
            project_export.eda_cli,
            "_run_official_cli",
            return_value={"ok": True, "value": {"status": "closed"}},
        ) as run:
            project_export._close_isolated_project("only-this-id")
        self.assertEqual(
            run.call_args.args[0],
            ["session", "close", "--session", "only-this-id", "--destroy", "true"],
        )
        for value in ({"status": "alive"}, {}, []):
            with self.subTest(value=value), mock.patch.object(
                project_export.eda_cli,
                "_run_official_cli",
                return_value={"ok": True, "value": value},
            ):
                with self.assertRaises(eda_cli.EdaCliError):
                    project_export._close_isolated_project("only-this-id")


class ExportProjectSnapshotTests(unittest.TestCase):
    def test_success_uses_snapshot_new_session_and_cleans_everything(self):
        with tempfile.TemporaryDirectory() as tmp:
            original = Path(tmp) / "测试工程2"
            original.mkdir()
            entry = original / "测试工程2.eprj3"
            entry.write_text("{}", encoding="utf-8")
            observed = {}

            def fake_open(snapshot_entry, *, open_timeout):
                observed["snapshot_entry"] = Path(snapshot_entry)
                observed["open_timeout"] = open_timeout
                self.assertTrue(Path(snapshot_entry).exists())
                self.assertNotEqual(
                    Path(snapshot_entry).resolve(), entry.resolve()
                )
                return "new-session", {"title": "临时副本", "headless": True}

            def fake_export(session_id, title="", timeout_ms=30000):
                observed["session_id"] = session_id
                observed["title"] = title
                observed["timeout_ms"] = timeout_ms
                return _export_result()

            with (
                mock.patch.object(project_export, "_open_isolated_project", side_effect=fake_open),
                mock.patch.object(project_export, "_wait_for_project") as wait,
                mock.patch.object(project_export, "_activate_first_schematic_page") as activate,
                mock.patch.object(exporter, "export_from_session", side_effect=fake_export),
                mock.patch.object(project_export, "_close_isolated_project") as close,
            ):
                result = project_export.export_project_snapshot(
                    original, timeout_ms=23456, open_timeout=17.5, ready_timeout=12.0
                )

            self.assertEqual(observed["session_id"], "new-session")
            self.assertEqual(observed["title"], "临时副本")
            self.assertEqual(observed["timeout_ms"], 23456)
            self.assertEqual(observed["open_timeout"], 17.5)
            wait.assert_called_once_with("new-session", ready_timeout=12.0, poll_interval=1.0)
            activate.assert_called_once_with("new-session")
            close.assert_called_once_with("new-session")
            self.assertEqual(result["source"], {
                "mode": "diskSnapshot",
                "projectPath": str(entry.resolve()),
            })
            self.assertFalse(observed["snapshot_entry"].exists())
            self.assertFalse(observed["snapshot_entry"].parent.parent.exists())
            self.assertEqual(entry.read_text("utf-8"), "{}")

    def test_export_failure_still_closes_only_own_session_and_removes_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            original = Path(tmp) / "工程"
            original.mkdir()
            entry = original / "工程.eprj3"
            entry.write_text("{}", encoding="utf-8")
            observed = {}

            def fake_open(snapshot_entry, *, open_timeout):
                observed["snapshot_entry"] = Path(snapshot_entry)
                return "created-by-us", {"title": "副本"}

            with (
                mock.patch.object(project_export, "_open_isolated_project", side_effect=fake_open),
                mock.patch.object(project_export, "_wait_for_project"),
                mock.patch.object(project_export, "_activate_first_schematic_page"),
                mock.patch.object(
                    exporter, "export_from_session", side_effect=eda_cli.EdaCliError("官方导出失败")
                ),
                mock.patch.object(project_export, "_close_isolated_project") as close,
            ):
                with self.assertRaisesRegex(eda_cli.EdaCliError, "官方导出失败"):
                    project_export.export_project_snapshot(original)
            close.assert_called_once_with("created-by-us")
            self.assertFalse(observed["snapshot_entry"].exists())
            self.assertFalse(observed["snapshot_entry"].parent.parent.exists())

    def test_cleanup_failure_is_reported_when_export_itself_succeeded(self):
        with tempfile.TemporaryDirectory() as tmp:
            original = Path(tmp) / "工程"
            original.mkdir()
            (original / "工程.eprj3").write_text("{}", encoding="utf-8")
            with (
                mock.patch.object(
                    project_export,
                    "_open_isolated_project",
                    return_value=("created-by-us", {"title": "副本"}),
                ),
                mock.patch.object(project_export, "_wait_for_project"),
                mock.patch.object(project_export, "_activate_first_schematic_page"),
                mock.patch.object(exporter, "export_from_session", return_value=_export_result()),
                mock.patch.object(
                    project_export,
                    "_close_isolated_project",
                    side_effect=eda_cli.EdaCliError("仍存活"),
                ),
            ):
                with self.assertRaisesRegex(eda_cli.EdaCliError, "导出完成但临时资源清理失败.*仍存活"):
                    project_export.export_project_snapshot(original)

    def test_primary_failure_is_preserved_even_if_cleanup_also_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            original = Path(tmp) / "工程"
            original.mkdir()
            (original / "工程.eprj3").write_text("{}", encoding="utf-8")
            with (
                mock.patch.object(
                    project_export,
                    "_open_isolated_project",
                    return_value=("created-by-us", {"title": "副本"}),
                ),
                mock.patch.object(project_export, "_wait_for_project"),
                mock.patch.object(project_export, "_activate_first_schematic_page"),
                mock.patch.object(
                    exporter, "export_from_session", side_effect=eda_cli.EdaCliError("主流程失败")
                ),
                mock.patch.object(
                    project_export,
                    "_close_isolated_project",
                    side_effect=eda_cli.EdaCliError("取消失败"),
                ),
            ):
                with self.assertRaisesRegex(eda_cli.EdaCliError, "^主流程失败$"):
                    project_export.export_project_snapshot(original)


class ManifestAndCliTests(unittest.TestCase):
    def test_save_export_records_source_only_for_snapshot_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            snap = exporter.save_export(_export_result(source=True), Path(tmp) / "snapshot")
            legacy = exporter.save_export(_export_result(source=False), Path(tmp) / "legacy")
            self.assertEqual(snap["manifest"]["source"]["mode"], "diskSnapshot")
            self.assertNotIn("source", legacy["manifest"])
            self.assertEqual(
                (Path(tmp) / "snapshot" / "netlist.net").read_bytes(),
                b"PROTEL NETLIST 2.0\n",
            )
            self.assertEqual(
                (Path(tmp) / "snapshot" / "bom.csv").read_bytes(),
                b"\xff\xfeB\x00O\x00M\x00",
            )
            on_disk = json.loads(Path(snap["manifestPath"]).read_text("utf-8"))
            self.assertEqual(on_disk["source"], snap["manifest"]["source"])

    def test_help_lists_optional_project_path(self):
        completed = subprocess.run(
            [sys.executable, "-m", "labcheck", "export", "--help"],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("--out OUT", completed.stdout)
        self.assertIn("--project PROJECT", completed.stdout)
        self.assertIn("省略时保留旧模式", completed.stdout)

    def test_run_export_path_mode_saves_outputs_and_reports_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out"
            result = _export_result(source=True)
            with (
                mock.patch.object(
                    project_export, "export_project_snapshot", return_value=result
                ) as snapshot,
                mock.patch.object(exporter, "export_current_project") as legacy,
                contextlib.redirect_stdout(io.StringIO()) as captured,
            ):
                ok = cli.run_export(str(out), r"D:\示例工程\测试工程2.eprj3")
            self.assertTrue(ok)
            snapshot.assert_called_once_with(r"D:\示例工程\测试工程2.eprj3")
            legacy.assert_not_called()
            self.assertIn("已从磁盘工程快照只读导出", captured.getvalue())
            manifest = json.loads((out / "export.json").read_text("utf-8"))
            self.assertEqual(manifest["source"], result["source"])

    def test_run_export_without_project_keeps_legacy_and_never_calls_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out"
            with (
                mock.patch.object(
                    exporter, "export_current_project", return_value=_export_result()
                ) as legacy,
                mock.patch.object(project_export, "export_project_snapshot") as snapshot,
                contextlib.redirect_stdout(io.StringIO()) as captured,
            ):
                ok = cli.run_export(str(out), None)
            self.assertTrue(ok)
            legacy.assert_called_once_with()
            snapshot.assert_not_called()
            self.assertIn("已从官方会话导出", captured.getvalue())
            manifest = json.loads((out / "export.json").read_text("utf-8"))
            self.assertNotIn("source", manifest)

    def test_run_export_path_failure_returns_false_without_gui_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch.object(
                    project_export,
                    "export_project_snapshot",
                    side_effect=eda_cli.EdaCliError("找不到工程路径"),
                ),
                mock.patch.object(exporter, "export_current_project") as legacy,
                mock.patch.object(exporter, "save_export") as save,
                contextlib.redirect_stdout(io.StringIO()) as captured,
            ):
                ok = cli.run_export(str(Path(tmp) / "out"), r"D:\不存在.eprj3")
            self.assertFalse(ok)
            legacy.assert_not_called()
            save.assert_not_called()
            self.assertEqual(captured.getvalue().strip(), "FAIL: 找不到工程路径")


if __name__ == "__main__":
    unittest.main()
