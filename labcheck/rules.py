"""规则判定层：``component_required`` 与 ``pin_on_net``。

这一层只读取 :mod:`labcheck.model` 已经整理好的工程模型，不调用 EDA、
不读写文件，也不修改传入的模型或规则。它的输出只有三种自动结论：

* ``PASS``：有足够、无冲突的数据，实际值满足规则；
* ``FAIL``：有足够、无冲突的数据，实际值确定不满足规则；
* ``UNVERIFIABLE``：缺数据、数据源冲突或有歧义，不能猜成通过或失败。

规则本身填写错误（例如缺少必填字段、出现不认识的字段）不是学生工程的
结论，会抛出 :class:`RuleConfigError`，交由调用方按“规则配置错误”处理。

``component_required`` 的规则字典只使用以下字段::

    {
        "id": "CHECK-01",             # 必填：规则编号
        "type": "component_required", # 必填：规则类型
        "designator": "R1",           # 必填：要检查的位号
        "value": "820kΩ",             # 可选：要求的 Value，按原文精确比较
        "footprint": "R0402",         # 可选：要求的封装，按原文精确比较
    }

一条规则可以只要求位号存在，也可以同时要求 value、footprint 中的一个或
两个属性。规则校验通过后，判定顺序为：

1. 按规范化后的 designator 在网表器件中查找；
2. 位号缺失或重复时先返回 ``UNVERIFIABLE``；
3. 每个被要求的属性分别检查，必须同时取得网表与唯一匹配 BOM 行的
   非空、相同实际值；只有一个来源或两个来源不一致，都不能判 PASS；
4. 同一规则中有属性确定不符时整体为 ``FAIL``；没有确定不符但有属性
   无法核验时为 ``UNVERIFIABLE``；全部核对成功才是 ``PASS``。

实际值不与期望值做单位换算、大小写折叠或空白修剪。E 系列电阻的
``10k`` 与 ``10kΩ`` 是否等价属于规则录入约定，不在这一层猜测。

``pin_on_net`` 的规则字典只使用以下字段::

    {
        "id": "CHECK-02",       # 必填：规则编号
        "type": "pin_on_net",   # 必填：规则类型
        "designator": "R1",     # 必填：目标器件位号
        "pin": "2",             # 必填：官方网表 connection.pin 原文（字符串）
        "net": "VCC",           # 必填：期望网络名，按原文精确比较
    }

这条规则只读取网表的引脚连接关系，不要求目标器件有 BOM 行。位号在网表
中缺失、重复或身份有歧义，以及引脚连接自身重复/冲突时，不能用猜测选出
其中一个成员关系。只有当位号唯一且该引脚在唯一网络块中恰好出现一次时，
才用实际网络名与期望网络名比较。
"""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy


STATUS_PASS = "PASS"
STATUS_FAIL = "FAIL"
STATUS_UNVERIFIABLE = "UNVERIFIABLE"

RULE_TYPE_COMPONENT_REQUIRED = "component_required"
RULE_TYPE_PIN_ON_NET = "pin_on_net"

# 内部规范化后的属性名 → 官方 BOM 中的列名。顺序也决定核对和展示顺序。
_EXPECTED_ATTRIBUTES: tuple[tuple[str, str], ...] = (
    ("value", "Value"),
    ("footprint", "Footprint"),
)
_ALLOWED_RULE_KEYS = frozenset(
    {"id", "type", "designator", "value", "footprint"}
)
_ALLOWED_PIN_RULE_KEYS = frozenset({"id", "type", "designator", "pin", "net"})

# 位号不存在时，下列 issue 可能掩盖“目标其实存在、只是数据有问题”的情况。
# 此时不能下了干净的 FAIL，必须保守返回 UNVERIFIABLE。
_ABSENCE_GUARD_CODES = frozenset(
    {
        "COMPONENT_MISSING_DESIGNATOR",
        "UNKNOWN_COMPONENT_REFERENCE",
        "BOM_MISSING_DESIGNATOR",
        "BOM_DESIGNATOR_NOT_SINGLE",
        "BOM_INVALID_QUANTITY",
        "BOM_COMPONENT_NOT_IN_NETLIST",
    }
)


