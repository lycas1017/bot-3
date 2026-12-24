"""
apply_update.py
---------------
Слага обновлението от city_update.zip в папката на бота. Всеки файл, който се сменя, първо
се копира в backup_2026-12-02_city10/ (стария вид). Отчет: logs/update_city.log.
Пуска се от update_city.cmd, след това install_bot.py рестартира бота.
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
    """Валидира ZIP пътя и връща части и целеви път вътре в папката на бота."""
    normalized = name.replace("\\", "/")
    if not normalized or "\x00" in normalized or normalized.startswith("/") or ":" in normalized:
        raise RuntimeError(f"непозволен път в архива: {name}")
    parts = normalized.rstrip("/").split("/")
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise RuntimeError(f"непозволен път в архива: {name}")

    root = os.path.realpath(HERE)
    dst = os.path.realpath(os.path.join(root, *parts))
    try:
        inside = os.path.normcase(os.path.commonpath((root, dst))) == os.path.normcase(root)
    except ValueError:
        inside = False
    if not inside:
        raise RuntimeError(f"пътят излиза от папката на бота: {name}")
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
                    raise RuntimeError(f"повтарящ се път в архива: {info.filename}")
                seen.add(key)
                prepared.append((info, parts, dst))

            # Първо валидираме целия архив: не започваме подмяна, ако по-късен член е невалиден.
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
        lines.append("ГОТОВО: всички файлове са сменени.")
        code = 0
    except Exception as e:
        lines.append(f"ГРЕШКА: {e!r}")
        code = 1
    with open(LOG, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main())
