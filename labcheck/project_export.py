"""按磁盘上的 .eprj3 路径导出：只读原始工程，在隔离官方会话里取数。

这条路径和旧的 export_current_project（从当前 GUI 的唯一用户会话取数）
相互独立，但最终都交给 exporter.export_from_session 解码与校验：

    resolve_project_entry               找到 .eprj3 入口及工程根目录
      → _copy_project_to_snapshot       把整个工程根目录复制到临时快照
      → _open_isolated_project          官方 CLI 以 headless+offline 打开副本
      → _wait_for_project              轮询官方只读状态，等原理图页可用
      → _activate_first_schematic_page 打开并激活副本中的第一张原理图页
      → exporter.export_from_session   只用官方 API 取原始网表与 BOM
      → finally 关闭本次新建会话、删除临时副本

隔离承诺
--------
1. 路径模式绝不读取当前 GUI 正在显示的其他工程，也不向它发 invoke。
2. 官方 open 收到的是临时副本路径，不是用户原始路径；只读承诺因此
   不依赖官方 API 是否出错，不会修改磁盘上的原工程文件。
3. 只关闭本次 open 返回的 sessionId；调用前已存在的 GUI/CLI 会话不动。
4. 无界面后台启动使用 `--headless true --mode offline`；不要求用户先
   打开 EDA。若官方失败，就报错，绝不退回 GUI 会话假装成功。

已实测的边界
------------
2027-01-01 在官方 lceda-pro 4.1.140.8cc86230 的冷启动条件（没有存活
session）下，以本机真实单页工程测试通过。后台初始化阶段
`eda.dmt_Project.getCurrentProjectInfo()` 会阻塞很久，所以这里不使用它；
只用 getReadyState、getAllSchematicsInfo、getAllSchematicPagesInfo 判断。
多原理图/多页时当前只激活第一张可用原理图页，尚未把多页遍历作为验收项。
"""

from __future__ import annotations

from pathlib import Path
import shutil
import tempfile
import time

from . import eda_cli, exporter
from .eda_cli import EdaCliError


# 官方无界面会话里的只读状态查询源码。每个调用都单独 try/catch：初始化
# 未完成时某些 API 可能暂时 undefined，不能因一个探测调用让整个导出失败；
# 也不调用已证实会在冷启动/后台阶段长时间阻塞的 getCurrentProjectInfo。
_PROJECT_STATE_SOURCE = r"""
const out = {};
try {
  out.state = await eda.dmt_Project.getReadyState();
} catch (error) {
  out.stateError = String((error && (error.message || error)) || error);
}
try {
  const schematics = await eda.dmt_Schematic.getAllSchematicsInfo();
  out.schematics = Array.isArray(schematics) ? schematics.length : typeof schematics;
} catch (error) {
  out.schematicsError = String((error && (error.message || error)) || error);
}
try {
  const pages = await eda.dmt_Schematic.getAllSchematicPagesInfo();
  out.pages = Array.isArray(pages)
    ? pages.map((page) => ({ uuid: page.uuid, name: page.name }))
    : null;
} catch (error) {
  out.pagesError = String((error && (error.message || error)) || error);
}
return out;
"""


# 打开并激活第一张原理图页。getNetlistFile/getBomFile 是原理图制造数据 API：
# 只有在官方文档编辑器实际加载该页后才稳定可用。所有调用都是只读文档
# 导航（打开/激活/等待/查询状态），不修改原理图内容；操作对象仍是副本。
_NAVIGATE_FIRST_SCHEMATIC_SOURCE = r"""
const out = {};
try {
  const pages = await eda.dmt_Schematic.getAllSchematicPagesInfo();
  if (!Array.isArray(pages) || pages.length === 0) {
    throw new Error("没有找到可打开的原理图页面");
  }
  const page = pages[0];
  if (!page || typeof page.uuid !== "string" || !page.uuid) {
    throw new Error("第一张原理图页面缺少有效的 uuid");
  }
  out.page = { uuid: page.uuid, name: page.name };
  out.tabId = await eda.dmt_EditorControl.openDocument(page.uuid);
  if (!out.tabId) {
    throw new Error("官方 API 未返回文档标签编号");
  }
  out.active = await eda.dmt_EditorControl.activateDocument(out.tabId);
  out.docReady = await eda.dmt_EditorControl.waitForDocumentReady(out.tabId, 90000);
  out.docState = await eda.dmt_EditorControl.getDocumentReadyState(out.tabId);
} catch (error) {
  out.error = String((error && (error.stack || error.message)) || error);
}
return out;
"""


