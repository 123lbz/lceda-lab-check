"""labcheck 的命令行入口：python -m labcheck <子命令> [参数]。

模块职责
--------
这个文件负责三件事：
1. 用 argparse 声明 labcheck 的 --version、--help、doctor、export 接口；
2. 根据用户选中的子命令调用对应的执行函数；
3. 把执行函数的布尔结果变成进程退出码：成功 0，失败 1。
具体官方 CLI 通信在 eda_cli.py；官方只读取数、验证与保存文件在 exporter.py；
按磁盘上的 .eprj3 路径创建隔离快照并调官方后台会话在 project_export.py。

当前支持的调用
--------------
python -m labcheck --version
    只打印固定版本 "labcheck 0.1.0" 并退出 0。
python -m labcheck doctor
    调用 run_doctor() 检查 Python、lceda-pro 及与 EDA 的连接等；不读工程。
python -m labcheck export --out <目录>
    旧模式：调用 run_export(output_dir)，经官方只读 API 导出当前已打开工程。
python -m labcheck export --out <目录> --project <工程目录或.eprj3文件>
    路径模式（推荐）：只读复制指定工程到临时快照，用独立官方后台会话
    导出原始网表 netlist.net、BOM（bom.csv）和来源清单 export.json。
    原始工程不被官方打开；取数完成或失败后只关闭本次创建的临时会话。

执行顺序
--------
import 标准库 → 构建 parser → 注册选项/子命令 → 文件末尾 parser.parse_args()
→ if/elif 按 args.command 分派 → run_doctor/run_export → sys.exit。
导入本模块本身不会自动执行检查；参数解析在文件末尾显式发生。

后续如何扩展
------------
- 要新增子命令：先在这里注册 subparser 和它自己的选项，再实现/导入
  对应执行函数；执行函数通常返回 bool，由文件末尾映射退出码。
- 要让 export 接收更多选项：在 export_parser.add_argument(...) 声明，
  解析后通过 args.xxx 传给 run_export，并更新其参数/提示/测试。
- 保持职责边界：命令行层只解析/分派和打印用户提示；不要把协议细节、
  base64 解码、文件写入或规则判定塞回本文件的 run_export。
- 修改 __version__ 时同步 parser 的 version 字符串与 README。
"""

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

# 注册 export 子命令：路径模式从磁盘工程只读导出；旧模式从当前 GUI 导出。
# --out 指定保存目录；它是必填项，避免用户不知道文件被写到了哪里。
# required=True：不写 --out 时 argparse 在真正执行前报错并退出 2。
# 这里 --out 是单次命令选项，不是全局配置；相对路径由 save_export
# 按运行命令时的当前目录解析，目录不存在时会自动创建。
export_parser = subparsers.add_parser(
    "export", help="只读导出 EDA 工程的原始网表和 BOM"
)
export_parser.add_argument(
    "--out", required=True, help="保存原始网表、BOM 和导出记录的目录"
)
export_parser.add_argument(
    "--project",
    help=(
        "要只读导出的 .eprj3 入口文件或包含唯一入口的文件夹；"
        "省略时保留旧模式，读取当前唯一已打开的 EDA 界面工程"
    ),
)

# 注册 inspect 子命令：它比 export 多走“解析与建模”一步，仍不判规则。
# --project 必填，避免 inspect 在“检查已有输出”与“检查实时工程”之间猜。
# --output 可选：不给时只在终端显示摘要，给了才额外保存完整 JSON 模型。
inspect_parser = subparsers.add_parser(
    "inspect",
    help="只读解析 .eprj3 工程，输出器件/网络/BOM 组成的结构化模型摘要",
)
inspect_parser.add_argument(
    "--project",
    required=True,
    help="要只读检查的 .eprj3 入口文件或包含唯一入口的文件夹",
)
inspect_parser.add_argument(
    "--output",
    help="可选：把完整的工程模型 JSON 保存到这个文件路径（已存在则覆盖）",
)

# 注册 check 子命令：先读规则表，再由官方 CLI 从磁盘工程取数并逐条判定。
# 三个路径都必填，避免从当前 GUI 猜工程或不知道输出写到了哪里。
check_parser = subparsers.add_parser(
    "check",
    help="读取 Excel 规则工作簿，只读核验 .eprj3 并输出每条规则的证据化结果",
)
check_parser.add_argument(
    "--workbook",
    required=True,
    help="规则工作簿 .xlsx（读取名为“自动规则”的工作表）",
)
check_parser.add_argument(
    "--project",
    required=True,
    help="要只读检查的 .eprj3 入口文件或包含唯一入口的文件夹",
)
check_parser.add_argument(
    "--out",
    required=True,
    help="保存 check.json 结构化检查结果的目录（不存在时创建）",
)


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


