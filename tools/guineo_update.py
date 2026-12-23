"""
GUINEO updater (P3.46.2 / B — audit H1, H2, H3, H12).

Replaces the PowerShell one-liner in the old update.bat, which:
  H1  failed on stock PowerShell 5.1 (no Add-Type for ZipFile);
  H2  overwrote the running update.bat (cmd reads .bat files by offset);
  H3  wrote zip entries without a containment check (zip-slip) and
      without any integrity check, and expected a renamed zip;
  H12 shipped only .py/.txt/.bat/.md/.yaml files (no assets), never
      removed files deleted upstream, and had no rollback.

What this updater does:
  1. Finds the release ZIP (``GUINEO_*.zip`` in the app folder, or
     ``--zip``) and verifies its SHA-256 against ``<zip>.sha256`` or a
     ``checksums.txt`` next to it. No checksum -> no update.
  2. Extracts it into a staging folder. Every entry is checked: no
     absolute paths, drive letters, ``..`` parts or symlinks. A single
     wrapping folder (``GUINEO/...``) is stripped. Data folders are
     never taken from the ZIP.
  3. Checks the staged release (entry point, bootstrap, engine, ui).
  4. Backs up every file it will replace or delete into
     ``_update_backups/<timestamp>/`` and verifies the backup.
  5. Installs the full file set (assets included), removes files the
     release no longer ships (inside the release's own folders, or
     recorded in the previous install manifest), writes the manifest.
  6. On any error while installing, restores the backup and removes
     the files it added, so the install is exactly as before.

User data is never touched: settings, voices, outputs, presets, models,
logs, temp, projects, .cache, the speech engine (native), the installer's
Python and the venv.

STDLIB ONLY. update.bat copies this file to %TEMP% and runs it from
there with ``python -I`` so the files being replaced are never the ones
running.
"""

import argparse
import datetime
import hashlib
import json
import os
import re
import shutil
import stat
import sys
import zipfile

# Top-level folders that hold user data or local state. Never read from
# the ZIP, never modified, never deleted.
PROTECTED_DIRS = frozenset({
    "settings", "voices", "outputs", "presets", "models", "logs", "temp",
    "projects", "native", "python", ".cache", "venv", ".venv", ".git", "releases",
    "_update_staging", "_update_backups",
})
# Never installed and never treated as an install file.
SKIPPED_PARTS = frozenset({"__pycache__"})

STAGING_DIR = "_update_staging"
BACKUP_DIR = "_update_backups"
MANIFEST_FILE = ".guineo_install_manifest.json"
KEEP_BACKUPS = 3
REQUIRED_RELEASE_FILES = ("SpeechStudio.py", "bootstrap.py",
                          "engine/__init__.py", "ui/main_window.py")
ZIP_NAME_RE = re.compile(r"^GUINEO_.*\.zip$", re.IGNORECASE)
VERSION_RE = re.compile(r"GUINEO_(P\d+(?:\.\d+)*)", re.IGNORECASE)
_CHUNK = 4 * 1024 * 1024


class UpdateError(Exception):
    """A refused or failed update. The install is unchanged."""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(_CHUNK)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _is_protected(rel):
    parts = rel.split("/")
    if parts[0] in PROTECTED_DIRS or parts[0].startswith("_update_"):
        return True
    return any(p in SKIPPED_PARTS for p in parts)


def _native(root, rel):
    return os.path.join(root, *rel.split("/"))


def find_zip(app_root):
    candidates = sorted(
        name for name in os.listdir(app_root)
        if ZIP_NAME_RE.match(name) and os.path.isfile(os.path.join(app_root, name))
    )
    if not candidates:
        raise UpdateError(
            "No release ZIP found. Put the downloaded GUINEO_<version>.zip "
            "(and its .sha256 file) into:\n  " + app_root)
    if len(candidates) > 1:
        raise UpdateError(
            "More than one release ZIP in the app folder ({0}). Keep only "
            "the one you want to install, or pass --zip.".format(
                ", ".join(candidates)))
    return os.path.join(app_root, candidates[0])


