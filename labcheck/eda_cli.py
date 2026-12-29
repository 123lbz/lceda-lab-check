"""labcheck 与嘉立创 EDA 官方 lceda-pro CLI 之间的通信层。

模块职责
--------
本模块只管“怎么安全地调用官方命令行工具”，不包含任何规则判断逻辑：
1. 在当前进程的 PATH 中查找 lceda-pro；
2. 用参数列表启动子进程，捕获输出，设置等待超时；
3. 检查进程退出码和官方返回的 JSON 外层结构；
4. 把面向用户的错误信息统一整理成 EdaCliError。

对外提供的查询能力
------------------
list_sessions(timeout=15)
    调用 `lceda-pro session list`，返回当前可见的 EDA 会话列表。
    这里原样返回官方列表，不决定“哪个会话适合导出”。

invoke(session_id, source, timeout_ms=30000)
    把一段 JavaScript 函数体写入临时 .js 文件，再调用
    `lceda-pro invoke --session ... --code-file ... --timeout ...`，
    在指定 EDA 会话里执行并取回结果中的 value。
    它只负责传输；value 是否符合业务预期由调用方检查。
    例如 exporter.py 会检查 value.error、网表和 BOM 的字节完整性。

内部辅助
--------
EdaCliError
    表示“本机环境、官方进程或通信协议出了问题”的预期异常。
_shorten(...)
    压缩错误文本，避免把很长的日志直接刷到终端。
_run_official_cli(...)
    所有官方 CLI 调用共用的底层执行与响应校验函数。

一次完整取数的调用链（配合 exporter.py）
----------------------------------------
run_export（__main__.py）
  → export_current_project（exporter.py）
      → list_sessions（本模块）
      → _choose_user_session（exporter.py，筛选唯一用户会话）
      → invoke（本模块，执行导出 JavaScript）
          → _run_official_cli → subprocess.run → lceda-pro
      → _decode_official_file（exporter.py，解码并校验原始字节）
  → save_export（exporter.py，写入输出目录）

后续如何修改
------------
- 如果只是新增一种“调用官方 CLI 读取信息”的能力：优先在本模块增加一个
  小函数，复用 _run_official_cli，把官方 JSON 的 value 检查清楚后返回；
  不要在这里写规则 PASS/FAIL，也不要直接操作 EDA 工程文件。
- 如果官方返回的 JSON 信封（ok/value/error/logs）改变：集中修改
  _run_official_cli 的校验，其他调用方仍可沿用 EdaCliError。
- 如果要支持更长的脚本或不同参数：修改 invoke 的命令行参数和临时文件
  清理逻辑；脚本正文本身应放在功能模块（如 exporter.py）中维护。
- 本模块不读写输出目录；报告/文件由 exporter.py 负责，职责保持分离。
"""

import json
from pathlib import Path
import shutil
import subprocess
import tempfile


class EdaCliError(RuntimeError):
    """labcheck 明确预期并会转为 FAIL 提示的运行时错误。

    什么时候抛出
    ------------
    - 找不到 lceda-pro、进程无法启动或等待超时；
    - lceda-pro 退出码非零、输出不是合法的官方 JSON 信封；
    - 官方外层 ok 不是严格的 True，或缺少约定的 value 字段；
    - invoke 参数不合法，或 exporter.py 发现返回的导出数据不完整。

    为什么继承 RuntimeError
    -----------------------
    这是原有可正常捕获的运行时异常子类，不改变 Python 异常体系。
    本类没有新增属性或方法，只通过类名把“预期内的环境/协议失败”
    与程序本身的 TypeError、NameError 等编码错误区分开。

    调用方如何处理
    --------------
    __main__.py 的 run_export() 会捕获 EdaCliError，向终端打印
    “FAIL: ...”，返回 False，最终由入口转为退出码 1。
    _run_official_cli 会把原始 OSError、TimeoutExpired、JSONDecodeError
    作为异常链保留（raise ... from error），方便调试。

    后续修改
    --------
    如果未来需要让调用程序按错误种类分支处理，可在这里增加枚举属性或
    子类；在此之前保持简单，不要捕获后假装成功，也不要泄露密钥/令牌。
    """


