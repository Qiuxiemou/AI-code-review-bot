"""Review changed call order, dispatch, declarations, and test assertions."""

import re

from .evidence import changes
from .language_checks import start, val, walk


def managed(u, f):
    lines = u.text.split("\n")
    for n, s in u.edits.items():
        row = s.strip()
        before = "\n".join(lines[max(0, n - 40) : n - 1])
        if (
            "cs19" in u.rules
            and row == "using Microsoft.VisualStudio.TestTools.UnitTesting;"
            and re.search(r"\[(?:Fact|Theory)\]", u.text)
        ):
            yield (
                "cs.mixed_runner",
                n,
                "格式",
                "这个测试文件同时使用 xUnit 特性和 MSTest 命名空间。请统一使用项目的 xUnit 依赖，核对 Assert 等符号的解析，避免引入其他运行器。",
            )
        if (
            "cs19" in u.rules
            and row.startswith("[QuarantinedTest(")
            and before.rstrip().endswith("[TestMethod]")
        ):
            yield (
                "cs.quarantine",
                n,
                "格式",
                "隔离标记与 TestMethod 同时使用。QuarantinedTest 是项目元数据，不能替代 xUnit 的测试发现特性，请确认隔离逻辑仍由目标运行器识别。",
            )
        if m := re.search(
            r"Assert\.Equal\(typeof\((\w+)<(\w+)>\)\.FullName,\s*(\w+)\.TypeName\)", row
        ):
            earlier = re.findall(
                r"PrerenderComponentAsync\([^\n]*typeof\(" + m[1] + r"<(\w+)>\)", before
            )
            if earlier and earlier[-1] != m[2] and "PrerenderComponentAsync" in before:
                yield (
                    "cs.generic_marker",
                    n,
                    "功能",
                    f"本例渲染的是 {m[1]}<{earlier[-1]}>，却断言 {m[3]} 的类型名为 {m[1]}<{m[2]}>。请用与渲染入参相同的封闭泛型类型校验标记。",
                )
        if (
            "Convert.ToInt64(" in row
            and re.search(r"typeof\(\w+<int>\)", before[-750:])
            and "Assert.Equal(" in row
        ):
            yield (
                "cs.strong_type",
                n,
                "功能",
                "测试目标是 int，但断言先用 ToInt64 扩宽或转换了实际值，其他能转成相同数字的类型也会通过。若要验证反序列化保留类型，请先断言 int 类型再比较数值。",
            )
        if m := re.match(r"if \(!(\w+)\(\)\)", row):
            gate = m[1]
            old_if = re.search(
                r"if \(\(([\w.]+) != null && !"
                + gate
                + r"\(\)\)\s*\|\|\s*(?://[^\n]*\s*)?\(\1 == null && !await ([\w.]+)\(\)\)\)",
                u.old,
            )
            if (
                old_if
                and old_if[2] + "()" not in u.text
                and "IsNullOrEmpty(" + old_if[1] + ")" in u.text
            ):
                yield (
                    "cs.null_path",
                    n,
                    "功能",
                    f"原来 {old_if[1]} 为空时会调用 {old_if[2]}，现在统一依赖 {gate}。请验证没有历史状态的合法请求是否被拒绝，保留必要的兼容验证。",
                )
        if m := re.fullmatch(r"await (\w+)\.DisposeAsync\(\)(.*);", row):
            sibling = re.search(r"await (\w+)\.DisposeAsync\(\).*;\s*$", before)
            if (
                sibling
                and sibling[1] != m[1]
                and re.search(
                    r"await "
                    + m[1]
                    + r"\.DisposeAsync\(\).*;\s*await "
                    + sibling[1]
                    + r"\.DisposeAsync\(",
                    u.old,
                )
                and m[1] + ".InvokeAsync(" in before
            ):
                yield (
                    "cs.teardown",
                    n,
                    "功能",
                    f"本次把 {sibling[1]} 的释放移到了发起调用的 {m[1]} 之前。若前一次释放阻塞或抛出，发起方将无法释放。请核对未完成回调，并用 finally 保证两条连接都清理。",
                )
        if m := re.match(r"([\w.]+\.Description) = (\w+);", row):
            if (
                row in u.old
                and "foreach" in before[-1400:]
                and "Example" in before[-1400:]
            ):
                area = u.old.split(row)[-1][:750]
                if "foreach" in area and "Example" in area:
                    yield (
                        "cs.description_order",
                        n,
                        "功能",
                        f"{m[1]} 的赋值移到示例处理循环之后。若示例处理提前退出或抛出，描述将不再写入。请核对失败场景，避免独立的描述信息依赖示例是否成功。",
                    )
        if (
            "cs2" in u.rules
            and re.fullmatch(r"namespace [\w.]+", row)
            and row + ";" in u.old
            and len(re.findall(r"(?m)^namespace ", u.text)) == 1
        ):
            yield (
                "cs.namespace",
                n,
                "格式",
                "本次将唯一的文件作用域命名空间改成了块级声明。项目规范要求使用文件作用域，请保留分号形式并移除对应的外层花括号。",
            )
        if (
            "cs2" in u.rules
            and ".verified." in u.path
            and not u.old
            and row.startswith("namespace ")
            and not row.endswith(";")
            and len(re.findall(r"(?m)^namespace ", before)) == 0
        ):
            yield (
                "cs.namespace_template",
                n,
                "格式",
                "这个快照使用块级命名空间，与文件作用域规范不同。同一文件有多段命名空间时不能直接替换为分号，请在生成模板层决定拆分输出或明确生成文件豁免。",
            )


