"""Command-line interface."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

from . import __version__
from .converter import ConversionOptions, convert_3mf_to_step


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="3mf-to-step",
        description="将 3MF 三角网格转换为 STEP 分面壳体/实体。",
    )
    parser.add_argument("input", type=Path, help="输入 .3mf 文件")
    parser.add_argument("output", type=Path, nargs="?", help="输出 .step/.stp 文件")
    parser.add_argument(
        "--tolerance",
        type=float,
        default=0.001,
        metavar="MM",
        help="三角面缝合公差，单位 mm（默认：0.001）",
    )
    parser.add_argument("--no-sew", action="store_true", help="不缝合三角面，仅输出面集合")
    parser.add_argument("--no-solid", action="store_true", help="闭合网格也不转换为实体")
    parser.add_argument(
        "--no-optimize",
        action="store_true",
        help="不合并共面三角面（通常会增加内存与文件大小）",
    )
    parser.add_argument(
        "--triangle-budget",
        type=int,
        default=100000,
        metavar="N",
        help="进入 STEP 前的总三角面上限；0 表示禁用减面（默认：100000）",
    )
    parser.add_argument(
        "--split",
        action="store_true",
        help="按顶层 Build 项拆分为多个 STEP，输出到 *_parts 文件夹",
    )
    parser.add_argument(
        "--schema",
        choices=("AP203", "AP214", "AP242DIS"),
        default="AP214",
        help="STEP 协议版本（默认：AP214）",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    output = args.output or args.input.with_suffix(".step")
    options = ConversionOptions(
        sew=not args.no_sew,
        make_solids=not args.no_solid,
        tolerance_mm=args.tolerance,
        schema=args.schema,
        split_build_items=args.split,
        merge_coplanar_faces=not args.no_optimize,
        triangle_budget=args.triangle_budget,
    )
    try:
        report = convert_3mf_to_step(args.input, output, options, progress=print)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    print(
        f"已生成：{report.output_path}（{len(report.output_paths)} 个 STEP）\n"
        f"单位：{report.unit}；模型文档：{report.model_documents}；"
        f"Build 项：{report.build_items}；实例：{report.mesh_instances}；"
        f"输入三角面：{report.input_triangles}；写入面：{report.written_faces}；"
        f"闭合实体：{report.closed_solids}；开放壳体：{report.open_shells}；"
        f"跳过退化面：{report.skipped_degenerate_triangles}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