def _shorten(text: str, limit: int = 300) -> str:
    """把错误输出整理成适合单行提示的短文本。

    参数：
        text: 原始错误文本，可能来自 stderr、stdout 或官方 JSON 字段。
        limit: 保留的最大字符数，默认 300；超过时截断并追加省略号。

    执行逻辑：
        1. text.split() 把换行、连续空格和制表符都切开；
        2. " ".join(...) 用单个空格重新连接，压成一行；
        3. 长度不超过 limit 原样返回；否则返回前 limit 个字符加 "..."。

    返回：
        单行字符串。调用方只把它用于错误信息，不会拿它做规则判定。

    后续修改：
        若错误输出很长但没有空格（如超长 URL），当前按字符硬截断即可；
        若以后要保留末尾的异常类型，可在这里调整截断策略，但调用方
        （_run_official_cli、invoke 的错误包装）不需要改接口。
    """
    compact = " ".join(text.split())
    if len(compact) <= limit:
        return compact
    return compact[:limit] + "..."


def _run_official_cli(arguments: list[str], timeout: float) -> dict[str, object]:
    """执行一条官方 CLI 命令，校验外层响应并返回完整 JSON 对象。

    参数：
        arguments: 传给 lceda-pro 的参数列表，例如 ["session", "list"]。
                   使用列表而不是拼接 shell 字符串，可避免带空格的参数被拆开。
        timeout: 等待进程结束的秒数。

    返回：
        官方 CLI 输出的完整字典；这里只保证 ok 严格等于 True。

    执行流程：
        1. 每次调用时用 shutil.which 在 PATH 中定位 lceda-pro；找不到就
           抛出带安装/PATH 提示的 EdaCliError，不启动任何子进程。
        2. 用 subprocess.run([executable, *arguments], ...) 启动官方程序。
           使用参数列表而非 shell=True，code-file 路径也不需手工加引号。
           捕获 stdout/stderr，按 UTF-8 解码；非法字节用替换符代替以便显示。
           timeout 是这里的“本机进程等待秒数”，和 invoke 脚本的毫秒预算不同。
        3. TimeoutExpired 转为 EdaCliError；OSError（例如权限、文件损坏）
           也转为 EdaCliError，并用 from error 保留原始原因。
        4. 退出码非零：优先取 stderr，若为空取 stdout，整理成单行错误。
        5. json.loads 解析 stdout；失败时保留已取得文本片段提示这是无效 JSON。
        6. 顶层必须是 dict（例如顶层 [] 也不接受）。
        7. ok 必须用 `is not True` 判断；返回 1 或字符串 "true" 都不算成功。
           如果失败，从 error、message、logs 中依次找可用于提示的细节。
        8. 成功时原样返回整个 dict，包含 value、logs、durationMs 等字段。

    可能抛出：
        EdaCliError: 上述任一环境、进程、JSON 或协议检查失败。

    后续修改：
        - 如果官方 CLI 命令名或 JSON 信封字段有变化，只改这一层的检查，
          并同步 update list_sessions/invoke 的单元测试与错误提示。
        - timeout 的单位是秒；调用 invoke 时传入的是已换算的
          timeout_ms / 1000.0 + 5.0，改超时策略时注意保持单位差别。
        - 不要在这里打印或判断业务内容：本函数只返回已经确认 ok 的 payload。
        - 不要把用户输入拼成 shell=True 的命令，也不要静默重试写操作。
    """
    command_label = "lceda-pro " + " ".join(arguments)

    # shutil.which 按当前进程的 PATH 查找可执行文件；找不到时返回 None。
    executable = shutil.which("lceda-pro")
    if executable is None:
        raise EdaCliError(
            "未找到官方 CLI：请确认已安装嘉立创 EDA 专业版，"
            "并确保 lceda-pro 已加入 PATH。"
        )

    try:
        completed = subprocess.run(
            [executable, *arguments],
            capture_output=True,       # 同时保留标准输出和标准错误，不刷到调用者终端
            text=True,                 # 以文本而不是原始 bytes 返回
            encoding="utf-8",          # 官方 JSON 为 UTF-8
            errors="replace",          # 意外乱码不直接导致解码异常
            timeout=timeout,
            check=False,               # 退出码由本函数自行检查，以给出更清楚的提示
        )
    except subprocess.TimeoutExpired as error:
        # from error 保留原始异常链，方便以后调试。
        raise EdaCliError(f"{command_label} 超过 {timeout:g} 秒未返回。") from error
    except OSError as error:
        # 例如找到路径但程序无法启动、权限不足等。
        raise EdaCliError(f"无法启动 {command_label}：{error}") from error

    if completed.returncode != 0:
        # 优先显示标准错误；没有时再回退到标准输出。
        detail = completed.stderr.strip() or completed.stdout.strip()
        if detail:
            detail = "：" + _shorten(detail)
        else:
            detail = "（没有错误输出）"
        raise EdaCliError(
            f"{command_label} 退出码为 {completed.returncode}{detail}"
        )

    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        # 官方 CLI 偶尔会返回空的文本；在提示里明确区分，方便排查环境问题。
        output = completed.stdout.strip() or "（空输出）"
        raise EdaCliError(
            f"{command_label} 的返回不是有效 JSON：{_shorten(output)}"
        ) from error

    if not isinstance(payload, dict):
        raise EdaCliError(
            f"{command_label} 的返回顶层应为 JSON 对象，"
            f"实际为 {type(payload).__name__}。"
        )

    # 注意用 is not True：1 在 Python 中虽然等于 True，但不应被当作成功标志。
    if payload.get("ok") is not True:
        detail = payload.get("error") or payload.get("message")
        if detail is None and payload.get("logs"):
            detail = payload.get("logs")
        suffix = f"：{_shorten(str(detail))}" if detail else ""
        raise EdaCliError(
            f"{command_label} 返回失败（ok={payload.get('ok')!r}）{suffix}"
        )

    return payload


