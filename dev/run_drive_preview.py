"""Local fake camera + real Google Drive, confined to the TEST child folder."""
import logging
import os
from pathlib import Path
import runpy
import secrets
import sys
import tempfile
import threading

repo = Path(__file__).resolve().parents[1]
base = Path(tempfile.gettempdir()) / "springxyz_drive_test"
sys.path[:0] = [str(repo / "dev/fakes"), str(repo)]
os.environ.update(SPRINGXYZ_BASE_DIR=str(base), XYZ_BASE_DIR=str(base),
                  XYZ_DRIVE_TOKEN_FILE=str(repo / "drive_token.json"),
                  XYZ_DRIVE_SPOOL=str(base / "spool"),
                  XYZ_DRIVE_UPLOAD_DB=str(base / "upload.sqlite3"),
                  XYZ_DRIVE_BACKUP_ENABLED="false", SERVER_HOST="127.0.0.1",
                  SERVER_PORT="3001", XYZ_CONTROL_PASSWORD=secrets.token_urlsafe(8))
import config
from services import drive_backup as drive

def main():
    import socket
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 3001))
    drive.validate_destination()
    parent = drive.DRIVE_FOLDER_ID
    target = drive.ensure_folder(parent, "TEST")
    if not target or target == parent:
        raise RuntimeError("Invalid TEST folder")
    config.DRIVE_FOLDER_ID = drive.DRIVE_FOLDER_ID = target
    os.environ["XYZ_DRIVE_FOLDER_ID"] = target
    from services import storage_manager as manager, manual_archive
    manager.set_mode("drive")
    print("Open TEST: https://drive.google.com/drive/folders/" + target, flush=True)
    print("Local preview http://127.0.0.1:3001  Password:", config.CONTROL_PASSWORD, flush=True)

    def worker():
        while True:
            try:
                with manager.connect() as db:
                    paused = db.execute("SELECT paused FROM workers WHERE provider='drive'").fetchone()[0]
                root = config.IMAGE_DIR / "manual"
                if not paused and any((root / ".drive_pending").glob("*.json")):
                    manual_archive.drain(root)
                    manual_archive.index.cache_clear()
                    if not any((root / ".drive_pending").glob("*.json")):
                        print("Drive TEST upload verified", flush=True)
            except Exception:
                logging.exception("TEST upload retry pending")
            threading.Event().wait(10)

    threading.Thread(target=worker, daemon=True).start()
    runpy.run_path(str(repo / "server.py"), run_name="__main__")

if __name__ == "__main__":
    main()
