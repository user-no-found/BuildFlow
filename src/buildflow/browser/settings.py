"""Read and atomically register browser paths in the user's shared configuration."""
import json
import os
from pathlib import Path
import tempfile
from ..contracts import BuildError
from ..environment_paths import config_directory

KEYS = frozenset({"node", "playwright", "chromium"})
ENVIRONMENT = {"node": "BUILDFLOW_BROWSER_NODE", "playwright": "BUILDFLOW_PLAYWRIGHT_PACKAGE",
               "chromium": "BUILDFLOW_CHROMIUM"}


def settings_path():
    return config_directory() / "browser.json"


def read_settings():
    path = settings_path()
    if path.is_symlink():
        raise BuildError(f"浏览器配置不能是符号链接: {path}")
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or set(data) != {"schema", "tools"}:
            raise ValueError("expected schema and tools")
        if type(data["schema"]) is not int or data["schema"] != 1:
            raise ValueError("schema must be integer 1")
        if not isinstance(data["tools"], dict) or set(data["tools"]) != KEYS:
            raise ValueError("tools must contain node, playwright and chromium")
        return data["tools"]
    except (OSError, ValueError) as error:
        raise BuildError(f"无法读取共享浏览器配置 {path}: {error}") from error


def select_settings(overrides=None):
    overrides = overrides or {}
    if set(overrides) - KEYS:
        raise BuildError("浏览器覆盖只接受 node/playwright/chromium")
    previous = {} if set(overrides) == KEYS else read_settings()
    result = {}
    for name, variable in ENVIRONMENT.items():
        if name in overrides:
            value, source = overrides[name], f"显式覆盖 {name}"
        elif variable in os.environ:
            value, source = os.environ[variable], f"环境变量 {variable}"
        else:
            source = f"{settings_path()} 的 tools.{name}"
            if name not in previous:
                raise BuildError(f"浏览器工具 {name} 未登记：{source}；"
                                 "运行 python3 -m buildflow.browser --help 查看登记参数")
            value = previous[name]
        if not isinstance(value, (str, Path)) or not str(value) or not Path(value).is_absolute():
            raise BuildError(f"浏览器工具 {name} 必须是非空绝对路径（来源：{source}）；"
                             "运行 python3 -m buildflow.browser --help 查看登记参数")
        if any(char in str(value) for char in "\r\n\0"):
            raise BuildError(f"浏览器工具 {name} 路径含控制字符（来源：{source}）")
        result[name] = str(Path(value).resolve())
    return result


def write_settings(settings):
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise BuildError(f"浏览器配置不能是符号链接: {path}")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile("w", dir=path.parent, prefix=".browser-", encoding="utf-8", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump({"schema": 1, "tools": settings}, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return path
