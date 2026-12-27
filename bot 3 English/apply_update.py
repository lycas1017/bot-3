"""
apply_update.py
---------------
Puts the update from city_update.zip into the bot's folder. Every file that gets replaced is first
copied to backup_2026-12-02_city10/ (the old version). Report: logs/update_city.log.
Started by update_city.cmd; after that install_bot.py restarts the bot.
"""
import os
import shutil
import sys
import time
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ZIP = os.path.join(HERE, "city_update.zip")
BACKUP = os.path.join(HERE, "backup_2026-12-02_city10")
LOG = os.path.join(HERE, "logs", "update_city.log")


def _safe_destination(name):
    """Validates the ZIP path and returns its parts and a target path inside the bot's folder."""
    normalized = name.replace("\\", "/")
    if not normalized or "\x00" in normalized or normalized.startswith("/") or ":" in normalized:
        raise RuntimeError(f"path not allowed in the archive: {name}")
    parts = normalized.rstrip("/").split("/")
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise RuntimeError(f"path not allowed in the archive: {name}")

    root = os.path.realpath(HERE)
    dst = os.path.realpath(os.path.join(root, *parts))
    try:
        inside = os.path.normcase(os.path.commonpath((root, dst))) == os.path.normcase(root)
    except ValueError:
        inside = False
    if not inside:
        raise RuntimeError(f"the path leaves the bot's folder: {name}")
    return parts, dst


def main():
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    lines = [f"apply_update.py {time.strftime('%Y-%m-%d %H:%M:%S')}"]
    try:
        with zipfile.ZipFile(ZIP) as z:
            prepared = []
            seen = set()
            for info in z.infolist():
                parts, dst = _safe_destination(info.filename)
                if info.is_dir():
                    continue
                key = os.path.normcase(dst)
                if key in seen:
                    raise RuntimeError(f"repeated path in the archive: {info.filename}")
                seen.add(key)
                prepared.append((info, parts, dst))

            # Validate the whole archive first: do not start replacing files if a later member is invalid.
            for info, parts, dst in prepared:
                name = info.filename
                if os.path.exists(dst):
                    bak = os.path.join(BACKUP, *parts)
                    if not os.path.exists(bak):
                        os.makedirs(os.path.dirname(bak), exist_ok=True)
                        shutil.copy2(dst, bak)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                tmp = dst + ".new"
                with z.open(info) as src, open(tmp, "wb") as out:
                    shutil.copyfileobj(src, out)
                os.replace(tmp, dst)
                lines.append(f"OK {name}")
        lines.append("DONE: all files are replaced.")
        code = 0
    except Exception as e:
        lines.append(f"ERROR: {e!r}")
        code = 1
    with open(LOG, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main())
