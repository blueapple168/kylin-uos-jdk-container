#!/usr/bin/env python3
"""把各构建产物里的 tag / JDK 版本合并进 README.md 的版本表。

用法:
    update-readme.py <结果目录>          就地更新 README.md，有变化则打印 changed
    update-readme.py <结果目录> --check   只检查，需要更新则退出码 10

结果目录里每个文件形如:
    {"variant":"jdk8/Dockerfile","dir":"jdk8","tag":"uos-20-1070a-openjdk-...",
     "java_version":"1.8.0_422","os":"uos","osver":"20-1070a",
     "vendor":"openjdk","flavor":""}

为什么是"合并"而不是"覆盖":
    定时 bump 每次只改 1~3 个 Dockerfile，产物里也只有这几个变体的结果。
    若直接用产物整表覆盖，README 会被削成只剩本次构建的那几行。
    因此这里按"变体家族"做 upsert —— 同家族的新结果替换旧行，其它行原样保留。
"""
import json
import re
import sys
from pathlib import Path

BEGIN = "<!-- VERSIONS:BEGIN"
END = "<!-- VERSIONS:END -->"

VARIANT_FILE = Path(__file__).resolve().parent.parent / "variants.txt"

# 表头与分隔行，解析旧表时要跳过
HEADER_CELLS = {"镜像 tag", "镜像内 java-version", "镜像内 `java-version`"}
SEP_RE = re.compile(r"^-{3,}$")


def load_variants() -> list[dict]:
    """读 .github/variants.txt，取出每个变体的 (os, osver, vendor, flavor)。"""
    rows: list[dict] = []
    if not VARIANT_FILE.exists():
        print(f"未找到 {VARIANT_FILE}，无法判定变体家族", file=sys.stderr)
        return rows
    for line in VARIANT_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        f = line.split("|")
        if len(f) < 9:
            continue
        rows.append(
            {"os": f[5], "osver": f[6], "vendor": f[7], "flavor": f[8]}
        )
    return rows


VARIANTS = load_variants()
FLAVORS = sorted({v["flavor"] for v in VARIANTS if v["flavor"]})


def family_of(tag: str):
    """tag -> 变体家族键 (前缀, 后缀, JDK 主版本)；判定不了返回 None。

    tag 形如 {os}-{osver}-{vendor}-{版本}[-{flavor}]，
    同家族的 tag 才是同一个变体的不同版本，合并只在这个范围内发生。
    """
    for v in VARIANTS:
        prefix = f"{v['os']}-{v['osver']}-{v['vendor']}-"
        if not tag.startswith(prefix):
            continue
        rest = tag[len(prefix):]
        flavor = v["flavor"]
        if flavor:
            suffix = f"-{flavor}"
            if not rest.endswith(suffix):
                continue
            rest = rest[: -len(suffix)]
        else:
            # 无 flavor 的变体不得吞掉带 flavor 的同主版本 tag
            if any(rest.endswith(f"-{f}") for f in FLAVORS):
                continue
        return (prefix, f"-{flavor}" if flavor else "", rest.split(".")[0])
    return None


def load_new(results_dir: Path) -> list[dict]:
    rows = []
    for f in sorted(results_dir.glob("*.json")):
        try:
            r = json.loads(f.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            print(f"跳过无法解析的 {f.name}: {exc}", file=sys.stderr)
            continue
        if r.get("tag"):
            rows.append(r)
    return rows


def parse_existing(lines: list[str]) -> list[dict]:
    """从 README 现有的版本表里解析出已有行。"""
    rows = []
    for line in lines:
        if not line.startswith("|"):
            continue
        cells = [c.strip().strip("`").strip() for c in line.strip().strip("|").split("|")]
        if len(cells) != 2:
            continue
        tag, java_ver = cells
        if tag in HEADER_CELLS or SEP_RE.match(tag) or not tag:
            continue
        rows.append({"tag": tag, "java_version": java_ver})
    return rows


def merge(existing: list[dict], new: list[dict]) -> list[dict]:
    new_fams = {family_of(r["tag"]) for r in new} - {None}
    # 家族不在本次构建范围内的旧行原样保留；家族为 None 的未知行也保留
    kept = [r for r in existing if family_of(r["tag"]) not in new_fams]
    merged: list[dict] = []
    seen: set[str] = set()
    for r in sorted(kept + new, key=lambda r: r.get("tag", "")):
        tag = r.get("tag", "")
        if not tag or tag in seen:
            continue
        seen.add(tag)
        merged.append(r)
    return merged


def render(rows: list[dict]) -> list[str]:
    lines = [
        f"{BEGIN} 本块由构建工作流自动重写，不要手工编辑 -->",
        "| 镜像 tag | 镜像内 `java -version` |",
        "|---|---|",
    ]
    for r in rows:
        tag = r.get("tag") or "-"
        java_ver = r.get("java_version") or "-"
        lines.append(f"| `{tag}` | `{java_ver}` |")
    lines.append(END)
    return lines


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    results_dir = Path(sys.argv[1])
    check_only = "--check" in sys.argv

    new = load_new(results_dir)
    if not new:
        print("未找到任何构建结果，跳过 README 更新", file=sys.stderr)
        return 0

    readme = Path("README.md")
    text = readme.read_text(encoding="utf-8")
    lines = text.splitlines()

    start = next((i for i, l in enumerate(lines) if l.startswith(BEGIN)), None)
    end = next((i for i, l in enumerate(lines) if l.strip() == END), None)
    if start is None or end is None or end < start:
        print("README.md 里找不到 VERSIONS 标记块，跳过", file=sys.stderr)
        return 0

    existing = parse_existing(lines[start:end + 1])
    merged = merge(existing, new)
    new_block = render(merged)
    new_text = "\n".join(lines[:start] + new_block + lines[end + 1:]) + "\n"

    if new_text == text:
        print("README 版本表无变化")
        return 0

    if check_only:
        print("需要更新")
        return 10

    readme.write_text(new_text, encoding="utf-8")
    print("changed")
    print(
        f"README 版本表已更新：本次构建 {len(new)} 个变体，"
        f"合并后共 {len(merged)} 行（保留原有 {len(existing)} 行中的 "
        f"{len(merged) - len(new)} 行）"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
