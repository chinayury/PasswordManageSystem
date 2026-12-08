"""v0.1.0 第七轮交付打包脚本（无 Git 仓库方案）。

按全局开发规范 §三 3.2 与 §5.4：
- 产物命名 app_YYYYMMDD_HHMMSS.zip
- 敏感文件双排除（.env / 密钥 / 证书 / 日志 / 数据库 / __pycache__ / 临时目录）
- 仅归档正式交付产物，不含原始素材与历史交付包
"""
import os
import sys
import zipfile
from datetime import datetime

ROOT = os.path.dirname(os.path.abspath(__file__))
STAMP = datetime.now().strftime("%Y%m%d_%H%M%S")
OUT_NAME = f"app_{STAMP}.zip"
OUT_PATH = os.path.join(os.path.dirname(ROOT), OUT_NAME)

# 目录级排除（相对项目根）
EXCLUDE_DIRS = {
    "__pycache__", ".pytest_cache", ".zcode", ".mimosa",
    ".tmpsearch", ".tmpsearch2", "node_modules",
    "logs", "uploads", "backups", "legacy_v0", "data", ".git", "instance",
    "build", "dist", "_tmp_run", "docs-archive",
}
EXCLUDE_DIRS_LOWER = {name.lower() for name in EXCLUDE_DIRS}

# 文件级排除（精确名 / 后缀）
EXCLUDE_FILES = {
    ".env", "password_manager.db", "password_manager.db-wal",
    "password_manager.db-shm", ".DS_Store", "Thumbs.db",
}
EXCLUDE_SUFFIX = (
    ".pyc", ".log", ".pyd", ".zip", ".db", ".db-wal", ".db-shm",
    ".restore_staged", ".restore_lock",
)

# 文件级精确排除：PyInstaller 构建配置按惯例不入交付包（源码运行/Docker 不依赖）
EXCLUDE_EXACT = {"password_manager.spec"}


def _is_sensitive_name(name: str) -> bool:
    lower = name.lower()
    if lower == ".env.example":
        return False
    if lower == ".env" or lower.startswith(".env."):
        return True
    if lower.endswith((
        ".env", ".db", ".sqlite", ".sqlite3", ".log", ".pyc", ".key", ".pem",
        ".restore_staged", ".restore_lock", "-wal", "-shm", "-journal",
    )):
        return True
    return ".db-" in lower or ".sqlite-" in lower or ".restore_staged_" in lower


def should_exclude(rel_path: str) -> bool:
    parts = rel_path.replace("\\", "/").split("/")
    for part in parts:
        if part.lower() in EXCLUDE_DIRS_LOWER:
            return True
    name = parts[-1]
    if _is_sensitive_name(name):
        return True
    if name.lower() in {item.lower() for item in EXCLUDE_FILES | EXCLUDE_EXACT}:
        return True
    if name.lower().endswith(EXCLUDE_SUFFIX):
        return True
    return False


def main() -> int:
    added, skipped = [], []
    with zipfile.ZipFile(OUT_PATH, "w", zipfile.ZIP_DEFLATED) as zf:
        for dirpath, dirnames, filenames in os.walk(ROOT):
            # 原地剪枝，避免进入排除目录
            dirnames[:] = [d for d in dirnames if d.lower() not in EXCLUDE_DIRS_LOWER]
            for fn in filenames:
                full = os.path.join(dirpath, fn)
                rel = os.path.relpath(full, ROOT)
                if should_exclude(rel):
                    skipped.append(rel)
                    continue
                zf.write(full, os.path.join("PasswordManageSystem", rel))
                added.append(rel)

    size_mb = os.path.getsize(OUT_PATH) / (1024 * 1024)
    print(f"交付包已生成：{OUT_PATH}")
    print(f"  纳入文件：{len(added)} 个，包体 {size_mb:.2f} MB")
    print(f"  排除文件：{len(skipped)} 个")
    # 敏感文件自检：包内不得出现任何敏感名
    with zipfile.ZipFile(OUT_PATH) as zf:
        names = zf.namelist()
    leaked = [n for n in names
              if should_exclude(n) or n.endswith("__pycache__")]
    if leaked:
        print("[FAIL] 包内发现敏感/临时文件：")
        for n in leaked[:20]:
            print("   ", n)
        os.remove(OUT_PATH)
        return 1
    print("[OK] 敏感文件零泄露（.env / 数据库 / 日志 / __pycache__ 均不在包内）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
