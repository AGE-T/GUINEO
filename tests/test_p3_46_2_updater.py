"""
P3.46.2 / B — the new updater (audit H1, H2, H3, H12).

tools/guineo_update.py is exercised end to end on a temporary install:
checksum, zip-slip and symlink refusal, prefix stripping, the full file
set (assets included), upstream deletions, the user-data guarantee,
backup + verified rollback, the manifest, backup pruning. update.bat is
checked statically (Windows batch cannot run here portably).
"""

import hashlib
import io
import json
import os
import shutil
import stat
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_ROOT, "tools"))
import guineo_update as upd  # noqa: E402

BASE_RELEASE = {
    "SpeechStudio.py": b"print('v1')\n",
    "bootstrap.py": b"# boot v1\n",
    "update.bat": b"@echo off\r\n",
    "engine/__init__.py": b"",
    "engine/old_module.py": b"# removed in v2\n",
    "ui/main_window.py": b"# ui v1\n",
    "assets/icons/ok.png": b"\x89PNG v1",
    "README.md": b"v1\n",
}
USER_DATA = {
    "settings/settings.json": b'{"theme": "dark"}',
    "voices/alice/profile.json": b"{}",
    "projects/p1/project.json": b"{}",
    "outputs/a.wav": b"RIFF",
    "presets/x.yaml": b"a: 1",
    "models/higgs-audio-v3/config.json": b"{}",
    "logs/app.log": b"log",
    "venv/Scripts/python.exe": b"MZ",
    ".cache/huggingface/x": b"x",
    "engine/__pycache__/x.cpython-311.pyc": b"pyc",
    "my_notes.txt": b"user file at the top level",
}


def _write(root, rel, data):
    path = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(data)


def _read(root, rel):
    with open(os.path.join(root, *rel.split("/")), "rb") as handle:
        return handle.read()


def _snapshot(root):
    out = {}
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            path = os.path.join(dirpath, name)
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            with open(path, "rb") as handle:
                out[rel] = hashlib.sha256(handle.read()).hexdigest()
    return out


def _make_zip(path, files, prefix="", extra_infos=()):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for rel, data in sorted(files.items()):
            archive.writestr(prefix + rel, data)
        for info, data in extra_infos:
            archive.writestr(info, data)
    return path


def _sign(zip_path, digest=None, style="sha256"):
    if digest is None:
        with open(zip_path, "rb") as handle:
            digest = hashlib.sha256(handle.read()).hexdigest()
    name = os.path.basename(zip_path)
    if style == "sha256":
        target = zip_path + ".sha256"
    else:
        target = os.path.join(os.path.dirname(zip_path), "checksums.txt")
    with open(target, "w", encoding="utf-8") as handle:
        handle.write("{0}  {1}\n".format(digest, name))


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="guineo_upd_")
        self.app = os.path.join(self.tmp, "GUINEO")
        os.makedirs(self.app)
        for rel, data in BASE_RELEASE.items():
            _write(self.app, rel, data)
        for rel, data in USER_DATA.items():
            _write(self.app, rel, data)
        self.v2 = dict(BASE_RELEASE)
        del self.v2["engine/old_module.py"]
        self.v2.update({
            "SpeechStudio.py": b"print('v2')\n",
            "ui/main_window.py": b"# ui v2\n",
            "assets/icons/ok.png": b"\x89PNG v2",
            "assets/fonts/new.ttf": b"TTF",
            "engine/model_pin.py": b"# new in v2\n",
        })
        self.log = []

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _zip(self, files=None, name="GUINEO_P3.46.2_current.zip", **kw):
        path = _make_zip(os.path.join(self.app, name), files or self.v2, **kw)
        return path

    def _run(self, **kw):
        return upd.run_update(self.app, log=self.log.append, **kw)


