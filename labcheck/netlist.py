"""严格解析嘉立创 EDA 官方导出的 Protel2 文本网表。

这一层只回答“文件写了什么”，不判断电路是否正确，也不套用实验规则。
它接收导出目录里的 ``netlist.net`` 原始 bytes，返回 JSON 友好的字典：

``components``
    按官方顺序保存每个 ``[ ... * ]`` 器件块。``fields`` 保留原始键值，
    ``line`` 是起始方括号的行号（从 1 开始）。
``nets``
    按官方顺序保存每个 ``( ... )`` 网络块。第一行是网络名；后续每一行
    是一个引脚成员，解析出位号、引脚号、引脚名称及类型，同时保留原始行。

目前只接受已经实际观察到并验收的 ``PROTEL NETLIST 2.0`` 结构。
文件级结构错误（坏编码、缺开头、缺结束括号、字段没有值、引脚引用
没有连字符等）直接抛出 :class:`NetlistParseError`，不猜测、不修复。
位号是否重复、引脚是否存在等语义问题在 ``model.py`` 中记录为 issues。
"""

from __future__ import annotations

import codecs


NETLIST_HEADER = "PROTEL NETLIST 2.0"
NETLIST_FORMAT = "Protel2"


class NetlistParseError(ValueError):
    """官方网表不能在文件层面按 Protel2 结构解析。"""


def _at(line_number: int, message: str) -> NetlistParseError:
    """生成带一基行号的中文错误，便于直接定位原始文件。"""
    return NetlistParseError(f"网表第 {line_number} 行：{message}")


def _parse_component(lines: list[str], start: int) -> tuple[dict, int]:
    """解析从 ``lines[start] == '['`` 开始的一个器件块。

    返回 ``(器件记录, 下一个块的下标)``。器件块内部严格按“键行 + 值行”
    成对读取；空字符串也是合法的值（例如未填写的 Reuse Block），但
    键不能为空，值也不能直接是结束标记。实测官方导出会在 ``*`` 前多写
    一个尾部空行；只允许在字段全部读取完后、紧邻 ``*`` 处跳过这样的空行，
    其他位置的空行仍报错，不猜测缺失字段。
    """
    fields: dict[str, str] = {}
    index = start + 1
    found_star = False

    while index < len(lines):
        raw_line = lines[index]
        line_number = index + 1
        stripped = raw_line.strip()

        if stripped == "*":
            found_star = True
            break
        if stripped == "":
            # 官方 Protel2 实测形状：键值对之后、单独的 "*" 之前有一个
            # 尾部空行。只允许跳过紧邻 "*" 的空白；若空行后另有内容，
            # 仍说明这里混入了非字段行，不能悄悄吞掉。
            next_index = index
            while next_index < len(lines) and lines[next_index].strip() == "":
                next_index += 1
            if next_index < len(lines) and lines[next_index].strip() == "*":
                index = next_index
                continue
            raise _at(line_number, "器件块内本应是字段名，却遇到空行")
        if stripped == "]" or stripped == "[" or stripped == "(" or stripped == ")":
            raise _at(line_number, f"器件块内意外的结构行 {stripped!r}，缺少 * 或字段名")

        key = stripped
        if key in fields:
            raise _at(line_number, f"器件块内字段名重复：{key!r}")

        index += 1
        if index >= len(lines):
            raise _at(start + 1, "器件块在字段值之前到达文件末尾")

        # 值允许为空行，也允许包含空格、括号等普通字符；只把单独的 "*"
        # 当成错误，因为那几乎一定是字段缺少了值。
        value = lines[index].strip()
        if value == "*":
            raise _at(index + 1, f"字段 {key!r} 缺少值，下一行就是块结束标记")
        fields[key] = value
        index += 1

    if not found_star:
        raise _at(start + 1, "器件块在结束标记 * 前到达文件末尾")
    if not fields:
        raise _at(start + 1, "器件块没有任何字段")

    index += 1  # 越过 "*"
    if index >= len(lines) or lines[index].strip() != "]":
        actual = "文件末尾" if index >= len(lines) else f"第 {index + 1} 行"
        raise _at(start + 1, f"器件块结束标记 * 后缺少 ]（实际是{actual}）")

    component = {"line": start + 1, "fields": fields}
    return component, index + 1


