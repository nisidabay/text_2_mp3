#!/usr/bin/env python3
"""Entry point for the Mimic3 Text-to-Speech converter."""

import os
from pathlib import Path

from text2speech import TextToSpeechConverter


def change_to_script_directory() -> None:
    """Change the working directory to the script's directory."""
    script_path = Path(__file__).resolve()
    script_directory = script_path.parent
    os.chdir(script_directory)


if __name__ == "__main__":
    change_to_script_directory()
    TextToSpeechConverter()
