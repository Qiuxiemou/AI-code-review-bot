"""Review changed module boundaries, state transfers and type declarations."""

import posixpath
import re
from pathlib import PurePosixPath

from .evidence import changes
from .language_checks import field, start, val, walk


def renamed_requires(u, f, paths):
    """Find path substitutions that have no corresponding file in a bulk rename."""
    updated = []
    if "require(" not in u.text:
        return
    for block in changes(f):
        old = {}
        for _, row in block.old:
            if m := re.search(r"""require\(['"](\.[^'"]+)['"]\)""", row):
                old[re.sub("[-_]", "", m[1].lower())] = m[1]
        for n, row in block.new:
            if not (m := re.search(r"""require\(['"](\.[^'"]+)['"]\)""", row)):
                continue
            target = m[1]
            was = old.get(re.sub("[-_]", "", target.lower()))
            if not was or target == was or "-" not in target.split("/")[-1]:
                continue
            key = posixpath.normpath(posixpath.join(posixpath.dirname(u.path), target))
            variants = [
                key + ext
                for ext in ("", ".js", ".ts", ".json", "/index.js", "/index.ts")
            ]
            if not any(v in paths for v in variants):
                updated.append((n, was, target))
    if updated and len(paths) > 1:
        n = updated[0][0]
        names = "、".join(
            f"{posixpath.basename(a)} → {posixpath.basename(b)}"
            for _, a, b in updated[:5]
        )
        yield (
            "js.rename_gap",
            n,
            "功能",
            f"相对依赖改名为 {names}，本次变更清单未见对应目标。请核对提交中的文件名和大小写，若目标仍用原名，加载模块时会失败。",
        )


