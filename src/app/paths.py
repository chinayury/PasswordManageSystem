"""路径解析模块。

统一解决两类运行形态下的可写数据目录问题：
- 源码运行：项目根目录 = 从本文件逐级向上查找，最先包含 ``pyproject.toml``
  或 ``run.py`` / ``wsgi.py`` 的目录（兼容 ``src/app`` 标准布局与旧扁平布局，
  布局调整无需改本文件）；
- PyInstaller 打包运行：可执行文件所在目录（而 *不是* sys._MEIPASS
  临时解压目录——旧版把数据库/上传目录放进 _MEIPASS，重启后数据全部丢失）；
- wheel 安装运行：用户可写数据目录，并从旧版 site-packages 相邻位置迁移存量数据。
"""
import logging
import os
import shutil
import sys

logger = logging.getLogger(__name__)

# 用于判定"项目根"的标记文件（任一存在即视为项目根）
_ROOT_MARKERS = ("pyproject.toml", "run.py", "wsgi.py")
_RUNTIME_FILES = (
    ".env", "password_manager.db", "password_manager.db-wal",
    "password_manager.db-shm",
)
_RUNTIME_DIRS = ("uploads", "backups", "logs")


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


def _migrate_legacy_data(legacy: str, target: str) -> None:
    """把旧版 wheel 安装相邻目录中的运行数据复制到用户目录，不删除旧副本。"""
    if not _has_runtime_data(legacy):
        return
    if _has_runtime_data(target):
        raise RuntimeError(
            "检测到旧版与新版 PasswordManageSystem 数据目录同时存在，"
            "请手动合并后再启动，避免覆盖现有数据")
    os.makedirs(target, mode=0o700, exist_ok=True)
    for name in _RUNTIME_FILES:
        source = os.path.join(legacy, name)
        if os.path.isfile(source):
            shutil.copy2(source, os.path.join(target, name))
    for name in _RUNTIME_DIRS:
        source = os.path.join(legacy, name)
        if os.path.isdir(source):
            shutil.copytree(source, os.path.join(target, name), dirs_exist_ok=True)
    logger.warning("已从旧版 wheel 数据目录迁移运行数据到: %s", target)


def _base_dir() -> str:
    if getattr(sys, "frozen", False):  # PyInstaller 打包环境
        return os.path.dirname(os.path.abspath(sys.executable))
    # 源码运行：从本文件所在目录逐级向上，定位项目根
    here = os.path.dirname(os.path.abspath(__file__))
    cur = here
    while True:
        if any(os.path.exists(os.path.join(cur, m)) for m in _ROOT_MARKERS):
            return cur
        parent = os.path.dirname(cur)
        if parent == cur:  # 已到文件系统根仍未命中，使用用户数据目录
            target = _user_data_dir()
            legacy = os.path.dirname(os.path.dirname(here))
            _migrate_legacy_data(legacy, target)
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
