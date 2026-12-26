"""
tests_v2/test_macos_openssl_fix.py:
Regression tests verifying macOS PyInstaller OpenSSL isolation helper and
build_mac_dmg.sh ordering so `_ssl` cannot accidentally bind OpenCV's bundled libssl.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from scripts.fix_macos_python_openssl import (
    discover_python_openssl_dylibs,
    parse_otool_deps,
    parse_otool_rpaths,
    patch_bundle_openssl,
    resolve_host_dylib_path,
)

ROOT = Path(__file__).resolve().parents[1]


def test_parse_otool_deps_and_rpaths():
    otool_l_out = """\
/Library/Frameworks/Python.framework/Versions/3.13/lib/python3.13/lib-dynload/_ssl.cpython-313-darwin.so:
\t/Library/Frameworks/Python.framework/Versions/3.13/lib/libssl.3.dylib (compatibility version 3.0.0, current version 3.0.0)
\t@rpath/libcrypto.3.dylib (compatibility version 3.0.0, current version 3.0.0)
\t/usr/lib/libSystem.B.dylib (compatibility version 1.0.0, current version 1351.0.0)
"""
    assert parse_otool_deps(otool_l_out) == [
        "/Library/Frameworks/Python.framework/Versions/3.13/lib/libssl.3.dylib",
        "@rpath/libcrypto.3.dylib",
        "/usr/lib/libSystem.B.dylib",
    ]

    otool_rpath_out = """\
Load command 15
      cmd LC_RPATH
  cmdsize 32
     path @loader_path/../../lib (offset 12)
