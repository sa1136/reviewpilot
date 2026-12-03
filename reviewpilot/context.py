"""The context step: code from outside the diff, from the head commit, as a short references block.

Plain code, no model. From the diff it builds a list of names, greps the head commit for them
outside the diff, and renders what it finds:
- callers of changed functions (signature changed, removed, or a return replaced by a raise)
- readers of keys and fields that the diff removed or renamed
- users of fields that new code reads from events and responses
- the whole function around each hunk
The data agent gets its own block instead: the model and table definitions behind the queries and
migrations it reviews, plus the whole function around each of its hunks. The judge sees both.

It finds names with regexes, not a parser, so it can miss things. It only ever adds context.
"""

import io
import re
import tarfile
from dataclasses import dataclass
from itertools import zip_longest
from pathlib import PurePosixPath

from reviewpilot.diff import parse_hunks, should_skip
from reviewpilot.models import FileDiff
from reviewpilot.router import data_files, is_test

# Only code is searched and shown. Config and env files stay out, as they may hold secrets.
CODE_EXTENSIONS = {
    ".py", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".go", ".rb", ".java", ".kt", ".rs",
    ".php", ".cs", ".sql", ".prisma", ".graphql", ".proto",
}  # fmt: skip
MAX_FILE_BYTES = 200_000
MAX_TREE_BYTES = 30_000_000

MAX_HITS = 10
AROUND = 4  # lines before and after a hit
MAX_BLOCK_LINES = 60  # one function or definition
MAX_LINE_CHARS = 200

STOP_NAMES = {
    "args", "kwargs", "self", "this", "cls", "true", "false", "none", "null", "undefined", "get",
    "set", "data", "value", "values", "items", "keys", "name", "type", "length", "main", "init",
    "__init__", "constructor", "return", "result", "str", "int", "dict", "list", "utf",
}  # fmt: skip

# --- finding functions ----------------------------------------------------------------------------

DEF_PATTERNS = [
    re.compile(p)
    for p in (
        r"^\s*(?:async\s+)?def\s+(\w+)",
        r"^\s*class\s+(\w+)",
        r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*(\w+)",
        r"^\s*(?:export\s+)?(?:const|let)\s+(\w+)\s*(?::[^=]+)?=\s*(?:async\s*)?"
        r"(?:\([^)]*\)?\s*(?::[^=]+)?=>|\(\s*$|\w+\s*=>|function\b)",
        r"^\s*export\s+(?:default\s+)?(?:abstract\s+)?(?:class|interface|type|const)\s+(\w+)",
        r"^\s*func\s+(?:\([^)]*\)\s*)?(\w+)",
        # a method in a JS or TS class body
        r"^\s+(?:(?:public|private|protected|static|async)\s+)*"
        r"(?!(?:if|for|while|switch|catch|function|return)\b)(\w+)\s*\([^)]*\)\s*(?::[^{=]+)?\{\s*$",
    )
]


def def_name(line: str) -> str | None:
    for pattern in DEF_PATTERNS:
        if match := pattern.match(line):
            return match.group(1)
    return None


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def _signature_end(lines: list[str], start: int) -> int:
    """Index of the last line of the signature that starts at `start`."""
    depth = 0
    for i in range(start, min(start + 30, len(lines))):
        line = lines[i]
        depth += line.count("(") - line.count(")")
        if depth <= 0 and re.search(r"(:|\{|=>|;)\s*(#.*|//.*)?$", line):
            return i
    return start


def _block_end(lines: list[str], start: int, path: str) -> int:
    """Index of the last line of the function, class or definition that starts at `start`."""
    sig = _signature_end(lines, start)
    if path.endswith(".sql"):
        return next((i for i in range(start, len(lines)) if ";" in lines[i]), start)
    if path.endswith(".py"):
        base, end = _indent(lines[start]), sig
        for i in range(sig + 1, len(lines)):
            if lines[i].strip():
                if _indent(lines[i]) <= base:
                    break
                end = i
        return end
    depth, opened = 0, False
    for i in range(start, len(lines)):
        depth += lines[i].count("{") - lines[i].count("}")
        opened = opened or "{" in lines[i]
        if opened and depth <= 0:
            return i
        if not opened and i > sig:
            return sig
    return len(lines) - 1


