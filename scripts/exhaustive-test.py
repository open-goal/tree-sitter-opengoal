
#!/usr/bin/env python3

import argparse
import collections
import os
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from datetime import datetime


ERROR_RE = re.compile(
    r'\((ERROR|MISSING)\b.*?\[([0-9]+),\s*([0-9]+)\]'
)

ANSI = {
    "red": "\033[0;31m",
    "green": "\033[0;32m",
    "yellow": "\033[0;33m",
    "cyan": "\033[0;36m",
    "dim": "\033[2m",
    "reset": "\033[0m",
}


def color(name):
    if sys.stdout.isatty() and "NO_COLOR" not in os.environ:
        return ANSI[name]
    return ""


def normalize_line(line, prefix_length):
    """Produce a grouping key from a source line."""
    line = re.sub(r'\s+', ' ', line.strip())
    return line[:prefix_length] or "<empty line>"


def get_errors(output):
    """Extract all ERROR and MISSING nodes with their positions."""
    errors = []

    for match in ERROR_RE.finditer(output):
        errors.append({
            "type": match.group(1),
            "row": int(match.group(2)),
            "column": int(match.group(3)),
        })

    return errors


def parse_file(file, grammar_dir):
    """Run tree-sitter and return its diagnostics."""
    try:
        result = subprocess.run(
            ["yarn", "tree-sitter", "parse", str(file)],
            capture_output=True,
            text=True,
            errors="replace",
            cwd=grammar_dir,
        )
    except OSError as error:
        return {
            "success": False,
            "errors": [],
            "output": str(error),
        }

    output = result.stdout + result.stderr
    errors = get_errors(output)

    if result.returncode != 0 or errors:
        return {
            "success": False,
            "errors": errors,
            "output": output,
        }

    return {
        "success": True,
        "errors": [],
        "output": output,
    }


def analyze_file(file, target_dir, prefix_length, grammar_dir):
    """Parse a file and collect its first failure."""
    result = parse_file(file, grammar_dir)

    if result["success"]:
        return None

    errors = result["errors"]

    if errors:
        first = errors[0]
        line_number = first["row"] + 1
        column = first["column"] + 1

        try:
            source_lines = file.read_text(
                encoding="utf-8", errors="replace"
            ).splitlines()
            source_line = source_lines[first["row"]]
        except IndexError:
            source_line = "<source line unavailable>"

        grouping_key = normalize_line(
            source_line, prefix_length
        )

        return {
            "file": file,
            "relative": file.relative_to(target_dir),
            "line": line_number,
            "column": column,
            "source": source_line,
            "group": grouping_key,
            "error_type": first["type"],
            "errors": errors,
            "output": result["output"],
            "status": 0,
        }

    return {
        "file": file,
        "relative": file.relative_to(target_dir),
        "line": None,
        "column": None,
        "source": None,
        "group": "<parser failure without ERROR/MISSING node>",
        "error_type": "PARSER FAILURE",
        "errors": [],
        "output": result["output"],
        "status": 1,
    }


def build_groups(results, prefix_length, min_prefix=3):
    """Group failures by their longest shared token-boundary prefix."""
    candidates_by_item = []
    candidate_counts = collections.Counter()

    for item in results:
        if item["source"] is None:
            candidates_by_item.append(None)
            continue

        line = normalize_line(item["source"], prefix_length)

        # Generate prefixes ending at whitespace boundaries.
        candidates = {
            line[:match.start()].rstrip()
            for match in re.finditer(r'\s+', line)
        }

        # Allow identical complete lines to form a group.
        candidates.add(line)

        candidates = {
            candidate
            for candidate in candidates
            if len(candidate) >= min_prefix
        }

        candidates_by_item.append(candidates)
        candidate_counts.update(candidates)

    groups = collections.defaultdict(list)

    for item, candidates in zip(results, candidates_by_item):
        if candidates is None:
            # Parser failures without a source location.
            pass
        else:
            shared = [
                candidate
                for candidate in candidates
                if candidate_counts[candidate] > 1
            ]

            if shared:
                # Choose the most specific shared prefix.
                item["group"] = max(shared, key=len)
            else:
                # Preserve individual unmatched lines.
                item["group"] = normalize_line(
                    item["source"], prefix_length
                )

        groups[item["group"]].append(item)

    return groups