def swift(u, f):
    lines = u.text.split("\n")
    for b in changes(f):
        old = "\n".join(s for _, s in b.old)
        for n, s in b.new:
            row = s.strip()
            if (
                "@MainActor" in old
                and "@MainActor" not in s
                and re.search(r"\w+:\s*\{\s*\[weak self\]", row)
                and re.search(r"\w+:\s*\{\s*@MainActor\s*\[weak self\]", old)
            ):
                yield (
                    "swift.action_isolation",
                    n,
                    "功能",
                    "回调删除了显式 @MainActor。若参数类型未保证主执行器隔离，UI 相关状态的读取就取决于调用方所在的执行器。请核对回调类型并保留必要的隔离。若参数类型本身是 @MainActor，编译器可能已推断隔离。",
                )
                for j, t in u.edits.items():
                    if (
                        t.strip() == "Task {"
                        and n < j <= n + 3
                        and "}"
                        not in "".join(lines[n : j - 1]).replace("{ return }", "")
                    ):
                        yield (
                            "swift.unstructured",
                            j,
                            "功能",
                            "原本在回调内完成的处理改由非结构化 Task 执行，回调可以提前返回。Task 继承的是创建处的隔离上下文，请核对 UI 操作的执行器、取消和 completion 的触发次序。",
                        )
                        break
            if m := re.match(r"displayView:\s*\.(\w+LongPress\w*),", row):
                prev = re.search(r"displayView:\s*\.(\w+),", old)
                if prev and m[1].startswith(prev[1]) and u.text.count("." + m[1]) > 1:
                    yield (
                        "swift.action_kind",
                        n,
                        "功能",
                        f"普通操作从 .{prev[1]} 切换为 .{m[1]}，与长按处理共享显示状态。请让普通操作保持原来的视图，并分别验证点击和长按。",
                    )
    for n, s in u.edits.items():
        row = s.strip()
        before = "\n".join(lines[max(n - 26, 0) : n - 1])
        after = "\n".join(lines[n : n + 18])
        if (
            "ios9" in u.rules
            and (m := re.fullmatch(r"class (\w+)\s*\{", row))
            and f"static let shared = {m[1]}()" in after
            and "@MainActor" not in before
            and re.search(r"\b(?:UIKit|SwiftUI)\b", u.text)
        ):
            yield (
                "swift.global_ui",
                n,
                "格式",
                f"界面文件中的共享实例 {m[1]}.shared 既没有主执行器隔离，也未声明 Sendable。请核对其 UI 依赖，若在主线程使用，给类型标注 @MainActor；纯值计算可改成无状态静态方法。",
            )
        if m := re.match(r"(\w+): @escaping @MainActor @Sendable \(\) -> Void", row):
            forwarded = re.search(r"\b(\w+)\(" + m[1] + r"\)", after)
            if forwarded and re.search(
                r"func " + forwarded[1] + r"\(_ \w+: @escaping \(\) -> Void\)", u.text
            ):
                yield (
                    "swift.forward",
                    n,
                    "格式",
                    f"参数 {m[1]} 已标明 @MainActor @Sendable，接收它的 {forwarded[1]} 却只接受普通闭包。请同步辅助函数的类型，让编译器在整个回调链上检查隔离约束。",
                )
        if (
            row.startswith("override func setUp() async")
            and re.search(r"@MainActor\s+(?:final )?class (\w+): XCTestCase", u.old)
            and not re.search(
                r"@MainActor\s+(?:final )?class (\w+): XCTestCase", u.text
            )
            and not before.rstrip().endswith("@MainActor")
        ):
            yield (
                "swift.fixture_actor",
                n,
                "功能",
                "测试类移除了 @MainActor，异步 setUp 也未声明主执行器隔离。请核对界面模型的初始化约束，必要时把相关构造、读写和清理移回主执行器。",
            )
        if "ios12" in u.rules and (
            m := re.match(r"class (Mock\w+): .*@unchecked Sendable", row)
        ):
            yield (
                "swift.sendable_subclass",
                n,
                "格式",
                f"{m[1]} 现在自行承诺可发送，但未标记 final，派生类还可以添加可变状态。若没有继承需求，请收紧类型并验证已有状态的同步。",
            )
        if (m := re.fullmatch(r"(\w+)\.goto\((\w+)\)", row)) and re.search(
            r"\.switches\[.*?\]\.waitAndTap\(\)\s*\w+\.buttons\[.*?\]\.waitAndTap\(\)\s*$",
            before,
        ):
            yield (
                "swift.transition",
                n,
                "功能",
                f"切换设置并点完成后马上跳转到 {m[2]}。请确认设置页已退出且新值已保存，再验证目标页面，避免慢设备上的过渡状态影响测试。",
            )
        if m := re.search(r"(?:let|var) (\w+): \(@MainActor .*-> Void\)\? = \{", row):
            capture = re.search(r"^\s*(\w+)\?\(", after)
            if capture and re.search(
                r"\b" + capture[1] + r":\s*\(@Sendable @MainActor ", before
            ):
                yield (
                    "swift.wrapper_sendable",
                    n,
                    "格式",
                    f"源回调 {capture[1]} 的显式 @Sendable 在包装为 {m[1]} 后消失。请核对目标 API 和 Swift 版本的推断行为，需要显式并发契约时保持两端的声明一致。",
                )
        if m := re.search(r"let (\w+) = (\w+)\.targetFrame$", row):
            if m[1] + "?.securityOrigin" in after and ".sourceFrame" not in after:
                yield (
                    "swift.frame_source",
                    n,
                    "功能",
                    f"这里用 {m[2]}.targetFrame 代表发起导航的页面。新窗口或跨框架跳转时目标与来源可能不同。若测试要验证请求来源，应取 sourceFrame 和对应的 origin。",
                )
        if m := re.match(r"let (\w+) = XCTWaiter\.wait\(", row):
            if not re.search(r"\b" + m[1] + r"\b", after):
                yield (
                    "swift.unused_wait",
                    n,
                    "格式",
                    f"常量 {m[1]} 在赋值后没有引用，保留未使用的局部变量会引发编译器警告。请在断言中使用等待结果。",
                )
        if (
            re.match(r"if self\.name\.contains\(.+\) \|\| \w+\(\) \{", row)
            and "func tearDown(" in before
            and "return" in after[:220]
            and re.search("theme", after, re.I)
        ):
            yield (
                "swift.skip_reset",
                n,
                "功能",
                "这里把特定用例和设备条件用 || 连接，满足其中一个就跳过主题恢复。请将豁免限定到实际没有切换主题的用例，另测同一设备上的其他测试。",
            )
        if (
            "ios11" in u.rules
            and re.match(r"var \w+: \(@MainActor @Sendable ", row)
            and "{ get" not in row
            and not re.search(r"\bprotocol\s+\w+", before)
            and not row.endswith("{")
        ):
            yield (
                "swift.callback_visibility",
                n,
                "格式",
                "新增并发标注的闭包属性没有显式访问级别。作为协议实现时请按要求声明 internal 或更宽的可见性，避免误用 private。",
            )
        if re.match(r"public func check\w+\(\)", row) and re.search(
            r"(?m)^\s*func test\w+\(", "\n".join(lines[n : n + 50])
        ):
            name = row.split("func ")[1].split("(")[0]
            if re.search(r"(?m)^\s*" + name + r"\(\)", u.old) and not re.search(
                r"(?m)^\s*" + name + r"\(\)", u.text
            ):
                yield (
                    "swift.lost_verification",
                    n,
                    "功能",
                    f"验证辅助方法 {name} 改为公开后，原有测试里的调用被删除。请保留对最终结果的断言或确认已由其他测试覆盖，避免只执行操作就通过。",
                )


