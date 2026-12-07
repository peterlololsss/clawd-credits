"""Set up console-models: a private Python environment with its two packages, outside the skill folder.

  python3 install.py            create or update the environment
Then store your API key once:   run key set   (run.cmd key set on Windows)
"""
import subprocess, sys, venv
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import catalog  # noqa: E402  (standard library only)

if sys.version_info < (3, 9):
    sys.exit("console-models needs Python 3.9 or newer")

env = catalog.state_dir() / "venv"
py = env / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
if not py.exists():
    print(f"creating {env}")
    venv.EnvBuilder(with_pip=True, clear=env.exists()).create(env)
subprocess.check_call([str(py), "-m", "pip", "install", "-q", "--upgrade", "-r", str(HERE / "requirements.txt")])
run = HERE / ("run.cmd" if sys.platform == "win32" else "run")
print(f"ready. Next, store your Anthropic API key once (it is asked for, never shown):\n  {run} key set\n"
      f"then check it with:\n  {run} smoke")
