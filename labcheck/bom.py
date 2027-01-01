"""严格解析嘉立创 EDA 官方导出的 BOM 表。

文件名虽然叫 ``bom.csv``，但实测官方 4.1.140 的原始 bytes 是：

* UTF-16LE 编码，并以 ``FF FE`` BOM 开头；
* 以 TAB（制表符）分隔字段；
* 表头十列：No.、Quantity、Comment、Designator、Footprint、Value、
  Manufacturer Part、Manufacturer、Supplier Part、Supplier。

本层只做文件层面解析，保留每个单元格的原始文本；不把 Quantity 自动
拆成多个器件，也不把空值补成型号。编码、分隔符或列数不符合实测格式时
抛出 :class:`BomParseError`。内容层面的重复、多数量或与网表不一致由
``model.py`` 记录成 issues。
"""

from __future__ import annotations

import codecs
import csv
import io


BOM_ENCODING = "utf-16-le"
BOM_DELIMITER = "\t"
BOM_HEADERS = (
    "No.",
    "Quantity",
    "Comment",
    "Designator",
    "Footprint",
    "Value",
    "Manufacturer Part",
    "Manufacturer",
    "Supplier Part",
    "Supplier",
)


class BomParseError(ValueError):
    """官方 BOM 不能在文件层面按已验收的格式解析。"""


def parse_bom(data: bytes) -> dict:
    """解码原始 BOM bytes，并返回表头、行记录和编码元数据。

    ``rows`` 中每项形如 ``{"line": 2, "values": {"Designator": "R1", ...}}``。
    这里 ``line`` 是表格记录序号（表头是第 1 行），用于定位问题。
    """
    if not isinstance(data, bytes):
        raise BomParseError("BOM 输入必须是 bytes")
    if not data:
        raise BomParseError("BOM 文件为空")
    if not data.startswith(codecs.BOM_UTF16_LE):
        raise BomParseError(
            "BOM 文件必须带 UTF-16LE BOM（FF FE）；当前格式不符合已验收的官方输出"
        )

    try:
        text = data.decode("utf-16")
    except UnicodeDecodeError as error:
        raise BomParseError(f"BOM 不是有效的 UTF-16LE 文本：{error}") from error

    try:
        reader = csv.reader(
            io.StringIO(text, newline=""),
            delimiter=BOM_DELIMITER,
            quotechar='"',
            doublequote=True,
            strict=True,
        )
        records = list(reader)
    except csv.Error as error:
        raise BomParseError(f"BOM 的带引号字段格式错误：{error}") from error

    if not records:
        raise BomParseError("BOM 解码后没有任何表格行")

    header = records[0]
    if tuple(header) != BOM_HEADERS:
        got = len(header)
        raise BomParseError(
            "BOM 表头不符合已验收的官方格式："
            f"需要 UTF-16LE 编码、TAB 分隔的 {len(BOM_HEADERS)} 列，实际表头有 {got} 列"
        )

    rows: list[dict] = []
    for record_number, cells in enumerate(records[1:], start=2):
        # csv.reader 把纯空行读成 []；文件末尾的换行不产生额外记录。
        if not cells:
            continue
        if len(cells) != len(BOM_HEADERS):
            raise BomParseError(
                f"BOM 第 {record_number} 条记录有 {len(cells)} 列，"
                f"应为 {len(BOM_HEADERS)} 列"
            )
        rows.append(
            {
                "line": record_number,
                "values": dict(zip(BOM_HEADERS, cells)),
            }
        )

    return {
        "encoding": BOM_ENCODING,
        "hasBom": True,
        "delimiter": BOM_DELIMITER,
        "headers": list(BOM_HEADERS),
        "rows": rows,
    }