class RuleConfigError(ValueError):
    """规则配置本身不合法；不是对学生工程的 PASS/FAIL 判定。"""


def validate_component_required_rule(rule: Mapping[str, object]) -> dict[str, str]:
    """检查规则字段并返回只含合法字段的新字典，不修改调用方的规则。"""
    if not isinstance(rule, Mapping):
        raise RuleConfigError("规则必须是字典")

    unexpected = sorted(str(key) for key in rule if key not in _ALLOWED_RULE_KEYS)
    if unexpected:
        raise RuleConfigError(
            "component_required 规则包含不认识的字段："
            + "、".join(unexpected)
        )

    for field in ("id", "type", "designator"):
        value = rule.get(field)
        if not isinstance(value, str) or not value.strip():
            raise RuleConfigError(
                f"component_required 规则的 {field} 必须是非空字符串"
            )

    if rule["type"] != RULE_TYPE_COMPONENT_REQUIRED:
        raise RuleConfigError(
            f"不支持的规则类型 {rule['type']!r}；"
            "当前 evaluate_component_required 只接受 component_required"
        )

    normalized = {
        "id": str(rule["id"]),
        "type": RULE_TYPE_COMPONENT_REQUIRED,
        "designator": str(rule["designator"]),
    }
    for attribute, _ in _EXPECTED_ATTRIBUTES:
        if attribute not in rule or rule[attribute] is None:
            # 没写或明确为 None 都表示“不要求检查这个属性”。
            continue
        expected = rule[attribute]
        if not isinstance(expected, str) or not expected.strip():
            raise RuleConfigError(
                f"规则 {normalized['id']} 的 {attribute} 如果填写，"
                "必须是非空字符串"
            )
        normalized[attribute] = expected
    return normalized


def validate_pin_on_net_rule(rule: Mapping[str, object]) -> dict[str, str]:
    """检查 ``pin_on_net`` 的五个必填字段，返回独立的新字典。"""
    if not isinstance(rule, Mapping):
        raise RuleConfigError("规则必须是字典")

    unexpected = sorted(
        str(key) for key in rule if key not in _ALLOWED_PIN_RULE_KEYS
    )
    if unexpected:
        raise RuleConfigError(
            "pin_on_net 规则包含不认识的字段：" + "、".join(unexpected)
        )

    for field in ("id", "type", "designator", "pin", "net"):
        value = rule.get(field)
        if not isinstance(value, str) or not value.strip():
            raise RuleConfigError(
                f"pin_on_net 规则的 {field} 必须是非空字符串"
            )

    if rule["type"] != RULE_TYPE_PIN_ON_NET:
        raise RuleConfigError(
            f"不支持的规则类型 {rule['type']!r}；"
            "当前 validate_pin_on_net_rule 只接受 pin_on_net"
        )

    return {
        "id": str(rule["id"]),
        "type": RULE_TYPE_PIN_ON_NET,
        "designator": str(rule["designator"]),
        "pin": str(rule["pin"]),
        "net": str(rule["net"]),
    }


def _netlist_reference(component: Mapping[str, object]) -> dict:
    """把一个网表器件的关键事实整理成可追溯的证据引用。"""
    return {
        "source": "netlist",
        "line": component.get("line"),
        "designator": component.get("designator", ""),
        "value": component.get("value", ""),
        "footprint": component.get("footprint", ""),
    }


def _bom_reference(row: Mapping[str, object]) -> dict:
    """把一个原始 BOM 行整理成可追溯的证据引用。"""
    values = row.get("values", {})
    if not isinstance(values, Mapping):
        values = {}
    return {
        "source": "bom",
        "line": row.get("line"),
        "designator": values.get("Designator", ""),
        "value": values.get("Value", ""),
        "footprint": values.get("Footprint", ""),
    }


def _target_bom_rows(model: Mapping[str, object], designator: str) -> list[dict]:
    """返回原始 BOM 中 Designator 恰好等于目标位号的所有行（不拆分列表）。"""
    bom = model.get("bom", {})
    rows = bom.get("rows", []) if isinstance(bom, Mapping) else []
    found: list[dict] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        values = row.get("values", {})
        if isinstance(values, Mapping) and values.get("Designator") == designator:
            found.append(deepcopy(dict(row)))
    return found