# ---------------------------------------------------------------------------
class TestHappyPath(_Base):
    def test_full_release_is_installed(self):
        _sign(self._zip())
        result = self._run()
        self.assertEqual(result["version"], "P3.46.2")
        for rel, data in self.v2.items():
            self.assertEqual(_read(self.app, rel), data, rel)
        # H12: assets are installed, not only .py/.bat/.md
        self.assertEqual(_read(self.app, "assets/fonts/new.ttf"), b"TTF")
        self.assertIn("assets/icons/ok.png", result["replaced"])

    def test_file_removed_upstream_is_removed(self):
        _sign(self._zip())
        result = self._run()
        self.assertFalse(os.path.exists(
            os.path.join(self.app, "engine", "old_module.py")))
        self.assertEqual(result["deleted"], ["engine/old_module.py"])

    def test_user_data_is_untouched(self):
        before = {rel: _read(self.app, rel) for rel in USER_DATA}
        _sign(self._zip())
        self._run()
        for rel, data in before.items():
            self.assertEqual(_read(self.app, rel), data, rel)

    def test_data_folders_in_the_zip_are_ignored(self):
        files = dict(self.v2)
        files["settings/settings.json"] = b'{"theme": "OVERWRITTEN"}'
        files["models/higgs-audio-v3/config.json"] = b"evil"
        files["engine/__pycache__/y.pyc"] = b"stale"
        _sign(self._zip(files))
        self._run()
        self.assertEqual(_read(self.app, "settings/settings.json"),
                         USER_DATA["settings/settings.json"])
        self.assertEqual(_read(self.app, "models/higgs-audio-v3/config.json"),
                         b"{}")
        self.assertFalse(os.path.exists(
            os.path.join(self.app, "engine", "__pycache__", "y.pyc")))

    def test_wrapping_folder_is_stripped(self):
        _sign(self._zip(prefix="GUINEO/"))
        self._run()
        self.assertEqual(_read(self.app, "SpeechStudio.py"), b"print('v2')\n")
        self.assertFalse(os.path.isdir(os.path.join(self.app, "GUINEO")))

    def test_checksums_txt_is_accepted(self):
        _sign(self._zip(), style="checksums")
        self._run()
        self.assertEqual(_read(self.app, "SpeechStudio.py"), b"print('v2')\n")

    def test_backup_holds_replaced_and_deleted_files(self):
        _sign(self._zip())
        result = self._run()
        backup = result["backup"]
        self.assertEqual(_read(backup, "SpeechStudio.py"), b"print('v1')\n")
        self.assertEqual(_read(backup, "engine/old_module.py"),
                         b"# removed in v2\n")
        meta = json.loads(_read(backup, "update.json"))
        self.assertEqual(meta["deleted"], ["engine/old_module.py"])
        self.assertIn("assets/fonts/new.ttf", meta["added"])

    def test_staging_is_cleaned_up(self):
        _sign(self._zip())
        self._run()
        self.assertFalse(os.path.exists(os.path.join(self.app, upd.STAGING_DIR)))

    def test_top_level_user_file_is_kept_but_manifest_files_are_removed(self):
        _sign(self._zip())
        self._run()
        self.assertTrue(os.path.isfile(os.path.join(self.app, "my_notes.txt")))
        manifest = json.loads(_read(self.app, upd.MANIFEST_FILE))
        self.assertIn("README.md", manifest["files"])
        # v3 stops shipping the top-level README.md: the manifest says it
        # was installed, so it goes; my_notes.txt never was, so it stays.
        v3 = dict(self.v2)
        del v3["README.md"]
        os.remove(os.path.join(self.app, "GUINEO_P3.46.2_current.zip"))
        os.remove(os.path.join(self.app, "GUINEO_P3.46.2_current.zip.sha256"))
        _sign(self._zip(v3, name="GUINEO_P3.46.3_current.zip"))
        result = upd.run_update(self.app, log=self.log.append,
                                now=__import__("datetime").datetime(2030, 1, 1))
        self.assertIn("README.md", result["deleted"])
        self.assertTrue(os.path.isfile(os.path.join(self.app, "my_notes.txt")))

    def test_old_backups_are_pruned(self):
        import datetime
        for day in range(1, 6):
            os.makedirs(os.path.join(self.app, upd.BACKUP_DIR,
                                     "2020010{0}-000000".format(day)))
        _sign(self._zip())
        self._run(now=datetime.datetime(2031, 1, 1))
        runs = sorted(os.listdir(os.path.join(self.app, upd.BACKUP_DIR)))
        self.assertEqual(len(runs), upd.KEEP_BACKUPS)
        self.assertEqual(runs[-1], "20310101-000000")