def run_export(output_dir, project_path=None):
    """执行 export 子命令：按指定路径或旧 GUI 模式取数，保存原始文件与来源记录。

    参数：
        output_dir: 来自 argparse 的 args.out，通常是字符串形式的目录路径；
            表示把导出文件写到哪里，可为相对路径；由 exporter.save_export
            统一转成 Path、递归创建目录，并在成功返回中给出解析后的绝对路径。
        project_path: 来自 argparse 的可选 args.project，None 表示保留旧模式；
            非 None 时是用户给的 .eprj3 入口文件或工程目录字符串，由
            project_export.export_project_snapshot 严格解析，绝不静默回退。

    返回：
        bool。取数和保存全部成功返回 True（入口映射为退出码 0）；
        发生预期的 EdaCliError 时打印 FAIL 并返回 False（入口映射为退出码 1）。

    异常处理：
        只捕获 EdaCliError。它覆盖路径无效、多入口歧义、临时复制失败、
        后台初始化/导航失败、旧模式的没有/多个用户会话、官方 CLI 找不到、
        超时、官方返回异常、脚本内 error、base64/大小校验失败、临时资源
        清理失败、输出目录或文件写入 OSError 等可解释的失败。程序自身如
        TypeError/NameError 不应被伪装为环境失败，会继续抛出供开发时修复。

    执行逻辑：
        1. 延迟导入：只有运行 export 时才加载 exporter/project_export 与
           eda_cli；doctor 不需要这些模块。两条导出路径捕获同一个 EdaCliError。
        2. 分派取数：
           · project_path is None（命令未给 --project）→ 旧兼容/调试模式，
             调用 export_current_project() 读取当前唯一用户 GUI 会话；
           · project_path is not None → 路径模式，调用
             export_project_snapshot(project_path)：解析入口→复制原工程为
             临时快照→官方 headless/offline 新会话→等待 ready→激活第一张
             原理图页→官方只读 API 导出并校验原始 bytes→finally 清理。
           两条路径都把原始 bytes 交给同一个 save_export，未给 --project
           且旧模式失败时不会尝试任何新路径；给了路径失败也不会退回 GUI。
        3. 调用 save_export(result, output_dir)：写 netlist.net、bom.csv 和
           export.json；路径模式还会带上 source.mode=diskSnapshot 与原入口。
        4. 取数或保存任一抛 EdaCliError → 打印一行“FAIL: ...”并返回 False，
           不会打印 PASS，也不会由本函数直接 sys.exit。
        5. 全部成功才打印：路径模式显示原始工程入口（证明取的是哪个磁盘
           工程的快照）；旧模式显示当前官方会话标题。随后两者都打印网表/
           BOM 字节数+SHA-256、输出目录与三个文件名并返回 True。

    输出与副作用：
        终端只输出上述 PASS/INFO（失败只输出 FAIL）；成功会创建 output_dir
        并写入三份文件，重复运行会覆盖同名文件。路径模式只把临时副本给
        官方打开，原始工程不在官方进程中打开；旧模式保持原行为。不自动
        提交 Git、不上传网络，也不生成最终规则反馈/班级汇总 Excel。

    后续修改：
        - 要新增导出参数（例如显式会话/格式/是否覆盖）：先在 export_parser
           添加选项，修改本函数签名接收必要的普通值，再在末尾分派处传参；
           保持“取数→保存→全部成功才打印 PASS”。模式分派只在本函数做。
        - 要改变输出文件名/格式：在 exporter.py 修改常量与保存/清单逻辑，
          同时更新这里 INFO 行的文件名；不要让终端提示和实际文件不一致。
        - 要输出更友好错误或日志：保持 FAIL 前缀和布尔返回约定；若要换
          退出码，需同步入口 sys.exit 及测试/README。
        - 不要在 run_export 中重复取数、解码或写文件逻辑；它只负责把两个
          exporter 步骤串起来并报告结果，方便以后单独测试各层。
    """
    # 延迟导入：仅在真正使用 export 时才加载取数模块，doctor 不依赖这部分逻辑。
    # project_export 也使用 eda_cli.EdaCliError，下面只捕获这一个业务异常类。
    from labcheck.exporter import EdaCliError, export_current_project, save_export
    from labcheck.project_export import export_project_snapshot

    # 把“取数并校验”与“保存并写清单”放在同一个 try 中：任何一步抛
    # EdaCliError 都走统一失败分支；不要在这里吞掉其他程序错误。
    try:
        # 第 1 步：显式给 --project 就严格走磁盘快照隔离模式；只有完全没有
        # 提供该选项（None）时才保留旧 GUI 模式。两种失败绝不互相回退。
        if project_path is None:
            result = export_current_project()
        else:
            result = export_project_snapshot(project_path)
        # 第 2 步：原样写原始 bytes 和 export.json 清单；成功后 saved 有绝对路径。
        saved = save_export(result, output_dir)
    except EdaCliError as error:
        # 可解释的环境/协议/IO失败：打印一行失败原因并返回 False；
        # 入口据此返回退出码 1。如果取数已失败，save_export 不会被调用。
        print(f"FAIL: {error}")
        return False

    # 只有前两步都成功才到这里：逐项打印可复核摘要。
    # 路径模式明确打印原入口；旧模式打印官方用户会话标题，不能混为一种来源。
    if project_path is None:
        print(f"PASS: 已从官方会话导出：{result['session']['title']}")
    else:
        print(f"PASS: 已从磁盘工程快照只读导出：{result['source']['projectPath']}")
    print(
        f"PASS: 网表 {result['netlist']['bytes']} 字节，"
        f"sha256={result['netlist']['sha256']}"
    )
    print(
        f"PASS: BOM {result['bom']['bytes']} 字节，"
        f"sha256={result['bom']['sha256']}"
    )
    # saved 中的目录是 resolve 后的绝对路径；提示固定文件名，与 exporter 一致。
    print(f"INFO: 已保存到 {saved['outputDir']}")
    print(f"INFO: 保存的文件：netlist.net、bom.csv、export.json")
    # 返回 True 由文件末尾入口转换为退出码 0。
    return True


