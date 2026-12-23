#!/usr/bin/env python3
"""
GUINEO Bootstrap
================

Prepares everything before the graphical application starts:

    launch.bat / GUINEO.exe
        -> Python version
        -> virtual environment (venv/)
        -> dependencies (requirements.txt)
        -> project folders
        -> graphics card check (information only)
        -> speech engine and its model (engine/native_pin.py)
        -> SpeechStudio.py

After a successful run the slow steps are skipped while nothing they
depend on has changed ("bootstrap.py --full" runs everything). Bootstrap
never loads the model and never generates speech.

Every path is relative to the application root. Only the Python standard
library is used, because this runs on a bare system Python before the
virtual environment exists.
"""

import os
import sys
import subprocess
import platform
import time
import logging
import traceback

# ---------------------------------------------------------------------------
# Paths and constants
# ---------------------------------------------------------------------------
# Every path is resolved relative to this file so that the application is
# fully portable. No absolute paths are ever used.

# P3.37 rebrand: user-facing product name (internal identifiers unchanged)
APP_NAME = "GUINEO"
APP_ROOT = os.path.dirname(os.path.abspath(__file__))
VENV_DIR = os.path.join(APP_ROOT, "venv")
LOGS_DIR = os.path.join(APP_ROOT, "logs")
REQUIREMENTS_FILE = os.path.join(APP_ROOT, "requirements.txt")
APP_ENTRY = os.path.join(APP_ROOT, "SpeechStudio.py")