def resolve_project_entry(project_path: str | Path) -> tuple[Path, Path]:
    """把用户给的 --project 解析为绝对工程根目录和唯一的 .eprj3 入口文件。

    参数：
        project_path: 用户命令行传入的字符串或 Path。允许两种形式：
            ① 直接指向某个 .eprj3 入口文件；
            ② 指向一个工程文件夹，该文件夹下恰好有一个 .eprj3 文件。
            其他形式一律报可解释的 EdaCliError，不猜测目标。

    返回：
        (原工程根目录, 原工程入口文件)，两者都是 resolve 后的绝对 Path。
        给文件时根目录是该文件的父目录；给目录时根目录就是该目录。
        后续复制的是整个根目录，因为 .eprj3 是工程归档/索引，需要同目录
        的 sch/、pcb/ 等配套文件一起进入快照。

    校验顺序：
        1. 空字符串拒绝；Path(...).expanduser().resolve(strict=True) 找不到
           时转成提示“工程路径不存在”的 EdaCliError；
        2. 是普通文件：后缀必须为 .eprj3（不区分大小写）；
        3. 是目录：只看该目录的直接子文件，筛选后缀 .eprj3；0 个报错，
           多于 1 个要求用户明确指定入口文件，恰好 1 个才返回；
        4. 既不是文件也不是目录：报错。函数只读路径元数据，不写磁盘。
    """
    if isinstance(project_path, str) and not project_path.strip():
        raise EdaCliError("工程路径不能为空。")

    try:
        candidate = Path(project_path).expanduser().resolve(strict=True)
    except (OSError, RuntimeError) as error:
        raise EdaCliError(f"找不到工程路径：{project_path}（{error}）") from error

    if candidate.is_file():
        if candidate.suffix.lower() != ".eprj3":
            raise EdaCliError(
                f"工程入口必须是 .eprj3 文件：{candidate}"
            )
        return candidate.parent, candidate

    if candidate.is_dir():
        try:
            entries = sorted(
                (
                    item
                    for item in candidate.iterdir()
                    if item.is_file() and item.suffix.lower() == ".eprj3"
                ),
                key=lambda item: item.name.lower(),
            )
        except OSError as error:
            raise EdaCliError(f"无法读取工程目录 {candidate}：{error}") from error
        if not entries:
            raise EdaCliError(f"工程目录中没有找到 .eprj3 入口文件：{candidate}")
        if len(entries) > 1:
            names = "、".join(item.name for item in entries)
            raise EdaCliError(
                f"工程目录中有 {len(entries)} 个 .eprj3 入口文件（{names}），"
                "请直接用 --project 指定其中一个入口文件。"
            )
        return candidate, entries[0]

    raise EdaCliError(f"工程路径既不是文件也不是文件夹：{candidate}")


def _copy_project_to_snapshot(original_root: Path) -> tuple[Path, Path]:
    """把原工程根目录完整复制到新的系统临时目录，返回临时父目录与副本根。

    参数：
        original_root: resolve_project_entry 返回的原始工程根目录 Path。

    返回：
        (temp_parent, snapshot_root)。temp_parent 是本次唯一新建的临时
        目录，snapshot_root 是其中的工程副本。调用方必须在 finally 中
        移除 temp_parent；本函数只负责创建和复制，不关闭会话。

    执行逻辑：
        1. tempfile.mkdtemp(prefix="labcheck-export-") 创建不可预测的新目录，
           不与用户工程混在一起；创建失败（权限/磁盘）转成 EdaCliError。
        2. shutil.copytree 把整个工程复制到 temp_parent/原目录名；.eprj3
           依赖同目录的其它工程文件，所以不能只复制入口这一个文件。
        3. 复制失败时先尽力删除本次临时目录，再抛 EdaCliError 提示检查
           工程是否被占用/读权限；不会退回原路径给官方操作。

    可能的边界：
        · 此处只做文件系统复制，不修改原文件，也不读取/解析工程内容；
        · 原目录内的符号链接等由 shutil.copytree 的默认行为处理；文件被
          其它程序独占锁定时复制会报 OSError，需要用户保存/关闭后重试。
    """
    try:
        temp_parent = Path(tempfile.mkdtemp(prefix="labcheck-export-"))
    except OSError as error:
        raise EdaCliError(f"无法创建临时快照目录：{error}") from error

    snapshot_root = temp_parent / original_root.name
    try:
        shutil.copytree(original_root, snapshot_root)
    except OSError as error:
        shutil.rmtree(temp_parent, ignore_errors=True)
        raise EdaCliError(
            f"无法把工程复制为临时快照 {original_root}：{error}。"
            "请确认工程文件可读，必要时先在 EDA 中保存并关闭占用它的程序。"
        ) from error
    return temp_parent, snapshot_root