def _related_issues(
    model: Mapping[str, object],
    component_indexes: set[int],
    designator: str,
    bom_lines: set[int],
) -> list[dict]:
    """收集与目标器件/位号/BOM 行有关的模型 issue，作为证据保留。"""
    issues = model.get("issues", [])
    if not isinstance(issues, list):
        return []
    related: list[dict] = []
    for issue in issues:
        if not isinstance(issue, Mapping):
            continue
        evidence = issue.get("evidence", {})
        if not isinstance(evidence, Mapping):
            evidence = {}

        block = evidence.get("componentBlock")
        if isinstance(block, int) and block - 1 in component_indexes:
            related.append(deepcopy(dict(issue)))
            continue
        if evidence.get("designator") == designator:
            related.append(deepcopy(dict(issue)))
            continue
        if evidence.get("bomLine") in bom_lines:
            related.append(deepcopy(dict(issue)))
            continue
        values = evidence.get("values")
        if isinstance(values, Mapping) and designator in values.values():
            related.append(deepcopy(dict(issue)))
    return related


def _make_result(
    rule: Mapping[str, str],
    status: str,
    message: str,
    actual: dict,
    references: list[dict],
    issues: list[dict],
) -> dict:
    """组装每条规则都相同的输出外壳，避免各分支漏掉证据字段。"""
    expected = {
        key: value for key, value in rule.items() if key not in ("id", "type")
    }
    return {
        "ruleId": rule["id"],
        "type": rule["type"],
        "status": status,
        "message": message,
        "expected": expected,
        "actual": actual,
        "evidence": {
            "references": references,
            "issues": issues,
        },
    }


