"""通过嘉立创 EDA 官方 lceda-pro CLI 执行只读查询。

这一层只负责三件事：
1. 找到官方 CLI；
2. 启动它、设置超时、检查退出码；
3. 检查 JSON 外层结构，并把有用的错误信息整理成 EdaCliError。

规则判定的业务逻辑不放在这里，方便后续单独测试和复用。
"""

import json
import shutil
import subprocess


class EdaCliError(RuntimeError):
    """官方 CLI 找不到、调用失败，或返回内容不符合约定。"""


def _shorten(text: str, limit: int = 300) -> str:
    """把多行错误输出压成一行并限制长度，避免刷屏，又保留排错线索。"""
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

    注意：会话 ID 可能随 EDA 重启而改变，调用者不应写死。
    没有打开 EDA 会话时通常会得到空列表；由上层决定如何提示用户。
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