def _open_isolated_project(
    snapshot_entry: Path, *, open_timeout: float = 90.0
) -> tuple[str, dict[str, object]]:
    """让官方 CLI 以无界面离线模式打开临时副本，返回本次专属会话和值。

    参数：
        snapshot_entry: 临时副本内 .eprj3 入口文件的绝对路径；绝不会是
            用户原工程路径，避免官方启动/自动保存等副作用落到原件。
        open_timeout: 等待官方 `lceda-pro open` 进程返回的秒数，默认 90；
            这是本机等待预算，不是导出脚本毫秒预算。

    返回：
        (session_id, open_value)。session_id 非空字符串，open_value 是官方
        open 返回的 value 字典（包含 path/headless/mode 等可追溯字段）。

    执行逻辑：
        1. 调用通信层共享的官方执行函数，参数列表固定为：
           open --path <副本入口> --headless true --mode offline。
           headless 保证没有窗口/不抢焦点；offline 避免联网；路径作为独立
           参数传递，支持中文或空格而不需手工加引号。
        2. 外层 ok=True 后仍检查 value 是 dict 且 sessionId 是非空字符串；
           不符合就抛 EdaCliError，不把未知会话交给 invoke。
        3. 本函数不关闭会话，也不判断是否已有其它 GUI 会话；只创建新的
           后台会话并返回其编号，清理由 export_project_snapshot 的 finally
           仅针对这个编号执行。
    """
    command = [
        "open",
        "--path",
        str(snapshot_entry),
        "--headless",
        "true",
        "--mode",
        "offline",
    ]
    opened = eda_cli._run_official_cli(command, timeout=open_timeout)
    value = opened.get("value")
    if not isinstance(value, dict):
        raise EdaCliError(
            f"官方 open 返回的 value 应为对象，实际为 {type(value).__name__}。"
        )
    session_id = value.get("sessionId")
    if not isinstance(session_id, str) or not session_id.strip():
        raise EdaCliError("官方 open 成功返回但缺少有效的 sessionId。")
    return session_id, value


def _is_project_ready(state: object) -> bool:
    """判断一次只读状态查询的结果是否达到“可激活并导出原理图”的条件。

    参数：
        state: invoke 返回的任意 JSON 值，正常应是 _PROJECT_STATE_SOURCE
            生成的字典。

    返回：
        bool。只有同时满足以下三项才为 True，其他一律 False：
        1. state 是 dict 且 state.get("state") == "ready"；
        2. schematics 是不为 bool 的整数且大于 0；
        3. pages 是非空 list（页面对象的具体字段由下一步导航再校验）。

    设计原因：
        后台初始化会经历 notLoaded/loading/ready，接口暂时返回 string
        "undefined"/None 都只是“还没好”，不能误判成功；本函数纯判断、
        不调用官方、不改状态，可单独用字典测试所有边界。
    """
    if not isinstance(state, dict) or state.get("state") != "ready":
        return False
    schematics = state.get("schematics")
    if isinstance(schematics, bool) or not isinstance(schematics, int):
        return False
    pages = state.get("pages")
    return schematics > 0 and isinstance(pages, list) and len(pages) > 0


def _wait_for_project(
    session_id: str,
    *,
    ready_timeout: float = 120.0,
    poll_interval: float = 1.0,
) -> dict[str, object]:
    """在后台官方会话中轮询只读状态，直到工程和原理图页准备完成。

    参数：
        session_id: 刚由 _open_isolated_project 创建的后台会话 ID。
        ready_timeout: 从本函数开始等待初始化的总秒数，默认 120；是总预算，
            不是单次 invoke 的超时。
        poll_interval: 两次状态查询之间的等待秒数，默认 1；测试可传更小值。

    返回：
        通过 _is_project_ready 检查的原始状态字典，至少含 state="ready"、
        schematics 数量、pages 列表，供调试/记录；调用方不必依赖额外字段。

    执行逻辑：
        1. 记录 time.monotonic() 截止时间 deadline；
        2. 循环调用 eda_cli.invoke(session_id, _PROJECT_STATE_SOURCE,
           timeout_ms=15000)；每次查询都独立设较短预算，避免某次异常拖死。
        3. 若本次 invoke 抛 EdaCliError（例如初始化中暂不可用/一次超时），
           记住最后错误继续等到总预算；若 value.state == "failed" 则立即
           报错，不把失败的工程当成功；
        4. 若 _is_project_ready(state) 为 True 立即返回；否则等到下一次
           间隔。超过总预算抛 EdaCliError，附最后状态或错误摘要，绝不猜。
    """
    deadline = time.monotonic() + ready_timeout
    last_state: object = None
    last_error: str | None = None

    while True:
        try:
            state = eda_cli.invoke(
                session_id, _PROJECT_STATE_SOURCE, timeout_ms=15000
            )
        except EdaCliError as error:
            last_error = str(error)
        else:
            last_state = state
            if _is_project_ready(state):
                return state  # type: ignore[return-value]
            if isinstance(state, dict) and state.get("state") == "failed":
                detail = " ".join(str(state).split())[:300]
                raise EdaCliError(f"官方后台工程初始化失败：{detail}")

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            detail = last_error or repr(last_state)
            detail = " ".join(detail.split())[:300]
            raise EdaCliError(
                f"等待后台工程初始化超过 {ready_timeout:g} 秒；最后状态：{detail}"
            )
        time.sleep(min(poll_interval, remaining))


