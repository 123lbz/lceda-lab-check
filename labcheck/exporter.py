"""labcheck 的“官方只读取数”模块：导出原始网表和 BOM，并保存来源记录。

一、这个模块在整个工具中的位置
------------------------------
最终流程是：取数 → 解析 → 自动规则三态判断 + 人工复核 → Excel 报告。
本模块负责“已经确定一个官方会话之后”的取数、原始字节校验和保存清单。
它有两种上游入口：
· 旧兼容/调试模式 export_current_project：读取当前唯一已打开的 GUI 会话；
· 磁盘路径模式 project_export.export_project_snapshot：复制 .eprj3 工程到
  临时快照，在独立官方后台会话里取数，再调用本模块的 export_from_session。
两条路径都输出官方制造数据 API 返回的两份原始字节以及来源 export.json。

本模块不负责：解析 Protel2 网表或 UTF-16LE BOM、判断任何规则 PASS/FAIL、
读取规则 Excel、生成 feedback.xlsx/class.xlsx/report.json，也不修改或保存
EDA 工程。把职责分开是为了以后可以单独测试取数是否忠实、解析是否正确、
规则是否判定正确。

二、对外功能
------------
export_current_project(timeout_ms=30000) -> dict
    找到当前唯一存活的用户 EDA 会话，通过 eda_cli.invoke 执行本模块内嵌的
    只读 JavaScript：调用官方 `eda.sch_ManufactureData.getNetlistFile`
    以 Protel2 格式取网表，调用 `getBomFile` 以官方 "csv" 格式取 BOM。
    把返回的 base64 还原为 bytes，核对官方报告的大小并计算 SHA-256。
    只返回内存中的结果字典，不向磁盘写任何文件。

save_export(export_result, output_dir) -> dict
    把上面两份原始字节写出为 netlist.net、bom.csv，并把会话、API、大小、
    SHA-256 等信息写为 UTF-8 的 export.json；返回输出文件的绝对路径和记录。
    同目录下同名文件会被覆盖（重复执行 export 会更新它们）。

内部辅助函数
------------
_choose_user_session(sessions)
    从 list_sessions() 的原始列表中筛选 status=="alive"、origin=="user"、
    sessionId 非空字符串的会话。0 个 → 提示打开工程；多于 1 个 → 报错而
    不猜测选哪个；恰好 1 个 → 返回该会话。
_decode_official_file(label, file_info)
    校验 invoke 返回的单个文件对象：base64 必须合法、size 与 byteLength
    必须都等于解码后字节数、内容不能为空；返回 data/bytes/sha256/officialName。
_EXPORT_SOURCE（常量字符串，不是 Python 函数）
    实际发给 EDA 执行的 JavaScript 函数体；其内部 toBase64(bytes) 把原始
    字节转为 base64 文本。该字符串的每一段逻辑在下面就地注释。

三、完整执行逻辑（从用户命令到磁盘文件）
----------------------------------------
1. __main__.py 解析 `python -m labcheck export --out <目录>`，调用 run_export。
2. run_export 导入本模块并调用 export_current_project()。
3. export_current_project 调 list_sessions()，再用 _choose_user_session()
   确认只有一个存活的用户 GUI 会话；会话 ID 不写死。
4. 调 invoke(session_id, _EXPORT_SOURCE, timeout_ms=...) 在 EDA 内运行 JS：
   a. getNetlistFile 返回类 File 对象，取其 arrayBuffer 的原始字节；
   b. getBomFile 同样取原始字节；
      （不能用 text() 再 Python 重编码：实测 BOM 是带 BOM 的 UTF-16LE，
       直接按 UTF-8 写会损坏 BOM，任意二进制也不应经过文本解码。）
   c. 用 toBase64 把字节转成 JSON 可传的 base64 字符串，并带官方 name、
      size 以及实际 byteLength 一起 return；JS 层任何异常被 catch 成
      value.error 字符串（因为官方外层 ok=True 只表示脚本执行完毕）。
5. Python 确认 value 是 dict 且没有 error，再分别调用 _decode_official_file
   还原 bytes，核对大小并计算哈希；全部通过才返回内存中的 result 字典。
6. run_export 再调用 save_export(result, output_dir)：创建目录，先用
   write_bytes 原样保存两个文件，最后写 export.json 清单。写文件失败转成
   EdaCliError，run_export 打印 FAIL 并最终以退出码 1 结束。
7. 只有导出和保存全部成功，run_export 才打印 PASS 摘要并返回 True。

内存中的 export_result 结构：
    {
      "session": {"sessionId": str, "title": str},
      "netlist": {"data": bytes, "bytes": int, "sha256": str, "officialName": str|None},
      "bom":     {"data": bytes, "bytes": int, "sha256": str, "officialName": str|None},
    }
save_export 额外返回：
    {"outputDir": str, "netlistPath": str, "bomPath": str,
     "manifestPath": str, "manifest": dict}

四、后续需要修改时怎么做
------------------------
- 改导出格式或来源：只读 API 的调用参数（"Protel2"、"csv"）在
  _EXPORT_SOURCE 中；改格式时必须同步核对官方 API 支持、后面解析器假设，
  以及 export.json 的 api 字段。BOM 显示为 csv 但实测为 UTF-16LE 制表符
  文本；不要仅凭扩展名改成按 UTF-8 解析。
- 改输出文件名：修改下面的 NETLIST_OUTPUT_NAME / BOM_OUTPUT_NAME /
  MANIFEST_OUTPUT_NAME 常量；同时更新 __main__.py 中 run_export 的成功
  提示文字（目前手写了三个文件名）和相关测试/文档。
- 想导出更多官方文件（例如其他格式）：在 _EXPORT_SOURCE 里增加只读调用、
  返回新字段；在 export_current_project 校验解码；在 save_export 选择
  固定文件名并写清单；同步更新内存结构和测试。不要改动或保存工程。
- 想支持多个 EDA 会话或指定工程：先在上层明确 --session 等接口，再扩展
  _choose_user_session；不要静默取第一个，否则可能导出错工程。当前版本
  legacy export_current_project 仍只从当前唯一 GUI 会话取数；按 .eprj3
  路径只读导出的功能由独立模块 project_export 提供，二者共用本文件的
  export_from_session，不要为了路径模式让 _choose_user_session 猜会话。
- 想避免覆盖已有输出：当前 export 有意允许重复运行覆盖同目录同名输出，
  方便迭代；若改为拒绝覆盖或写临时文件后整体替换，只需在 save_export
  中改存储策略，不要改取数返回值结构。
- 想改变错误呈现：本模块只抛 EdaCliError 给 __main__；保持“不确定就
  报错、不猜、不算成功”，不要把无法验证的文件当空文件或继续给规则引擎。
- export.json 当前 schemaVersion=1，是原始取数清单，不是最终核验报告；
  新增字段优先向后兼容，破坏字段含义时再考虑升版本并更新文档/测试。
"""