def sorted_groups(groups):
    """Sort groups by frequency, then alphabetically."""
    return sorted(
        groups.items(),
        key=lambda group: (-len(group[1]), group[0]),
    )


def write_report(report_file, target_dir, grammar_dir,
                 results, groups, total, passed, failed):
    """Write the complete diagnostic report."""
    with report_file.open("w", encoding="utf-8") as report:
        report.write("TREE-SITTER PARSE REPORT\n")
        report.write("=" * 70 + "\n")
        report.write(f"Date:    {datetime.now()}\n")
        report.write(f"Grammar: {grammar_dir}\n")
        report.write(f"Sources: {target_dir}\n")
        report.write(f"Total:   {total}\n")
        report.write(f"Passed:  {passed}\n")
        report.write(f"Failed:  {failed}\n")

        report.write("\n")
        report.write("=" * 70 + "\n")
        report.write("FAILURE GROUPS (MOST FREQUENT FIRST)\n")
        report.write("=" * 70 + "\n")

        for index, (key, members) in enumerate(
            sorted_groups(groups), 1
        ):
            report.write(
                f"\n[{index}] {len(members)} failures\n"
            )
            report.write(f"Pattern: {key}\n")

            for item in members:
                if item["line"] is not None:
                    report.write(
                        f"  {item['relative']}:{item['line']}"
                        f":{item['column']}\n"
                    )
                else:
                    report.write(
                        f"  {item['relative']} (no source location)\n"
                    )

        report.write("\n\n")
        report.write("=" * 70 + "\n")
        report.write("INDIVIDUAL FILE DIAGNOSTICS\n")
        report.write("=" * 70 + "\n")

        for item in results:
            report.write(
                f"\n{'-' * 70}\n"
            )
            report.write(
                f"FILE: {item['relative']}\n"
            )

            if item["line"] is not None:
                report.write(
                    f"LOCATION: {item['line']}:"
                    f"{item['column']}\n"
                )
                report.write(
                    f"SOURCE:   {item['source']}\n"
                )

            report.write(
                f"GROUP:    {item['group']}\n"
            )

            report.write("\nALL ERROR / MISSING NODES:\n")

            for error in item["errors"]:
                report.write(
                    f"  {error['type']} "
                    f"[{error['row']}, {error['column']}]\n"
                )

            if not item["errors"]:
                report.write("  No ERROR/MISSING nodes found.\n")

            report.write("\nCOMPLETE PARSER OUTPUT:\n")
            report.write(item["output"])
            report.write("\n")


