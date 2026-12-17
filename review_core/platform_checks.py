"""Check callback contracts, initialization order and platform-specific evidence."""

import ast
import re

from .evidence import changes
from .language_checks import start, val


def signature(lines, n):
    """Compare multiline callbacks only within a function header."""
    scope = []
    for row in reversed(lines[max(0, n - 12) : n]):
        if not row.strip() or row.strip().startswith("//"):
            continue
        if "{" in row or "}" in row:
            break
        scope.append(row.replace("@Sendable", ""))
        if re.match(
            r"\s*(?:(?:private|internal|public|open|override)\s+)*func \w+\(", row
        ):
            return re.sub(r"\s+", " ", " ".join(reversed(scope))).strip()
    return None


def callback_contracts(units):
    index = {}
    for p, u in units.items():
        if not p.endswith(".swift") or "@Sendable" not in u.text:
            continue
        lines = u.text.split("\n")
        for n, row in enumerate(lines, 1):
            if "@Sendable" in row and "@escaping" in row and "->" in row:
                key = signature(lines, n)
                if key:
                    index.setdefault(key, set()).add(p)
    return index


def swift(u, f, contracts):
    lines = u.text.split("\n")
    for block in changes(f):
        old = {
            re.sub(r"\s+", " ", s.replace("@Sendable", "").strip())
            for _, s in block.old
            if "@Sendable" in s and "->" in s
        }
        for n, s in block.new:
            if (
                "@Sendable" not in s
                and "@escaping" in s
                and contracts.get(signature(lines, n), set()) - {u.path}
                and re.sub(r"\s+", " ", s.strip()) in old
            ):
                yield (
                    "opt.swift.sendable",
                    n,
                    "功能",
                    "同次改动中另一个相同签名仍有 @Sendable，这里却把它移除。请对照目标 SDK 的协议声明和其他实现，确认回调是否仍需跨并发域传递。若协议要求该约束，请保留它并用严格并发检查编译。",
                )
        for _, prior in block.old:
            previous = re.fullmatch(
                r"\s*(.+)\.press\(forDuration:\s*(\d+(?:\.\d+)?)\)\s*", prior
            )
            if not previous:
                continue
            for n, s in block.new:
                now = re.match(
                    r"\s*(.+)\.pressWithRetry\(duration:\s*(\d+(?:\.\d+)?),\s*element:",
                    s,
                )
                if (
                    now
                    and previous[1] == now[1]
                    and 0 < float(now[2]) <= float(previous[2]) / 2
                ):
                    yield (
                        "opt.swift.press_time",
                        n,
                        "功能",
                        f"长按从 {previous[2]} 秒缩至 {now[2]} 秒。若触发菜单所需的持续时间更长，重试多次也不能替代一次足够长的按压。请验证菜单出现的时序，保留原时长作为对照。",
                    )
    added_versions = {}
    for n, s in u.edits.items():
        if m := re.search(
            r"\b(?:let|var) (\w+?)V([2-9]\d*)\s*=\s*(?:NS|MZ)LocalizedString\(", s
        ):
            added_versions[m[1]] = m[1] + "V" + m[2]
    for n, s in u.edits.items():
        row = s.strip()
        if m := re.match(r"(\w+):\s*@escaping\s+@MainActor\b.*->", row):
            cb = m[1]
            area = "\n".join(lines[n : n + 30])
            queue = re.match(r"\s*\)\s*\{\s*([\w.]+)\.async\s*\{", area)
            header = "\n".join(lines[max(0, n - 11) : n])
            caller = re.search(r"func (\w+)\([^{}]*$", header)
            if (
                queue
                and caller
                and queue[1] not in {"DispatchQueue.main", "mainQueue"}
                and re.search(
                    r"\b"
                    + caller[1]
                    + r"\(\s*[^;{}]{0,500}?\b"
                    + re.escape(queue[1])
                    + r":\s*(?:self\.)?(?:userInitiated|background|utility|worker)Queue\b",
                    u.text,
                )
            ):
                for j in range(n, min(n + 22, len(lines))):
                    if j + 1 not in u.edits or not lines[j].strip().startswith(
                        cb + "("
                    ):
                        continue
                    block = "\n".join(lines[n:j])
                    following = "\n".join(lines[j + 1 : j + 12])
                    if not re.search(r"else\s*\{\s*$", block) or re.search(
                        r"ensureMainThread|MainActor|DispatchQueue\.main", block
                    ):
                        continue
                    if re.search(
                        r"(?:ensureMainThread|DispatchQueue\.main\.async)\s*\{\s*"
                        + cb
                        + r"\(",
                        following,
                    ):
                        yield (
                            "swift.callback_actor",
                            j + 1,
                            "功能",
                            f"{cb} 声明为 @MainActor。成功路径切回主线程，失败路径却直接在 {queue[1]}.async 内调用，而调用方传入了后台队列。请让两条路径都切回主执行器，并验证只回调一次。",
                        )
                        break
        if m := re.match(r"return String\(format:\s*\w+\.(\w+),", row):
            if m[1] in added_versions and re.search(
                r"\blet " + m[1] + r"\s*=\s*(?:NS|MZ)LocalizedString\(", u.text
            ):
                v = added_versions[m[1]]
                if len(re.findall(r"\b" + v + r"\b", u.text)) == 1:
                    yield (
                        "opt.swift.translation_version",
                        n,
                        "功能",
                        f"本次新增了 {v}，格式化函数仍读取旧的 {m[1]}，新文案在本文件中没有引用。请核对目标界面是否应使用新版，并核对占位符。",
                    )
        if (
            re.match(
                r"springboard\.buttons\[.+\]\.tapIfExists\(timeout:\s*0\.\d+\)", row
            )
            and "wait" in "\n".join(lines[n : n + 4]).lower()
        ):
            yield (
                "opt.swift.system_dialog",
                n,
                "功能",
                "系统弹窗可能在不足一秒的查找期限之后才出现。可选点击会跳过，后续等待则可能被弹窗阻塞。请使用项目的弹窗等待时限，并覆盖已授权和首次授权。",
            )
        if "ios11" in u.rules and re.fullmatch(r"(class|struct|enum)\s+\w+\s*\{", row):
            block = "\n".join(lines[n : n + 14])
            if re.search(r"\bpublic static let\s+\w+", block) and re.match(
                r"\s*public static let ", block
            ):
                yield (
                    "opt.swift.enclosing_access",
                    n,
                    "格式",
                    "外层类型采用默认 internal 访问级别，即使内部静态成员写了 public，模块外也无法通过该类型访问。请根据 API 的预期范围统一声明访问级别。",
                )
            elif (
                re.search(r"static let shared\s*=", block)
                and "private init()" in block
                and re.search(r"(?m)^\s*func \w+", block)
                and re.match(r"\s*static let shared\s*=", block)
            ):
                yield (
                    "swift.singleton_access",
                    n,
                    "格式",
                    "这个单例限制了构造器，但共享实例和方法仍依赖默认可见性。项目要求显式声明属性和方法的访问范围，请分别标明 internal、private 或 public。",
                )
    if "ios11" in u.rules and "@MainActor" in u.text:
        for t in u.tree.named_children:
            if t.type != "property_declaration" or start(t) not in u.edits:
                continue
            m = re.match(r"@MainActor\s+(let|var)\s+(\w+)", val(t))
            if m:
                yield (
                    "swift.global_" + m[1],
                    start(t),
                    "格式",
                    f"文件顶层的 {m[1]} 声明只标了 @MainActor，仍使用默认访问级别。请按项目约定显式限定作用域，仅供本文件使用时可加 private。",
                )


