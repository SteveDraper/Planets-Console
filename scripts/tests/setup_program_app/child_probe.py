"""Run by a plain Python: write what this process got from the app that started it."""

import ctypes
import json
import os
import sys
from pathlib import Path

buffer = ctypes.create_unicode_buffer(32768)
ctypes.windll.kernel32.GetDllDirectoryW(len(buffer), buffer)
output = Path(sys.argv[1])
partial = output.with_suffix(".partial")
partial.write_text(
    json.dumps(
        {
            "dll_directory": buffer.value,
            "pyinstaller_names": sorted(name for name in os.environ if name.startswith("_PYI_")),
            "path": os.environ["PATH"],
        }
    ),
    encoding="utf-8",
)
partial.replace(output)