def expected_sha256(zip_path):
    """The published SHA-256 for the ZIP, from <zip>.sha256 or checksums.txt."""
    folder, name = os.path.split(zip_path)
    for candidate in (zip_path + ".sha256", os.path.join(folder, "checksums.txt")):
        if not os.path.isfile(candidate):
            continue
        with open(candidate, "r", encoding="utf-8-sig") as handle:
            for line in handle:
                fields = line.strip().split()
                if not fields:
                    continue
                digest = fields[0].lower()
                target = fields[1].lstrip("*") if len(fields) > 1 else name
                if (re.fullmatch(r"[0-9a-f]{64}", digest)
                        and os.path.basename(target) == name):
                    return digest
    raise UpdateError(
        "No checksum for {0}. Download {0}.sha256 from the same place as "
        "the ZIP and put it next to it.".format(name))


def safe_entry_name(name):
    """Normalised relative path of a ZIP entry, or UpdateError if unsafe."""
    rel = name.replace("\\", "/")
    if rel.startswith("/") or re.match(r"^[A-Za-z]:", rel) or "\x00" in rel:
        raise UpdateError("Unsafe path in the ZIP: " + name)
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise UpdateError("Unsafe path in the ZIP: " + name)
    if any(re.search(r'[<>:"|?*]', p) or p.endswith((" ", ".")) for p in parts):
        raise UpdateError("Unsafe file name in the ZIP: " + name)
    return "/".join(parts)


def _is_symlink(info):
    return stat.S_ISLNK(info.external_attr >> 16)


# ---------------------------------------------------------------------------
# Stages
# ---------------------------------------------------------------------------
def stage_release(zip_path, staging):
    """Extract the release into ``staging``. Returns the set of rel paths."""
    if os.path.isdir(staging):
        shutil.rmtree(staging)
    os.makedirs(staging)
    try:
        archive = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile as exc:
        raise UpdateError("The ZIP is damaged: {0}".format(exc))
    with archive:
        entries = []
        for info in archive.infolist():
            if info.is_dir():
                safe_entry_name(info.filename)
                continue
            if _is_symlink(info):
                raise UpdateError("Symbolic link in the ZIP: " + info.filename)
            entries.append((safe_entry_name(info.filename), info))
        names = [rel for rel, _ in entries]
        prefix = ""
        if "SpeechStudio.py" not in names:
            roots = [rel[:-len("SpeechStudio.py")] for rel in names
                     if rel.endswith("/SpeechStudio.py")
                     and rel.count("/") == 1]
            if len(roots) != 1:
                raise UpdateError(
                    "This ZIP is not a GUINEO release (no SpeechStudio.py).")
            prefix = roots[0]
        installed = set()
        for rel, info in entries:
            if prefix:
                if not rel.startswith(prefix):
                    raise UpdateError("Unexpected file outside the release "
                                      "folder in the ZIP: " + info.filename)
                rel = rel[len(prefix):]
            if not rel or _is_protected(rel):
                continue
            if rel.lower() in {x.lower() for x in installed}:
                raise UpdateError("Duplicate file in the ZIP: " + rel)
            dest = _native(staging, rel)
            real_staging = os.path.realpath(staging)
            if os.path.commonpath([real_staging, os.path.realpath(dest)]) != real_staging:
                raise UpdateError("Unsafe path in the ZIP: " + info.filename)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with archive.open(info) as src, open(dest, "wb") as out:
                shutil.copyfileobj(src, out, _CHUNK)
            installed.add(rel)
    missing = [f for f in REQUIRED_RELEASE_FILES if f not in installed]
    if missing:
        raise UpdateError("The release is incomplete; missing: " + ", ".join(missing))
    return installed


def current_files(app_root):
    """Relative paths of the install's own files (data folders excluded)."""
    found = set()
    for dirpath, dirnames, filenames in os.walk(app_root):
        rel_dir = os.path.relpath(dirpath, app_root).replace(os.sep, "/")
        rel_dir = "" if rel_dir == "." else rel_dir + "/"
        dirnames[:] = [d for d in dirnames
                       if not _is_protected(rel_dir + d)]
        for name in filenames:
            rel = rel_dir + name
            if not _is_protected(rel):
                found.add(rel)
    return found


