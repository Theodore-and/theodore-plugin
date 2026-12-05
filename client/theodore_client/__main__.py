import os
import sys

from .cli import main

if __name__ == "__main__":
    code = main()
    if sys.argv[1:2] == ["mcp"]:
        os._exit(code)  # same bounded drain as the launcher's entry point (client/__main__.py)
    sys.exit(code)