# The speech engine (audio.cpp) and its model: exact files with SHA-256.
# Loaded BY PATH, so that the bootstrap never imports the engine package.
def _load_native_pin():
    import importlib.util
    path = os.path.join(APP_ROOT, "engine", "native_pin.py")
    spec = importlib.util.spec_from_file_location("guineo_native_pin", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


native_pin = _load_native_pin()

# Python version policy (AI Development Rules section 3, System Specification
# section 21). Python 3.11 is the required runtime. The bootstrap refuses to
# proceed on any other version so that the application always runs in the
# tested, approved environment.
REQUIRED_PYTHON = (3, 11)

# The engine is built with CUDA 13: driver 580 or newer, and a GPU of compute
# capability 7.5 or newer (GTX 16xx / RTX 20xx and later).
MIN_DRIVER = 580
MIN_COMPUTE_CAP = (7, 5)

# Folders that must exist inside the project directory
# (System Specification, section 6).
REQUIRED_FOLDERS = [
    "logs",
    "models",
    "outputs",
    "presets",
    "settings",
    "temp",
    "voices",
    "engine",
    "ui",
    "spec",
    "research",
]

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
def setup_logger():
    """Create a logger that writes to logs/bootstrap.log and to stdout.

    Uses only the standard library so it works on a bare system Python.
    """
    os.makedirs(LOGS_DIR, exist_ok=True)
    log_file = os.path.join(LOGS_DIR, "bootstrap.log")

    logger = logging.getLogger("speechstudio.bootstrap")
    logger.setLevel(logging.DEBUG)
    # Avoid duplicate handlers if bootstrap re-enters (it should not, but be safe).
    if not logger.handlers:
        file_handler = logging.FileHandler(log_file, mode="a", encoding="utf-8")
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(
            logging.Formatter("%(asctime)s [%(levelname)s] %(message)s",
                               datefmt="%Y-%m-%d %H:%M:%S")
        )
        logger.addHandler(file_handler)

        console_handler = logging.StreamHandler(sys.stdout)
        console_handler.setLevel(logging.INFO)
        console_handler.setFormatter(
            logging.Formatter("[%(levelname)s] %(message)s")
        )
        logger.addHandler(console_handler)
    return logger


def log_banner(logger):
    """Write a clearly delimited header so each bootstrap run is traceable."""
    logger.info("=" * 60)
    logger.info("%s Bootstrap starting", APP_NAME)
    logger.info("Application root : %s", APP_ROOT)
    logger.info("Platform         : %s", platform.platform())
    logger.info("Python executable: %s", sys.executable)
    logger.info("Python version   : %s", platform.python_version())
    logger.info("=" * 60)


# ---------------------------------------------------------------------------
# Stage 1: Environment validation
# ---------------------------------------------------------------------------
def verify_python_version(logger):
    """Verify that the Python interpreter is exactly the required version.

    Python 3.11 is the approved runtime (AI Development Rules section 3,
    System Specification section 21). The bootstrap refuses to proceed on
    any other version so the application always runs in the tested
    environment.
    """
    current = sys.version_info[:2]
    if current != REQUIRED_PYTHON:
        raise RuntimeError(
            "GUINEO requires Python {0}.{1} exactly, but the current "
            "interpreter is Python {2}.{3}.\n"
            "Please install Python {0}.{1} from https://www.python.org/ and "
            "make sure it is the first 'python' or 'py' on your PATH, then "
            "run launch.bat again.".format(
                REQUIRED_PYTHON[0], REQUIRED_PYTHON[1],
                current[0], current[1],
            )
        )
    logger.info("Python version OK (%s.%s).", current[0], current[1])


# ---------------------------------------------------------------------------
# Stage 2: Virtual environment
# ---------------------------------------------------------------------------
def is_windows():
    return platform.system() == "Windows"


def get_venv_python():
    """Return the path to the Python interpreter inside the project venv."""
    if is_windows():
        return os.path.join(VENV_DIR, "Scripts", "python.exe")
    return os.path.join(VENV_DIR, "bin", "python")


def venv_exists():
    """Return True if the virtual environment looks complete."""
    return os.path.isfile(get_venv_python())


def ensure_virtualenv(logger):
    """Create the project local virtual environment if it is missing."""
    if venv_exists():
        logger.info("Virtual environment found: %s", VENV_DIR)
        return
    logger.info("Creating virtual environment at: %s", VENV_DIR)
    start = time.time()
    subprocess.check_call(
        [sys.executable, "-m", "venv", "--clear", VENV_DIR]
    )
    elapsed = time.time() - start
    logger.info("Virtual environment created in %.1f s.", elapsed)


# ---------------------------------------------------------------------------
# Stage 3: Dependency validation
# ---------------------------------------------------------------------------
def ensure_dependencies(logger):
    """Install missing dependencies from requirements.txt into the venv.

    pip skips already-satisfied packages, so only missing packages are
    actually installed (System Specification section 14).
    """
    if not os.path.isfile(REQUIREMENTS_FILE):
        raise RuntimeError("requirements.txt not found: " + REQUIREMENTS_FILE)

    venv_python = get_venv_python()

    # Upgrade pip quietly so that dependency resolution is reliable.
    logger.info("Upgrading pip inside the virtual environment...")
    subprocess.check_call(
        [venv_python, "-m", "pip", "install", "--upgrade", "pip"],
        stdout=subprocess.DEVNULL,
    )

    logger.info("Validating dependencies against requirements.txt...")
    start = time.time()
    subprocess.check_call(
        [venv_python, "-m", "pip", "install", "-r", REQUIREMENTS_FILE]
    )
    elapsed = time.time() - start
    logger.info("Dependencies ready (%.1f s).", elapsed)


# ---------------------------------------------------------------------------
# Stage 4: Folder validation
# ---------------------------------------------------------------------------
def ensure_folders(logger):
    """Create every required project folder if it does not exist."""
    logger.info("Validating project folder structure...")
    for folder in REQUIRED_FOLDERS:
        path = os.path.join(APP_ROOT, *folder.split("/"))
        os.makedirs(path, exist_ok=True)
        # Keep empty folders present in the project tree.
        gitkeep = os.path.join(path, ".gitkeep")
        if not os.listdir(path) and not os.path.exists(gitkeep):
            open(gitkeep, "w").close()
    logger.info("Folder structure ready (%d folders).", len(REQUIRED_FOLDERS))


# ---------------------------------------------------------------------------
# Stage 5: Graphics card (information only)
# ---------------------------------------------------------------------------
def _query_nvidia_smi(fields):
    """``nvidia-smi --query-gpu=<fields>`` first row as a list, or None."""
    try:
        proc = subprocess.run(
            ["nvidia-smi", "--query-gpu=" + fields,
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    return [v.strip() for v in proc.stdout.strip().splitlines()[0].split(",")]


def check_gpu(logger):
    """Say in the log whether speech can be generated on this computer.
    Never stops the start: projects can be edited without a GPU."""
    row = _query_nvidia_smi("name,driver_version,compute_cap")
    if not row or len(row) != 3:
        logger.warning("No NVIDIA graphics card was detected. GUINEO starts, "
                       "but it can only generate speech with one.")
        return False
    name, driver, cap = row
    logger.info("Graphics card: %s (driver %s).", name, driver)
    try:
        if int(driver.split(".")[0]) < MIN_DRIVER:
            logger.warning("The NVIDIA driver is too old for the speech "
                           "engine. Install version %d or newer.", MIN_DRIVER)
            return False
        if tuple(int(x) for x in cap.split(".")) < MIN_COMPUTE_CAP:
            logger.warning("This graphics card is too old for the speech "
                           "engine (GTX 16xx, RTX 20xx or newer is needed).")
            return False
    except ValueError:
        pass                             # unknown format: let it try
    return True


# ---------------------------------------------------------------------------
# Stage 6: Speech engine and model
# ---------------------------------------------------------------------------
DOWNLOAD_ATTEMPTS = 5


def ensure_speech_engine(logger):
    """Download the speech engine and its model if they are missing.

    Interrupted downloads continue, here and at the next start.
    """
    if not is_windows():
        logger.warning("The speech engine is packaged for Windows only; "
                       "GUINEO starts without speech generation.")
        return
    problems = native_pin.problems(APP_ROOT)
    if not problems:
        logger.info("Speech engine and model are in place.")
        return
    logger.info("Speech engine: %s.", "; ".join(problems))

    needed = native_pin.bytes_needed(APP_ROOT)
    import shutil
    free = shutil.disk_usage(APP_ROOT).free
    if free < needed:
        raise RuntimeError(
            "Not enough disk space for the speech engine: {0:.1f} GB needed, "
            "{1:.1f} GB free.".format(needed / 1e9, free / 1e9))
    logger.info("Downloading the speech engine and its model (up to 9.3 GB, "
                "once). If it is interrupted, just start GUINEO again.")

    shown = [None]

    def progress(name, done, total):
        now = (name, int(100 * done / max(1, total)))
        if now != shown[0]:
            shown[0] = now
            print("{0}: {1} %   ".format(*now), end="\r", flush=True)

    for attempt in range(1, DOWNLOAD_ATTEMPTS + 1):
        try:
            native_pin.install(APP_ROOT, progress=progress)
            break
        except Exception as exc:  # noqa: BLE001 - network, disk, hash
            logger.warning("Attempt %d of %d failed: %s", attempt,
                           DOWNLOAD_ATTEMPTS, exc)
            if attempt == DOWNLOAD_ATTEMPTS:
                raise RuntimeError("The speech engine could not be "
                                   "downloaded: {0}".format(exc)) from exc
            time.sleep(5)
    problems = native_pin.problems(APP_ROOT)
    if problems:
        raise RuntimeError("The speech engine is not complete: "
                           + "; ".join(problems))
    logger.info("Speech engine installed.")


# ---------------------------------------------------------------------------
# Stage 7: Start the application
# ---------------------------------------------------------------------------
def start_application(logger):
    """Launch SpeechStudio.py using the venv Python.

    The GUI runs as an independent process so that bootstrap can exit cleanly
    once the environment is ready.
    """
    if not os.path.isfile(APP_ENTRY):
        raise RuntimeError("Application entry point not found: " + APP_ENTRY)

    logger.info("Starting %s ...", APP_NAME)
    env = dict(os.environ)
    # Detach the GUI so it survives the bootstrap process exiting.
    kwargs = dict(env=env)
    if is_windows():
        # Audit H13: with the launcher's console, closing that window
        # killed the app and its unsaved work. A windowless console of its
        # own (not DETACHED_PROCESS) also keeps FFmpeg from flashing one.
        kwargs["creationflags"] = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200))
    else:
        kwargs["start_new_session"] = True
    # What the console showed (early errors, native crashes) goes to a file.
    out = None
    try:
        out = open(os.path.join(APP_ROOT, "logs", "startup.log"), "w",
                   encoding="utf-8", errors="replace")
        kwargs.update(stdin=subprocess.DEVNULL, stdout=out,
                      stderr=subprocess.STDOUT)
    except OSError as exc:
        logger.warning("No startup.log: %s", exc)
    try:
        subprocess.Popen([get_venv_python(), APP_ENTRY], **kwargs)
    finally:
        if out is not None:
            out.close()
    logger.info("%s launched.", APP_NAME)


# ---------------------------------------------------------------------------
# Fast start: skip the slow checks when nothing they look at has changed
# ---------------------------------------------------------------------------
# pip needs seconds even when there is nothing to do. After a successful
# bootstrap its inputs are remembered; while they are the same, only the
# folders and the presence of the engine and model files are checked. "bootstrap.py --full" always runs everything.
READY_FILE = os.path.join(VENV_DIR, "guineo_ready.json")
# What SpeechStudio.py prints once its window is open (logs/startup.log).
APP_IS_UP_TEXT = "main window shown"


def environment_fingerprint():
    """Everything the skipped steps depend on, or None if the full
    bootstrap has to run on every start."""
    import hashlib

    def stat_of(path):
        try:
            info = os.stat(path)
            return [info.st_size, int(info.st_mtime)]
        except OSError:
            return None

    files = {}
    for path in (REQUIREMENTS_FILE, os.path.abspath(__file__),
                 os.path.join(APP_ROOT, "engine", "native_pin.py"),
                 os.path.join(VENV_DIR, "pyvenv.cfg")):
        try:
            with open(path, "rb") as handle:
                files[os.path.basename(path)] = hashlib.sha256(
                    handle.read()).hexdigest()
        except OSError:
            return None
    try:
        packages = sorted(n for n in os.listdir(
            os.path.join(VENV_DIR, "Lib", "site-packages"))
            if n.endswith(".dist-info"))
    except OSError:
        return None                      # not a Windows venv
    # The NVIDIA driver: another version replaces this file.
    driver = stat_of(os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                                  "System32", "nvcuda.dll"))
    return {"root": APP_ROOT, "python": platform.python_version(),
            "venv_python": stat_of(get_venv_python()), "files": files,
            "packages": packages, "driver": driver}