def _activate_first_schematic_page(
    session_id: str, *, navigation_timeout_ms: int = 110000
) -> dict[str, object]:
    """在后台会话里打开、激活并等待第一张原理图页，确认文档确实就绪。

    参数：
        session_id: 已创建并初始化好的隔离后台会话 ID。
        navigation_timeout_ms: 传给官方 invoke 的毫秒预算，默认 110000。
            内嵌 JS 的 waitForDocumentReady 最多等待 90000ms，外层 Python
            还会由 invoke 额外多留 5 秒，故默认预算留有超过 20 秒余量。

    返回：
        官方脚本返回值（含 page/tabId/active/docReady/docState），只有
        docReady 严格为 True 才返回；否则抛 EdaCliError。

    执行逻辑：
        1. invoke 执行 _NAVIGATE_FIRST_SCHEMATIC_SOURCE，只对临时副本
           中的第一张原理图页做官方文档导航；
        2. value 不是 dict 或带非空 error → 抛带短错误文本的 EdaCliError；
        3. value.get("docReady") is not True → 说明等待窗口内页面未就绪，
           抛错终止本次导出；绝不在未就绪文档上直接调制造数据 API；
        4. 成功原样返回字典供上层记录/测试，不重新读取任何文件。
    """
    value = eda_cli.invoke(
        session_id,
        _NAVIGATE_FIRST_SCHEMATIC_SOURCE,
        timeout_ms=navigation_timeout_ms,
    )
    if not isinstance(value, dict):
        raise EdaCliError(
            f"打开原理图页的脚本应返回对象，实际为 {type(value).__name__}。"
        )
    if value.get("error"):
        detail = " ".join(str(value["error"]).split())[:500]
        raise EdaCliError(f"打开或等待原理图页面失败：{detail}")
    if value.get("docReady") is not True:
        detail = " ".join(str(value).split())[:400]
        raise EdaCliError(f"原理图页面在等待窗口内未就绪：{detail}")
    return value


def _close_isolated_project(session_id: str, *, timeout: float = 30.0) -> None:
    """只关闭本次创建的隔离后台会话，并确认官方报告其状态为 closed。

    参数：
        session_id: _open_isolated_project 返回的本次专属编号；调用方必须
            只在成功创建后才传这里，绝不能把已有 GUI 会话编号带进来。
        timeout: 等待官方 close 命令结束的秒数，默认 30。

    返回：
        无。官方 value.status == "closed" 才算成功；否则抛 EdaCliError。

    执行逻辑：
        调用官方 `session close --session <id> --destroy true`（与冷启动
        探针实测一致），检查 value 是 dict 且 status == "closed"。本函数
        不直接杀 OS 进程，避免误伤其它 EDA 窗口；若取消失败，由上层在
        清理报告中说明，不悄悄假装会话已退出。
    """
    payload = eda_cli._run_official_cli(
        ["session", "close", "--session", session_id, "--destroy", "true"],
        timeout=timeout,
    )
    value = payload.get("value")
    if not isinstance(value, dict) or value.get("status") != "closed":
        raise EdaCliError(
            f"关闭临时会话 {session_id} 后，官方未确认 closed：{value!r}"
        )


