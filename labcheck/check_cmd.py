"""``labcheck check``：把 Excel 规则、真实工程模型和自动判定串成最小闭环。

流程是：

    规则工作簿（先完整读取、校验）
      → export_project_snapshot（官方 CLI 从磁盘快照只读导出到临时目录）
      → inspect_saved_export（核对字节哈希、解析并交叉核查）
      → evaluate_rules（每条 component_required / pin_on_net 规则独立判定）
      → 终端逐条结果 + --out 目录下的 check.json

目前实现了 ``component_required`` 与 ``pin_on_net``；本命令不生成最终
feedback.xlsx 或 class.xlsx，也不自动分发。检查执行完成就会生成报告，
无论结论是 PASS、FAIL 还是 UNVERIFIABLE；后两种是待继续核验的业务
结果，不是程序错误。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile

from labcheck.eda_cli import EdaCliError
from labcheck.exporter import save_export
from labcheck.inspect_cmd import InspectError, inspect_saved_export
from labcheck.project_export import export_project_snapshot
from labcheck.rulebook import SHEET_NAME, RulebookError, load_rulebook
from labcheck.rules import (
    RULE_TYPE_COMPONENT_REQUIRED,
    RULE_TYPE_PIN_ON_NET,
    RuleConfigError,
    STATUS_FAIL,
    STATUS_PASS,
    STATUS_UNVERIFIABLE,
    evaluate_rule,
)


CHECK_SCHEMA_VERSION = 1
REPORT_FILENAME = "check.json"


class CheckError(ValueError):
    """检查过程的可解释运行错误（不是单条规则的 FAIL）。"""


def evaluate_rules(model: dict, rules: Sequence[Mapping[str, object]]) -> list[dict]:
    """按规则表中的顺序逐条调用判定器，不合并、不覆盖任何一条结论。"""
    results: list[dict] = []
    for rule in rules:
        rule_type = rule.get("type") if isinstance(rule, Mapping) else None
        if rule_type not in (RULE_TYPE_COMPONENT_REQUIRED, RULE_TYPE_PIN_ON_NET):
            rule_id = rule.get("id") if isinstance(rule, Mapping) else None
            raise RuleConfigError(
                f"规则 {rule_id!r} 的类型 {rule_type!r} 暂不支持；"
                f"当前支持 {RULE_TYPE_COMPONENT_REQUIRED}、{RULE_TYPE_PIN_ON_NET}"
            )
        results.append(evaluate_rule(model, rule))
    return results


def summarize_results(results: Sequence[Mapping[str, object]]) -> dict[str, int]:
    """统计三态条数；出现未知状态视为程序错误而非静默忽略。"""
    counts = {STATUS_PASS: 0, STATUS_FAIL: 0, STATUS_UNVERIFIABLE: 0}
    for result in results:
        status = result.get("status")
        if status not in counts:
            raise CheckError(f"规则结果出现未知状态：{status!r}")
        counts[str(status)] += 1
    return {
        "total": len(results),
        "pass": counts[STATUS_PASS],
        "fail": counts[STATUS_FAIL],
        "unverifiable": counts[STATUS_UNVERIFIABLE],
    }


def _utc_now() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def _write_report(report: dict, output_dir: str | Path) -> Path:
    destination = Path(output_dir)
    if destination.exists() and not destination.is_dir():
        raise CheckError(f"--out 需要目录路径，但已有一个同名文件：{destination}")
    try:
        destination.mkdir(parents=True, exist_ok=True)
        report_path = (destination / REPORT_FILENAME).resolve()
        text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        report_path.write_text(text, encoding="utf-8", newline="\n")
        return report_path
    except OSError as error:
        raise CheckError(f"无法写入检查报告 {destination}：{error}") from error


def _print_results(report: dict, report_path: Path) -> None:
    for result in report["results"]:
        print(f"{result['status']}: [{result['ruleId']}] {result['message']}")
    counts = report["summary"]
    print(
        "INFO: 规则核验完成："
        f"共 {counts['total']} 条，PASS {counts['pass']}，"
        f"FAIL {counts['fail']}，UNVERIFIABLE {counts['unverifiable']}"
    )
    print(f"INFO: 结构化结果已写入：{report_path}")


def run_check(
    workbook_path: str | Path,
    project_path: str | Path,
    output_dir: str | Path,
) -> bool:
    """执行规则表核验并返回是否成功生成报告。

    规则填写/工作簿损坏、缺依赖、官方导出失败、解析失败都打印 FAIL 并返回
    False；返回 True 只表示检查流程和报告写入成功，并不表示所有规则 PASS。
    """
    try:
        rules = load_rulebook(workbook_path)
        destination = Path(output_dir)
        if destination.exists() and not destination.is_dir():
            raise CheckError(f"--out 需要目录路径，但已有一个同名文件：{destination}")

        with tempfile.TemporaryDirectory(prefix="labcheck-check-") as temporary:
            snapshot_dir = Path(temporary) / "snapshot"
            export_result = export_project_snapshot(str(project_path))
            save_export(export_result, snapshot_dir)
            model = inspect_saved_export(snapshot_dir)

        results = evaluate_rules(model, rules)
        counts = summarize_results(results)
        source = model.get("export", {}).get("source", {})
        if not isinstance(source, Mapping):
            source = {}
        report = {
            "tool": "labcheck check",
            "checkSchemaVersion": CHECK_SCHEMA_VERSION,
            "checkedAt": _utc_now(),
            "workbook": {
                "path": str(Path(workbook_path).expanduser().resolve()),
                "sheet": SHEET_NAME,
                "ruleCount": len(rules),
            },
            "project": {"path": source.get("projectPath")},
            "modelSummary": model.get("summary", {}),
            "summary": counts,
            "results": results,
        }
        report_path = _write_report(report, destination)
        _print_results(report, report_path)
        return True
    except (EdaCliError, InspectError, RulebookError, RuleConfigError, CheckError) as error:
        print(f"FAIL: {error}")
        return False


__all__ = [
    "CHECK_SCHEMA_VERSION",
    "REPORT_FILENAME",
    "CheckError",
    "evaluate_rules",
    "summarize_results",
    "run_check",
]