def modules(u, f, paths):
    path = PurePosixPath(u.path)
    yield from renamed_requires(u, f, paths)
    lines = u.text.split("\n")
    for n, s in u.edits.items():
        s = s.strip()
        if m := re.fullmatch(
            r"""import (?:type )?\{[^{}]+\} from ["']([^"']+)["'];?""", s
        ):
            parts = m[1].split("/")
            if "web2" not in u.rules:
                continue
            if u.path.startswith("packages/features/") and parts[0] == "@trpc":
                yield (
                    "js.direct_rpc",
                    n,
                    "格式",
                    f"功能包直接依赖 {m[1]}，把业务层绑定到 RPC 框架。请确认项目的依赖边界是否覆盖外部框架包。若只需表达业务异常，建议在适配层转换。",
                )
            if (
                len(parts) > 2
                and parts[1] == "features"
                and "platform" in path.parts
                and "types" in path.parts
            ):
                yield (
                    "js.types_upstream",
                    n,
                    "格式",
                    f"公共类型包直接依赖 {m[1]}。即使用 import type 消除了运行时引用，发布声明仍可能需要上层包。请考虑下移共享类型。",
                )
            if (
                len(parts) > 2
                and parts[1] == "features"
                and u.path.startswith("apps/api/")
                and "/controllers/" in u.path
                and parts[0] + "/platform-" in u.text
            ):
                yield (
                    "js.bypass_facade",
                    n,
                    "格式",
                    f"控制器已使用平台统一入口，又直接导入 {m[1]}。请核对该服务是否已由平台层导出，避免绕过统一依赖边界。",
                )
        if (
            "web3" in u.rules
            and len(u.edits[n]) > 110
            and s.startswith("className={")
            and "?" in s
            and ":" in s
        ):
            yield (
                "js.jsx_width",
                n,
                "格式",
                f"这个条件类名表达式长 {len(u.edits[n])} 列，超出 110 列。请拆分条件分支或提取类名变量。",
            )
        if (
            "web3" in u.rules
            and len(u.edits[n]) > 110
            and re.match(r"^\|\s+\{.*:\s*.+\}", s)
        ):
            yield (
                "js.union_width",
                n,
                "格式",
                f"该联合类型成员共 {len(u.edits[n])} 个字符，超过 110 列，请将各个属性分行。",
            )
        if (
            "web3" in u.rules
            and len(u.edits[n]) > 110
            and re.fullmatch(r'\w+:\s*\[(?:"[^"]+",\s*){2,}"[^"]+"\],?', s)
        ):
            yield (
                "js.fixture_width",
                n,
                "格式",
                f"该数组声明占 {len(u.edits[n])} 列，超过 110 列，请在方括号内按元素分行。",
            )
        if "js15" in u.rules and re.search(
            r"""className=['"]p[trblxy]?-\S+\s+-?m[trblxy]?-\S+['"]""", s
        ):
            yield (
                "js.utilities",
                n,
                "格式",
                "这里把内边距工具类放在了外边距之前。请用仓库的 Tailwind 排序规则调整，使 margin 类排在 padding 类前。",
            )
        if "js12" in u.rules and re.search(
            r"<[\w.]+\.Provider\s+children=\{[^}]+\}\s+value=", s
        ):
            yield (
                "js.children",
                n,
                "格式",
                "Provider 把 children 显式写在 value 之前。为便于区分上下文值和子树，建议先声明 value，再用成对标签包裹子节点。",
            )
        if (
            m := re.search(r"return .\$\{(\w+)\.protocol\}//\$\{\1\.hostname\}", s)
        ) and "prefix" in s.lower():
            context = "\n".join(lines[max(0, n - 20) : n])
            if re.search(r"(?:domain|URL) prefix", context, re.I) and re.search(
                r"new URL\(", context
            ):
                yield (
                    "js.prefix_format",
                    n,
                    "功能",
                    "这里的显示前缀包含协议和双斜线，与注释里的纯域名前缀不同。请核对输入框是否另有协议区域，显示时避免重复或挤占可用宽度，并将完整链接留给复制操作。",
                )
        if (
            (m := re.match(r"(\w+):\s*(\w+)\?\.length$", s))
            and m[1] in ("AND", "OR")
            and n + 3 < len(lines)
        ):
            rest = " ".join(x.strip() for x in lines[n : n + 4])
            if "? " + m[2] + "?.map(" in rest and ": undefined" in rest:
                yield (
                    "js.empty_predicate",
                    n,
                    "功能",
                    f"当 {m[2]} 是空数组时，{m[1]} 被整个省略。请区分未传筛选项和显式空列表，并验证 ORM 的空条件行为，尤其是本应排除部分记录的查询。",
                )
        if m := re.fullmatch(r"await (?:fire|emit|publish|send)(\w+?)Event\(\{", s):
            result = m[1]
            area = "\n".join(lines[n : n + 22])
            after = re.search(
                r"\b(\w+)\.map\([^\n]+\n\s*[\w.]+\.update\(\{[\s\S]{0,240}?\bstatus:\s*\w+\.(\w+)",
                area,
            )
            if after and result.lower().endswith(after[2].lower()):
                yield (
                    "js.event_order",
                    n,
                    "功能",
                    f"在写入 {after[1]} 的 {after[2]} 状态之前就发送 {result} 事件。订阅方可能读到旧状态，且写入失败后已产生成功事件。请在持久化完成后再通知。",
                )
        if m := re.fullmatch(r"(?:const|let) (\w+) = (\w+) \? undefined : (\w+)", s):
            if not m[1].lower().startswith("normalized"):
                continue
            region = "\n".join(lines[n : n + 90])
            if (
                f"if (!{m[2]} && typeof {m[3]} === 'string')" in region
                and f"JSON.parse({m[3]})" in region
                and m[1] not in region
            ):
                line = next(
                    (
                        j
                        for j in u.edits
                        if n < j <= n + 90 and f"JSON.parse({m[3]})" in u.edits[j]
                    ),
                    None,
                )
                if line:
                    yield (
                        "js.normalized_validation",
                        line,
                        "格式",
                        f"验证代码仍解析原始 {m[3]}，没有复用刚生成的 {m[1]}。当前判空让两者等价，后续再加规范化步骤容易漏到此处。请让校验和保存读取同一份值。",
                    )
        if m := re.fullmatch(r"(?:return )?(\w+)\(['\"](\w+)['\"]\)\((\w+)\);?", s):
            recent = "\n".join(lines[max(0, n - 7) : n])
            if "JSON.parse(" + m[3] + ")" in recent and re.search(
                r"\b" + m[1] + r"\(['\"]" + m[2] + r"['\"]\)\(JSON\.stringify", u.old
            ):
                yield (
                    "js.raw_json",
                    n,
                    "功能",
                    f"{m[2]} 以前用 JSON.stringify 序列化后写入，现在解析成功后仍保存原始 {m[3]}。仅调整空格或缩进也会形成不同的保存值，请确认是否应维持规范化存储。",
                )
        if re.match(r"if \(\w+\[\w+\] !== undefined\)", s):
            m = re.search(r"(\w+)\[(\w+)\]", s)
            if (
                m
                and m[2].lower().startswith("full")
                and re.search(
                    r"if \(" + m[1] + r"\[key\] !== undefined\)",
                    "\n".join(lines[n : n + 8]),
                )
                and f"{m[1]}[key] first" in u.text
            ):
                yield (
                    "js.lookup_priority",
                    n,
                    "功能",
                    f"裸键和带命名空间的键同时存在时，先返回 {m[1]}[{m[2]}]，会遮蔽原先约定的裸键覆盖值。请补一个两项值不同的兼容性测试并统一优先级。",
                )
        if m := re.match(
            r"\s*([A-Za-z_.]+):\s*([A-Za-z_]\w*)\?\.(\w+)\s*\?\s*\{\s*\3:\s*\2\.\3\s*\}\s*:\s*\2,",
            s,
        ):
            yield (
                "js.rewrap",
                n,
                "功能",
                f"{m[2]}.{m[3]} 为真时重建了只有 {m[3]} 的对象，否则传原对象，其他字段会随结果真假变化。请核对下游预期的包装层次，并测试空结果和带元数据的响应。",
            )
        if re.search(r"\?\.\w+\s*\?\?\s*['\"]0['\"]", s) and re.search(
            "retr(y|ies)|count|duration|limit", s, re.I
        ):
            yield (
                "js.numeric_default",
                n,
                "格式",
                "数值缺省时使用字符串零，正常路径却可能返回数字。若字段为计数，请统一为数字 0 或在展示边界显式转成字符串。",
            )
        if (m := re.search(r"\{([\w.]+)\s*\|\|\s*0\}", s)) and re.search(
            "count|total|size", m[1], re.I
        ):
            yield (
                "js.numeric_truth",
                n,
                "格式",
                f"{m[1]} 用 || 0 同时处理空值和所有假值。数值 0 仍显示为 0，但 NaN 或空串也会被掩盖。若只对缺失值兜底请用 ?? 0。",
            )
        if re.search(r"^\w+\.parse\(", s):
            continue
        if m := re.fullmatch(r"(\w+): string\[\];", s):
            if (
                m[1] == "days"
                and "startTime: Date" in "\n".join(lines[n : n + 5])
                and "endTime: Date" in "\n".join(lines[n : n + 5])
            ):
                yield (
                    "js.day_contract",
                    n,
                    "功能",
                    "此日程类型将 days 声明为 string[]。如果接口按数字返回星期索引，按字符串筛选会漏选，建议直接复用接口的字段类型并验证反序列化样本。",
                )

    for block in changes(f):
        if not block.new:
            continue
        for n, new in block.new:
            if not (m := re.search(r"maxLength=\{(\w+)\}", new)):
                continue
            if re.search(
                r"maxLength=\{" + m[1] + r"\s*(?:\|\||\?\?)\s*\w+", u.old
            ) and re.search(r"<Textarea\b", "\n".join(lines[max(0, n - 10) : n])):
                yield (
                    "js.text_limit",
                    n,
                    "功能",
                    f"多行输入现在直接传入 maxLength，未沿用原单行输入的默认上限。若 {m[1]} 缺失，浏览器不再限制长度，请与单行输入和提交校验的缺省策略保持一致。",
                )
    # A renamed subscription method or a moved registration should not be flagged.
    for match in re.finditer(r"(?m)^\s*(\w+)\.listen\(\),\s*$", u.old):
        name = match[1]
        if not re.search(r"\b(?:const|let) " + name + r"\s*=\s*require", u.text):
            continue
        if (
            len(
                re.findall(
                    r"\b" + name + r"\b", re.sub(r"['\"][^'\"\n]*['\"]", "", u.text)
                )
            )
            != 1
        ):
            continue
        for t in walk(u.tree):
            if t.type != "call_expression" or field(t, "function") != "Promise.all":
                continue
            if val(t).count(".init(") < 2:
                continue
            owned = [
                j
                for j in u.edits
                if start(t) <= j <= t.end_point.row + 1 and ".init(" in u.edits[j]
            ]
            if owned and any(
                name + ".listen()" in group
                and sum(
                    line.strip() in group
                    for line in val(t).splitlines()
                    if ".init(" in line
                )
                >= 2
                for group in re.findall(r"Promise\.all\(\[([\s\S]*?)\]\)", u.old)
            ):
                yield (
                    "js.listener_removed",
                    owned[-1],
                    "功能",
                    f"这组初始化移除了 {name}.listen()，但保留了模块导入且没有其他调用。请确认监听器移到了哪里，否则依赖它的事件会失去处理程序。",
                )
                break


