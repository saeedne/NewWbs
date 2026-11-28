"""Install this app's requirements from a local wheelhouse on cPanel.

Place a folder named ``wheelhouse311`` (preferred) or ``wheelhouse`` beside
this script and upload ``requirements.txt`` beside it. Run the script with the
cPanel app's Python environment (Python Selector -> Execute Python Script).
"""

from pathlib import Path
import subprocess
import sys


APP_DIR = Path(__file__).resolve().parent
REQUIREMENTS = APP_DIR / "requirements.txt"
WHEELHOUSE_CANDIDATES = (APP_DIR / "wheelhouse311", APP_DIR / "wheelhouse")


def main() -> int:
    if not REQUIREMENTS.is_file():
        print(f"ERROR: requirements file not found: {REQUIREMENTS}")
        return 2
    wheelhouse = next(
        (
            candidate
            for candidate in WHEELHOUSE_CANDIDATES
            if candidate.is_dir() and any(candidate.glob("*.whl"))
        ),
        None,
    )
    if wheelhouse is None:
        expected = " or ".join(str(path) for path in WHEELHOUSE_CANDIDATES)
        print(f"ERROR: no .whl files found in: {expected}")
        return 2

    print(f"Python: {sys.executable}")
    print(f"Installing requirements from {REQUIREMENTS}")
    print(f"Using local wheels in {wheelhouse}")
    command = [
        sys.executable,
        "-m",
        "pip",
        "install",
        "--no-index",
        "--find-links",
        str(wheelhouse),
        "-r",
        str(REQUIREMENTS),
    ]
    result = subprocess.run(command, cwd=APP_DIR, check=False)
    if result.returncode:
        print(f"ERROR: pip exited with status {result.returncode}")
        return result.returncode
    print("Offline dependency installation completed successfully.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