def evaluate_component_required(model: dict, rule: Mapping[str, object]) -> dict:
    """判断指定器件及其 value/footprint 是否符合规则。

    ``model`` 是 :func:`labcheck.model.build_model` 构建的工程模型字典；
    函数只读取它，返回可直接 JSON 序列化的单条规则结果。``rule`` 必须是
    本模块文件头说明的 ``component_required`` 字典。

    返回结果固定有 ``ruleId``、``type``、``status``、``message``、
    ``expected``、``actual``、``evidence``。其中：

    * ``expected`` 保存规则要求的位号及填写了的属性；
    * ``actual`` 保存是否找到、网表实际属性、BOM 是否唯一匹配，以及
      ``checks`` 中每个被要求属性的三态和两个来源的实际文本；
    * ``evidence.references`` 保存网表/BOM 行号和实际值；
    * ``evidence.issues`` 保存相关模型疑点（没有则为空列表）。

    规则配置非法时抛 :class:`RuleConfigError`；不会把错误配置当成学生的
    FAIL，也不会把无法核验误写为 PASS。
    """
    normalized = validate_component_required_rule(rule)
    target = normalized["designator"]
    components = model.get("components", [])

    # 只按模型规范化后的 designator 精确匹配，不做去空格、改大小写等猜测。
    matches: list[tuple[int, Mapping]] = []
    for index, component in enumerate(components):
        if isinstance(component, Mapping) and component.get("designator") == target:
            matches.append((index, component))

    raw_bom_rows = _target_bom_rows(model, target)
    bom_references = [_bom_reference(row) for row in raw_bom_rows]
    target_bom_lines = {
        row["line"] for row in raw_bom_rows if isinstance(row.get("line"), int)
    }

    # ---------- 1. 没找到：区分“确实不存在”与“数据不完整导致无法确定” ----------
    if not matches:
        issues = model.get("issues", [])
        guards: list[dict] = []
        for issue in issues if isinstance(issues, list) else []:
            if not isinstance(issue, Mapping):
                continue
            code = issue.get("code")
            evidence = issue.get("evidence", {})
            if not isinstance(evidence, Mapping):
                evidence = {}
            values = evidence.get("values", {})
            hides_target = (
                isinstance(values, Mapping) and target in values.values()
            )
            if code in _ABSENCE_GUARD_CODES or hides_target:
                guards.append(deepcopy(dict(issue)))

        actual = {"found": None if (guards or bom_references) else False,
                  "matchCount": 0, "checks": {}}
        if guards or bom_references:
            return _make_result(
                normalized,
                STATUS_UNVERIFIABLE,
                f"未找到位号 {target} 的网表器件块，但存在无法归属或与 BOM "
                "冲突的记录，无法确认该器件确实不存在。",
                actual,
                bom_references,
                guards,
            )
        return _make_result(
            normalized,
            STATUS_FAIL,
            f"未找到必需器件位号 {target}。",
            actual,
            [],
            [],
        )

    # ---------- 2. 位号重复：不选择其中一个继续判定 ----------
    if len(matches) > 1:
        indexes = {index for index, _ in matches}
        references = [_netlist_reference(component) for _, component in matches]
        references.extend(bom_references)
        issues = _related_issues(model, indexes, target, target_bom_lines)
        return _make_result(
            normalized,
            STATUS_UNVERIFIABLE,
            f"位号 {target} 在网表中出现了 {len(matches)} 次，"
            "无法确定应核验哪一条器件记录。",
            {"found": True, "matchCount": len(matches), "checks": {}},
            references,
            issues,
        )

    # ---------- 3. 唯一候选：继续核对身份、BOM 对应关系和期望属性 ----------
    index, component = matches[0]
    matched_bom = component.get("bom")
    has_bom_match = isinstance(matched_bom, Mapping)
    references = [_netlist_reference(component), *bom_references]
    issues = _related_issues(model, {index}, target, target_bom_lines)
    actual: dict = {
        "found": True,
        "matchCount": 1,
        "value": component.get("value", ""),
        "footprint": component.get("footprint", ""),
        "bomMatched": has_bom_match,
        "checks": {},
    }

    def is_field_conflict(field: str) -> bool:
        for issue in issues:
            evidence = issue.get("evidence", {})
            if (
                issue.get("code") == "COMPONENT_FIELD_CONFLICT"
                and isinstance(evidence, Mapping)
                and evidence.get("componentBlock") == index + 1
                and evidence.get("field") == field
            ):
                return True
        return False

    if is_field_conflict("designator"):
        return _make_result(
            normalized,
            STATUS_UNVERIFIABLE,
            f"位号 {target} 对应的器件块存在位号字段冲突，"
            "无法确认该器件身份。",
            actual,
            references,
            issues,
        )

    # component_required 要求器件同时在网表与 BOM 中有唯一对应记录。
    # 只有网表单边信息时，不把“没有第二份证据”冒充成 PASS。
    if not has_bom_match:
        return _make_result(
            normalized,
            STATUS_UNVERIFIABLE,
            f"位号 {target} 在 BOM 中没有唯一有效的对应记录，"
            "无法确认该必需器件及其属性。",
            actual,
            references,
            issues,
        )

    # 每个属性独立得出 PASS/FAIL/UNVERIFIABLE；最后按三态逻辑合并。
    failed_attributes: list[str] = []
    unknown_reasons: list[str] = []
    bom_values = matched_bom.get("values", {})
    if not isinstance(bom_values, Mapping):
        bom_values = {}

    for attribute, bom_column in _EXPECTED_ATTRIBUTES:
        if attribute not in normalized:
            continue
        expected = normalized[attribute]
        netlist_value = component.get(attribute)
        bom_value = bom_values.get(bom_column)
        check: dict = {
            "status": STATUS_UNVERIFIABLE,
            "expected": expected,
            "netlist": netlist_value,
            "bom": bom_value,
        }
        actual["checks"][attribute] = check

        if is_field_conflict(attribute):
            unknown_reasons.append(f"{attribute} 对应的规范字段存在别名冲突")
        elif not isinstance(netlist_value, str) or not isinstance(bom_value, str):
            unknown_reasons.append(f"{attribute} 在网表或 BOM 中不是可核对的文本")
        elif not netlist_value.strip() or not bom_value.strip():
            unknown_reasons.append(f"{attribute} 在网表或 BOM 中为空，缺少可核验数据")
        elif netlist_value == expected and bom_value == expected:
            check["status"] = STATUS_PASS
        elif netlist_value == bom_value:
            # 两份官方导出给出同一个非空实际值，且都不等于期望 → 确定不符。
            check["status"] = STATUS_FAIL
            failed_attributes.append(attribute)
        else:
            # 两个来源不一致时不能挑一个相信，也不能直接判不符。
            unknown_reasons.append(
                f"{attribute} 在网表与 BOM 中不一致"
                f"（网表={netlist_value!r}，BOM={bom_value!r}）"
            )

    if failed_attributes:
        message = f"位号 {target} 的 " + "、".join(failed_attributes) + " 与期望不一致。"
        if unknown_reasons:
            message += "另有属性无法核验：" + "；".join(unknown_reasons) + "。"
        return _make_result(
            normalized, STATUS_FAIL, message, actual, references, issues
        )
    if unknown_reasons:
        return _make_result(
            normalized,
            STATUS_UNVERIFIABLE,
            f"位号 {target} 无法完成核验：" + "；".join(unknown_reasons) + "。",
            actual,
            references,
            issues,
        )

    if not actual["checks"]:
        message = (
            f"位号 {target} 的存在性核验通过，"
            "网表与 BOM 均有其唯一对应记录。"
        )
    else:
        checked = "、".join(actual["checks"])
        message = (
            f"位号 {target} 的 {checked} 核验通过，"
            "网表与 BOM 的实际值均符合期望。"
        )
    return _make_result(
        normalized,
        STATUS_PASS,
        message,
        actual,
        references,
        issues,
    )


