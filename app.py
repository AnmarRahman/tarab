"""Tarab (formerly Music Library Tidy) - entry point.

  Tarab.exe [music folder]   the desktop app
  Tarab.exe --bot            the Discord bot only, no window (started at Windows logon)
"""
import sys


def run():
    if "--bot" in sys.argv[1:]:
        from musiclib.bot import run_bot
        return run_bot()
    from musiclib.gui import main
    return main()


if __name__ == "__main__":
    sys.exit(run())
