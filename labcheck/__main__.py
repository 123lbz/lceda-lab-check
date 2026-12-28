import argparse
import sys #sys 是 Python 自带的系统模块，可以取得解释器版本
import shutil #shutil 也是 Python 自带模块，其中 shutil.which() 会按照系统的 PATH 查找可执行程序。
import subprocess #subprocess 是 Python 自带的标准库，作用是：让 Python 启动另一个外部程序，并等待它结束。
import json


#创建一个参数解析器对象，并把它保存在变量 parser 中。后面需要通过 parser 添加参数、解析命令行。
parser = argparse.ArgumentParser(
    prog="labcheck",#指定帮助信息中显示的程序名。没有它时，帮助里可能显示成脚本名；有了它，帮助会更明确地显示 labcheck
    description="面向嘉立创 EDA 工程的本地规则核验工具",#设置描述文字。运行 --help 时，这段中文会显示在 usage: labcheck [-h] 下面。
)

#给解析器新增一个版本命令的参数
parser.add_argument("--version", action="version", version="labcheck 0.1.0")

subparsers = parser.add_subparsers(dest="command")#让 parser 支持子命令，并把用户选择的子命令名字存到 args.command。
doctor_parser = subparsers.add_parser("doctor", help="检查本地运行环境")#注册一个名为 doctor 的子命令；以后可以继续给它单独加参数。

def run_doctor():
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