def run_inspect(project_path, output_path=None):
    """运行 inspect：把参数原样交给 inspect_cmd，并保留其布尔返回约定。

    这里只延迟导入和转发，不重复实现导出、解析或建模逻辑。参数来自
    argparse 的普通字符串：project_path 对应必填 --project，output_path
    对应可选 --output（未给时为 None）。预期失败已在 inspect_cmd 内转成
    终端 FAIL 和 False，入口再映射成退出码 1；编程错误不会被吞掉。
    """
    from labcheck.inspect_cmd import run_inspect as inspect_project

    return inspect_project(project_path, output_path)


def run_check(workbook_path, project_path, output_dir):
    """运行 check：延迟导入并原样转发三个路径，保留布尔返回约定。

    工作簿可使用 component_required 和 pin_on_net；规则配置错误和运行
    错误在 check_cmd 内转成可读 FAIL；规则本身的 FAIL/UNVERIFIABLE 是
    正常报告内容，不使命令返回 False。入口再按 True/False 映射退出码 0/1。
    """
    from labcheck.check_cmd import run_check as check_project

    return check_project(workbook_path, project_path, output_dir)


#真正开始读取命令行参数。比如你运行：
args = parser.parse_args()
if args.command == "doctor":
    passed = run_doctor()
    sys.exit(0 if passed else 1)
elif args.command == "export":
    # args.out 是 export_parser 定义的 --out 值；run_export 返回 True/False，
    # 这里负责将布尔结果映射为进程退出码 0/1，方便脚本/测试判断是否成功。
    # args.project 为 None 时保持旧行为；非 None 时走磁盘快照隔离导出。
    exported = run_export(args.out, args.project)
    sys.exit(0 if exported else 1)
elif args.command == "inspect":
    # inspect 只从 --project 指定的磁盘工程快照取数，不读取当前 GUI。
    # 成功返回 True（退出码 0）；取数/解析/建模/保存任一步可解释失败为 1。
    inspected = run_inspect(args.project, args.output)
    sys.exit(0 if inspected else 1)
elif args.command == "check":
    # 成功生成报告返回 True（退出码 0），即使报告里含 FAIL/UNVERIFIABLE。
    # 工作簿/工程/依赖/写入等流程错误才返回 False（退出码 1）。
    checked = run_check(args.workbook, args.project, args.out)
    sys.exit(0 if checked else 1)