def main():
    parser = argparse.ArgumentParser(
        description="Exhaustively parse GC files and group failures."
    )

    parser.add_argument("gc_directory")
    parser.add_argument(
        "grammar_directory",
        nargs="?",
        default=".",
    )
    parser.add_argument(
        "--report",
        default=None,
        help="Output report path (default: tree-sitter-report.txt)",
    )
    parser.add_argument(
        "--group-prefix",
        type=int,
        default=40,
        help="Maximum number of characters used when grouping source lines (default: 40)",
    )
    parser.add_argument(
        "--min-group-prefix",
        type=int,
        default=3,
        help="Minimum shared prefix length for grouping (default: 3)",
    )
    parser.add_argument(
        "--jobs",
        type=int,
        default=os.cpu_count() or 1,
        help=f"Number of parallel parser processes (default: {os.cpu_count() or 1})",
    )

    args = parser.parse_args()

    target_dir = Path(args.gc_directory).resolve()
    grammar_dir = Path(args.grammar_directory).resolve()

    if not target_dir.is_dir():
        parser.error(f"Not a directory: {target_dir}")

    if not grammar_dir.is_dir():
        parser.error(f"Not a directory: {grammar_dir}")

    if args.group_prefix < 1:
        parser.error("--group-prefix must be positive")

    if args.min_group_prefix < 3:
        parser.error("--min-group-prefix must be at least 3")

    if args.jobs < 1:
        parser.error("--jobs must be positive")

    if not shutil.which("yarn"):
        print("ERROR: yarn not found.", file=sys.stderr)
        return 1

    report_file = Path(args.report).resolve() if args.report else (
        grammar_dir / "tree-sitter-report.txt"
    )

    files = sorted(target_dir.rglob("*.gc"))

    if not files:
        print("WARNING: No .gc files found.")
        return 2

    print(f"Grammar: {grammar_dir}")
    print(f"Sources: {target_dir}")
    print(f"Files:   {len(files)}")
    print(f"Workers: {args.jobs}")
    print()

    results_by_index = {}

    passed = 0
    failed = 0

    progress_interval = max(1, len(files) // 20)
    is_tty = sys.stdout.isatty()

    # Parse files concurrently. Only the main thread prints output.
    with ThreadPoolExecutor(max_workers=args.jobs) as executor:
        futures = {
            executor.submit(
                analyze_file,
                file,
                target_dir,
                args.group_prefix,
                grammar_dir,
            ): index
            for index, file in enumerate(files)
        }

        for completed, future in enumerate(
            as_completed(futures), 1
        ):
            index = futures[future]

            try:
                item = future.result()
            except Exception as error:
                file = files[index]

                item = {
                    "file": file,
                    "relative": file.relative_to(target_dir),
                    "line": None,
                    "column": None,
                    "source": None,
                    "group": "<internal analysis failure>",
                    "error_type": "ANALYSIS FAILURE",
                    "errors": [],
                    "output": str(error),
                    "status": 1,
                }

            results_by_index[index] = item

            if item is None:
                passed += 1
            else:
                failed += 1

            remaining = len(files) - completed

            # Update progress without allowing worker output to interfere.
            if is_tty:
                print(
                    f"\r\033[K{color('yellow')}"
                    f"[{completed}/{len(files)}] "
                    f"{remaining} remaining"
                    f"{color('reset')}",
                    end="",
                    flush=True,
                )
            elif completed % progress_interval == 0 or completed == len(files):
                print(
                    f"Progress: {completed}/{len(files)} "
                    f"({remaining} remaining)"
                )

    if is_tty:
        print("\r\033[K", end="")

    # Restore original file ordering for deterministic output.
    results = [
        results_by_index[index]
        for index in range(len(files))
        if results_by_index[index] is not None
    ]

    # Build failure groups using common prefixes.
    groups = build_groups(
        results,
        args.group_prefix,
        args.min_group_prefix,
    )

    # Print individual failures.
    for item in results:
        if item["line"] is not None:
            location = (
                f"{item['file']}:"
                f"{item['line']}:"
                f"{item['column']}"
            )

            print(
                f"{color('red')}FAIL{color('reset')} "
                f"{color('cyan')}{location}{color('reset')}"
            )
        else:
            print(
                f"{color('red')}FAIL{color('reset')} "
                f"{item['file']}"
                " (no source location)"
            )

    print()

    # Print groups, sorted by frequency.
    print("=" * 70)
    print(" FAILURE GROUPS (MOST FREQUENT FIRST)")
    print("=" * 70)

    for index, (key, members) in enumerate(
        sorted_groups(groups), 1
    ):
        count = len(members)

        print()
        print(
            f"{color('red')}{count:4} failures"
            f"{color('reset')}  [{index}]"
        )
        print(f"      {key}")

        for item in members[:5]:
            if item["line"] is not None:
                print(
                    f"      {item['file']}:"
                    f"{item['line']}:"
                    f"{item['column']}"
                )
            else:
                print(f"      {item['file']}")

        if count > 5:
            print(f"      ... and {count - 5} more")

    # Final summary.
    print()
    print("=" * 70)
    print(" RESULTS")
    print("=" * 70)

    print(f"Total:  {len(files)}")
    print(
        f"{color('green')}Passed: {passed}{color('reset')}"
    )
    print(
        f"{color('red')}Failed: {failed}{color('reset')}"
    )

    # Generate the detailed report.
    write_report(
        report_file,
        target_dir,
        grammar_dir,
        results,
        groups,
        len(files),
        passed,
        failed,
    )

    print()
    print(f"Full report: {report_file}")

    if failed:
        return 1

    print("\nAll files parsed successfully!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
