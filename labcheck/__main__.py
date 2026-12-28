import argparse
import sys #sys 是 Python 自带的系统模块，可以取得解释器版本
import shutil #shutil 也是 Python 自带模块，其中 shutil.which() 会按照系统的 PATH 查找可执行程序。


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
    if sys.version_info >= (3, 10):
        #当前 Python 的版本信息，major、minor、micro 分别是主版本号、次版本号、小版本号。
        print(f"PASS: Python {sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}")
    else:
        print("FAIL: Python 版本过低，需要 3.10 或更高版本")
    cli_path = shutil.which("lceda-pro")
    if cli_path:
        print(f"PASS: lceda-pro {cli_path}")
    else:
        print("FAIL: 未找到 lceda-pro，请确认已安装并加入 PATH")


#真正开始读取命令行参数。比如你运行：
args = parser.parse_args()
if args.command == "doctor":
    run_doctor()