def _pin_reference(membership: Mapping[str, object]) -> dict:
    """把一条网表 connection 记录整理成可追溯的引用。"""
    return {"source": "netlist", **dict(membership)}


def _collect_pin_memberships(
    model: Mapping[str, object], designator: str, pin: str
) -> list[dict]:
    """收集指定位号、引脚在原始网表网络块里的全部连接记录。

    这里保留重复记录，不在读取时去重。是否唯一、是否冲突由判定层显式
    判断，这样 UNVERIFIABLE 的证据里能看到全部原始成员关系。
    """
    memberships: list[dict] = []
    raw_nets = model.get("nets", [])
    if not isinstance(raw_nets, list):
        return memberships
    for net in raw_nets:
        if not isinstance(net, Mapping):
            continue
        net_name = net.get("name")
        connections = net.get("connections", [])
        if not isinstance(connections, list):
            continue
        for connection in connections:
            if not isinstance(connection, Mapping):
                continue
            if (
                connection.get("designator") == designator
                and connection.get("pin") == pin
            ):
                memberships.append(
                    {
                        "net": net_name if isinstance(net_name, str) else "",
                        "netLine": net.get("line"),
                        "designator": connection.get("designator"),
                        "pin": connection.get("pin"),
                        "reference": connection.get("reference", ""),
                        "pinName": connection.get("pinName", ""),
                        "line": connection.get("line"),
                    }
                )
    return memberships


def _pin_related_issues(
    model: Mapping[str, object],
    component_indexes: set[int],
    target: str,
    bom_lines: set[int],
    actual_nets: list[str],
) -> list[dict]:
    """收集位号相关 issue，并补入实际网络名对应的同名网络块疑点。"""
    issues = _related_issues(model, component_indexes, target, bom_lines)
    raw_issues = model.get("issues", [])
    if not isinstance(raw_issues, list):
        return issues
    for issue in raw_issues:
        if not isinstance(issue, Mapping) or issue.get("code") != "DUPLICATE_NET_NAME":
            continue
        evidence = issue.get("evidence", {})
        if not isinstance(evidence, Mapping):
            continue
        copied = deepcopy(dict(issue))
        if evidence.get("net") in actual_nets and copied not in issues:
            issues.append(copied)
    return issues