def enclosing_def(lines: list[str], line_no: int, path: str) -> tuple[str, int, int] | None:
    """(name, first line, last line), 1 based, of the innermost function or class at line_no."""
    for start in range(min(line_no, len(lines)) - 1, -1, -1):
        name = def_name(lines[start])
        if name and (end := _block_end(lines, start, path)) >= line_no - 1:
            return name, start + 1, end + 1
    return None


# --- what the diff changed ------------------------------------------------------------------------


@dataclass
class Changes:
    added: list[tuple[int, str]]  # (new line number, code)
    deleted: list[tuple[int, str]]  # (new line number where it was removed, code)
    hunks: list[tuple[int, list[str], list[str]]]  # (first changed line, added code, deleted code)


def changes(diff: FileDiff) -> Changes:
    out = Changes([], [], [])
    for hunk in parse_hunks(diff.patch):
        new_line, first = hunk.new_start, None
        plus, minus = [], []
        for raw in hunk.lines:
            if raw.startswith("\\"):
                continue
            prefix, text = raw[:1], raw[1:]
            if prefix in ("+", "-"):
                first = first or new_line
            if prefix == "+":
                out.added.append((new_line, text))
                plus.append(text)
            elif prefix == "-":
                out.deleted.append((new_line, text))
                minus.append(text)
            if prefix != "-":
                new_line += 1
        if first:
            out.hunks.append((first, plus, minus))
    return out


RAISE = re.compile(r"^\s*(?:raise\s+|throw\s+new\s+)([A-Z]\w+)")
RETURN = re.compile(r"^\s*return\b")


def changed_functions(diff: FileDiff, lines: list[str]) -> list[str]:
    """Names whose callers may break: def line or signature changed or removed, or a return
    replaced by a raise (then the exception name too). Brand new functions are not included."""
    c = changes(diff)
    added_numbers = {n for n, _ in c.added}
    names = [name for _, code in c.deleted if (name := def_name(code))]

    # a changed line inside the signature of a def whose own line did not change
    for number, _ in c.added + c.deleted:
        found = enclosing_def(lines, number, diff.path)
        if not found:
            continue
        name, start, _end = found
        in_signature = start < number <= _signature_end(lines, start - 1) + 1
        if start not in added_numbers and in_signature:
            names.append(name)

    for first, plus, minus in c.hunks:
        raised = [m.group(1) for code in plus if (m := RAISE.match(code))]
        if raised and any(RETURN.match(code) for code in minus):
            found = enclosing_def(lines, first, diff.path)
            names += ([found[0]] if found else []) + raised
    return names


FIELD_PATTERNS = [
    re.compile(p)
    for p in (
        r"""["']([A-Za-z_]\w*)["']""",  # a string key
        r"\.([A-Za-z_]\w*)\b(?!\s*\()",  # an attribute, not a method call
        r"""^\s*([A-Za-z_]\w*)\??\s*:(?!\s*$)""",  # an object key or typed field
        r"^\s*([A-Za-z_]\w*)\s*=\s*(?:models\.|fields\.|Column\(|mapped_column\(|Field\()",
    )
]


def removed_fields(diff: FileDiff) -> list[str]:
    """Keys and fields on deleted lines that appear on no added line: removed or renamed."""
    c = changes(diff)
    added = "\n".join(code for _, code in c.added)
    names = []
    for _, code in c.deleted:
        if re.match(r"^\s*(#|//|\*|import\b|from\b)", code) or def_name(code):
            continue
        for pattern in FIELD_PATTERNS:
            names += [n for n in pattern.findall(code) if not re.search(rf"\b{n}\b", added)]
    return names


READ_CHAIN = re.compile(
    r"\b(?:event|evt|payload|response|resp|res|data|message|msg|body|record)\w*"
    r"""((?:\.get\(\s*["']\w+["'][^()]*\)|\[\s*["']\w+["']\s*\]|\??\.[A-Za-z_]\w*\b(?!\s*\())+)"""
)
CHAIN_NAME = re.compile(r"""(?:\.get\(\s*["']|\[\s*["']|\.(?!get\())([A-Za-z_]\w*)""")


def read_fields(diff: FileDiff) -> list[str]:
    """Fields that new code reads from events and responses."""
    return [
        name
        for _, code in changes(diff).added
        for chain in READ_CHAIN.findall(code)
        for name in CHAIN_NAME.findall(chain)
    ]


def _useful(names: list[str]) -> list[str]:
    return [n for n in dict.fromkeys(names) if len(n) > 2 and n.lower() not in STOP_NAMES]


# --- searching the head commit --------------------------------------------------------------------