import base64
import binascii
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from .eda_cli import EdaCliError, invoke, list_sessions


# ======================================================================
# 一、输出文件常量与交给官方 EDA 执行的 JavaScript 源码
# ======================================================================

# 输出目录中的固定文件名。用 ASCII 固定名可避免官方文件名/路径中的
# 特殊字符影响后续读取；官方原始文件名另存在 export.json 的 officialName。
# 修改这些名称时，记得同步 __main__.py:run_export 里打印的文件名。
NETLIST_OUTPUT_NAME = "netlist.net"
BOM_OUTPUT_NAME = "bom.csv"
MANIFEST_OUTPUT_NAME = "export.json"

# 交给官方 invoke 执行的 JavaScript 函数体（官方外层会包装成异步函数）。
# 为什么不写在 Python 字符串拼接里：源码是一个完整的小脚本，集中在这里
# 方便阅读和修改；Python 只负责把它原样通过临时 .js 文件交给 invoke。
# 它只调用两个官方只读制造数据 API：
#   getNetlistFile(输出文件名前缀, "Protel2") → 返回类似 File 的对象
#   getBomFile(输出文件名前缀, "csv")         → 返回类似 File 的对象
# 注意第二个接口格式标识虽然叫 "csv"，实测 BOM 是带 BOM 的 UTF-16LE、
#  TAB 分隔文本；API 的格式标识与真实编码不是一回事，不能想当然转码。
# 因此取 arrayBuffer() 原始字节，再用 base64 无损穿过 JSON；在 Python
# 解码后依旧按原始 bytes 保存，交给未来解析器按真实编码处理。
_EXPORT_SOURCE = r"""
// 整个脚本包在 try/catch 中：异常时返回 { error: ... }，不要让它悄悄
// 变成不清楚的外层失败。Python 收到后会检查 error 并抛 EdaCliError。
try {
  // 局部函数 toBase64：把 Uint8Array 原始字节编码成标准 base64 字符串。
  // 为什么需要它：官方 invoke 的返回值要经过 JSON，JSON 只能传文本；
  // 直接传 Uint8Array/ArrayBuffer 不可靠，转成文本后 Python 可无损还原。
  // 为什么不用 TextDecoder：那会把二进制/UTF-16LE 文本先变成另一套
  // Unicode 字符串，编码不再逐字节等于原文件；这里必须保留原始字节。
  function toBase64(bytes) {
    // btoa 的输入是“每个字符代码点 0..255 的二进制字符串”，
    // 所以先用 fromCharCode 把每个字节转成一个字符，再整体 btoa。
    let binary = "";
    // 每次处理 0x8000 个字节：用 subarray 取窗口后 apply 到 fromCharCode。
    // 分块是为了避免一次展开过多函数参数触发 JS 引擎参数/调用栈上限。
    const chunk = 0x8000;
    for (let i = 0; i < bytes.length; i += chunk) {
      // 把 [i, i+chunk) 的字节按原数值拼进 binary；不会做字符集转换。
      binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
    }
    // 返回标准 base64 文本；Python 稍后用 base64.b64decode(validate=True) 还原。
    return btoa(binary);
  }

  // 第一步：向官方申请当前已打开工程的 Protel2 网表。
  // 第一个参数是导出文件名称前缀（不是工程路径）；这是之前实测可用的
  // 调用方式，保持只读。exporter.py 的清单也记录该 API 与格式。
  const netlistFile = await eda.sch_ManufactureData.getNetlistFile(
    "LabCheck_Export_NET",
    "Protel2"
  );
  // 第二步：向官方申请当前工程的 BOM。第二个参数是官方格式标识 "csv"；
  // 实际字节可能是 UTF-16LE+BOM+TAB，后续按原始 bytes 保存，不在此转码。
  const bomFile = await eda.sch_ManufactureData.getBomFile(
    "LabCheck_Export_BOM",
    "csv"
  );

  // 防御：正常应返回类 File 对象；若官方在某种状态下返回空值，
  // 抛出中文错误，由下面 catch 转成 value.error，避免对 null 调方法。
  if (!netlistFile) {
    throw new Error("官方 API 未返回网表文件");
  }
  if (!bomFile) {
    throw new Error("官方 API 未返回 BOM 文件");
  }

  // 取原始二进制字节，而不是 text()：Uint8Array 的每个元素 0..255
  // 精确保留文件内容（包括中文、BOM、换行等）。这两步是异步的，要 await。
  const netlistBytes = new Uint8Array(await netlistFile.arrayBuffer());
  const bomBytes = new Uint8Array(await bomFile.arrayBuffer());

  // 组装可 JSON 序列化的返回值；netlist 与 bom 各带四项：
  //   name:       官方文件对象报告的名称，记录到清单便于追溯；
  //   size:       官方文件对象报告的字节数，Python 后面必须核对；
  //   byteLength: 实际 arrayBuffer 的字节数，Python 再核对；
  //   base64:     原始字节的无损文本表示，Python 解码为 bytes。
  // 为什么要同时带 size 和 byteLength：任一环节截断/乱码都会导致不一致，
  // Python 检测到就报错，不把不完整的数据留给解析和规则阶段。
  return {
    netlist: {
      name: netlistFile.name,
      size: netlistFile.size,
      byteLength: netlistBytes.length,
      base64: toBase64(netlistBytes)
    },
    bom: {
      name: bomFile.name,
      size: bomFile.size,
      byteLength: bomBytes.length,
      base64: toBase64(bomBytes)
    }
  };
} catch (error) {
  // 官方外层 ok=true 仅表示“脚本正常跑完”，catch 后 return 也算跑完；
  // 所以这里把错误转成普通字段 value.error。优先取 stack（含出错位置），
  // 没有 stack 再取 message，最后退化为转成字符串的 error；Python 检查它。
  return {
    error: String((error && (error.stack || error.message)) || error)
  };
}
"""