def read_manifest(app_root):
    try:
        with open(os.path.join(app_root, MANIFEST_FILE), "r", encoding="utf-8") as h:
            data = json.load(h)
        files = data.get("files", [])
        return set(f for f in files if isinstance(f, str))
    except (OSError, ValueError, AttributeError):
        return set()


def plan_update(app_root, new_files):
    """Return (replace, add, delete) lists of relative paths."""
    old = current_files(app_root)
    old.discard(MANIFEST_FILE)
    previously_installed = read_manifest(app_root)
    release_roots = {rel.split("/")[0] for rel in new_files if "/" in rel}
    replace = sorted(old & new_files)
    add = sorted(new_files - old)
    delete = sorted(
        rel for rel in old - new_files
        if rel.split("/")[0] in release_roots or rel in previously_installed
    )
    return replace, add, delete


def make_backup(app_root, backup_root, paths):
    """Copy ``paths`` into ``backup_root`` and verify every copy."""
    for rel in paths:
        src = _native(app_root, rel)
        dst = _native(backup_root, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)
    for rel in paths:
        if sha256_file(_native(app_root, rel)) != sha256_file(_native(backup_root, rel)):
            raise UpdateError("Backup verification failed for " + rel)


def _replace_file(src, dest):
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    tmp = dest + ".guineo-update-tmp"
    shutil.copyfile(src, tmp)
    os.replace(tmp, dest)


def _remove_empty_parents(app_root, rel):
    parts = rel.split("/")[:-1]
    while parts:
        folder = _native(app_root, "/".join(parts))
        try:
            os.rmdir(folder)
        except OSError:
            return
        parts.pop()


def rollback(app_root, backup_root, restore, added):
    """Put back every backed-up file and remove every added file."""
    problems = []
    for rel in added:
        path = _native(app_root, rel)
        for victim in (path, path + ".guineo-update-tmp"):
            try:
                if os.path.isfile(victim):
                    os.remove(victim)
            except OSError as exc:
                problems.append("{0}: {1}".format(rel, exc))
        _remove_empty_parents(app_root, rel)
    for rel in restore:
        dest = _native(app_root, rel)
        try:
            _replace_file(_native(backup_root, rel), dest)
        except OSError as exc:
            problems.append("{0}: {1}".format(rel, exc))
        try:
            os.remove(dest + ".guineo-update-tmp")
        except OSError:
            pass
    return problems


def write_manifest(app_root, files, version):
    path = os.path.join(app_root, MANIFEST_FILE)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump({"version": version, "files": sorted(files)}, handle, indent=1)
    os.replace(tmp, path)


