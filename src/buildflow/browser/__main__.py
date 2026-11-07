"""Register existing shared browser test tools without installing software."""
import argparse
import json
from ..contracts import BuildError
from .tools import register_browser


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("node", "playwright", "chromium"):
        parser.add_argument("--" + name, help="existing absolute tool path; playwright directory or package.json")
    args = parser.parse_args()
    try:
        tools = register_browser({name: value for name, value in vars(args).items() if value is not None})
    except BuildError as error:
        parser.exit(1, f"BuildFlow browser: {error}\n")
    print(json.dumps({"tools": tools.environment(), "versions": tools.versions}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
