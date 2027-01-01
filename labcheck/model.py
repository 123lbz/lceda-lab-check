"""把已解析的网表、BOM 和导出清单组装成可追溯的工程模型。

模型是后续规则引擎的输入，还不是规则结论。它把“文件里的事实”和
“这些事实中需要人工/规则注意的疑点”分开：

* ``components``：按网表顺序保存规范化属性、完整原始字段、所属引脚及
  能唯一匹配到的 BOM 行；
* ``nets``：按网表顺序保存网络名、成员、网表引脚名/方向与原始引用；
* ``bom``：保留完整的表头与原始行，不丢信息；
* ``issues``：只记录可从数据中证实的问题，例如位号重复、同一引脚出现在
  多个网络、BOM 与网表同名字段不一致。问题不会被偷偷修正。

空字符串表示“官方没有填这个值”或“没有该键”；模型不会把空值补成
0、N/A、其他型号，也不会用 Name 代替缺失的 Value。后续规则遇到空值或
相关 issue 时应输出 UNVERIFIABLE，而不是猜测或当作有效值。
"""

from __future__ import annotations

from copy import deepcopy


MODEL_SCHEMA_VERSION = 1

# (模型属性名, 官方网表可能使用的字段名，按优先级排列)。
# Protel2 中同一概念确实可能同时以大写和小写字段出现（例如 DESIGNATOR
# 与 Designator、DESCRIPTION 与 Description）；两者都保留在 fields，
# 规范化时取第一个，并核对它们是否一致。
_NORMALIZED_COMPONENT_FIELDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("designator", ("DESIGNATOR", "Designator")),
    ("value", ("Value",)),
    ("footprint", ("FOOTPRINT",)),
    ("manufacturerPart", ("Manufacturer Part",)),
    ("manufacturer", ("Manufacturer",)),
    ("supplierPart", ("Supplier Part",)),
    ("supplier", ("Supplier",)),
    ("description", ("DESCRIPTION", "Description")),
    ("lcscPartName", ("LCSC Part Name",)),
    ("name", ("Name",)),
    ("partType", ("PARTTYPE",)),
    ("supplierFootprint", ("Supplier Footprint",)),
    ("uniqueId", ("Unique ID",)),
)


# 仅核对两源中含义相同的字段。D1 的 PARTTYPE=1N4148W_C109203 是网表内部
# 标识，而 BOM 的 Manufacturer Part=1N4148W；后者与网表的
# “Manufacturer Part”字段同名且一致，所以只比较同名字段，不拿 PARTTYPE
# 去和 BOM 型号硬比。BOM 的 Comment 在三个实测器件上等于网表 Name。
_BOM_NETLIST_CHECKS: tuple[tuple[str, str], ...] = (
    ("Comment", "name"),
    ("Footprint", "footprint"),
    ("Value", "value"),
    ("Manufacturer Part", "manufacturerPart"),
    ("Manufacturer", "manufacturer"),
    ("Supplier Part", "supplierPart"),
    ("Supplier", "supplier"),
)


def _add_issue(
    issues: list[dict], code: str, message: str, evidence: dict
) -> None:
    """追加一条机器可识别、人工可追溯的问题；不修改原始数据。"""
    issues.append({"code": code, "message": message, "evidence": evidence})


def _normalize_component(
    raw: dict, block_number: int, issues: list[dict]
) -> dict:
    """复制一个器件块并生成常用属性；保留 fields 作为完整证据。"""
    fields = dict(raw["fields"])
    component: dict = {"line": raw["line"]}

    for normalized_name, source_names in _NORMALIZED_COMPONENT_FIELDS:
        present = [name for name in source_names if name in fields]
        value = fields[present[0]] if present else ""
        if any(fields[name] != value for name in present[1:]):
            _add_issue(
                issues,
                "COMPONENT_FIELD_CONFLICT",
                f"第 {block_number} 个器件块的别名 {normalized_name} 对应字段值不一致",
                {
                    "componentBlock": block_number,
                    "line": raw["line"],
                    "field": normalized_name,
                    "values": {name: fields[name] for name in present},
                },
            )
        component[normalized_name] = value

    component["fields"] = fields
    component["pins"] = []
    component["bom"] = None
    return component


def _looks_like_single_designator(value: str) -> bool:
    """只把不含分隔符/空白的单个位号交给后续匹配，不尝试拆分列表。"""
    return bool(value) and not any(
        character.isspace() or character in ",;/、，；" for character in value
    )


