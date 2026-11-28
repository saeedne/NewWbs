import os
import subprocess


project = "/home/cp63927264387/wbs_app"
python = "/home/cp63927264387/virtualenv/wbs_app/3.11/bin/python"
wheels = os.path.join(project, "wheels")
log_path = os.path.join(project, "pip_install_openpyxl.log")

required_wheels = [
    "openpyxl-3.1.5-py2.py3-none-any.whl",
    "et_xmlfile-2.0.0-py3-none-any.whl",
]

missing_wheels = [
    filename for filename in required_wheels
    if not os.path.isfile(os.path.join(wheels, filename))
]

if missing_wheels:
    output = (
        "Missing wheel file(s) in " + wheels + ":\n"
        + "\n".join(missing_wheels)
        + "\n\nUpload both wheel files to the application's wheels folder, then run this script again."
    )
else:
    command = [
        python,
        "-m",
        "pip",
        "install",
        "--no-index",
        "--find-links",
        wheels,
        "openpyxl==3.1.5",
        "et-xmlfile==2.0.0",
    ]

    try:
        result = subprocess.run(
            command,
            cwd=project,
            capture_output=True,
            text=True,
            timeout=300,
        )
        output = (
            f"Exit code: {result.returncode}\n\n"
            f"OUTPUT:\n{result.stdout}\n\n"
            f"ERROR:\n{result.stderr}"
        )
    except Exception as error:
        output = f"Script error: {error!r}"

with open(log_path, "w", encoding="utf-8") as log:
    log.write(output)
