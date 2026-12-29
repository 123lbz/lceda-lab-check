import argparse
import sys #取得解释器版本
import shutil #shutil.which() 会按照系统的 PATH 查找可执行程序。
import subprocess #Python 启动另一个外部程序，并等待它结束。
import json


# ======================================================================
# 一、命令行参数定义（argparse）
# ----------------------------------------------------------------------
# 这一部分只负责告诉程序：labcheck 如何解析命令行、有哪些可选参数
# 和子命令。它不会开始环境检查；真正的解析发生在文件末尾的
# parser.parse_args()，真正执行检查的是 run_doctor()。
# ======================================================================

# 创建 ArgumentParser 对象，后续的 --version、--help 和子命令都依附于它。
# prog：指定帮助信息里的程序名，这里固定显示为 labcheck。
# description：运行 --help 时显示在用法下面的中文项目介绍。
# argparse 会自动提供 -h / --help。
parser = argparse.ArgumentParser(
    prog="labcheck",
    description="面向嘉立创 EDA 工程的本地规则核验工具",
)

# 注册 --version 选项。
# 用户运行 `python -m labcheck --version` 时，argparse 会自动打印
# "labcheck 0.1.0" 并以退出码 0 结束，不会继续执行后面的检查逻辑。
# 注意：版本号在这里是固定的，以后发布新版本时应同步维护。
parser.add_argument("--version", action="version", version="labcheck 0.1.0")

# 创建子命令管理器：让 labcheck 可以根据第一个位置参数选择不同功能。
# dest="command" 表示把用户选中的子命令名保存到解析结果 args.command。
# 例如运行 `labcheck doctor`，后面 parse_args() 得到的 args.command 就是 "doctor"。
# 当前没有设置 required=True，所以一个子命令都不写时程序暂不提示错误。
subparsers = parser.add_subparsers(dest="command")

# 注册 doctor 子命令。
# help="检查本地运行环境" 会显示在 `labcheck --help` 的子命令列表里。
# doctor_parser 目前没有单独参数，保留它是为了以后给 doctor 增加选项；
# 这里只是声明子命令，不会立刻调用 run_doctor()。
# 实际分派在文件末尾：args.command == "doctor" 时才调用自检函数。
doctor_parser = subparsers.add_parser("doctor", help="检查本地运行环境")