# ======================================================================
# 二、选会话：确定要读取哪一个已打开的 EDA 工程
# ======================================================================

def _choose_user_session(
    sessions: list[dict[str, object]],
) -> dict[str, object]:
    """从官方会话列表中选出唯一一个由用户打开的存活会话。

    参数：
        sessions: list_sessions() 返回的原始会话字典列表；可能为空，也可
            能包含已关闭、由脚本或其他模式启动的非用户会话。

    返回：
        唯一符合条件的会话字典（仍保留官方字段，例如 sessionId、title），
        而不是只返回 ID，方便调用方记录会话标题。

    执行逻辑：
        1. 用列表推导逐个检查四项条件：
           - status == "alive"：会话进程还活着，不是已关闭的残留项；
           - origin == "user"：是用户在 EDA 图形界面打开的会话；本功能
             只读取当前打开的一个工程，不尝试操作无界面或工具自建会话；
           - sessionId 是字符串且非空，后续可作为 invoke 参数。
        2. 符合条件的数量为 0：抛出 EdaCliError，提示用户先打开 EDA 和
           要核验的工程并确保界面没有关闭。
        3. 符合条件多于 1：当前命令行没有让用户选会话的参数，因此抛出
           EdaCliError 要求先关闭多余 EDA 窗口，绝不静默取第一个，避免
           把另一个工程的数据当成目标工程。
        4. 恰好 1 个：返回 active[0]。

    可能抛出：
        EdaCliError: 没有存活的用户会话，或存在多个无法唯一确定的对象。

    后续修改：
        - 若以后要支持多会话/指定会话，先给 export 命令设计明确的会话
          选择参数或匹配规则，再修改本函数及调用方；不要在这里随便选第一个。
        - 若官方 origin/status 的取值变化，应同步更新这里的条件、错误提示
          和模拟 list_sessions 返回值的测试。
        - 此函数是纯筛选函数：不发命令、不写文件；可以单独喂模拟列表测试。
    """
    # 第一步：只保留同时满足“存活、用户界面打开、sessionId 非空字符串”
    # 的条目。注意 isinstance(..., str) 先排除 None/数字，再用 truthiness
    # 排除空字符串；两个条件都满足才可能传给 invoke。
    active = [
        session
        for session in sessions
        if session.get("status") == "alive"
        and session.get("origin") == "user"
        and isinstance(session.get("sessionId"), str)
        and session.get("sessionId")
    ]
    # 第二步：无法唯一确定目标时一律报错，不返回 None、不继续用空会话。
    if not active:
        raise EdaCliError(
            "没有找到正在运行的嘉立创 EDA 用户会话："
            "请先打开 EDA 和要核验的工程，并确保界面没有关闭。"
        )
    # 第三步：结构化地报告数量，提醒用户关闭多余窗口后重试。当前版本
    # 没有 --session 参数，所以不能在多个候选中替用户选择。
    if len(active) > 1:
        raise EdaCliError(
            f"发现 {len(active)} 个正在运行的 EDA 用户会话；"
            "当前一次只支持导出一个工程，请先关闭多余的 EDA 窗口再重试。"
        )
    # 第四步：到达这里说明 len(active) 只能为 1；原样返回该会话字典。
    return active[0]


