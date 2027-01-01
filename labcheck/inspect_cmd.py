"""``labcheck inspect``：把真实工程快照变成可复用的结构化工程模型。

这一层连接“已经能取到原始文件”和“以后要判断规则”两件事：

    磁盘 .eprj3
      → 已有 project_export.export_project_snapshot（官方只读导出）
      → 已有 exporter.save_export（把原始字节和 export.json 写到临时目录）
      → 本模块先核对清单里的字节数/SHA-256，再调用 netlist/bom 解析器
      → model.build_model（规范化、关联、交叉核查）
      → 终端摘要；可选写入 --output 指定的 UTF-8 JSON 文件

这里不实现规则判定，也不生成 PASS/FAIL/UNVERIFIABLE 的规则结果。模型中的
``issues`` 是“这份数据里有需要规则阶段注意的事实”，例如 BOM 与网表的值不
一致、同一引脚列在多个网络里；它不是对作业的最终判定。核对器只检查能由
官方数据直接证实的关系，不会根据经验修正不一致，也不会展开多数量 BOM 行。

``inspect_saved_export`` 是独立的纯读取/解析入口：给定一个已经包含
netlist.net、bom.csv、export.json 的目录即可构建模型，便于单元测试、复现
和以后直接检查历史快照。``run_inspect`` 才负责调用官方 CLI 和终端输出。
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import tempfile

from labcheck.bom import BomParseError, parse_bom
from labcheck.exporter import (
    BOM_OUTPUT_NAME,
    MANIFEST_OUTPUT_NAME,
    NETLIST_OUTPUT_NAME,
    EdaCliError,
    save_export,
)
from labcheck.model import build_model
from labcheck.netlist import NetlistParseError, parse_netlist
from labcheck.project_export import export_project_snapshot


INSPECT_SCHEMA_VERSION = 1
_HEX = frozenset("0123456789abcdef")


class InspectError(ValueError):
    """快照不完整、清单与原始文件不一致，或输出文件无法写入。"""


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_export_snapshot(snapshot_dir: str | Path) -> dict:
    """读取并校验一个已导出的原始快照目录。

    期望目录中恰好有固定文件名的三份产物。export.json 必须声明
    schemaVersion=1，并分别为 netlist、bom 给出正确的 savedAs、正整数
    bytes 和 64 位小写十六进制 sha256。只有两份原始 bytes 的大小与摘要都
    和清单完全相等才返回，避免把损坏、被替换或来自另一个导出的文件
    混在一起继续解析。

    返回 ``{"manifest": dict, "netlist_bytes": bytes, "bom_bytes": bytes}``。
    不修改目录；所有路径/读取/格式/完整性错误都转成 InspectError。
    """
    root = Path(snapshot_dir)
    if not root.exists():
        raise InspectError(f"快照目录不存在：{root}")
    if not root.is_dir():
        raise InspectError(f"快照路径不是目录：{root}")

    manifest_path = root / MANIFEST_OUTPUT_NAME
    try:
        manifest_text = manifest_path.read_text(encoding="utf-8")
    except OSError as error:
        raise InspectError(f"无法读取快照清单 {manifest_path}：{error}") from error
    except UnicodeDecodeError as error:
        raise InspectError(f"快照清单不是有效的 UTF-8：{error}") from error
    try:
        manifest = json.loads(manifest_text)
    except json.JSONDecodeError as error:
        raise InspectError(f"快照清单不是有效 JSON：{error}") from error
    if not isinstance(manifest, dict):
        raise InspectError("快照清单的顶层必须是 JSON 对象")
    if manifest.get("schemaVersion") != 1:
        raise InspectError(
            f"不支持的快照清单 schemaVersion={manifest.get('schemaVersion')!r}，当前只支持 1"
        )

    files = manifest.get("files")
    if not isinstance(files, dict):
        raise InspectError("快照清单缺少 files 对象")

    result: dict = {"manifest": manifest}
    for key, expected_name in (
        ("netlist", NETLIST_OUTPUT_NAME),
        ("bom", BOM_OUTPUT_NAME),
    ):
        info = files.get(key)
        if not isinstance(info, dict):
            raise InspectError(f"快照清单的 files.{key} 必须是对象")
        if info.get("savedAs") != expected_name:
            raise InspectError(
                f"快照清单的 files.{key}.savedAs 应为 {expected_name!r}，"
                f"实际为 {info.get('savedAs')!r}"
            )
        size = info.get("bytes")
        digest = info.get("sha256")
        if type(size) is not int or size < 1:
            raise InspectError(f"快照清单的 files.{key}.bytes 必须是正整数")
        if (
            not isinstance(digest, str)
            or len(digest) != 64
            or any(character not in _HEX for character in digest)
        ):
            raise InspectError(f"快照清单的 files.{key}.sha256 必须是 64 位小写十六进制")

        raw_path = root / expected_name
        try:
            data = raw_path.read_bytes()
        except OSError as error:
            raise InspectError(f"无法读取快照原始文件 {raw_path}：{error}") from error
        if len(data) != size:
            raise InspectError(
                f"快照校验失败：{expected_name} 实际 {len(data)} 字节，清单记录 {size} 字节"
            )
        actual_digest = _sha256(data)
        if actual_digest != digest:
            raise InspectError(
                f"快照校验失败：{expected_name} 的 SHA-256 与清单不一致"
            )
        result[f"{key}_bytes"] = data

    return result


def inspect_saved_export(snapshot_dir: str | Path) -> dict:
    """校验原始快照并返回结构化工程模型；本函数不调用官方 CLI。

    读取顺序是：校验完整性 → 解析网表 → 解析 BOM → 规范化/关联/核查。
    因此损坏的原始文件不会进入模型；语法正确但有语义疑点的数据保留在模型
    的 issues 中，供后续规则决定 UNVERIFIABLE，而不是在这里擅自判失败。
    """
    loaded = load_export_snapshot(snapshot_dir)
    try:
        netlist = parse_netlist(loaded["netlist_bytes"])
    except NetlistParseError as error:
        raise InspectError(f"网表解析失败：{error}") from error
    try:
        bom = parse_bom(loaded["bom_bytes"])
    except BomParseError as error:
        raise InspectError(f"BOM 解析失败：{error}") from error

    model = build_model(netlist, bom, loaded["manifest"])
    # 模型内部字段先保持确定性；只有这一层为一次实际检查附加工具名/时间。
    return {
        "tool": "labcheck inspect",
        "inspectionSchemaVersion": INSPECT_SCHEMA_VERSION,
        "inspectedAt": datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z"),
        **model,
    }


def _write_report(report: dict, output_path: str | Path) -> Path:
    """把完整模型写为 UTF-8、2 空格缩进、LF 换行的 JSON，并返回绝对路径。"""
    destination = Path(output_path)
    if destination.exists() and destination.is_dir():
        raise InspectError(f"--output 需要文件路径，但得到的是目录：{destination}")
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        destination.write_text(text, encoding="utf-8", newline="\n")
        return destination.resolve()
    except OSError as error:
        raise InspectError(f"无法写入工程模型文件 {destination}：{error}") from error


def _print_summary(report: dict, saved_path: Path | None) -> None:
    """打印人能快速读懂的结果摘要；完整事实保存在内存模型/JSON 中。"""
    summary = report["summary"]
    issues = report["issues"]
    print(f"PASS: 快照文件校验通过（原始字节数与 SHA-256 均与清单一致）")
    print(
        f"PASS: 网表解析成功：{summary['components']} 个器件块，"
        f"{summary['nets']} 个网络块，{summary['connections']} 条引脚连接记录"
    )
    print(f"PASS: BOM 解析成功：{summary['bomRows']} 条数据行")
    print("INFO: 已构建工程模型（解析成功不等于规则检查通过）")
    if issues:
        counts = Counter(issue["code"] for issue in issues)
        print(
            f"INFO: 交叉核查发现 {len(issues)} 个待规则阶段注意的数据问题"
            "（不是规则 FAIL）："
        )
        for code, count in sorted(counts.items()):
            print(f"  {code}: {count} 处")
    else:
        print("INFO: 交叉核查未发现数据问题")
    if saved_path is not None:
        print(f"INFO: 工程模型已写入：{saved_path}")


def run_inspect(project_path: str, output_path: str | None = None) -> bool:
    """执行 inspect 子命令；成功返回 True，预期失败打印 FAIL 并返回 False。

    工作流：
      1. 在系统临时目录中创建一次性暂存位置；
      2. 复用已实测的导出管线，从 --project 的磁盘快照只读取数；
      3. 把原始 bytes 和 export.json 保存到一次性目录；
      4. 通过 inspect_saved_export 校验清单并解析/建模；
      5. 输出摘要；如果给了 --output 则写完整 JSON。

    无论中途成功或失败，TemporaryDirectory 都会清理暂存目录。它只影响工具
    自己的临时导出文件，不会关闭用户 GUI，也不修改原工程或输入清单。
    若提供 --output，目标文件由用户指定、持久保留；同路径已存在时覆盖。
    """
    destination: Path | None = None
    try:
        if output_path is not None:
            destination = Path(output_path)
            if destination.exists() and destination.is_dir():
                raise InspectError(
                    f"--output 需要文件路径，但得到的是目录：{destination}"
                )

        with tempfile.TemporaryDirectory(prefix="labcheck-inspect-") as temporary:
            snapshot_dir = Path(temporary) / "snapshot"
            export_result = export_project_snapshot(project_path)
            save_export(export_result, snapshot_dir)
            report = inspect_saved_export(snapshot_dir)

        saved_path = None
        if destination is not None:
            saved_path = _write_report(report, destination)
        _print_summary(report, saved_path)
        return True
    except (EdaCliError, InspectError) as error:
        print(f"FAIL: {error}")
        return False