def _parse_net(lines: list[str], start: int) -> tuple[dict, int]:
    """解析从 ``lines[start] == '('`` 开始的一个网络块。

    网络名占用开括号后的第一行；每个非空成员行再拆成三部分：

    * 第一列 ``R1-2``：位号 R1、引脚号 2；最后一条连字符用于切分。
    * 第二列 ``0402WGF8203TCE-2``：器件标识加引脚名，保存其末段为
      ``pinName``，例如 D1 的 ``1N4148W_C109203-A`` 得到 ``A``。
    * 后续列（实测为 ``Input``）：原样作为 ``electricalType``。

    保留 ``raw`` 原始行，方便证据追溯；这里不检查 R1 是否存在于器件块。
    """
    opening_line = start + 1
    index = start + 1
    if index >= len(lines):
        raise _at(opening_line, "网络块缺少网络名和结束 )")

    name = lines[index].strip()
    if not name:
        raise _at(index + 1, "网络块缺少网络名")
    if name in {"(", ")", "[", "]"}:
        raise _at(index + 1, f"网络块本应是网络名，却遇到 {name!r}")
    index += 1

    members: list[dict] = []
    while index < len(lines):
        line_number = index + 1
        raw_line = lines[index]
        stripped = raw_line.strip()

        if stripped == ")":
            net = {"line": opening_line, "name": name, "members": members}
            return net, index + 1
        if stripped == "":
            # 官方输出可能在网络成员之间夹空行；空行不携带连接事实。
            index += 1
            continue
        if stripped == "(" or stripped == "[":
            raise _at(line_number, f"网络 {name!r} 尚未用 ) 结束，就遇到新的结构行")

        parts = stripped.split()
        reference = parts[0]
        if "-" not in reference:
            raise _at(line_number, f"引脚引用 {reference!r} 缺少位号与引脚之间的连字符")
        designator, pin = reference.rsplit("-", 1)
        if not designator or not pin:
            raise _at(line_number, f"引脚引用 {reference!r} 的位号或引脚为空")

        pin_name = ""
        if len(parts) >= 2 and "-" in parts[1]:
            pin_name = parts[1].rsplit("-", 1)[1]
        electrical_type = " ".join(parts[2:]) if len(parts) >= 3 else ""

        members.append(
            {
                "line": line_number,
                "raw": raw_line,
                "reference": reference,
                "designator": designator,
                "pin": pin,
                "pinName": pin_name,
                "electricalType": electrical_type,
            }
        )
        index += 1

    raise _at(opening_line, f"网络 {name!r} 缺少结束标记 )")


def parse_netlist(data: bytes) -> dict:
    """把官方 Protel2 网表 bytes 解析成器件块和网络块。

    只接受 UTF-8（可有 UTF-8 BOM）文本，首行必须是 ``PROTEL NETLIST 2.0``。
    顶层只允许器件块 ``[ ... * ]``、网络块 ``( ... )`` 和块之间空行；
    其他内容一律报告文件级错误。返回值仅含 JSON 基础类型，可直接写入档案。
    """
    if not isinstance(data, bytes):
        raise NetlistParseError("网表输入必须是 bytes")
    if not data:
        raise NetlistParseError("网表文件为空")

    payload = data[len(codecs.BOM_UTF8) :] if data.startswith(codecs.BOM_UTF8) else data
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError as error:
        raise NetlistParseError(f"网表不是有效的 UTF-8 文本：{error}") from error

    lines = text.splitlines()
    if not lines:
        raise NetlistParseError("网表文件为空或只有换行")
    if lines[0].strip() != NETLIST_HEADER:
        raise _at(1, f"首行必须是 {NETLIST_HEADER!r}，实际是 {lines[0].strip()!r}")

    components: list[dict] = []
    nets: list[dict] = []
    index = 1
    while index < len(lines):
        stripped = lines[index].strip()
        if stripped == "":
            index += 1
        elif stripped == "[":
            component, index = _parse_component(lines, index)
            components.append(component)
        elif stripped == "(":
            net, index = _parse_net(lines, index)
            nets.append(net)
        else:
            raise _at(index + 1, f"顶层只允许 [ 或 ( 开头的新块，实际是 {stripped!r}")

    return {
        "format": NETLIST_FORMAT,
        "components": components,
        "nets": nets,
    }