def csharp(u):
    lines = u.text.split("\n")
    for n, s in u.edits.items():
        row = s.strip()
        if "cs2" in u.rules and (m := re.fullmatch(r"namespace\s+([\w.]+)", row)):
            if (
                re.search(r"(?m)^namespace\s+" + re.escape(m[1]) + r";\s*$", u.old)
                and len(re.findall(r"(?m)^\s*namespace\s+", u.text)) == 1
                and re.match(r"\s*\{", "\n".join(lines[n : n + 2]))
            ):
                yield (
                    "cs.namespace_change",
                    n,
                    "格式",
                    "这里把原有的文件作用域 namespace 改回了块级声明。当前文件只有一个命名空间，按项目规范请保留原有分号形式。",
                )
        if m := re.fullmatch(r"if\s*\((\w+)\s*!=\s*(_\w+)\)", row):
            value, prev = m.groups()
            area = "\n".join(lines[n : n + 12])
            diff = re.search(
                r"var (\w+)\s*=\s*[\w.]+\("
                + value
                + r"\);\s*(_\w+)\s*=\s*\1;\s*\w+\.Render\((\w+)\);\s*"
                + prev
                + r"\s*=\s*"
                + value
                + ";",
                area,
            )
            if (
                diff
                and re.search(r"Expression<[^;\n]+[?]?\s+" + prev + r";", u.text)
                and re.search(
                    r"void "
                    + diff[3]
                    + r"\([^{]+\{\s*\w+\.AddContent\(\d+,\s*"
                    + diff[2]
                    + r"\);\s*\}",
                    u.text,
                )
            ):
                yield (
                    "opt.cs.render_change",
                    n,
                    "功能",
                    f"只比较表达式 {value} 的引用。父组件每次重建等价表达式时，即使唯一显示的 {diff[2]} 不变也会触发 Render。请保留首次渲染，并在后续比较显示值后再刷新。",
                )