def core(u, f, units):
    lines = u.text.split("\n")
    for n, s in u.edits.items():
        row = s.strip()
        before = "\n".join(lines[max(n - 24, 0) : n - 1])
        after = "\n".join(lines[n : n + 18])
        if m := re.match(r"if \((\w+) > 0\) \{", row):
            write = re.match(
                r"\s*\*(\w+) = \w+\(.*?\);\s*\}\s*return " + m[1] + r";", after
            )
            if (
                write
                and m[1] + " = 0;" in before
                and "*" + write[1] + " =" not in before
            ):
                yield (
                    "c.partial_output",
                    n,
                    "功能",
                    f"当 {m[1]} 为零时，新增条件会跳过对输出参数 {write[1]} 的赋值。请明确无结果时的哨兵值，保证调用方不会沿用上次的值。",
                )
        if m := re.match(r"\} else if \((\w+) >= 0\) \{", row):
            if re.search(
                r"if \(" + m[1] + r" < 0\) \{[^{}]*return;", before
            ) and re.search(r"if \(\w+->\w+ == [A-Z_]+\)", after):
                yield (
                    "c.zero_case",
                    n,
                    "功能",
                    f"负值已提前返回，这个 >= 0 分支仍包含 {m[1]} 为零的情况。若没有结果时下方检查所读的字段未被写入，应只在有结果时检查，或显式重置字段。",
                )
        if m := re.match(r"(?:int|long|size_t|unsigned int) (\w+) = 0;", row):
            if re.search(r"while\s*\(\s*" + m[1] + r"\s*<", after):
                for t in walk(u.tree):
                    if (
                        t.type != "function_definition"
                        or not start(t) < n <= t.end_point.row + 1
                    ):
                        continue
                    scope = "\n".join(lines[start(t) - 1 : n - 1])
                    if re.search(r"\bsize_t [^;\n]*\b" + m[1] + r"\s*=\s*0;", scope):
                        yield (
                            "c.inner_counter",
                            n,
                            "格式",
                            f"局部计数器 {m[1]} 遮蔽了同一函数已有的同名变量。请区分局部与外层采样单位，若要累加到同一个统计结果则复用外层变量。",
                        )
                    break
        if "c5" in u.rules and (
            m := re.match(r"static int ((?:validate|test)\w+)\(", row)
        ):
            if (
                len(re.findall(r"\b" + m[1] + r"\s*\(", u.text)) == 1
                and "#ifdef REDIS_TEST" in u.text
                and "REDIS_TEST" not in before
                and "return " in after
            ):
                yield (
                    "c.test_guard",
                    n,
                    "格式",
                    f"校验函数 {m[1]} 未见实际调用，又在测试宏之外编译。若只用于自测，请纳入 REDIS_TEST 条件块并添加调用它的测试。",
                )
        if m := re.match(r"(?:const )?(?:void \*|int )(\w+) = ([^;]+);", row):
            if "->" in m[2] or "." in m[2] or "(" in m[2]:
                if "c4" not in u.rules:
                    continue
                for t in walk(u.tree):
                    if (
                        t.type == "function_definition"
                        and start(t) < n <= t.end_point.row + 1
                    ):
                        scope = re.sub(r"/\*[\s\S]*?\*/|//[^\n]*", " ", val(t))
                        break
                else:
                    continue
                if len(re.findall(r"\b" + m[1] + r"\b", scope)) == 1:
                    yield (
                        "c.unused",
                        n,
                        "格式",
                        f"新增局部变量 {m[1]} 在函数中只出现一次。请确认计算结果应在哪里被消费，避免未使用变量触发 -Werror。",
                    )
        if m := re.search(r"\(size_t\)\(([\w.]+) - (\w+)\)\s*<", row):
            if m[2] + " == -1" in before and m[2] + " > " + m[1] not in before:
                yield (
                    "c.negative_size",
                    n,
                    "功能",
                    f"这里只排除了 {m[2]} 等于 -1，若它大于 {m[1]}，负差值转换为 size_t 后会变成很大的无符号数。请先验证偏移范围再比较长度。",
                )
        if m := re.match(r"(\w+Cron)\(\);", row):
            nxt = re.match(r"\s*(\w+Cron)\(\);", after)
            cond = re.search(r"if \(\w+\.(\w+)_enabled\) \{\s*$", before)
            if (
                nxt
                and cond
                and nxt[1].lower() == cond[1].lower() + "cron"
                and nxt[1] + "();" in u.old
            ):
                yield (
                    "c.tick_order",
                    n,
                    "功能",
                    f"在 {nxt[1]} 刷新本轮状态前运行了 {m[1]}。如果它使用本轮计算结果，会读到上轮状态。请确认先后依赖，覆盖状态刚切换的情形。",
                )
        if m := re.match(r"if \{\$(\w+) % \$(\w+) != 0\} \{", row):
            if re.search(r"proc \w+_every \{", before) and " read " in after:
                yield (
                    "tcl.frequency",
                    n,
                    "功能",
                    f"条件是取余不为零，频率为 1 时一次也不执行，频率为 3 时反而执行两次。若约定每隔 {m[2]} 次执行，请在整除时触发。",
                )
        if m := re.match(r'format!\("([^"]+)\{(\w+)\}"\)', row):
            old = re.findall(r'format!\("([^"\n]+)\{' + m[2] + r'\}"\)', u.old)
            if (
                len(set(old)) == 1
                and old[0] != m[1]
                and re.search(r"(?i)windowbuilder", before)
            ):
                yield (
                    "rust.label",
                    n,
                    "功能",
                    f"动态窗口标识的前缀从 {old[0]} 改为 {m[1]}。请核对按旧标识检索窗口的调用方、测试和配置，若无迁移需求请保留原前缀。",
                )
        if m := re.match(r"if let Some\((\w+)\) = (\w+)\.size\(\)", row):
            if ".position()" in after[:300] and re.search(
                r"\.position\(\)[\s\S]{0,270}\.size\(\)", u.old
            ):
                yield (
                    "rust.window_sequence",
                    n,
                    "功能",
                    "窗口几何设置从先定位后设大小改为先设大小。多屏缩放或窗口约束可能改变最终位置，建议验证跨屏打开并保留必要的设置顺序。",
                )
        if ".to_string().into()" in row and ".iter().map(" in row:
            m = re.search(
                r"(\w+)\.iter\(\)\.map\(\|(\w+)\| \2\.to_string\(\)\.into\(\)\)", row
            )
            if not m:
                continue
            decl = re.search(r"if let Some\(" + m[1] + r"\) = &\w+\.(\w+) \{", before)
            if decl and any(
                re.search(r"pub " + decl[1] + r": Option<Vec<String>>", z.text)
                for z in units.values()
                if z.path.endswith(".rs")
            ):
                yield (
                    "rust.string_copy",
                    n,
                    "格式",
                    f"{decl[1]} 已声明为 Vec<String>，迭代元素是 &String。若目标需要自有字符串，可用 .cloned().map(Into::into)，更清楚地表达复制意图。",
                )