@dataclass(frozen=True)
class Section:
    label: str
    path: str
    start: int  # 1 based, inclusive
    end: int


def _hidden_lines(diffs: list[FileDiff]) -> dict[str, set[int]]:
    """Lines the prompt already shows, per file."""
    return {d.path: d.valid_lines for d in diffs}


def grep(
    tree: dict[str, list[str]], names: list[tuple[str, str]], shown: dict[str, set[int]]
) -> list[Section]:
    """Up to MAX_HITS places outside the diff, taken in turn from each name so one common name
    cannot fill every slot. `names` is (name, what it is)."""
    per_name = []
    for name, kind in names:
        word = re.compile(rf"\b{re.escape(name)}\b")
        found = []
        for path, lines in tree.items():
            for number, line in enumerate(lines, 1):
                if not word.search(line) or number in shown.get(path, ()):
                    continue
                code = line.strip()
                if code.startswith(("#", "//", "*", "--")) or def_name(line) == name:
                    continue
                is_import = code.startswith(("import ", "from "))
                found.append(((is_test(path), is_import, path, number), kind, name, path, number))
        if found:
            per_name.append(sorted(found))
    # specific names (few hits) first within each turn
    per_name.sort(key=len)

    sections: list[Section] = []
    for turn in zip_longest(*per_name):
        for hit in filter(None, turn):
            _, kind, name, path, number = hit
            if len(sections) >= MAX_HITS:
                return sections
            if any(s.path == path and s.start <= number <= s.end for s in sections):
                continue
            start, end = max(1, number - AROUND), min(len(tree[path]), number + AROUND)
            sections.append(Section(f"{kind} `{name}`", path, start, end))
    return sections


def surrounding(diffs: list[FileDiff], tree: dict[str, list[str]]) -> list[Section]:
    """The whole function around each hunk, when the diff does not already show all of it."""
    sections: dict[tuple, Section] = {}
    for diff in diffs:
        lines = tree.get(diff.path)
        if not lines:
            continue
        for first, _, _ in changes(diff).hunks:
            found = enclosing_def(lines, first, diff.path)
            if not found:
                continue
            name, start, end = found
            if set(range(start, end + 1)) <= diff.valid_lines:
                continue
            if end - start >= MAX_BLOCK_LINES:  # too long: the part around the change
                start = max(start, first - MAX_BLOCK_LINES // 2)
                end = min(end, start + MAX_BLOCK_LINES - 1)
            sections[(diff.path, start)] = Section(f"whole `{name}`", diff.path, start, end)
    return list(sections.values())


# --- definitions for the data agent ---------------------------------------------------------------

DATA_NAMES = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\b([A-Z]\w+)\.objects\b",
        r"\b(?:select|query)\(\s*([A-Z]\w+)",
        r"\bprisma\.(\w+)\.",
        r"""\bForeignKey\(\s*["']?(?:\w+\.)?([A-Z]\w+)""",
        r"""\bmodel_name\s*=\s*["'](\w+)""",
        r"""\b(?:ALTER|CREATE)\s+TABLE\s+(?:IF\s+(?:NOT\s+)?EXISTS\s+)?(?:ONLY\s+)?"?(\w+)""",
        r"""\bREFERENCES\s+"?(\w+)""",
        r"""\bON\s+"?(\w+)"?\s*(?:USING\s+\w+\s*)?\(""",
        r"""\bop\.(?:add_column|alter_column|drop_column)\(\s*["'](\w+)""",
        r"""\bop\.(?:create_index|create_foreign_key|create_check_constraint)"""
        r"""\(\s*[^,]+,\s*["'](\w+)""",
    )
]
DEFINITIONS = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"^\s*(?:export\s+)?class\s+(\w+)",
        r"^\s*model\s+(\w+)\s*\{",
        r"""^\s*CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?"?(\w+)""",
        r"""\bcreate_table\(\s*["'](\w+)""",
        r"""^\s*__tablename__\s*=\s*["'](\w+)""",
    )
]


def _table_key(name: str) -> str:
    """So that `order_items`, `OrderItem` and `orderItem` all match."""
    key = name.lower().replace("_", "")
    if key.endswith("ies"):
        return key[:-3] + "y"
    return key[:-1] if key.endswith("s") and not key.endswith("ss") else key