def list_sessions(timeout: float = 15) -> list[dict[str, object]]:
    """查询官方 CLI 当前可见的 EDA 会话，并返回 value 列表。

    参数：
        timeout: 等待 `lceda-pro session list` 进程结束的秒数，默认 15。

    执行逻辑：
        1. 通过 _run_official_cli 执行 ["session", "list"]，得到已确认
           外层 ok=True 的完整 payload。
        2. 读取 payload["value"]，它必须是 list；否则抛 EdaCliError。
        3. 检查列表中的每个条目都是 dict，避免上游返回异常结构。
        4. 原样返回这个列表：每项通常有 sessionId、status、origin、mode、
           title、path 等。这里不筛选 alive/user，也不写死任何会话 ID，
           因为 ID 会随 EDA 重启改变，筛选策略属于 exporter._choose_user_session。

    返回：
        list[dict[str, object]]。没有打开会话时通常是空列表；是否会报错
        以及报什么错由上层决定（导出模块会提示用户先打开工程）。

    可能抛出：
        EdaCliError: 官方进程失败、value 不是列表或条目含非对象。

    后续修改：
        - 若官方新增会话字段，本函数一般无需改，直接原样传给上层。
        - 若官方把 value 的列表结构改成对象，要同时更新这里和
          exporter._choose_user_session 对会话条目的假设及相应测试。
        - 不要在此过滤或默认选第一个会话，以免上层误读另一个工程。
    """
    payload = _run_official_cli(["session", "list"], timeout=timeout)
    sessions = payload.get("value")

    if not isinstance(sessions, list):
        raise EdaCliError(
            "lceda-pro session list 返回的 value 应为列表，"
            f"实际为 {type(sessions).__name__}。"
        )
    if not all(isinstance(item, dict) for item in sessions):
        raise EdaCliError("lceda-pro session list 返回的 value 中含有非对象条目。")

    return sessions