# ---------------------------------------------------------------------------
class TestRefusals(_Base):
    def _assert_refused_unchanged(self, fragment=None):
        before = _snapshot(self.app)
        with self.assertRaises(upd.UpdateError) as ctx:
            self._run()
        after = _snapshot(self.app)
        self.assertEqual(before, after, "a refused update changed the install")
        if fragment:
            self.assertIn(fragment, str(ctx.exception))
        return ctx.exception

    def test_no_zip(self):
        self._assert_refused_unchanged("No release ZIP")

    def test_two_zips(self):
        _sign(self._zip())
        _sign(self._zip(name="GUINEO_P3.46.3_current.zip"))
        self._assert_refused_unchanged("More than one")

    def test_missing_checksum(self):
        self._zip()
        self._assert_refused_unchanged("No checksum")

    def test_wrong_checksum(self):
        _sign(self._zip(), digest="0" * 64)
        self._assert_refused_unchanged("Checksum mismatch")

    def test_checksum_for_another_file_does_not_count(self):
        path = self._zip()
        with open(path + ".sha256", "w", encoding="utf-8") as handle:
            handle.write("{0}  other.zip\n".format("a" * 64))
        self._assert_refused_unchanged("No checksum")

    def test_damaged_zip(self):
        path = os.path.join(self.app, "GUINEO_P3.46.2_current.zip")
        with open(path, "wb") as handle:
            handle.write(b"not a zip at all")
        _sign(path)
        self._assert_refused_unchanged("damaged")

    def test_zip_slip_parent_path(self):
        files = dict(self.v2)
        files["../../evil.bat"] = b"echo pwned"
        _sign(self._zip(files))
        self._assert_refused_unchanged("Unsafe path")
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "evil.bat")))

    def test_zip_slip_absolute_and_drive_paths(self):
        for bad in ("/etc/evil", "C:/Windows/evil.bat", "engine\\..\\..\\evil"):
            with self.subTest(bad=bad):
                files = dict(self.v2)
                files[bad] = b"x"
                for f in os.listdir(self.app):
                    if f.startswith("GUINEO_P3"):
                        os.remove(os.path.join(self.app, f))
                _sign(self._zip(files))
                self._assert_refused_unchanged("Unsafe")

    def test_symlink_entry(self):
        info = zipfile.ZipInfo("engine/link.py")
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        _sign(self._zip(extra_infos=[(info, "/etc/passwd")]))
        self._assert_refused_unchanged("Symbolic link")

    def test_not_a_guineo_release(self):
        _sign(self._zip({"readme.txt": b"hello"}))
        self._assert_refused_unchanged("not a GUINEO release")

    def test_incomplete_release(self):
        files = dict(self.v2)
        del files["ui/main_window.py"]
        _sign(self._zip(files))
        self._assert_refused_unchanged("incomplete")

    def test_not_a_guineo_folder(self):
        os.remove(os.path.join(self.app, "SpeechStudio.py"))
        _sign(self._zip())
        with self.assertRaises(upd.UpdateError):
            self._run()