def android(u, handlers):
    lines = u.text.split("\n")
    for n, s in u.edits.items():
        if (
            re.fullmatch(
                r"\s*override val handleBackNavigation:\s*Boolean\s*=\s*true\s*", s
            )
            and handlers
        ):
            yield (
                "opt.android.back",
                n,
                "功能",
                "此处启用框架返回导航，同一项目的改动又注册了已启用的 OnBackPressedCallback。请核实回退分发顺序，在无监听和有监听时分别验证一次按键只处理一次。",
            )
        if (
            s.strip() == "activity.finish()"
            and n < len(lines)
            and lines[n].strip() == "invoke.resolve()"
            and re.search(
                r"@Command\s+fun \w+\(invoke:\s*Invoke\)\s*\{\s*$",
                "\n".join(lines[max(0, n - 5) : n - 1]),
            )
        ):
            yield (
                "opt.android.finish",
                n,
                "功能",
                "命令先请求结束 Activity，再向调用端返回成功。如果宿主退出时销毁消息桥，结果可能无法送达。建议先确认回执，再请求结束，并测试关闭过程中调用端能否收到结果。",
            )


def startup(u):
    if "asyncio.Semaphore(" not in u.text:
        return
    try:
        root = ast.parse(u.text)
    except (ValueError, SyntaxError, RecursionError):
        return
    for fn in ast.walk(root):
        if not isinstance(fn, ast.AsyncFunctionDef):
            continue
        names = set()
        clients = []
        for t in fn.body:
            if isinstance(t, ast.Global):
                names.update(t.names)
            if (
                not isinstance(t, ast.Assign)
                or len(t.targets) != 1
                or not isinstance(t.targets[0], ast.Name)
            ):
                continue
            name = t.targets[0].id
            if name not in names:
                continue
            if (
                isinstance(t.value, ast.Await)
                and isinstance(t.value.value, ast.Call)
                and isinstance(t.value.value.func, ast.Attribute)
                and t.value.value.func.attr == "__aenter__"
            ):
                clients.append(name)
            if (
                clients
                and t.lineno in u.edits
                and isinstance(t.value, ast.Call)
                and ast.unparse(t.value.func) == "asyncio.Semaphore"
                and re.search(r"\basync with " + name + r"\b", u.text)
                and re.search(r"if " + name + r" is None:\s+raise ", u.text)
            ):
                yield (
                    "opt.py.startup",
                    t.lineno,
                    "功能",
                    f"启动函数先等待并写入全局 {clients[0]}，随后才初始化 {name}。若启动中途有任务访问该信号量，会触发已有的未初始化异常。请确认事件分发会等待启动完成，或先构造信号量再发布客户端。",
                )