def _remove_snapshot_tree(
    temp_parent: Path, *, attempts: int = 10, delay: float = 0.5
) -> None:
    """尽力删除本次临时快照，仅在多次重试仍被占用时抛出可解释错误。

    参数：
        temp_parent: _copy_project_to_snapshot 创建的临时父目录。
        attempts: 最多尝试次数，默认 10（含第一次）；必须是正整数。
        delay: 每次失败后等待秒数，默认 0.5。Windows 上官方关闭会话后
            文件句柄可能晚一个瞬间释放，因此做少量有界重试而非无限等待。

    返回：
        无。目录已不存在或某次 shutil.rmtree 成功即返回。

    可能抛出：
        EdaCliError: 重试用尽仍 OSError，保留最后一次错误信息。仅清理本次
        新建的 temp_parent，绝不删除用户原工程。
    """
    last_error: OSError | None = None
    for attempt in range(max(1, attempts)):
        try:
            shutil.rmtree(temp_parent)
            return
        except FileNotFoundError:
            return
        except OSError as error:
            last_error = error
            if attempt + 1 < max(1, attempts):
                time.sleep(delay)
    raise EdaCliError(f"无法清理临时快照 {temp_parent}：{last_error}")


def export_project_snapshot(
    project_path: str | Path,
    *,
    timeout_ms: int = 30000,
    ready_timeout: float = 120.0,
    open_timeout: float = 90.0,
    poll_interval: float = 1.0,
) -> dict[str, object]:
    """按路径只读导出：复制磁盘工程→隔离官方后台会话→取数→确定性清理。

    参数：
        project_path: 工程目录或 .eprj3 入口文件路径，见 resolve_project_entry。
        timeout_ms: export_from_session 的官方导出脚本预算，默认 30000。
        ready_timeout: 等待后台工程初始化完成的总秒数，默认 120。
        open_timeout: 等待官方 open 返回的秒数，默认 90。
        poll_interval: 初始化轮询间隔秒数，默认 1；测试可缩短。

    返回：
        exporter.export_from_session 的结果（session/netlist/bom），另加
        source={"mode": "diskSnapshot", "projectPath": 原入口绝对路径}。
        原始网表/BOM 仍是校验后的 bytes；不在此写输出文件。调用方随后用
        save_export 写盘；save_export 会把 source 一并记入 export.json。

    执行顺序：
        1. 解析并校验路径；完整复制工程到独立临时目录。
        2. 官方 open 临时副本入口（headless+offline），取得本次新 sessionId。
        3. 轮询只读状态直到 ready 且存在原理图页。
        4. 打开/激活/等待第一张原理图页。
        5. 复用 exporter.export_from_session 调用官方只读网表/BOM API 并
           逐字节校验解码；附加原始工程路径来源。
       finally：
        6. 只要拿到本次 sessionId，就单独 close 它；无论导出成败都尝试
           有界重试删除临时目录。清理失败且此前无主错误时抛清理错误，
           不把残留临时会话/目录悄悄当全成功；主流程已有错误时保留主错误。

    失败语义：
        路径无效、复制 IO、官方 open/invoke/状态/导航/解码/清理任一失败
        都转为 EdaCliError，由 CLI 打印 FAIL 并退出非零。没有自动回退到
        当前 GUI 会话；已有 GUI/CLI 会话不读取、不关闭。
    """
    original_root, original_entry = resolve_project_entry(project_path)
    temp_parent, snapshot_root = _copy_project_to_snapshot(original_root)
    snapshot_entry = snapshot_root / original_entry.relative_to(original_root)

    session_id: str | None = None
    primary_error: BaseException | None = None
    cleanup_errors: list[str] = []
    try:
        session_id, opened_value = _open_isolated_project(
            snapshot_entry, open_timeout=open_timeout
        )
        _wait_for_project(
            session_id,
            ready_timeout=ready_timeout,
            poll_interval=poll_interval,
        )
        _activate_first_schematic_page(session_id)
        title = opened_value.get("title")
        result = exporter.export_from_session(
            session_id,
            title if isinstance(title, str) else "",
            timeout_ms=timeout_ms,
        )
        result["source"] = {
            "mode": "diskSnapshot",
            "projectPath": str(original_entry),
        }
        return result
    except BaseException as error:
        # 记住主错误只为 finally 判断优先级，不在这里吞掉/改写原异常。
        primary_error = error
        raise
    finally:
        # 只关闭我们这次 open 确认返回的编号；绝不接触调用前的既有会话。
        if session_id is not None:
            try:
                _close_isolated_project(session_id)
            except EdaCliError as error:
                cleanup_errors.append(f"关闭临时会话失败：{error}")
        try:
            _remove_snapshot_tree(temp_parent)
        except EdaCliError as error:
            cleanup_errors.append(str(error))
        # 在 finally 里只有主流程原本要成功时才把清理失败升级为失败；
        # 若主流程已异常，保留原始原因，清理信息不覆盖它。
        if cleanup_errors and primary_error is None:
            raise EdaCliError("导出完成但临时资源清理失败：" + "；".join(cleanup_errors))
