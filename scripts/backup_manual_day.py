"""Explicit one-day backup. Dry run unless --upload is supplied."""
import argparse
import datetime
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from services import drive_backup as d
from services.manual_archive import day_of

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("date", type=datetime.date.fromisoformat)
    parser.add_argument("--upload", action="store_true")
    args = parser.parse_args()
    day = args.date.isoformat()
    folder = Path(d.IMAGE_DIR) / "manual"
    jobs = [j for j in (folder / ".drive_pending").glob("manual_*.jpg.json")
            if day_of(j.stem) == day]
    print(day, len(jobs), "queued manual photos")
    if jobs and args.upload:
        import fcntl
        from services import drive_spool, storage_manager
        from services.manual_archive import drain
        with drive_spool.DB.with_suffix(".worker.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with storage_manager.connect() as db:
                if db.execute("SELECT paused FROM workers WHERE provider='drive'").fetchone()[0]:
                    raise SystemExit("Drive paused")
            drain(folder, day, len(jobs))