def invoke(session_id: str, source: str, timeout_ms: int = 30000) -> object:
    """在指定 EDA 会话中执行一段官方 JavaScript 函数体并返回 value。

    参数：
        session_id: 由 list_sessions() 取得的会话编号，必须是当前存活会话的
            ID；不要写死，因为 EDA 重启后 ID 会变化。
        source: 官方 invoke 接受的 JavaScript 函数体文本。外层由官方 CLI
            包装为异步函数，因此可以使用 await；可以访问全局 eda 对象。
            source 的 return 值会进入官方 JSON 的 value。这里不验证脚本
            语法或业务含义，也不阻止调用写 API——是否只读由传入脚本决定。
        timeout_ms: 传给官方 --timeout 的毫秒预算，默认 30000；必须是
            1 到 86400000 之间的 int（bool 不算整数）。

    返回：
        官方响应中的 value，类型是 object，可能是 dict、list、数字等，
        取决于脚本 return 什么。注意：外层 ok=True 只表示官方 CLI 跑完
        了脚本，不表示脚本的业务目标成功；调用方必须检查 value 的内容
        （例如 exporter 检查 value["error"] 和文件完整性）。

    可能抛出：
        EdaCliError: 参数不合法、找不到官方 CLI、进程失败/超时、JSON
            信封异常（这些由 _run_official_cli 抛出），或响应缺少 value。

    执行逻辑（按顺序）：
        1. 检查 session_id 是非空字符串，source 不是纯空白，timeout_ms
           是合法整数毫秒。fail closed：参数有问题就不启动脚本。
        2. 用 tempfile.NamedTemporaryFile 创建 UTF-8、LF 换行的 .js 文件，
           写入 source；delete=False 让文件在 with 退出后仍可供子进程读取。
        3. 调用 _run_official_cli，传入 invoke、--session、--code-file、
           --timeout 参数。Python 等待子进程的时间是 timeout_ms/1000+5 秒，
           比官方脚本预算多 5 秒，好让官方先返回自己的超时错误 JSON。
        4. 无论 _run_official_cli 成功还是抛异常，finally 都删除临时脚本，
           防止在系统临时目录累积文件。FileNotFoundError 可忽略，因为
           其他清理程序可能已删掉它。
        5. 确认 payload 含 value 键（值可以是 None 等，但不能缺少）后返回。

    后续如何修改/扩展：
        - 普通调用者不要直接在这里追加业务判断；在本函数返回 value 后，
          由 exporter 等模块验证结构并抛出带业务语境的 EdaCliError。
        - 需要新增导出内容时，修改 exporter._EXPORT_SOURCE 这段 JS 让
          value 多带字段，再在 exporter 解码/验证；只有通信参数或官方
          invoke 接口本身变化时才改本函数。
        - 如果脚本可能返回很大的二进制数据，继续用 base64/分块等明确
          编码，并注意 JSON/命令行通道大小限制；本函数原样传递 value。
        - 不要把 source 抹掉换行或去注释成危险字符串；保持 UTF-8 和 LF
          可复现。临时文件只含本次调用脚本，不改工程目录，也不记录密钥。
        - 不要静默忽略 finally 清理失败以外的异常，也不要自动重试可能
          有副作用的未知脚本；只读导出可在上层明确决定重试策略。
    """
    if not isinstance(session_id, str) or not session_id.strip():
        raise EdaCliError("会话编号必须是非空字符串。")
    if not isinstance(source, str) or not source.strip():
        raise EdaCliError("要执行的官方脚本源码不能为空。")
    if (
        isinstance(timeout_ms, bool)
        or not isinstance(timeout_ms, int)
        or not 1 <= timeout_ms <= 86400000
    ):
        raise EdaCliError("timeout_ms 必须是 1 到 86400000 之间的整数毫秒数。")

    # Windows 命令行长度有限，把源码放进临时 UTF-8 文件，通过 --code-file 传给官方 CLI。
    # delete=False 是因为 Windows 下关闭文件后子进程才能按路径重新读取；
    # 无论调用成功还是抛错，都在 finally 中删除临时文件。
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        suffix=".js",
        delete=False,
        newline="\n",
    ) as temporary:
        temporary.write(source)
        code_path = Path(temporary.name)

    try:
        # 本机进程的等待时间比官方脚本预算多 5 秒，让官方 CLI 有机会
        # 先把自己的超时错误 JSON 返回，而不是被 Python 提前终止。
        payload = _run_official_cli(
            [
                "invoke",
                "--session",
                session_id,
                "--code-file",
                str(code_path),
                "--timeout",
                str(timeout_ms),
            ],
            timeout=timeout_ms / 1000.0 + 5.0,
        )
    finally:
        try:
            code_path.unlink()
        except FileNotFoundError:
            pass

    if "value" not in payload:
        raise EdaCliError("官方 CLI invoke 的返回缺少 value 字段。")
    return payload["value"]