def orphaned_cfg(u):
    """Deriving Default can leave a cfg attribute attached to the next item."""
    if "impl Default for " not in u.old or "#[cfg(" not in u.old:
        return
    moved = re.compile(
        r"(?m)^([ \t]*#\[cfg\([^\n]+\)\])\s*\n\s*impl Default for (\w+) \{\s*"
        r"fn default\(\) -> Self \{[^{}]*\}\s*\}\s*"
        r"((?:#\[[^\n]+\]\s*)*(?:pub(?:\([^)]+\))? )?(?:struct|enum|fn) (\w+))"
    )
    for m in moved.finditer(u.old):
        cfg, ty, decl, other = m.groups()
        if not re.search(re.escape(cfg) + r"\s*" + re.escape(decl), u.text):
            continue
        if re.search(r"\bimpl Default for " + re.escape(ty) + r"\b", u.text):
            continue
        lines = u.text.splitlines()
        for n, s in u.edits.items():
            if not re.search(r"#\[derive\([^)]*\bDefault\b", s):
                continue
            if re.search(
                r"(?:enum|struct) " + re.escape(ty) + r"\b", "\n".join(lines[n : n + 4])
            ):
                yield (
                    "rust.orphan_cfg",
                    n,
                    "功能",
                    f"{ty} 改成派生 Default 时删掉了手写实现，却留下 {cfg.strip()}，现在它约束的是紧随其后的 {other}。请移除遗留的属性，并在未启用相应功能时编译验证。",
                )
                break
