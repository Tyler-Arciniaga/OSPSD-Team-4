"""PyInstaller entry point: the same `main` as the `focus-day` console script.

PyInstaller needs a script to start from; `[project.scripts]` in
pyproject.toml only exists once the package is installed.
"""

from focus_day_tui.cli import main

if __name__ == "__main__":
    main()