def remember_ready(logger):
    import json
    try:
        state = environment_fingerprint()
        if state is None:
            if os.path.exists(READY_FILE):
                os.remove(READY_FILE)
            return
        with open(READY_FILE, "w", encoding="utf-8") as handle:
            json.dump(state, handle, indent=1)
    except OSError as exc:
        logger.warning("The next start will check everything again: %s", exc)


def can_start_fast(logger):
    """True if the last full bootstrap still holds and the last start of
    the app got as far as its window."""
    import json
    try:
        with open(READY_FILE, "r", encoding="utf-8") as handle:
            if json.load(handle) != environment_fingerprint():
                logger.info("Something changed since the last full check.")
                return False
    except (OSError, ValueError):
        return False
    try:
        with open(os.path.join(LOGS_DIR, "startup.log"), "r",
                  encoding="utf-8", errors="replace") as handle:
            if APP_IS_UP_TEXT not in handle.read():
                logger.info("The last start did not finish.")
                return False
    except OSError:
        return False
    problems = native_pin.problems(APP_ROOT) if is_windows() else []
    if problems:
        logger.info("Speech engine: %s.", "; ".join(problems))
    return not problems


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------
def main():
    logger = setup_logger()
    log_banner(logger)

    try:
        verify_python_version(logger)

        if "--full" not in sys.argv[1:] and can_start_fast(logger):
            logger.info("Nothing changed since the last full check.")
            ensure_folders(logger)
            start_application(logger)
            return 0

        ensure_virtualenv(logger)
        ensure_dependencies(logger)
        ensure_folders(logger)
        check_gpu(logger)
        ensure_speech_engine(logger)
        start_application(logger)
        remember_ready(logger)
        logger.info("Bootstrap complete.")
        return 0

    except subprocess.CalledProcessError as exc:
        logger.error("A subprocess failed (exit code %s).", exc.returncode)
        logger.error("Command: %s", " ".join(exc.cmd) if exc.cmd else "(unknown)")
        logger.debug(traceback.format_exc())
        return 1
    except Exception as exc:  # noqa: BLE001 - bootstrap must never crash silently
        logger.error("Bootstrap failed: %s", exc)
        logger.debug(traceback.format_exc())
        return 1


if __name__ == "__main__":
    sys.exit(main())