def prune_backups(app_root, keep=KEEP_BACKUPS):
    root = os.path.join(app_root, BACKUP_DIR)
    if not os.path.isdir(root):
        return
    runs = sorted(d for d in os.listdir(root) if os.path.isdir(os.path.join(root, d)))
    for old in runs[:-keep] if keep else runs:
        shutil.rmtree(os.path.join(root, old), ignore_errors=True)


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------
def run_update(app_root, zip_path=None, log=print, now=None):
    """Install a release. Returns a dict summary; raises UpdateError."""
    app_root = os.path.abspath(app_root)
    if not (os.path.isfile(os.path.join(app_root, "SpeechStudio.py"))
            and os.path.isfile(os.path.join(app_root, "bootstrap.py"))):
        raise UpdateError("This is not a GUINEO folder (no SpeechStudio.py / "
                          "bootstrap.py): " + app_root)
    zip_path = os.path.abspath(zip_path) if zip_path else find_zip(app_root)
    if not os.path.isfile(zip_path):
        raise UpdateError("ZIP not found: " + zip_path)
    name = os.path.basename(zip_path)
    match = VERSION_RE.search(name)
    version = match.group(1) if match else name

    log("Release: " + name)
    want = expected_sha256(zip_path)
    got = sha256_file(zip_path)
    if got != want:
        raise UpdateError(
            "Checksum mismatch for {0}.\n  expected {1}\n  actual   {2}\n"
            "The download is damaged or not the published file.".format(
                name, want, got))
    log("Checksum OK (SHA-256).")

    staging = os.path.join(app_root, STAGING_DIR)
    try:
        new_files = stage_release(zip_path, staging)
        log("Staged {0} files.".format(len(new_files)))

        replace, add, delete = plan_update(app_root, new_files)
        log("Plan: {0} to replace, {1} new, {2} to remove.".format(
            len(replace), len(add), len(delete)))

        stamp = (now or datetime.datetime.now()).strftime("%Y%m%d-%H%M%S")
        backup_root = os.path.join(app_root, BACKUP_DIR, stamp)
        if os.path.exists(backup_root):
            raise UpdateError("Backup folder already exists: " + backup_root)
        make_backup(app_root, backup_root, replace + delete)
        with open(os.path.join(backup_root, "update.json"), "w",
                  encoding="utf-8") as handle:
            json.dump({"release": name, "version": version, "replaced": replace,
                       "added": add, "deleted": delete}, handle, indent=1)
        log("Backup verified: " + backup_root)

        done_replace, done_add, done_delete = [], [], []
        try:
            for rel in replace:
                _replace_file(_native(staging, rel), _native(app_root, rel))
                done_replace.append(rel)
            for rel in add:
                done_add.append(rel)
                _replace_file(_native(staging, rel), _native(app_root, rel))
            for rel in delete:
                os.remove(_native(app_root, rel))
                done_delete.append(rel)
                _remove_empty_parents(app_root, rel)
            write_manifest(app_root, new_files, version)
        except Exception as exc:  # noqa: BLE001 - every failure rolls back
            log("Install failed ({0}); restoring the previous version ...".format(exc))
            problems = rollback(app_root, backup_root,
                                done_replace + done_delete
                                + [r for r in replace if r not in done_replace],
                                done_add)
            if problems:
                raise UpdateError(
                    "Install failed and the restore had problems:\n  "
                    + "\n  ".join(problems)
                    + "\nThe full backup is in: " + backup_root)
            raise UpdateError("Install failed: {0}\nThe previous version was "
                              "restored; nothing changed.".format(exc))
    finally:
        shutil.rmtree(staging, ignore_errors=True)

    prune_backups(app_root)
    log("Installed {0}.".format(version))
    return {"version": version, "replaced": replace, "added": add,
            "deleted": delete, "backup": backup_root}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Install a GUINEO release ZIP.")
    parser.add_argument("--app-root", required=True)
    parser.add_argument("--zip", default=None)
    parser.add_argument("--pause", action="store_true",
                        help="wait for Enter before exiting (update.bat)")
    parser.add_argument("--remove-self", action="store_true",
                        help="delete this script file when done (update.bat "
                             "runs a temporary copy)")
    args = parser.parse_args(argv)
    try:
        return _main(args)
    finally:
        if args.remove_self:
            me = os.path.abspath(__file__)
            # Only ever a temporary copy, never the installed tools file.
            if os.path.normcase(os.path.dirname(me)) != os.path.normcase(
                    os.path.join(os.path.abspath(args.app_root), "tools")):
                try:
                    os.remove(me)
                except OSError:
                    pass


def _main(args):

    print("=" * 60)
    print(" GUINEO Update")
    print("=" * 60)
    print("Your settings, voices, projects, outputs, presets and the model")
    print("are never touched. Close GUINEO before updating.")
    print()
    code = 0
    try:
        result = run_update(args.app_root, args.zip)
        print()
        print("Update complete: {0}".format(result["version"]))
        print("Backup of the replaced files: " + result["backup"])
        print("You can now launch GUINEO with launch.bat")
    except UpdateError as exc:
        print()
        print("UPDATE NOT INSTALLED:")
        print(str(exc))
        code = 1
    except Exception as exc:  # noqa: BLE001
        print()
        print("UPDATE FAILED unexpectedly: {0!r}".format(exc))
        code = 2
    if args.pause:
        try:
            input("\nPress Enter to close this window ...")
        except EOFError:
            pass
    return code


if __name__ == "__main__":
    sys.exit(main())