def transferred(u):
    lines = u.text.splitlines()
    old_jsx = (
        {
            old.split('className="')[0]
            for old in u.old.splitlines()
            if 'className="' in old
        }
        if "js18" in u.rules
        else set()
    )
    # A guarded mapping was deleted while its object literal was being changed.
    if "!== undefined" in u.old:
        for match in re.finditer(
            r"if \((\w+)\.(\w+) !== undefined\) \{\s*(\w+)\.(\w+) = \1\.\2;\s*\}", u.old
        ):
            src, key, target, fieldname = match.groups()
            if (
                re.search(
                    r"\b" + src + r"\." + key + r"\b",
                    re.sub(r"/\*[\s\S]*?\*/|//[^\n]*", "", u.text),
                )
                or f"{target}.{fieldname}" in u.text
            ):
                continue
            for n, s in u.edits.items():
                if (
                    re.match(r"\s*\w+: " + src + r"\.\w+,?$", s)
                    and f"const {target} = {{"
                    in "\n".join(lines[max(n - 18, 0) : n - 1])
                    and f"{target}." in u.text
                ):
                    yield (
                        "js.lost_mapping",
                        n,
                        "功能",
                        f"重构 {target} 时删除了 {src}.{key} 到 {fieldname} 的映射。原先传入的空字符串也会转发，现在该筛选条件会被忽略。请恢复按 undefined 判断的转发并补空字符串测试。",
                    )
                    break
    for n, s in u.edits.items():
        row = s.strip()
        after = "\n".join(lines[n : n + 16])
        before = "\n".join(lines[max(0, n - 13) : n - 1])
        if "web3" in u.rules and s.startswith("    ") and "\t" not in s:
            width = len(s) - len(s.lstrip())
            if (
                re.match(r"^<[A-Z]\w+$", row)
                and before.endswith(": (")
                and re.match(" " * (width + 4) + r"\w+=", after)
                and lines[n - 2].startswith(" " * (width - 4) + lines[n - 2].lstrip())
            ):
                yield (
                    "js.indent",
                    n,
                    "格式",
                    f"此 JSX 从属性值到组件、再到组件属性连续两级各增加四空格。项目要求每级两个空格，请从 {width - 2} 个空格的缩进开始调整这段 JSX。",
                )
            if re.match(r"^async \w+\(\w+: \{$", row) and re.match(
                " " * (width + 4) + r"\w+:\s*Array<\{\n" + " " * (width + 8) + r"\w+:",
                after,
            ):
                yield (
                    "js.indent",
                    n,
                    "格式",
                    "参数对象和内部数组元素的类型声明连续两级各增加四个空格。请按项目要求每级增加两个空格，统一方法体及嵌套类型。",
                )
        if (
            re.search(r"^<\w*Devtools\w* />$", row, re.I)
            and before.rstrip().endswith(">")
            and "Provider " in before.split("\n")[-1]
            and after.strip().startswith("{children}")
        ):
            yield (
                "js.tool_order",
                n,
                "格式",
                "调试工具作为 Provider 的第一个子节点，排在业务子树之前。请核对它加载时是否阻塞渲染，建议把调试入口放在 children 之后，并在生产构建中验证其不会挂载。",
            )
        if (
            (m := re.match(r"\{(\w+)\.(\w+)_id \? \(", row))
            and f"{m[1]}.{m[2]}_name && {m[1]}.{m[2]}_id" in u.old
            and "{" + m[1] + "." + m[2] + "_name}" in after
            and "<Link" in after
        ):
            yield (
                "js.link_name",
                n,
                "功能",
                f"分支现在只检查 {m[2]}_id，但链接文案仍依赖 {m[2]}_name。名称为空时会出现没有可读文本的链接，请恢复名称判断或回退显示标识。",
            )
        if (
            (m := re.match(r"\{(\w+\.\w+)\?\.(\w+) && \($", row))
            and "js12" in u.rules
            and after.lstrip().startswith("<img")
            and re.search(re.escape(m[1]) + r"\?\.\w+ \? \(", u.text)
        ):
            yield (
                "js.conditional",
                n,
                "格式",
                f"同一行数据里的 {m[1]} 可选字段混用了三元表达式和 &&。如果 {m[2]} 类型允许数字零，&& 会渲染 0。请沿用相邻字段的显式空分支或先转为布尔值。",
            )
        if "<DropdownMenuTrigger" in row:
            for name in re.findall(r"const \[(\w+), set\w+\] = useState", u.text):
                setter = "set" + name[0].upper() + name[1:]
                active = r"\b" + setter + r"\((?!null\)|undefined\)|false\))\w+\)"
                if (
                    re.search(active, u.old)
                    and not re.search(active, u.text)
                    and f"open={{!!{name}}}" in u.text
                ):
                    yield (
                        "js.missing_action",
                        n,
                        "功能",
                        f"重排菜单后，打开确认框的 {setter} 仅剩清空状态的调用，无法再设置 {name}。请恢复菜单中的操作入口并验证确认与取消流程。",
                    )
        if (
            (m := re.match(r'(\w+) === "(\w+)" \? "(\w+)\.(\w+)" : "\3\.(\w+)";', row))
            and "useWatch" in before
            and "FormField" in u.text
            and "resetField(" not in u.text
            and "unregister(" not in u.text
        ):
            yield (
                "js.field_switch",
                n,
                "功能",
                f"同一表单控件按 {m[1]} 切换到 {m[3]}.{m[4]} 或 {m[3]}.{m[5]}，本组件没有清理旧字段。请核实 {m[2]} 的字段约定，并测试切换后只提交正确的状态条件。",
            )
        if m := re.match(r"if \((\w+)\.current >= (\w+)\) \{", row):
            if (
                "setInterval(" in before.split("\n")[-1]
                and "clearInterval(" in after
                and f"{m[1]}.current += 1;" in after
                and "return;" in after
                and "}, " in after
            ):
                yield (
                    "js.stop_tick",
                    n,
                    "功能",
                    f"{m[1]} 在阈值检查之后递增，最后一次尝试结束后还要到下一次定时回调才清除计时器并处理超时。并不会多发一次请求。请确认这段等待是否必要，并测试达到 {m[2]} 后的实际超时时间。",
                )
        if "js18" in u.rules and row.startswith("import ") and " from '" in row:
            for index, stmt in enumerate(before.splitlines()[::-1]):
                if not stmt.startswith("import "):
                    break
                if ' from "' in stmt and "import type " in stmt:
                    yield (
                        "js.import_quotes",
                        n,
                        "格式",
                        f"这组导入的引号不统一。新路径用了单引号，同组第 {n - index - 1} 行的类型导入仍使用双引号。请按项目规范统一为单引号。",
                    )
                    break
        if (
            "js18" in u.rules
            and re.search(r'\bclassName="[^"]+"', row)
            and "className='" not in u.text
            and s.split('className="')[0] in old_jsx
        ):
            yield (
                "js.attr_quotes",
                n,
                "格式",
                "本次改动的 className 属性值使用双引号。项目规定字符串用单引号，但现有 JSX 普遍使用双引号，请核对规范是否覆盖 JSX 属性，再决定是否随文件统一转换。",
            )
        if (
            "web8" in u.rules
            and row.startswith("import type ")
            and "/test/" in u.path
            and 'from "jest-diff"' in before
            and 'from "vitest"' in before
        ):
            yield (
                "js.test_import",
                n,
                "格式",
                "调整测试依赖时请核对同组导入。断言使用 Vitest，差异比较仍直接依赖 jest-diff。若项目要求统一测试依赖，请评估替换成当前版本提供的 Vitest 工具。",
            )
        if (
            re.fullmatch(r"this\.\w+", row)
            and ".map(" in before.split("\n")[-1]
            and (m := re.search(r"this\.(\w+)", row))
        ):
            if re.search(r"=> this\." + m[1] + r"\(", u.text) and re.search(
                r"private " + m[1] + r"\(", u.text
            ):
                yield (
                    "js.unbound",
                    n,
                    "格式",
                    f"同一方法 {m[1]} 在这里作为未绑定的 map 回调传入，另一处使用箭头函数。当前若不访问实例状态则能工作，但以后使用 this 会丢失接收者。请统一回调形式或显式声明为静态方法。",
                )


def test_contracts(u, units):
    """Compare a controller declaration against a matching route and test expectation."""
    if not u.path.endswith(".controller.ts"):
        return
    lines = u.text.splitlines()
    for n, row in u.edits.items():
        role = re.match(r"""\s*@Roles\(["'](\w+_MEMBER)["']\)""", row)
        if not role or n < 2:
            continue
        route = re.match(r"""\s*@Post\(["']/([\w-]+)["']\)""", lines[n - 2])
        if not route:
            continue
        name = route[1]
        for p, case in units.items():
            if not p.endswith((".spec.ts", ".test.ts", ".e2e-spec.ts")):
                continue
            if re.search(
                r"""it\(["'][^\n]*non-admin[^\n]*[\s\S]{0,165}?\.post\([^()\n]*/"""
                + re.escape(name)
                + r"""[\x60'"]\)\.expect\(403\)""",
                case.text,
                re.I,
            ):
                yield (
                    "js.role_contract",
                    n,
                    "功能",
                    f"POST /{name} 声明允许 {role[1]}，{PurePosixPath(p).name} 的非管理员用例却要求返回 403。请核实角色守卫是否另有管理权限检查，并统一实现和测试的访问约定。",
                )
                break
