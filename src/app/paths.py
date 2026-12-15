"""路径解析模块。

统一解决两类运行形态下的可写数据目录问题：
- 源码运行：项目根目录 = 从本文件逐级向上查找，最先包含 ``pyproject.toml``
  或 ``run.py`` / ``wsgi.py`` 的目录（兼容 ``src/app`` 标准布局与旧扁平布局，
  布局调整无需改本文件）；
- PyInstaller 打包运行：可执行文件所在目录（而 *不是* sys._MEIPASS
  临时解压目录——旧版把数据库/上传目录放进 _MEIPASS，重启后数据全部丢失）；
- wheel 安装运行：用户可写数据目录，并从旧版 site-packages 相邻位置或项目根迁移存量数据。
"""
import logging
import os
import shutil
import sqlite3
import sys
import tempfile

logger = logging.getLogger(__name__)

# 用于判定"项目根"的标记文件（任一存在即视为项目根）
_ROOT_MARKERS = ("pyproject.toml", "run.py", "wsgi.py")
_RUNTIME_FILES = (
    ".env", "password_manager.db", "password_manager.db-wal",
    "password_manager.db-shm",
)
_RUNTIME_DIRS = ("uploads", "backups", "logs")
_MIGRATION_MARKER = ".legacy-migration-complete"


