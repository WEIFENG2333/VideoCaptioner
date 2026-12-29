"""发版时从桌面构建产物生成 ``vc-backend/src/config/releases.ts`` 可直接粘贴的 TypeScript 版本条目。

更新与公告后端（``WEIFENG2333/vc-backend``）改为代码驱动配置后，不再走 ``POST /api/admin/release``
或飞书多维表格；二进制仍托管在 GitHub Release，这里只扫描可自更新的 zip 资产并计算真实
``url`` / ``sha256`` / ``size``。资产名由 ``scripts/build_desktop.py`` 决定：

    VideoCaptioner-{version}-windows-x64.zip       Windows onedir 目录包
    VideoCaptioner-{version}-macos-x64-app.zip     macOS .app 包
    VideoCaptioner-{version}-macos-arm64-app.zip   macOS .app 包
    （macOS 非 -app 的裸 onedir 包、setup.exe、dmg 不参与自更新，自动跳过）

用法：
    python scripts/register_release.py \
        --tag v2.0.0 --repo WEIFENG2333/VideoCaptioner \
        --artifacts ./artifacts [--notes "本次更新…"] [--rollout 100] \
        [--output release-entry.ts]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

_NAME = re.compile(
    r"^VideoCaptioner-(?P<ver>.+?)-(?P<os>windows|macos)-(?P<arch>[a-z0-9]+)(?P<app>-app)?\.zip$"
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _platform_key(name: str) -> str | None:
    """资产名 → 平台键；不参与自更新的资产返回 None。"""
    m = _NAME.match(name)
    if not m:
        return None
    if m["os"] == "macos":
        return f"macos-{m['arch']}" if m["app"] else None  # 仅 .app 参与更新
    return f"windows-{m['arch']}"


def build_platforms(artifacts: Path, repo: str, tag: str) -> dict[str, dict[str, object]]:
    platforms: dict[str, dict[str, object]] = {}
    for zip_path in sorted(artifacts.rglob("VideoCaptioner-*.zip")):
        key = _platform_key(zip_path.name)
        if not key:
            continue
        platforms[key] = {
            "url": f"https://github.com/{repo}/releases/download/{tag}/{zip_path.name}",
            "sha256": _sha256(zip_path),
            "size": zip_path.stat().st_size,
        }
    return platforms


def format_release_snippet(
    version: str,
    notes: str,
    platforms: dict[str, dict[str, object]],
    *,
    rollout_percent: int = 100,
) -> str:
    """生成可直接粘贴进 ``vc-backend/src/config/releases.ts`` ``RELEASES`` 数组的 TS 条目。"""
    lines = [
        "{",
        f"  version: {json.dumps(version, ensure_ascii=False)},",
        f"  notes: {json.dumps(notes, ensure_ascii=False)},",
        "  enabled: true,",
        f"  rolloutPercent: {rollout_percent},",
        "  platforms: {",
    ]
    for key in sorted(platforms):
        asset = platforms[key]
        lines.extend(
            [
                f"    {json.dumps(key)}: {{",
                f"      url: {json.dumps(asset['url'], ensure_ascii=False)},",
                f"      sha256: {json.dumps(asset['sha256'])},",
                f"      size: {asset['size']},",
                "    },",
            ]
        )
    lines.extend(["  },", "},"])
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--tag", required=True, help="Release tag，如 v2.0.0")
    parser.add_argument("--repo", required=True, help="owner/name，如 WEIFENG2333/VideoCaptioner")
    parser.add_argument("--artifacts", required=True, type=Path, help="含 zip 资产的目录（递归扫描）")
    parser.add_argument("--notes", default="", help="更新说明")
    parser.add_argument("--rollout", type=int, default=100, help="灰度百分比 0-100（默认 100）")
    parser.add_argument("--output", type=Path, default=None, help="可选：写入 TypeScript 片段文件")
    args = parser.parse_args()

    if not 0 <= args.rollout <= 100:
        print("✗ --rollout 必须在 0-100 之间", file=sys.stderr)
        return 1

    version = args.tag.lstrip("vV")
    platforms = build_platforms(args.artifacts, args.repo, args.tag)
    if not platforms:
        print(
            f"✗ 未在 {args.artifacts} 找到可发布资产（VideoCaptioner-*-{{windows,macos}}-*.zip）",
            file=sys.stderr,
        )
        return 1

    notes = args.notes.strip() or f"VideoCaptioner {version}"
    snippet = format_release_snippet(
        version,
        notes,
        platforms,
        rollout_percent=args.rollout,
    )

    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(snippet + "\n", encoding="utf-8")

    print(snippet)
    print(
        f"\n# 已生成 {version}（{len(platforms)} 个平台：{', '.join(sorted(platforms))}）",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