def _decode_official_file(
    label: str, file_info: object
) -> dict[str, object]:
    """校验官方返回的单个文件对象，并把 base64 还原为原始 bytes。

    参数：
        label: 只用于错误提示的名称，例如 "网表" 或 "BOM"。
        file_info: invoke 返回的 value 中某个文件字段的原始值（运行前
            类型未知，所以标注为 object）；正常应是含 name/size/byteLength/
            base64 的字典。

    返回：
        {
          "data": bytes,                  # 解码后的原始字节，不经过文本转码
          "bytes": int,                   # len(data)，保存时直接使用
          "sha256": str,                  # 64 位十六进制 SHA-256，用于校验
          "officialName": str | None,     # 官方 name；不是字符串时记 None
        }

    执行逻辑（任一检查失败都抛 EdaCliError，不返回半成品）：
        1. file_info 必须是 dict，否则提示该文件信息缺失或类型错误。
        2. 取 base64，要求是非空 str；用 b64decode(validate=True) 严格解码，
           非法字符或错误填充会抛 binascii.Error/ValueError，被包装成
           EdaCliError 并保留原因。这里不是宽松解码，不会默默忽略坏字符。
        3. 核对官方对象报告的 size 是否等于 len(data)。True/False 是 bool，
           在 Python 中 True==1，所以要先用 isinstance(x, bool) 排除，
           防止用布尔值伪装成数字大小；不一致即报错。
        4. 同样核对实际 arrayBuffer 的 byteLength 是否等于 len(data)；
           两次检查和实际解码长度必须一致，任何截断/篡改/序列化错误都失败。
        5. 空文件（len(data)==0）也视为错误：导出承诺取到真实工程数据，
           不能把空文件继续交给规则引擎。未来若需要支持合法空导出，应
           先明确规则语义并同步修改测试，而不是在这里直接放行。
        6. 计算 sha256 十六进制摘要；officialName 不是 str 时统一为 None。

    后续修改：
        - 如果要增加新的校验（例如 magic bytes、文件最大大小限制），在
          解码后、return 前加入并抛 EdaCliError，返回字段尽量保持兼容。
        - 不要把返回的 data 改成 str；后续解析器需要原始 bytes 自行判断
          Protel2 文本或 UTF-16LE BOM 等编码。
        - 若新增返回字段（如 content-type），在调用方 export_current_project
          和 save_export 的清单中按需暴露，并补相应测试。
    """
    # 第 1 步：value 中每个文件字段必须是 JSON 对象（Python dict）。
    if not isinstance(file_info, dict):
        raise EdaCliError(f"官方返回的 {label} 信息缺失或不是对象。")

    # 第 2 步：要求存在非空字符串的 base64，严格解码为 bytes。
    encoded = file_info.get("base64")
    if not isinstance(encoded, str) or not encoded:
        raise EdaCliError(f"官方返回的 {label} 缺少 base64 文件内容。")
    try:
        data = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as error:
        raise EdaCliError(f"官方返回的 {label} base64 内容无法解码：{error}") from error

    # 第 3、4 步：两个独立大小字段都要和实际解码长度一致，并且排除 bool。
    # size 来自官方文件对象；byteLength 来自 JS arrayBuffer 的实际长度。
    # 两者都与 len(data) 对上，才能确认 base64 往返没有少字节或多字节。
    # 两个大小字段都必须与实际解码后的字节数一致；不一致说明传输或实现有问题，
    # 此时宁可报告失败，也不能把不完整的网表/BOM 留给后面的规则判断。
    reported_size = file_info.get("size")
    actual_byte_length = file_info.get("byteLength")
    if isinstance(reported_size, bool) or reported_size != len(data):
        raise EdaCliError(
            f"官方 {label} 报告大小与实际字节数不一致："
            f"报告 {reported_size!r}，实际 {len(data)}。"
        )
    if isinstance(actual_byte_length, bool) or actual_byte_length != len(data):
        raise EdaCliError(
            f"官方 {label} 原始字节长度与实际解码结果不一致："
            f"报告 {actual_byte_length!r}，实际 {len(data)}。"
        )
    # 第 5 步：空内容不符合“真实工程导出”的预期，直接拒绝。
    if not data:
        raise EdaCliError(f"官方返回的 {label} 是空文件。")

    # 第 6 步：记录官方文件名（非字符串时丢弃为 None），并对原始 bytes
    # 做 SHA-256。hexdigest() 输出小写十六进制；只要字节完全相同，哈希就相同。
    official_name = file_info.get("name")
    return {
        "data": data,
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "officialName": official_name if isinstance(official_name, str) else None,
    }