def evaluate_pin_on_net(model: dict, rule: Mapping[str, object]) -> dict:
    """判断指定位号的指定引脚是否属于期望网络。

    连接事实只取 ``model["nets"]`` 中的 ``name`` 与 ``connections``。
    本函数不修改传入对象，返回可直接 JSON 序列化的单条三态结果。

    * 位号在网表中缺失（且无歧义保护记录）→ ``FAIL``；
    * 位号缺失但存在无法归属的记录/BOM 冲突、位号重复或身份冲突 →
      ``UNVERIFIABLE``；
    * 位号唯一时，该引脚在唯一网络块里恰好出现一次：网络名原文等于
      期望值 → ``PASS``，否则 → ``FAIL``；引脚没有任何网络成员记录
      且数据无冲突 → ``FAIL``（它不在期望网络中）；
    * 同一引脚出现在多个不同网络、在同一网络重复出现，或所在网络名
      对应多个网表块 → ``UNVERIFIABLE``。

    这里只检查拓扑成员关系，不判断电阻/电容方向、电气意义或网络别名。
    """
    normalized = validate_pin_on_net_rule(rule)
    target = normalized["designator"]
    pin = normalized["pin"]
    expected_net = normalized["net"]
    components = model.get("components", [])

    matches: list[tuple[int, Mapping]] = []
    for index, component in enumerate(components):
        if isinstance(component, Mapping) and component.get("designator") == target:
            matches.append((index, component))

    memberships = _collect_pin_memberships(model, target, pin)
    actual_nets: list[str] = []
    for membership in memberships:
        if membership["net"] not in actual_nets:
            actual_nets.append(membership["net"])

    raw_bom_rows = _target_bom_rows(model, target)
    bom_references = [_bom_reference(row) for row in raw_bom_rows]
    target_bom_lines = {
        row["line"] for row in raw_bom_rows if isinstance(row.get("line"), int)
    }
    pin_references = [_pin_reference(membership) for membership in memberships]

    def actual_summary(found: bool | None, match_count: int) -> dict:
        return {
            "found": found,
            "matchCount": match_count,
            "pinFound": bool(memberships),
            "actualNets": actual_nets,
            "memberships": memberships,
        }

    # ---------- 1. 找不到目标位号：证据不足还是确定缺失 ----------
    if not matches:
        raw_issues = model.get("issues", [])
        guards: list[dict] = []
        for issue in raw_issues if isinstance(raw_issues, list) else []:
            if not isinstance(issue, Mapping):
                continue
            code = issue.get("code")
            evidence = issue.get("evidence", {})
            if not isinstance(evidence, Mapping):
                evidence = {}
            values = evidence.get("values", {})
            hides_target = (
                isinstance(values, Mapping) and target in values.values()
            )
            if code in _ABSENCE_GUARD_CODES or hides_target:
                guards.append(deepcopy(dict(issue)))

        uncertain = bool(guards or bom_references or memberships)
        actual = actual_summary(None if uncertain else False, 0)
        if uncertain:
            references = [*pin_references, *bom_references]
            return _make_result(
                normalized,
                STATUS_UNVERIFIABLE,
                f"未找到位号 {target} 的网表器件块，但存在无法归属、"
                "BOM 冲突或直接引用该位号的记录，无法确认该器件及其"
                "引脚网络。",
                actual,
                references,
                guards,
            )
        return _make_result(
            normalized,
            STATUS_FAIL,
            f"网表中不存在位号 {target}，无法满足引脚 {target}.{pin} "
            f"属于网络 {expected_net} 的要求。",
            actual,
            [],
            [],
        )

    # ---------- 2. 位号重复：不能任选一个器件块来判断引脚连接 ----------
    if len(matches) > 1:
        indexes = {index for index, _ in matches}
        references = [_netlist_reference(component) for _, component in matches]
        references.extend(pin_references)
        issues = _pin_related_issues(
            model, indexes, target, target_bom_lines, actual_nets
        )
        return _make_result(
            normalized,
            STATUS_UNVERIFIABLE,
            f"位号 {target} 在网表中出现了 {len(matches)} 次，"
            f"无法确定引脚 {target}.{pin} 属于哪一条器件记录。",
            actual_summary(True, len(matches)),
            references,
            issues,
        )

    # ---------- 3. 唯一器件块：核对身份与引脚成员关系本身是否自洽 ----------
    index, component = matches[0]
    references = [_netlist_reference(component), *pin_references]
    issues = _pin_related_issues(
        model, {index}, target, target_bom_lines, actual_nets
    )
    actual = actual_summary(True, 1)

    designator_conflict = any(
        issue.get("code") == "COMPONENT_FIELD_CONFLICT"
        and isinstance(issue.get("evidence"), Mapping)
        and issue["evidence"].get("componentBlock") == index + 1
        and issue["evidence"].get("field") == "designator"
        for issue in issues
    )
    if designator_conflict:
        return _make_result(
            normalized,
            STATUS_UNVERIFIABLE,
            f"位号 {target} 对应的器件块存在位号字段冲突，"
            "无法确认该器件身份，因而不能判断其引脚网络。",
            actual,
            references,
            issues,
        )

    if len(actual_nets) > 1:
        shown = "、".join(repr(name) for name in actual_nets)
        return _make_result(
            normalized,
            STATUS_UNVERIFIABLE,
            f"引脚 {target}.{pin} 被列在多个网络中：{shown}，"
            "无法唯一判断它属于哪个网络。",
            actual,
            references,
            issues,
        )
    # 即使模型层没有上报同名网络 issue，也从原始网表数一遍，避免漏判。
    duplicated_block_nets: list[tuple[str, int]] = []
    raw_nets = model.get("nets", [])
    raw_nets = raw_nets if isinstance(raw_nets, list) else []
    for name in actual_nets:
        count = sum(
            1
            for raw_net in raw_nets
            if isinstance(raw_net, Mapping) and raw_net.get("name") == name
        )
        if count > 1:
            duplicated_block_nets.append((name, count))
    if duplicated_block_nets:
        name, count = duplicated_block_nets[0]
        return _make_result(
            normalized,
            STATUS_UNVERIFIABLE,
            f"引脚 {target}.{pin} 所在的网络名 {name!r} 在网表中有 "
            f"{count} 个同名网络块，无法确认唯一归属。",
            actual,
            references,
            issues,
        )
    if len(memberships) > len(actual_nets):
        return _make_result(
            normalized,
            STATUS_UNVERIFIABLE,
            f"引脚 {target}.{pin} 在网络 {actual_nets[0]!r} 中"
            f"重复出现 {len(memberships)} 次，无法确认唯一成员关系。",
            actual,
            references,
            issues,
        )

    if not actual_nets:
        return _make_result(
            normalized,
            STATUS_FAIL,
            f"网表中未找到引脚 {target}.{pin} 的网络成员记录，"
            f"因此它不在期望网络 {expected_net!r} 中。",
            actual,
            references,
            issues,
        )

    actual_net = actual_nets[0]
    if actual_net == expected_net:
        return _make_result(
            normalized,
            STATUS_PASS,
            f"引脚 {target}.{pin} 属于期望网络 {expected_net!r}，"
            "网表成员关系唯一。",
            actual,
            references,
            issues,
        )
    return _make_result(
        normalized,
        STATUS_FAIL,
        f"引脚 {target}.{pin} 实际属于网络 {actual_net!r}，"
        f"不在期望网络 {expected_net!r} 中。",
        actual,
        references,
        issues,
    )


def evaluate_rule(model: dict, rule: Mapping[str, object]) -> dict:
    """按规则字典的 ``type`` 分发到对应判定函数，不修改输入。"""
    if not isinstance(rule, Mapping):
        raise RuleConfigError("规则必须是字典")
    rule_type = rule.get("type")
    if rule_type == RULE_TYPE_COMPONENT_REQUIRED:
        return evaluate_component_required(model, rule)
    if rule_type == RULE_TYPE_PIN_ON_NET:
        return evaluate_pin_on_net(model, rule)
    raise RuleConfigError(
        f"不支持的规则类型 {rule_type!r}；"
        "当前支持 component_required、pin_on_net"
    )


__all__ = [
    "RuleConfigError",
    "STATUS_PASS",
    "STATUS_FAIL",
    "STATUS_UNVERIFIABLE",
    "RULE_TYPE_COMPONENT_REQUIRED",
    "RULE_TYPE_PIN_ON_NET",
    "validate_component_required_rule",
    "validate_pin_on_net_rule",
    "evaluate_component_required",
    "evaluate_pin_on_net",
    "evaluate_rule",
]