def build_model(netlist: dict, bom: dict, export_manifest: dict) -> dict:
    """构建规范工程模型；返回可直接 JSON 序列化的字典。

    输入分别是 :func:`labcheck.netlist.parse_netlist`、
    :func:`labcheck.bom.parse_bom` 的结果和已读取的 export.json 内容。
    结构错误的文件在解析层就失败，到不了这里；可解析但语义有疑点的内容
    全部进入 ``issues``，原数据仍完整保留。
    """
    if not isinstance(export_manifest, dict):
        raise ValueError("export_manifest 必须是字典")

    issues: list[dict] = []

    # ---------- 1. 规范化网表器件，检查位号身份 ----------
    components: list[dict] = []
    for block_number, raw_component in enumerate(netlist["components"], start=1):
        components.append(_normalize_component(raw_component, block_number, issues))

    by_designator: dict[str, list[int]] = {}
    for index, component in enumerate(components):
        designator = component["designator"]
        if not designator:
            _add_issue(
                issues,
                "COMPONENT_MISSING_DESIGNATOR",
                f"第 {index + 1} 个器件块缺少 DESIGNATOR/Designator",
                {"componentBlock": index + 1, "line": component["line"]},
            )
        else:
            by_designator.setdefault(designator, []).append(index)

    for designator, indexes in by_designator.items():
        if len(indexes) > 1:
            _add_issue(
                issues,
                "DUPLICATE_COMPONENT_DESIGNATOR",
                f"网表中位号 {designator} 出现了 {len(indexes)} 次",
                {
                    "designator": designator,
                    "lines": [components[index]["line"] for index in indexes],
                },
            )

    # 只有位号唯一的器件才能安全接收引脚/BOM 关联。
    unique_designators = {
        designator: indexes[0]
        for designator, indexes in by_designator.items()
        if len(indexes) == 1
    }

    # ---------- 2. 规范化网络，关联器件引脚 ----------
    nets: list[dict] = []
    pin_occurrences: dict[tuple[str, str], list[dict]] = {}
    for raw_net in netlist["nets"]:
        name = raw_net["name"]
        net_record = {"name": name, "line": raw_net["line"], "connections": []}
        seen_in_block: dict[tuple[str, str], list[int]] = {}

        for raw_member in raw_net["members"]:
            designator = raw_member["designator"]
            pin = raw_member["pin"]
            connection = {
                "designator": designator,
                "pin": pin,
                "pinName": raw_member["pinName"],
                "electricalType": raw_member["electricalType"],
                "reference": raw_member["reference"],
                "raw": raw_member["raw"],
                "line": raw_member["line"],
            }
            net_record["connections"].append(connection)
            pair = (designator, pin)
            pin_occurrences.setdefault(pair, []).append(
                {"net": name, "line": raw_member["line"]}
            )

            if pair in seen_in_block:
                _add_issue(
                    issues,
                    "DUPLICATE_NET_MEMBER",
                    f"网络 {name} 中同一引脚 {designator}.{pin} 重复出现",
                    {
                        "net": name,
                        "designator": designator,
                        "pin": pin,
                        "lines": seen_in_block[pair] + [raw_member["line"]],
                    },
                )
                seen_in_block[pair].append(raw_member["line"])
            else:
                seen_in_block[pair] = [raw_member["line"]]

            if designator not in by_designator:
                _add_issue(
                    issues,
                    "UNKNOWN_COMPONENT_REFERENCE",
                    f"网络 {name} 引用了网表中不存在的位号 {designator}",
                    {
                        "net": name,
                        "reference": raw_member["reference"],
                        "line": raw_member["line"],
                    },
                )
            elif designator in unique_designators:
                component = components[unique_designators[designator]]
                component["pins"].append(
                    {
                        "net": name,
                        "pin": pin,
                        "pinName": raw_member["pinName"],
                        "electricalType": raw_member["electricalType"],
                        "reference": raw_member["reference"],
                        "line": raw_member["line"],
                    }
                )
            # 位号重复时，连接仍保存在 nets 原始连接中，但不猜它属于哪个重复器件。

        nets.append(net_record)

    nets_by_name: dict[str, list[dict]] = {}
    for net in nets:
        nets_by_name.setdefault(net["name"], []).append(net)
    for name, blocks in nets_by_name.items():
        if len(blocks) > 1:
            _add_issue(
                issues,
                "DUPLICATE_NET_NAME",
                f"网表中有 {len(blocks)} 个同名网络块 {name}",
                {"net": name, "lines": [block["line"] for block in blocks]},
            )

    for (designator, pin), hits in pin_occurrences.items():
        distinct_nets: list[str] = []
        for hit in hits:
            if hit["net"] not in distinct_nets:
                distinct_nets.append(hit["net"])
        if len(distinct_nets) > 1:
            _add_issue(
                issues,
                "PIN_ON_MULTIPLE_NETS",
                f"引脚 {designator}.{pin} 被列在多个网络中：{'、'.join(distinct_nets)}",
                {
                    "designator": designator,
                    "pin": pin,
                    "memberships": hits,
                },
            )

    # ---------- 3. BOM 内容检查与一一对应 ----------
    raw_bom_rows = deepcopy(bom["rows"])
    seen_bom_designators: set[str] = set()
    eligible_rows: dict[str, list[dict]] = {}

    for row in raw_bom_rows:
        values = row["values"]
        designator = values.get("Designator", "")
        quantity_text = values.get("Quantity", "")
        identity_ok = True

        if not designator:
            _add_issue(
                issues,
                "BOM_MISSING_DESIGNATOR",
                f"BOM 第 {row['line']} 条记录缺少位号 Designator",
                {"bomLine": row["line"]},
            )
            identity_ok = False
        else:
            seen_bom_designators.add(designator)
            if not _looks_like_single_designator(designator):
                _add_issue(
                    issues,
                    "BOM_DESIGNATOR_NOT_SINGLE",
                    f"BOM 第 {row['line']} 条记录的 Designator={designator!r} 不是单个位号；不推测拆分",
                    {"bomLine": row["line"], "designator": designator},
                )
                identity_ok = False

        quantity: int | None = None
        if quantity_text.isascii() and quantity_text.isdigit():
            number = int(quantity_text)
            if number >= 1:
                quantity = number

        if quantity is None:
            _add_issue(
                issues,
                "BOM_INVALID_QUANTITY",
                f"BOM 第 {row['line']} 条记录的 Quantity={quantity_text!r} 不是正整数",
                {"bomLine": row["line"], "quantity": quantity_text},
            )
        elif quantity > 1:
            _add_issue(
                issues,
                "BOM_MULTI_QUANTITY_ROW",
                f"BOM 第 {row['line']} 条记录的 Quantity={quantity}；不把一行推测展开成多个器件",
                {
                    "bomLine": row["line"],
                    "designator": designator,
                    "quantity": quantity,
                },
            )

        if identity_ok and quantity == 1:
            eligible_rows.setdefault(designator, []).append(row)

    for designator, rows_for_designator in eligible_rows.items():
        if len(rows_for_designator) > 1:
            _add_issue(
                issues,
                "DUPLICATE_BOM_DESIGNATOR",
                f"BOM 中位号 {designator} 出现在 {len(rows_for_designator)} 条有效单数量记录中",
                {
                    "designator": designator,
                    "bomLines": [row["line"] for row in rows_for_designator],
                },
            )
            continue

        row = rows_for_designator[0]
        if designator not in by_designator:
            _add_issue(
                issues,
                "BOM_COMPONENT_NOT_IN_NETLIST",
                f"BOM 位号 {designator} 在网表器件块中不存在",
                {
                    "designator": designator,
                    "bomLine": row["line"],
                },
            )
            continue
        if designator not in unique_designators:
            # 网表已有 DUPLICATE_COMPONENT_DESIGNATOR；不能把 BOM 随便配给其中之一。
            continue

        components[unique_designators[designator]]["bom"] = {
            "line": row["line"],
            "values": dict(row["values"]),
        }

    for designator, index in unique_designators.items():
        if designator not in seen_bom_designators:
            _add_issue(
                issues,
                "COMPONENT_MISSING_FROM_BOM",
                f"网表器件 {designator} 在 BOM 中没有任何对应位号记录",
                {
                    "designator": designator,
                    "netlistLine": components[index]["line"],
                },
            )

    # ---------- 4. 对能唯一匹配的器件核对 BOM 与网表字段 ----------
    for component in components:
        matched_bom = component["bom"]
        if matched_bom is None:
            continue
        for bom_field, model_field in _BOM_NETLIST_CHECKS:
            bom_value = matched_bom["values"][bom_field]
            netlist_value = component[model_field]
            if bom_value != netlist_value:
                _add_issue(
                    issues,
                    "BOM_NETLIST_MISMATCH",
                    f"器件 {component['designator']} 的 {bom_field} 在两个官方导出中不一致",
                    {
                        "designator": component["designator"],
                        "field": bom_field,
                        "netlistField": model_field,
                        "netlistValue": netlist_value,
                        "bomValue": bom_value,
                        "netlistLine": component["line"],
                        "bomLine": matched_bom["line"],
                    },
                )

    summary = {
        "components": len(components),
        "nets": len(nets),
        "connections": sum(len(net["connections"]) for net in nets),
        "bomRows": len(raw_bom_rows),
        "issues": len(issues),
    }
    return {
        "schemaVersion": MODEL_SCHEMA_VERSION,
        "export": deepcopy(export_manifest),
        "summary": summary,
        "components": components,
        "nets": nets,
        "bom": {
            "encoding": bom["encoding"],
            "hasBom": bom["hasBom"],
            "delimiter": bom["delimiter"],
            "headers": list(bom["headers"]),
            "rows": raw_bom_rows,
        },
        "issues": issues,
    }