def export_from_session(
    session_id: str,
    session_title: str = "",
    timeout_ms: int = 30000,
) -> dict[str, object]:
    """从指定的官方会话只读取回网表与 BOM，并把校验后的原始字节留在内存。

    用途与边界
    ----------
    本函数只负责“已经有一个确定的会话编号”之后的取数：执行只读导出
    脚本、检查脚本业务错误、解码并校验两份文件。它不会选择、创建或关闭
    会话，也不写磁盘。旧的“当前唯一 GUI 会话”模式与新的“磁盘快照
    隔离会话”模式共用本函数，避免两条路径对同一份官方数据使用不同校验。

    参数：
        session_id: 调用方已经确认存活且属于本次取数的官方会话编号。
            本函数直接传给 invoke，不会回退到其他会话。
        session_title: 写入结果清单的会话标题。GUI 模式传官方 title；
            后台隔离会话没有标题时可传空字符串。只用于记录，不参与判定。
        timeout_ms: 官方导出脚本的毫秒预算，默认 30000；由 invoke 校验
            范围，并额外留出 5 秒让官方先返回自己的超时错误。

    返回：
        {"session": {"sessionId": session_id, "title": session_title},
         "netlist": _decode_official_file(...),
         "bom": _decode_official_file(...)}
        两份文件字段均含 data(bytes)、bytes、sha256、officialName。

    可能抛出：
        EdaCliError: invoke 通信失败、value 不是对象、脚本返回 error、
            任一份文件缺失/为空/base64 或大小校验失败。
        任一检查失败都向上抛，不返回只有网表或只有 BOM 的半成品。

    执行流程：
        1. 把共享的只读 _EXPORT_SOURCE 交给 invoke 在指定会话执行；
        2. 外层 ok=True 只代表脚本执行完毕，因此继续检查 value：
           必须是 dict，且 value.get("error") 必须不存在；
        3. 若脚本返回错误，把连续空白折成单行并截到 500 字，抛业务错误；
        4. 用 _decode_official_file 分别严格校验网表与 BOM；
        5. 只有两份都通过才组装返回；不修改工程，不自行重试。
    """
    # 第 1 步：通过通信层在指定会话执行官方只读制造数据 API。
    value = invoke(session_id, _EXPORT_SOURCE, timeout_ms=timeout_ms)
    # 第 2 步：官方外层成功不等于业务成功，先检查返回对象与脚本 error。
    if not isinstance(value, dict):
        raise EdaCliError(
            f"官方导出脚本应返回对象，实际得到 {type(value).__name__}。"
        )
    if value.get("error"):
        detail = " ".join(str(value["error"]).split())
        raise EdaCliError(f"官方导出脚本执行失败：{detail[:500]}")

    # 第 3 步：两份文件都必须完整解码；缺一份也整体失败。
    netlist = _decode_official_file("网表", value.get("netlist"))
    bom = _decode_official_file("BOM", value.get("bom"))
    return {
        "session": {
            "sessionId": session_id,
            "title": str(session_title),
        },
        "netlist": netlist,
        "bom": bom,
    }