def run_doctor():
    """检查 labcheck 运行所需的本地环境，并逐项输出检查结果。

        用途
        ----
        本函数是 `python -m labcheck doctor` 子命令的实际执行入口。
        它只检查 Python、嘉立创 EDA 官方 CLI 及其连接状态，
        不会读取、修改或核验任何 EDA 工程，也不会生成核验报告。

        执行流程（按顺序）
        ------------------
        1. 检查 Python 版本：
           要求 Python 3.10 或更高版本。版本过低时只将该项记为失败，
           仍会继续检查后面的环境，不会立即返回。

        2. 查找官方 CLI：
           使用 shutil.which("lceda-pro") 在当前系统 PATH 中查找程序。
           找不到时记为失败，跳过后续的 CLI 调用。

        3. 调用官方 doctor：
           执行 `[cli_path, "doctor"]`，设置 timeout=15，
           同时捕获 stdout 和 stderr，并按 UTF-8 解码 stdout。
           如果超过 15 秒未返回，或进程无法启动，立即报告失败并返回 False。

        4. 检查 CLI 调用结果：
           - 进程退出码不是 0：失败；
           - stdout 不是合法 JSON：失败；
           - JSON 顶层不是字典，或 ok 字段不严格等于 True：失败；
           - value 字段不是字典：失败。
           以上情况属于结果结构或官方调用层面的错误，会提前返回 False。

        5. 检查 value 中的三个状态字段：
           - connected：是否已经连接嘉立创 EDA；
           - versionMatch：官方 CLI 与 EDA 版本是否匹配；
           - resultChannel：结果通道是否可用。
           每个字段都必须严格等于 True 才记为 PASS。
           False、None、字段缺失或类型不符合，都不能算通过。
           这三项不会提前返回：某一项失败后仍会继续检查并打印其余项。

        返回值
        ------
        bool
            - 所有检查全部通过时返回 True；
            - 任一项失败或无法确认时返回 False。
        文件末尾的入口代码会把 True 转为进程退出码 0，False 转为退出码 1。

        输出与判定说明
        --------------
        - 本函数只向终端逐行打印 PASS、FAIL 和 INFO，没有返回值以外的结果对象，
          当前也不会把自检结果写入文件。
        - "PASS: lceda-pro doctor 正常返回" 仅表示官方进程退出码为 0。
          后面仍必须通过 JSON 解析和字段检查，不能把这一行当成最终通过。
        - 官方 JSON 顶层的 ok=True 只表示官方命令执行成功；
          是否真正可用必须继续看 connected、versionMatch、resultChannel。
        - bridgeVersion 仅作为 INFO 信息打印，当前不参与是否通过的判定。

        维护提示
        --------
        - 新增“可继续检查”的项目时，发现失败或无法确认应设置
          all_passed = False，不要直接忽略。
        - 遇到超时、无法启动、非法 JSON 等无法继续取得数据的错误，
          可以直接 return False，避免把缺失数据误判为通过。
        - 当前没有为官方自检设置自定义超时参数，15 秒为固定值；
          修改该值时，应同步修改超时提示文字，避免输出与实际行为不一致。
        - 后续编写自动测试时，可用模拟替换 shutil.which 和 subprocess.run，
          分别测试全部通过、未连接、版本不匹配、超时、非法 JSON 等分支。
        """
    all_passed = True
    if sys.version_info >= (3, 10):
        #当前 Python 的版本信息，major、minor、micro 分别是主版本号、次版本号、小版本号。
        print(f"PASS: Python {sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}")
    else:
        print("FAIL: Python 版本过低，需要 3.10 或更高版本")
        all_passed = False
    cli_path = shutil.which("lceda-pro")
    if cli_path:
        print(f"PASS: lceda-pro {cli_path}")

        try:
            result = subprocess.run(
                [cli_path, "doctor"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
            )
        except subprocess.TimeoutExpired:
            print("FAIL: lceda-pro doctor 超过 15 秒未返回")
            return False
        except OSError as error:
            print(f"FAIL: 无法启动 lceda-pro: {error}")
            return False

        print("退出码:", result.returncode)
        print("原始输出:", result.stdout)

        if result.returncode != 0:
            print("FAIL: lceda-pro doctor 返回了非零退出码")
            return False

        print("PASS: lceda-pro doctor 正常返回")

        try:
            report = json.loads(result.stdout)
        except json.JSONDecodeError:
            print("FAIL: lceda-pro doctor 返回的不是有效 JSON")
            return False

        if not isinstance(report, dict) or report.get("ok") is not True:
            print("FAIL: lceda-pro doctor 报告未成功")
            return False

        value = report.get("value")
        if not isinstance(value, dict):
            print("FAIL: lceda-pro doctor 返回结果缺少 value")
            return False

        print("已连接:", value.get("connected"))
        if value.get("connected") is True:
            print("PASS: 已连接嘉立创 EDA")
        else:
            print("FAIL: 未连接嘉立创 EDA")
            all_passed = False

        if value.get("versionMatch") is True:
            print("PASS: CLI 与 EDA 版本匹配")
        else:
            print("FAIL: 版本不匹配或无法判断")
            all_passed = False

        if value.get("resultChannel") is True:
            print("PASS: 结果通道可用")
        else:
            print("FAIL: 结果通道不可用或无法判断")
            all_passed = False

        print("INFO: 桥接版本:", value.get("bridgeVersion"))
    else:
        print("FAIL: 未找到 lceda-pro，请确认已安装并加入 PATH")
        all_passed = False
    return all_passed

#真正开始读取命令行参数。比如你运行：
args = parser.parse_args()
if args.command == "doctor":
    passed = run_doctor()
    sys.exit(0 if passed else 1)
