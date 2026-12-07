"""Prepare external specifications and export Spex bundles."""

from __future__ import annotations

import json
from pathlib import Path

from cli import ArgumentParser
from common import logger
from export_bundle import publish_export
from export_candidate import read_marker
from export_sources import prepare_external
from spec_session import SessionError


def _build_parser():
    parser = ArgumentParser(
        prog="spex export",
        description="Prepare an external specification or publish a Spex bundle.",
        usage=(
            "%(prog)s --candidate <spec-dir> [--json] <destination>\n"
            "       %(prog)s --candidate <prepared-dir> --preview [--json] <destination>\n"
            "       %(prog)s --prepare --source-dir <dir> --name <name> --spec <file> [options]"
        ),
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--prepare", action="store_true",
                      help="Prepare an external specification and return candidate JSON")
    mode.add_argument("--candidate", type=Path, metavar="<spec-dir>",
                      help="Publish a native Spex or prepared external directory")
    parser.add_argument("--preview", action="store_true",
                        help="List files from a prepared external candidate as JSON")
    parser.add_argument("--json", action="store_true", help="Print publication result as JSON")
    parser.add_argument("destination", nargs="?", help="Output directory, ZIP, or tar.gz")
    source = parser.add_argument_group("External preparation options")
    source.add_argument("--source-dir", type=Path, help="Root of the external source files")
    source.add_argument("--name", help="Name of the prepared specification")
    source.add_argument("--spec", help="Source-relative main Markdown document")
    source.add_argument("--description", help="Specification description")
    source.add_argument("--task", help="Source-relative task file to export unchanged")
    source.add_argument("--document", action="append", dest="documents",
                        help="Source-relative supporting Markdown document (repeatable)")
    source.add_argument("--asset", action="append", dest="assets",
                        help="Source-relative attachment file or directory (repeatable)")
    source.add_argument("--field", action="append", dest="fields", metavar="KEY=JSON",
                        help="Additional metadata field (repeatable)")
    source.add_argument("--task-mode", choices=("software", "general"),
                        help="Required task mode for the prepared spec")
    source.add_argument("--branch",
                        help="Development baseline branch (default: current workspace branch)")
    return parser


def _run(parser, args):
    options = vars(args).copy()
    prepare = options.pop("prepare")
    candidate = options.pop("candidate")
    preview = options.pop("preview")
    as_json = options.pop("json")
    destination = options.pop("destination")
    options = {key: value for key, value in options.items() if value is not None}

    if prepare:
        if preview:
            parser.error("--preview requires --candidate with a prepared external directory")
        if destination is not None:
            parser.error("--prepare does not accept a destination")
        if not all(options.get(key) for key in ("source_dir", "name", "spec")):
            parser.error("--prepare requires --source-dir, --name, and --spec")
        if "task_mode" not in options:
            parser.error("--prepare requires --task-mode software or general (meta.json task_mode)")
        directory = prepare_external(**options)
        marker = read_marker(directory)
        result = {
            "candidate_path": str(directory),
            "spec_name": directory.name,
            "task_status": marker["task_status"],
            "task_source": marker["task_source"],
        }
        if "task_diagnostic" in marker:
            result["task_diagnostic"] = marker["task_diagnostic"]
        return json.dumps(result, ensure_ascii=False)

    if options:
        parser.error("external preparation options require --prepare")
    if not destination:
        parser.error("--candidate requires a destination")
    result = publish_export(candidate, destination, preview=preview)
    return json.dumps(result, ensure_ascii=False) if as_json or preview else result["output_path"]


def main(argv=None):
    parser = _build_parser()
    args = parser.parse_intermixed_args(argv)
    try:
        output = _run(parser, args)
    except (OSError, ValueError, SessionError) as exc:
        logger.error("Error: %s", exc)
        raise SystemExit(1) from exc
    print(output)