def _user_data_dir() -> str:
    """wheel 安装形态使用的用户可写数据目录，避免写入 site-packages。"""
    if os.name == "nt":
        root = os.getenv("LOCALAPPDATA") or os.path.expanduser("~/AppData/Local")
    elif sys.platform == "darwin":
        root = os.path.expanduser("~/Library/Application Support")
    else:
        root = os.getenv("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.join(root, "PasswordManageSystem")


def _has_runtime_data(path: str) -> bool:
    return any(os.path.exists(os.path.join(path, name)) for name in _RUNTIME_FILES)


def _is_installed_package_path(path: str) -> bool:
    parts = path.replace("\\", "/").split("/")
    return any(part.lower() in {"site-packages", "dist-packages"} for part in parts)


def _legacy_candidates(here: str) -> list[str]:
    """列出旧版可能使用过的数据目录：项目根与旧的包父目录。"""
    candidates = []
    cur = here
    while True:
        if os.path.exists(os.path.join(cur, "pyproject.toml")):
            candidates.append(cur)
            break
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    candidates.append(os.path.dirname(os.path.dirname(here)))
    return list(dict.fromkeys(candidates))


def _migrate_legacy_db(source: str, target: str) -> None:
    """用 SQLite 在线备份 API 生成一致快照，再原子发布到目标路径。"""
    if not os.path.isfile(source):
        return
    os.makedirs(os.path.dirname(target) or ".", mode=0o700, exist_ok=True)
    fd, staged = tempfile.mkstemp(
        prefix=".pdm-migrate-", suffix=".db",
        dir=os.path.dirname(target) or ".",
    )
    os.close(fd)
    try:
        src = sqlite3.connect(source)
        dst = sqlite3.connect(staged)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        os.replace(staged, target)
    except Exception:
        try:
            os.remove(staged)
        except OSError:
            logger.debug("清理迁移暂存数据库失败: %s", staged, exc_info=True)
        raise


def _tighten_secret_file(path: str) -> None:
    if os.name == "nt":
        return
    try:
        os.chmod(path, 0o600)
    except OSError:
        logger.warning("无法收紧密钥文件权限: %s", path, exc_info=True)


def _write_marker(target: str) -> None:
    """写入迁移完成标记，标记该目录已完成一次性初始化。"""
    os.makedirs(target, mode=0o700, exist_ok=True)
    marker = os.path.join(target, _MIGRATION_MARKER)
    with open(marker, "w", encoding="utf-8") as handle:
        handle.write("migrated\n")
        handle.flush()
        os.fsync(handle.fileno())


def _migrate_legacy_data(legacy_dirs, target: str) -> None:
    """把旧版数据迁移到用户目录；成功后写标记，保证重复启动幂等。"""
    if isinstance(legacy_dirs, str):
        legacy_dirs = [legacy_dirs]
    marker = os.path.join(target, _MIGRATION_MARKER)
    if os.path.exists(marker):
        return
    sources = [path for path in dict.fromkeys(legacy_dirs) if _has_runtime_data(path)]
    if not sources:
        # 无旧数据可迁移：目标目录里的内容就是本机首次运行生成的，
        # 补写标记让后续启动直接返回，避免把正常启动误判为数据冲突。
        if _has_runtime_data(target):
            _write_marker(target)
        return
    if _has_runtime_data(target):
        raise RuntimeError(
            "检测到新版数据目录已有数据，但缺少迁移完成标记；"
            "请人工核对旧版与新版数据后再启动，避免覆盖现有数据")
    if len(sources) > 1:
        raise RuntimeError(
            "检测到多个旧版数据目录同时存在数据，请人工合并后再启动："
            + "、".join(sources))
    legacy = sources[0]
    parent = os.path.dirname(target) or "."
    os.makedirs(parent, mode=0o700, exist_ok=True)
    staging = tempfile.mkdtemp(prefix=".pdm-migrate-", dir=parent)
    published = []
    try:
        env_source = os.path.join(legacy, ".env")
        env_staged = os.path.join(staging, ".env")
        if os.path.isfile(env_source):
            shutil.copy2(env_source, env_staged)
            _tighten_secret_file(env_staged)
        db_source = os.path.join(legacy, "password_manager.db")
        db_staged = os.path.join(staging, "password_manager.db")
        _migrate_legacy_db(db_source, db_staged)
        for name in _RUNTIME_DIRS:
            source = os.path.join(legacy, name)
            if os.path.isdir(source):
                shutil.copytree(source, os.path.join(staging, name), dirs_exist_ok=True)

        os.makedirs(target, mode=0o700, exist_ok=True)
        for name in (".env", "password_manager.db"):
            staged = os.path.join(staging, name)
            if os.path.exists(staged):
                dest = os.path.join(target, name)
                os.replace(staged, dest)
                published.append(dest)
        for name in _RUNTIME_DIRS:
            staged = os.path.join(staging, name)
            if os.path.isdir(staged):
                shutil.copytree(
                    staged, os.path.join(target, name), dirs_exist_ok=True)
        _write_marker(target)
        logger.warning("已从旧版数据目录迁移运行数据到: %s", target)
    except Exception:
        for path in reversed(published):
            try:
                os.remove(path)
            except OSError:
                logger.debug("清理迁移目标文件失败: %s", path, exc_info=True)
        try:
            os.remove(os.path.join(target, _MIGRATION_MARKER))
        except OSError:
            pass
        raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _base_dir(file_path: str | None = None) -> str:
    if getattr(sys, "frozen", False):  # PyInstaller 打包环境
        return os.path.dirname(os.path.abspath(sys.executable))
    here = os.path.dirname(os.path.abspath(file_path or __file__))
    if _is_installed_package_path(here):
        target = _user_data_dir()
        _migrate_legacy_data(_legacy_candidates(here), target)
        return target
    # 源码运行：从本文件所在目录逐级向上，定位项目根
    cur = here
    while True:
        if any(os.path.exists(os.path.join(cur, m)) for m in _ROOT_MARKERS):
            return cur
        parent = os.path.dirname(cur)
        if parent == cur:
            target = _user_data_dir()
            _migrate_legacy_data([os.path.dirname(os.path.dirname(here))], target)
            return target
        cur = parent


BASE_DIR = _base_dir()


def configure_paths(base_dir: str | None = None) -> None:
    """在 dotenv 加载后按最终环境变量重算路径；默认保留当前 BASE_DIR。"""
    global BASE_DIR, DATABASE_PATH, UPLOAD_FOLDER, BACKUP_FOLDER, LOG_FOLDER
    BASE_DIR = base_dir or BASE_DIR
    DATABASE_PATH = os.getenv(
        "DATABASE_PATH", os.path.join(BASE_DIR, "password_manager.db")
    )
    UPLOAD_FOLDER = os.getenv("UPLOAD_FOLDER", os.path.join(BASE_DIR, "uploads"))
    BACKUP_FOLDER = os.getenv("BACKUP_FOLDER", os.path.join(BASE_DIR, "backups"))
    LOG_FOLDER = os.getenv("LOG_FOLDER", os.path.join(BASE_DIR, "logs"))


configure_paths()


def ensure_runtime_dirs() -> None:
    """确保运行期需要的目录存在（幂等）。"""
    for folder in (BASE_DIR, UPLOAD_FOLDER, BACKUP_FOLDER, LOG_FOLDER):
        os.makedirs(folder, mode=0o700, exist_ok=True)
