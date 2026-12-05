import sys

from .cli import main

if __name__ == "__main__":
    code = main()
    if sys.argv[1:2] == ["mcp"]:
        from .mcp import exit_process
        exit_process(code)
    sys.exit(code)
