"""Importing the package prints no DEBUG line (FileOps #85): every process that imports it, render workers of
MovieRender included, would otherwise print them whatever the level that its command line chose."""
import subprocess
import sys


def test_importing_the_package_prints_no_debug_line():
    out = subprocess.run([sys.executable, "-c", "import fileops"], capture_output=True, text=True)

    assert out.returncode == 0, out.stderr
    assert "DEBUG:" not in out.stdout + out.stderr