"""
    assert parse_otool_rpaths(otool_rpath_out) == ["@loader_path/../../lib"]


def test_resolve_host_dylib_ignores_site_packages_and_resolves_rpath(tmp_path):
    py_root = tmp_path / "Python" / "3.13"
    lib_dir = py_root / "lib"
    dyn_dir = lib_dir / "python3.13" / "lib-dynload"
    cv2_dir = lib_dir / "python3.13" / "site-packages" / "cv2" / ".dylibs"
    lib_dir.mkdir(parents=True)
    dyn_dir.mkdir(parents=True)
    cv2_dir.mkdir(parents=True)

    real_ssl = lib_dir / "libssl.3.dylib"
    real_ssl.write_bytes(b"host-ssl")
    (cv2_dir / "libssl.3.dylib").write_bytes(b"cv2-old-ssl")
    so_path = dyn_dir / "_ssl.cpython-313-darwin.so"
    so_path.write_bytes(b"so")

    resolved = resolve_host_dylib_path(
        "@rpath/libssl.3.dylib",
        origin_file=so_path,
        rpaths=["@loader_path/../.."],
        fallback_lib_dirs=[cv2_dir],
    )
    assert resolved == real_ssl.resolve()

    isolated_dyn = tmp_path / "isolated" / "python3.13" / "lib-dynload"
    isolated_dyn.mkdir(parents=True)
    isolated_so = isolated_dyn / "_ssl.cpython-313-darwin.so"
    isolated_so.write_bytes(b"so")
    cv2_only = resolve_host_dylib_path(
        "/does/not/exist/libssl.3.dylib",
        origin_file=isolated_so,
        fallback_lib_dirs=[cv2_dir],
        use_default_python_dirs=False,
    )
    assert cv2_only is None

    # Default Python dir search must still never pick missing bogus dylib even from cv2
    missing_with_defaults = resolve_host_dylib_path(
        "/does/not/exist/libssl_nonexistent_fixture.3.dylib",
        origin_file=isolated_so,
        fallback_lib_dirs=[cv2_dir],
    )
    assert missing_with_defaults is None


def test_patch_bundle_openssl_isolates_ssl_and_hashlib_from_cv2(tmp_path):
    host_lib = tmp_path / "host_python" / "lib"
    host_dyn = host_lib / "python3.13" / "lib-dynload"
    host_dyn.mkdir(parents=True)
    host_ssl = host_lib / "libssl.3.dylib"
    host_crypto = host_lib / "libcrypto.3.dylib"
    host_ssl_so = host_dyn / "_ssl.cpython-313-darwin.so"
    host_hash_so = host_dyn / "_hashlib.cpython-313-darwin.so"
    host_ssl.write_bytes(b"python-openssl-3.4-ssl")
    host_crypto.write_bytes(b"python-openssl-3.4-crypto")
    host_ssl_so.write_bytes(b"ssl-so")
    host_hash_so.write_bytes(b"hash-so")

    app_bundle = tmp_path / "dist" / "ExamScan OCR.app"
    fw_dir = app_bundle / "Contents" / "Frameworks"
    app_dyn = fw_dir / "python3__dot__13" / "lib-dynload"
    app_cv2 = fw_dir / "cv2" / "__dot__dylibs"
    app_dyn.mkdir(parents=True)
    app_cv2.mkdir(parents=True)
    (app_cv2 / "libssl.3.dylib").write_bytes(b"cv2-old-ssl")
    (app_cv2 / "libcrypto.3.dylib").write_bytes(b"cv2-old-crypto")

    app_ssl_so = app_dyn / "_ssl.cpython-313-darwin.so"
    app_hash_so = app_dyn / "_hashlib.cpython-313-darwin.so"
    app_tk_so = app_dyn / "_tkinter.cpython-313-darwin.so"
    app_ssl_so.write_bytes(b"bundled-ssl-so")
    app_hash_so.write_bytes(b"bundled-hash-so")
    app_tk_so.write_bytes(b"bundled-tk-so")

    # Simulated otool deps before/after install_name_tool
    otool_state: dict[str, list[str]] = {
        str(host_ssl_so): [
            "@loader_path/../../libssl.3.dylib",
            "@loader_path/../../libcrypto.3.dylib",
        ],
        str(host_hash_so): ["@loader_path/../../libcrypto.3.dylib"],
        str(host_ssl): [str(host_ssl), "@loader_path/libcrypto.3.dylib"],
        str(fw_dir / "libssl.3.dylib"): [
            "/Library/Frameworks/Python.framework/Versions/3.13/lib/libssl.3.dylib",
            "/Library/Frameworks/Python.framework/Versions/3.13/lib/libcrypto.3.dylib",
        ],
        str(fw_dir / "libcrypto.3.dylib"): [
            "/Library/Frameworks/Python.framework/Versions/3.13/lib/libcrypto.3.dylib",
        ],
        str(app_ssl_so): [
            "@loader_path/../../cv2/__dot__dylibs/libssl.3.dylib",
            "@loader_path/../../cv2/__dot__dylibs/libcrypto.3.dylib",
            "/usr/lib/libSystem.B.dylib",
        ],
        str(app_hash_so): [
            "@rpath/libcrypto.3.dylib",
            "/usr/lib/libSystem.B.dylib",
        ],
        str(app_tk_so): [
            "@rpath/Tcl",
            "/System/Library/Frameworks/CoreFoundation.framework/Versions/A/CoreFoundation",
        ],
    }
    commands_run: list[list[str]] = []

    def fake_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
        commands_run.append(list(cmd))
        if cmd[:2] == ["otool", "-L"]:
            target = cmd[2]
            deps = otool_state.get(target, [])
            body = f"{target}:\n" + "".join(
                f"\t{d} (compatibility version 3.0.0, current version 3.0.0)\n" for d in deps
            )
            return subprocess.CompletedProcess(cmd, 0, stdout=body, stderr="")
        if cmd[:2] == ["otool", "-l"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        if cmd[0] == "install_name_tool" and cmd[1] == "-change":
            old_dep, new_dep, target = cmd[2], cmd[3], cmd[4]
            otool_state[target] = [new_dep if d == old_dep else d for d in otool_state[target]]
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        raise AssertionError(f"Unexpected command: {cmd}")

    discovered = discover_python_openssl_dylibs(
        [host_ssl_so, host_hash_so],
        runner=fake_runner,
        fallback_lib_dirs=[host_lib],
    )
    assert discovered["ssl"] == ("libssl.3.dylib", host_ssl.resolve())
    assert discovered["crypto"] == ("libcrypto.3.dylib", host_crypto.resolve())

    result = patch_bundle_openssl(app_bundle, discovered, runner=fake_runner)
    assert not any(c[:2] == ["codesign", "--remove-signature"] for c in commands_run)
    assert not any(c[:2] == ["install_name_tool", "-id"] for c in commands_run)
    assert (fw_dir / "libssl.3.dylib").read_bytes() == b"python-openssl-3.4-ssl"
    assert (fw_dir / "libcrypto.3.dylib").read_bytes() == b"python-openssl-3.4-crypto"
    assert (app_cv2 / "libssl.3.dylib").read_bytes() == b"cv2-old-ssl"
    assert "_ssl.cpython-313-darwin.so" in result["patched_dynloads"]
    assert "_hashlib.cpython-313-darwin.so" in result["patched_dynloads"]
    assert otool_state[str(app_ssl_so)][:2] == [
        "@loader_path/../../libssl.3.dylib",
        "@loader_path/../../libcrypto.3.dylib",
    ]
    assert otool_state[str(app_hash_so)][0] == "@loader_path/../../libcrypto.3.dylib"
    assert otool_state[str(fw_dir / "libssl.3.dylib")][1] == "@loader_path/libcrypto.3.dylib"

    # Negative check: residual cv2 reference in non-SSL dynload fails cleanly
    otool_state[str(app_ssl_so)][0] = "@loader_path/../../cv2/__dot__dylibs/libssl.3.dylib"
    from scripts.fix_macos_python_openssl import verify_bundle_openssl

    with pytest.raises(RuntimeError, match="Forbidden dynamic library reference|expected ssl"):
        verify_bundle_openssl(fw_dir, "libssl.3.dylib", "libcrypto.3.dylib", runner=fake_runner)


def test_install_name_change_falls_back_to_lipo_thin_on_universal_binary(tmp_path):
    from scripts.fix_macos_python_openssl import _install_name_change

    target = tmp_path / "libssl.3.dylib"
    target.write_bytes(b"universal2")
    calls: list[list[str]] = []

    def fake_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
        calls.append(list(cmd))
        if cmd[0] == "install_name_tool":
            # Fail once on universal binary, succeed after lipo -thin
            if not any(c[:2] == ["lipo", "-thin"] or (len(c) >= 4 and c[2] == "-thin") for c in calls):
                return subprocess.CompletedProcess(
                    cmd, 1, stdout="", stderr="link edit information does not fill the __LINKEDIT segment"
                )
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        if cmd[:2] == ["lipo", "-archs"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="x86_64 arm64\n", stderr="")
        if cmd[0] == "lipo" and "-thin" in cmd:
            out_path = Path(cmd[cmd.index("-output") + 1])
            out_path.write_bytes(b"arm64-thin")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        raise AssertionError(f"Unexpected command: {cmd}")

    _install_name_change(target, "/old/libcrypto.3.dylib", "@loader_path/libcrypto.3.dylib", fake_runner, target_arch="arm64")
    assert target.read_bytes() == b"arm64-thin"
    assert any("-thin" in c and "arm64" in c for c in calls)


def test_build_mac_dmg_invokes_openssl_fix_before_codesign():
    build_sh = (ROOT / "packaging" / "macos" / "build_mac_dmg.sh").read_text(encoding="utf-8")
    fix_idx = build_sh.index("python3 scripts/fix_macos_python_openssl.py")
    sign_idx = build_sh.index("codesign --force --deep --sign -")
    assert fix_idx < sign_idx, "OpenSSL isolation must run before ad-hoc codesign"
