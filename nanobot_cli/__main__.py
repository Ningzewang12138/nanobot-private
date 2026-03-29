"""
Entry point for running nanobot-cli as a module: python -m nanobot_cli
"""

from nanobot_cli.cli.commands import app

if __name__ == "__main__":
    app()