def definitions(
    diffs: list[FileDiff], tree: dict[str, list[str]], shown: dict[str, set[int]]
) -> list[Section]:
    """Model and table definitions behind the queries and migrations in the data files."""
    wanted: dict[str, str] = {}
    for diff in diffs:
        for pattern in DATA_NAMES:
            for name in pattern.findall(diff.patch):
                wanted.setdefault(_table_key(name), name)

    sections: dict[tuple, Section] = {}
    for key, name in wanted.items():
        for path, lines in tree.items():
            if is_test(path):
                continue
            for number, line in enumerate(lines, 1):
                match = next((m for p in DEFINITIONS if (m := p.search(line))), None)
                if not match:
                    continue
                # Django SQL names tables app_model
                defined = _table_key(match.group(1))
                if defined != key and _table_key(match.group(1).partition("_")[2]) != key:
                    continue
                start = number
                if line.strip().startswith("__tablename__"):
                    outer = enclosing_def(lines, number, path)
                    start = outer[1] if outer else number
                end = min(_block_end(lines, start - 1, path) + 1, start + MAX_BLOCK_LINES - 1)
                if set(range(start, end + 1)) <= shown.get(path, set()):
                    continue
                sections[(path, start)] = Section(f"definition of `{name}`", path, start, end)
    return list(sections.values())[:MAX_HITS]


# --- the blocks -----------------------------------------------------------------------------------


def render(sections: list[Section], tree: dict[str, list[str]], max_chars: int) -> str:
    """The references block, "" if nothing fits. Sections that would pass max_chars are left
    out whole. Repository text cannot close the block: its delimiter tags are broken up."""
    out, used = [], len("<untrusted_references>\n\n</untrusted_references>")
    for s in dict.fromkeys(sections):
        lines = tree[s.path]
        body = "\n".join(
            f"{n:>5} | {lines[n - 1][:MAX_LINE_CHARS]}" for n in range(s.start, s.end + 1)
        )
        text = f"--- {s.label}: {s.path} (lines {s.start}-{s.end})\n{body}"
        text = re.sub(r"<(/?)untrusted", r"<\1 untrusted", text, flags=re.IGNORECASE)
        if used + len(text) + 1 > max_chars:
            continue
        out.append(text)
        used += len(text) + 1
    if not out:
        return ""
    return "\n".join(["<untrusted_references>", *out, "</untrusted_references>"])


def build_references(diffs: list[FileDiff], tree: dict[str, str], max_chars: int) -> dict[str, str]:
    """{"callers": for correctness, security and quality; "data": for the data agent; "judge":
    both}. Each is at most max_chars; a block with nothing to show is left out."""
    files = {path: text.splitlines() for path, text in sorted(tree.items())}
    shown = _hidden_lines(diffs)

    code = [d for d in diffs if not is_test(d.path)]
    functions, fields, reads = [], [], []
    for diff in code:
        functions += changed_functions(diff, files.get(diff.path, []))
        fields += removed_fields(diff)
        reads += read_fields(diff)
    names: dict[str, str] = {}
    for found, kind in ((functions, "uses"), (fields, "removed field"), (reads, "read field")):
        for name in _useful(found):
            names.setdefault(name, kind)
    callers = grep(files, list(names.items()), shown) + surrounding(code, files)

    touched = data_files([d.path for d in diffs], {d.path: d.numbered_patch for d in diffs})
    data_diffs = [d for d in diffs if d.path in touched]
    data = definitions(data_diffs, files, shown) + surrounding(data_diffs, files)

    both = [s for pair in zip_longest(callers, data) for s in pair if s]
    blocks = {"callers": callers, "data": data, "judge": both}
    rendered = {key: render(sections, files, max_chars) for key, sections in blocks.items()}
    return {key: text for key, text in rendered.items() if text}


# --- the head commit ------------------------------------------------------------------------------


def read_tarball(data: bytes, skip_globs: tuple[str, ...]) -> dict[str, str]:
    """path -> text for the code files in a GitHub tarball. Read in memory, never extracted."""
    tree, total = {}, 0
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for member in tar:
            path = member.name.partition("/")[2]  # GitHub wraps everything in one directory
            if (
                not member.isfile()
                or member.size > MAX_FILE_BYTES
                or PurePosixPath(path).suffix.lower() not in CODE_EXTENSIONS
                or should_skip(path, skip_globs)
                or {"vendor", "node_modules", ".venv"} & set(PurePosixPath(path).parts)
            ):
                continue
            total += member.size
            if total > MAX_TREE_BYTES:
                break
            content = tar.extractfile(member).read()
            if b"\0" not in content:
                tree[path] = content.decode("utf-8", errors="replace")
    return tree
