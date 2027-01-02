"""Exercise native empty-copy initialization, then reopen it with the legacy store."""

import argparse
import subprocess
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from worktrace.storage.db import WorkTraceDB


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="worktrace_native_init_") as directory:
        data_dir = Path(directory) / "copy"
        data_dir.mkdir()
        command = [str(args.exe.resolve(strict=True)), "--init-copy", "--data-dir", str(data_dir)]
        subprocess.run(command, cwd=directory, timeout=10, check=True, capture_output=True)
        db_path = data_dir / "worktrace.db"
        if not (data_dir / ".worktrace-native-copy").is_file() or not db_path.is_file():
            raise RuntimeError("Native initialization did not create the database and isolation marker")
        with closing(WorkTraceDB(db_path)) as legacy:
            if legacy.query_saved_reports() or legacy.search("native smoke"):
                raise RuntimeError("The new native database was not empty")
            report_id = legacy.insert_saved_report(
                report_type="daily", report_date="2025-03-05", start_date="2025-03-05", end_date="2025-03-05",
                markdown="# Synthetic native smoke", source="manual",
            )
            if legacy.get_saved_report(report_id)["markdown"] != "# Synthetic native smoke":
                raise RuntimeError("The legacy store could not write into the native database")
        before = db_path.read_bytes()
        result = subprocess.run(command, cwd=directory, timeout=10, check=False, capture_output=True)
        if result.returncode == 0 or db_path.read_bytes() != before:
            raise RuntimeError("Native initialization did not preserve the existing database")
    print("Native empty-copy initialization smoke passed.")


if __name__ == "__main__":
    main()
