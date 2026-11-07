"""Validate one selected Node/Playwright/Chrome environment for browser checks."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import subprocess
from ..contracts import BuildError
from .settings import select_settings, write_settings


@dataclass(frozen=True)
class BrowserTools:
    node: Path
    playwright: Path
    chromium: Path
    versions: dict

    @property
    def runtime(self):
        return Path(__file__).with_name("runtime.mjs")

    def environment(self):
        return {"BUILDFLOW_BROWSER_NODE": str(self.node),
                "BUILDFLOW_PLAYWRIGHT_PACKAGE": str(self.playwright),
                "BUILDFLOW_CHROMIUM": str(self.chromium),
                "BUILDFLOW_BROWSER_RUNTIME": str(self.runtime)}


def _probe(argv):
    try:
        result = subprocess.run(list(map(str, argv)), check=True, capture_output=True, text=True, timeout=15)
        return result.stdout.strip()
    except (OSError, subprocess.SubprocessError) as error:
        raise BuildError(f"浏览器依赖检查失败 {argv[0]}: {error}") from error


def _validate(settings):
    paths = {name: Path(value) for name, value in settings.items()}
    package = paths["playwright"]
    if package.is_dir():
        package = package / "package.json"
    try:
        data = json.loads(package.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("name") != "playwright" or not isinstance(data.get("version"), str):
            raise ValueError("expected playwright package metadata")
    except (OSError, ValueError) as error:
        raise BuildError(f"Playwright 包无效 {package}: {error}") from error
    for name in ("node", "chromium"):
        if not paths[name].is_file() or not os.access(paths[name], os.X_OK):
            raise BuildError(f"浏览器工具 {name} 不是可执行文件: {paths[name]}")
    node_version = _probe([paths["node"], "--version"])
    if not node_version.startswith("v"):
        raise BuildError("浏览器 Node 工具未返回 Node.js 版本")
    browser_version = _probe([paths["chromium"], "--version"])
    if not any(name in browser_version.lower() for name in ("chromium", "chrome")):
        raise BuildError("浏览器工具未返回 Chrome/Chromium 版本")
    script = 'const p=require(process.argv[1]);if(typeof p.chromium?.launch!=="function")process.exit(1)'
    _probe([paths["node"], "-e", script, package.parent])
    return BrowserTools(paths["node"], package.resolve(), paths["chromium"],
                        {"node": node_version, "playwright": data["version"], "chromium": browser_version})


def resolve_browser(overrides=None):
    """Explicit values, then shared environment overrides, then registered paths."""
    return _validate(select_settings(overrides))


def register_browser(overrides=None):
    """Register existing tools only after validation; never install a dependency."""
    tools = resolve_browser(overrides)
    write_settings({"node": str(tools.node), "playwright": str(tools.playwright), "chromium": str(tools.chromium)})
    return tools