def export_current_project(timeout_ms: int = 30000) -> dict[str, object]:
    """从当前唯一存活的用户会话导出网表与 BOM，结果只留在内存中。

    参数：
        timeout_ms: 官方 invoke 等待导出 JavaScript 完成的毫秒预算，
            默认 30000（30 秒）；由 eda_cli.invoke 校验范围并多留 5 秒
            给本机进程。普通调用者一般无需修改。

    返回：
        见模块顶部说明的 export_result：包含 session、netlist、bom；
        两个文件字段都有原始 bytes、字节数、sha256、officialName。

    可能抛出：
        EdaCliError: 没有/多个用户会话、官方 CLI 调用失败/超时、
            脚本返回 value.error、返回类型或文件内容校验失败。
        （timeout_ms 不合法也由 invoke 转成 EdaCliError；其他意外编程错误
          不会被静默吞掉。）

    执行逻辑：
        1. list_sessions() 取得官方当前可见会话列表（原样，不筛选）。
        2. _choose_user_session(...) 取得唯一存活的用户会话；失败就抛错，
           不会在未确定工程时调用任何脚本。
        3. 从会话取 sessionId。前面的筛选已保证它是非空 str；这里 assert
           只用于告诉类型检查器收窄类型，不承担运行时验证职责。
        4. invoke(session_id, _EXPORT_SOURCE, timeout_ms=timeout_ms)：
           把内嵌 JS 交给官方 CLI，在 EDA 中调用两个只读制造数据 API。
        5. 检查 value 必须是 dict；再检查 value.get("error") 是否为非空值，
           若 JS catch 了异常就把错误压成单行、最多取前 500 字符并抛
           EdaCliError（消息前缀“官方导出脚本执行失败”）。
        6. 分别解码并验证 netlist、bom：任何一份失败都会让整次导出失败，
           不返回部分结果。两份都通过后才组装返回字典。
        7. 本函数只取数，不建目录、不写文件；保存交给 save_export。

    后续修改：
        - 新增导出内容：先在 _EXPORT_SOURCE 里调用相应只读官方 API 并
          返回新字段，再到本函数用 _decode_official_file 校验解码，
          最后同步返回结构、save_export 清单及测试。
        - 要支持指定 .eprj3 路径或选择多个会话：需要先设计并确认 CLI 接口，
          然后扩展 _choose_user_session/本函数签名；不要让它偷偷操作错误工程。
        - 想要重试/不同超时：在 __main__ 暴露明确参数并传入 timeout_ms；
          本函数保持一次调用只尝试一次，不暗中重试或返回不完整数据。
        - 保持只读：不要在 _EXPORT_SOURCE 里增加保存、修改、创建工程的调用。
    """
    # 第 1、2 步：读取会话列表并筛选唯一目标。list_sessions() 的调用在
    # list_sessions 内部可能抛 EdaCliError；筛选函数对 0/多会话同样抛错。
    session = _choose_user_session(list_sessions())
    # 第 3 步：sessionId 已由筛选条件确认；assert 仅是静态类型收窄。
    session_id = session["sessionId"]
    assert isinstance(session_id, str)  # _choose_user_session 已检查；供类型检查器收窄

    # 第 4 步：具体的官方调用、value.error 检查和两份文件校验统一放在
    # export_from_session；这里只负责把已经选定的会话与官方标题传进去。
    # 该函数的全部校验仍会向上抛出 EdaCliError，legacy 行为与报错保持不变。
    return export_from_session(
        session_id,
        str(session.get("title") or ""),
        timeout_ms=timeout_ms,
    )


