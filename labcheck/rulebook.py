"""规则工作簿读取层：从 Excel 的固定名称工作表读取并校验自动规则。

第一版只读取名称为 ``自动规则`` 的工作表，第一行是表头：

    规则ID | 规则类型 | 位号 | 期望值 | 期望封装

目前只支持 ``component_required``；期望值和期望封装可以留空，留空表示
这条规则只检查位号存在，不要求该属性。这里不导入 EDA、不检查工程，只把
“人填的 Excel”变成规则判定层能够接收的字符串字典列表。

规则工作簿填写错误属于规则配置问题，统一抛出 :class:`RulebookError`，
由命令行当作配置失败处理，而不是当成学生工程的 FAIL。尤其注意：首尾空白、
公式、数字形式的期望值都不是可以猜测的文本，本模块明确拒绝，而不是偷偷
转换或修剪。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from zipfile import BadZipFile
from xml.etree.ElementTree import ParseError as XmlParseError

from labcheck.rules import (
    RULE_TYPE_COMPONENT_REQUIRED,
    RuleConfigError,
    validate_component_required_rule,
)


SHEET_NAME = "自动规则"
HEADERS = ("规则ID", "规则类型", "位号", "期望值", "期望封装")


class RulebookError(ValueError):
    """规则工作簿无法读取或内容不符合约定，不是对学生工程的判定。"""


def _read_text_cell(cell: Any, row_number: int, label: str, *, required: bool) -> str | None:
    """读取一个文本单元格；空白可选列返回 None，其余非法输入报错。"""
    value = cell.value
    if getattr(cell, "data_type", None) == "f" or (
        isinstance(value, str) and value.startswith("=")
    ):
        raise RulebookError(f"第 {row_number} 行的“{label}”不能是公式")
    if value is None:
        if required:
            raise RulebookError(f"第 {row_number} 行的“{label}”是必填项，不能为空")
        return None
    if not isinstance(value, str):
        raise RulebookError(
            f"第 {row_number} 行的“{label}”必须是文本，不能是数字、日期或布尔值"
        )
    if value == "" and not required:
        return None
    if not value.strip():
        raise RulebookError(f"第 {row_number} 行的“{label}”如果是文本，不能只填空白")
    if value != value.strip():
        raise RulebookError(
            f"第 {row_number} 行的“{label}”开头或结尾有多余空白，请删掉后再保存"
        )
    return value


def load_rulebook(path: str | Path) -> list[dict[str, str]]:
    """读取规则工作簿并返回已规范化的 ``component_required`` 规则列表。

    读取采用 openpyxl 的只读模式且不计算公式。先完整校验全部行再返回；任一
    行不合法都会抛 :class:`RulebookError`，调用方不应在规则未校验通过时启动
    EDA。只读取名为 :data:`SHEET_NAME` 的工作表，其它工作表（例如以后用于
    人工复核的页）本函数忽略。规则顺序保持工作簿中的行顺序。
    """
    source = Path(path).expanduser()
    if source.suffix.lower() != ".xlsx":
        raise RulebookError("规则工作簿必须是 .xlsx 文件")
    if not source.is_file():
        raise RulebookError(f"找不到规则工作簿：{source}")

    try:
        from openpyxl import load_workbook
    except ImportError as error:
        raise RulebookError(
            "缺少依赖 openpyxl，无法读取 .xlsx。"
            "请先运行：python -m pip install -r requirements.txt"
        ) from error

    try:
        workbook = load_workbook(source, read_only=True, data_only=False)
    except (
        OSError,
        ValueError,
        KeyError,
        BadZipFile,
        XmlParseError,
        EOFError,
    ) as error:
        raise RulebookError(f"无法读取规则工作簿 {source}：{error}") from error
    except Exception as error:  # openpyxl 对某些损坏文件可能抛其内部异常。
        raise RulebookError(f"无法读取规则工作簿 {source}：{error}") from error

    try:
        if SHEET_NAME not in workbook.sheetnames:
            raise RulebookError(
                f"规则工作簿缺少工作表“{SHEET_NAME}”；"
                f"当前工作表：{'、'.join(workbook.sheetnames) or '无'}"
            )
        worksheet = workbook[SHEET_NAME]
        rows = worksheet.iter_rows()
        try:
            header_cells = list(next(rows))
        except StopIteration as error:
            raise RulebookError("规则工作表是空的，缺少表头") from error

        if len(header_cells) < len(HEADERS):
            raise RulebookError(
                f"规则表头必须依次为：{' | '.join(HEADERS)}；当前列数不足"
            )
        if any(cell.value not in (None, "") for cell in header_cells[len(HEADERS) :]):
            raise RulebookError(
                f"规则表头只能有五列：{' | '.join(HEADERS)}"
            )
        actual_header = tuple(header_cells[index].value for index in range(len(HEADERS)))
        if actual_header != HEADERS:
            raise RulebookError(
                f"规则表头必须依次为：{' | '.join(HEADERS)}；"
                f"当前为：{' | '.join(str(value) if value is not None else '（空）' for value in actual_header)}"
            )

        rules: list[dict[str, str]] = []
        seen_ids: dict[str, int] = {}
        for row_number, row in enumerate(rows, start=2):
            cells = list(row)
            cells.extend([None] * (len(HEADERS) - len(cells)))
            if any(
                cell is not None and cell.value not in (None, "")
                for cell in cells[len(HEADERS) :]
            ):
                raise RulebookError(
                    f"第 {row_number} 行在前五列以外还有内容，请删除多余列"
                )
            if all(cell is None or cell.value is None for cell in cells[: len(HEADERS)]):
                continue

            # cells 不足五列时以 None 补齐；必填列随后会得到明确的报错。
            id_cell, type_cell, designator_cell, value_cell, footprint_cell = cells[:5]
            if id_cell is None or type_cell is None or designator_cell is None:
                raise RulebookError(f"第 {row_number} 行缺少必填列")
            rule_id = _read_text_cell(id_cell, row_number, "规则ID", required=True)
            rule_type = _read_text_cell(type_cell, row_number, "规则类型", required=True)
            designator = _read_text_cell(designator_cell, row_number, "位号", required=True)
            expected_value = _read_text_cell(
                value_cell, row_number, "期望值", required=False
            ) if value_cell is not None else None
            expected_footprint = _read_text_cell(
                footprint_cell, row_number, "期望封装", required=False
            ) if footprint_cell is not None else None
            assert rule_id is not None and rule_type is not None and designator is not None

            if rule_type != RULE_TYPE_COMPONENT_REQUIRED:
                raise RulebookError(
                    f"第 {row_number} 行的规则类型“{rule_type}”暂不支持；"
                    f"当前只支持 {RULE_TYPE_COMPONENT_REQUIRED}"
                )
            if rule_id in seen_ids:
                raise RulebookError(
                    f"规则ID“{rule_id}”重复：第 {seen_ids[rule_id]} 行和第 {row_number} 行"
                )

            rule: dict[str, str] = {
                "id": rule_id,
                "type": rule_type,
                "designator": designator,
            }
            if expected_value is not None:
                rule["value"] = expected_value
            if expected_footprint is not None:
                rule["footprint"] = expected_footprint
            try:
                normalized = validate_component_required_rule(rule)
            except RuleConfigError as error:
                raise RulebookError(f"第 {row_number} 行：{error}") from error
            seen_ids[rule_id] = row_number
            rules.append(normalized)

        if not rules:
            raise RulebookError("规则工作表只有表头，没有自动规则")
        return rules
    finally:
        workbook.close()


__all__ = ["SHEET_NAME", "HEADERS", "RulebookError", "load_rulebook"]