# ---------------------------------------------------------------------------
class TestRollback(_Base):
    def test_failure_mid_install_restores_everything(self):
        zip_path = self._zip()
        _sign(zip_path)
        before = _snapshot(self.app)
        real_replace = os.replace
        calls = {"n": 0}

        def flaky(src, dst):
            if dst.endswith(".guineo-update-tmp") is False and \
                    src.endswith(".guineo-update-tmp"):
                calls["n"] += 1
                if calls["n"] == 5:
                    raise PermissionError("file in use (simulated)")
            return real_replace(src, dst)

        with mock.patch.object(upd.os, "replace", side_effect=flaky):
            with self.assertRaises(upd.UpdateError) as ctx:
                self._run()
        self.assertIn("restored", str(ctx.exception))
        after = _snapshot(self.app)
        # Everything is as before, except the new backup folder.
        after = {k: v for k, v in after.items()
                 if not k.startswith(upd.BACKUP_DIR + "/")}
        self.assertEqual(before, after)

    def test_failure_during_delete_restores_everything(self):
        _sign(self._zip())
        before = _snapshot(self.app)
        with mock.patch.object(upd.os, "remove",
                               side_effect=PermissionError("locked")):
            with self.assertRaises(upd.UpdateError) as ctx:
                self._run()
        # os.remove is mocked, so the restore cannot delete the added
        # files; the updater must SAY so and point at the backup, never
        # claim that nothing changed.
        msg = str(ctx.exception)
        self.assertIn("restore had problems", msg)
        self.assertIn(upd.BACKUP_DIR, msg)
        self.assertNotIn("nothing changed", msg)
        # Every file that existed before is back with its old content.
        after = _snapshot(self.app)
        for rel, digest in before.items():
            self.assertEqual(after.get(rel), digest, rel)

    def test_failure_during_delete_with_working_restore(self):
        _sign(self._zip())
        before = _snapshot(self.app)
        real_remove = os.remove

        def fail_on_old_module(path):
            if path.endswith("old_module.py"):
                raise PermissionError("locked")
            return real_remove(path)

        with mock.patch.object(upd.os, "remove", side_effect=fail_on_old_module):
            with self.assertRaises(upd.UpdateError) as ctx:
                self._run()
        self.assertIn("nothing changed", str(ctx.exception))
        after = {k: v for k, v in _snapshot(self.app).items()
                 if not k.startswith(upd.BACKUP_DIR + "/")}
        self.assertEqual(before, after)

    def test_bad_backup_aborts_before_any_change(self):
        _sign(self._zip())
        before = _snapshot(self.app)
        with mock.patch.object(upd, "sha256_file",
                               side_effect=lambda p: "x" if upd.BACKUP_DIR in p
                               else hashlib.sha256(open(p, "rb").read()).hexdigest()):
            with self.assertRaises(upd.UpdateError) as ctx:
                self._run()
        self.assertIn("Backup verification failed", str(ctx.exception))
        after = {k: v for k, v in _snapshot(self.app).items()
                 if not k.startswith(upd.BACKUP_DIR + "/")}
        self.assertEqual(before, after)


# ---------------------------------------------------------------------------
class TestSafeEntryName(unittest.TestCase):
    def test_accepts_normal_paths(self):
        self.assertEqual(upd.safe_entry_name("engine/x.py"), "engine/x.py")
        self.assertEqual(upd.safe_entry_name("./a//b.py"), "a/b.py")

    def test_rejects_unsafe(self):
        for bad in ("../x", "a/../../x", "/abs", "\\abs", "C:x", "c:/x",
                    "a\\..\\..\\x", "nul\x00", "a/b:c", "a/trail.", "a/con "):
            with self.subTest(bad=bad):
                with self.assertRaises(upd.UpdateError):
                    upd.safe_entry_name(bad)


class TestMainAndScript(_Base):
    def test_main_reports_refusal_with_exit_code_1(self):
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            code = upd.main(["--app-root", self.app])
        self.assertEqual(code, 1)
        self.assertIn("UPDATE NOT INSTALLED", out.getvalue())

    def test_main_success_and_remove_self_only_for_temp_copy(self):
        _sign(self._zip())
        out = io.StringIO()
        with mock.patch("sys.stdout", out), \
                mock.patch.object(upd.os, "remove") as removed:
            code = upd.main(["--app-root", self.app])
        self.assertEqual(code, 0)
        self.assertIn("Update complete: P3.46.2", out.getvalue())
        self.assertFalse(any(c.args and c.args[0] == os.path.abspath(upd.__file__)
                             for c in removed.call_args_list))

    def test_updater_is_stdlib_only(self):
        import ast
        tree = ast.parse(open(os.path.join(_ROOT, "tools", "guineo_update.py"),
                              encoding="utf-8").read())
        mods = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                mods.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                mods.add((node.module or "").split(".")[0])
        stdlib = getattr(sys, "stdlib_module_names", None)
        if stdlib:
            self.assertLessEqual(mods, set(stdlib))

    def test_update_bat_contract(self):
        bat = open(os.path.join(_ROOT, "update.bat"), encoding="utf-8").read()
        self.assertNotIn("SpeechStudio_clean.zip", bat)
        self.assertNotIn("ZipFile", bat)            # H1: no PowerShell extraction
        self.assertNotIn("powershell", bat.lower())
        self.assertIn("%TEMP%", bat)                # H2: runs a temp copy
        self.assertIn("--remove-self", bat)
        self.assertIn(" -I ", bat)                  # isolated mode
        # H2: the run + exit sit in one parenthesised block, parsed before
        # it runs, and nothing follows it.
        block = bat[bat.rindex("\n(\n"):]
        self.assertIn("exit /b", block)
        self.assertEqual(bat.rstrip().splitlines()[-1].strip(), ")")


if __name__ == "__main__":
    unittest.main()