def save_export(
    export_result: dict[str, object], output_dir: str | Path
) -> dict[str, object]:
    """把原始网表/BOM 保存到输出目录，并写一份来源与校验清单 export.json。

    参数：
        export_result: export_current_project() 返回并通过校验的内存结构，
            必须含 session、netlist.data、bom.data 及各 bytes/sha256/
            officialName 字段；本函数信任该内部结构，不重新向 EDA 取数。
        output_dir: 保存目录，可为 str 或 pathlib.Path；相对路径相对于
            运行 labcheck 时的当前工作目录。目录不存在时自动逐级创建。

    返回：
        {
          "outputDir": 绝对路径字符串,
          "netlistPath": 网表绝对路径字符串,
          "bomPath": BOM 绝对路径字符串,
          "manifestPath": 清单绝对路径字符串,
          "manifest": 已写入清单的同一个 dict,
        }
        这个返回值供 run_export 打印成功摘要/路径，不写入磁盘。

    可能抛出：
        EdaCliError: 创建目录、写任一文件或渲染 JSON 时发生 OSError
            等文件系统错误；消息以“无法把导出结果保存到 ...”开头，
            from error 保留原始异常。

    写入的文件与语义：
        netlist.net  — write_bytes 写入原始网表 bytes，不编解码、不改换行。
        bom.csv      — write_bytes 原样写入官方 BOM；可能是 UTF-16LE+BOM+
                       TAB，扩展名不意味着 UTF-8 或逗号分隔。
        export.json  — UTF-8 文本、ensure_ascii=False、indent=2、LF 换行，
                       记录机器可复核的来源和校验信息，不是规则核验报告。

    执行逻辑：
        1. Path(output_dir) 统一路径类型；mkdir(parents=True, exist_ok=True)
           递归创建目录（已存在不报错）。
        2. 拼出三个固定输出路径；先 write_bytes 写网表、BOM 两份原始内容。
        3. 组装 manifest：schemaVersion=1；exportedAt 为当前 UTC 时间，
           ISO8601 秒精度并以 Z 结尾；session 记录会话 ID/标题；api 记录
           使用过的官方 API 名称和传给 JS 的格式标识；files 分网表/BOM
           记录保存名、官方文件名、字节数与 sha256。若磁盘快照导出在
           export_result 中提供 source 字典，也原样写入 source，便于追溯
           原始工程路径与隔离会话模式；旧 GUI 模式不提供时不写该可选键。
        4. json.dumps(... ensure_ascii=False, indent=2) 加换行后以文本写入
           export.json（encoding="utf-8", newline 使用 LF）。
        5. OSError 统一包装为 EdaCliError 向上传播。
        6. 返回解析后的绝对路径及 manifest，供命令行显示。

    覆盖与失败时的行为（修改前必须了解）：
        - 同一输出目录重复执行会覆盖三个同名文件；不做备份、不询问。
        - 写入不是事务性的：若写第二份或清单时磁盘出错，前面已写出的文件
          可能留在目录中，且没有最终清单，不能把它当作完整成功导出。
          当前 run_export 只在全部保存成功后才打印 PASS/返回成功。
        - 如需“拒绝覆盖已有结果”“临时目录 + 原子替换”“失败清理半成品”，
          集中修改本函数存储策略并添加对应文件系统测试；取数逻辑无需改。

    后续修改：
        - 改文件名常量时同步 run_export 提示和测试；清单字段新增优先向后
          兼容，破坏性变更才提升 schemaVersion 并更新使用方。
        - 若添加文件内容哈希以外的校验（例如解析后实体数量），应放在后续
          规则/解析阶段或另加字段，不把规则结论混进取数清单。
    """
    # 第 1 步：把用户给的字符串/Path 转为 Path，并递归创建输出目录。
    destination = Path(output_dir)
    try:
        destination.mkdir(parents=True, exist_ok=True)
        # 第 2 步：三个固定输出位置；原始文件直接写 bytes，不重新编码。
        netlist_path = destination / NETLIST_OUTPUT_NAME
        bom_path = destination / BOM_OUTPUT_NAME
        manifest_path = destination / MANIFEST_OUTPUT_NAME

        netlist_path.write_bytes(export_result["netlist"]["data"])
        bom_path.write_bytes(export_result["bom"]["data"])

        # 第 3 步：组装来源与可复核记录。
        # schemaVersion：本清单结构版本，后续不兼容改字段才递增；
        # exportedAt：导出时 UTC 时间，秒精度，+00:00 换成 Z 便于阅读；
        # session：官方会话 ID 和标题，帮助知道数据从哪个打开工程来的；
        # api：记录实际调用的官方方法名及参数格式，方便核查/复现取数；
        # files：每份原始文件的保存名、官方报告名、字节数、SHA-256。
        manifest = {
            "schemaVersion": 1,
            "exportedAt": datetime.now(timezone.utc)
            .isoformat(timespec="seconds")
            .replace("+00:00", "Z"),
            "session": export_result["session"],
            "api": {
                "netlist": "eda.sch_ManufactureData.getNetlistFile",
                "netlistFormat": "Protel2",
                "bom": "eda.sch_ManufactureData.getBomFile",
                "bomFormat": "csv",
            },
            "files": {
                "netlist": {
                    "savedAs": NETLIST_OUTPUT_NAME,
                    "officialName": export_result["netlist"]["officialName"],
                    "bytes": export_result["netlist"]["bytes"],
                    "sha256": export_result["netlist"]["sha256"],
                },
                "bom": {
                    "savedAs": BOM_OUTPUT_NAME,
                    "officialName": export_result["bom"]["officialName"],
                    "bytes": export_result["bom"]["bytes"],
                    "sha256": export_result["bom"]["sha256"],
                },
            },
        }
        # 磁盘快照模式可附带原始工程来源；旧 GUI 模式没有这个可选键时，
        # 清单保持原结构，保证已有调用方和测试不受影响。
        source = export_result.get("source")
        if isinstance(source, dict):
            manifest["source"] = source
        # 第 4 步：ensure_ascii=False 保留中文可直接阅读；indent=2 便于人工
        # 查看和版本差异；末尾显式加换行，newline 参数保证 Windows 上也写 LF。
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )
    # 第 5 步：任何上述文件系统 OSError 都保留异常链转为业务层错误；
    # 调用方 run_export 捕获后打印 FAIL，并返回非零退出码。
    except OSError as error:
        raise EdaCliError(f"无法把导出结果保存到 {destination}：{error}") from error

    # 第 6 步：resolve() 生成绝对路径供显示；manifest 与磁盘内容一致。
    return {
        "outputDir": str(destination.resolve()),
        "netlistPath": str(netlist_path.resolve()),
        "bomPath": str(bom_path.resolve()),
        "manifestPath": str(manifest_path.resolve()),
        "manifest": manifest,
    }
