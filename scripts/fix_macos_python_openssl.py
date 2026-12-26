"""
scripts/fix_macos_python_openssl.py:
Ensures a PyInstaller-built macOS .app bundle packages the active Python runtime's
own OpenSSL libraries (libssl / libcrypto) in Contents/Frameworks/ and rewires
Python stdlib extension modules (_ssl, _hashlib, etc.) to load them directly via
@loader_path rather than colliding with OpenCV's older vendored cv2/.dylibs/ OpenSSL.
"""

from __future__ import annotations

import argparse
import os
import platform
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import Callable, Optional

CommandRunner = Callable[[list[str]], subprocess.CompletedProcess[str]]

FORBIDDEN_REF_SUBSTRINGS = (
    "cv2/",
    "cv2\\",
    "__dot__dylibs",
    "PIL/",
    "PIL\\",
    "/opt/homebrew/",
    "/usr/local/opt/",
    "/Users/",
)


def _default_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


def _run_checked(cmd: list[str], runner: CommandRunner = _default_runner) -> str:
    res = runner(cmd)
    if res.returncode != 0:
        detail = (res.stderr or res.stdout or "").strip()
        raise RuntimeError(f"Command failed ({res.returncode}): {' '.join(cmd)}\n{detail}")
    return res.stdout


def parse_otool_deps(output: str) -> list[str]:
    """Parse shared library dependency paths from `otool -L` output."""
    deps: list[str] = []
    for raw in output.splitlines():
        line = raw.strip()
        if not line or line.endswith(":"):
            continue
        if " (compatibility version " in line:
            dep = line.split(" (compatibility version ", 1)[0].strip()
        else:
            dep = line.split(" (", 1)[0].strip()
        if dep:
            deps.append(dep)
    return deps


def parse_otool_rpaths(output: str) -> list[str]:
    """Extract LC_RPATH paths from `otool -l` output."""
    rpaths: list[str] = []
    lines = output.splitlines()
    for idx, raw in enumerate(lines):
        if raw.strip() == "cmd LC_RPATH":
            for lookahead in lines[idx + 1 : idx + 8]:
                s = lookahead.strip()
                if s.startswith("cmd "):
                    break
                if s.startswith("path "):
                    rest = s[len("path ") :].strip()
                    if " (offset " in rest:
                        rest = rest.split(" (offset ", 1)[0].strip()
                    if rest:
                        rpaths.append(rest)
                    break
    return rpaths


def _classify_openssl_name(dep_path: str) -> Optional[str]:
    name = Path(dep_path.replace("\\", "/")).name
    if name.startswith("libssl") and name.endswith(".dylib"):
        return "ssl"
    if name.startswith("libcrypto") and name.endswith(".dylib"):
        return "crypto"
    return None


def _is_host_python_lib_candidate(path: Path) -> bool:
    if not path.is_file():
        return False
    low = path.as_posix().lower()
    if "site-packages" in low or "/cv2/" in low or "__dot__dylibs" in low:
        return False
    return True


def _expand_macho_token(token_path: str, origin_file: Path, executable_path: Optional[Path] = None) -> Optional[Path]:
    if token_path.startswith("@loader_path/"):
        return origin_file.parent / token_path[len("@loader_path/") :]
    if token_path == "@loader_path":
        return origin_file.parent
    if token_path.startswith("@executable_path/"):
        exe = executable_path or Path(sys.executable)
        return exe.parent / token_path[len("@executable_path/") :]
    if token_path == "@executable_path":
        exe = executable_path or Path(sys.executable)
        return exe.parent
    if token_path.startswith("/"):
        return Path(token_path)
    return None


def resolve_host_dylib_path(
    dep_path: str,
    origin_file: Path,
    rpaths: Optional[list[str]] = None,
    fallback_lib_dirs: Optional[list[Path]] = None,
    executable_path: Optional[Path] = None,
    use_default_python_dirs: bool = True,
) -> Optional[Path]:
    """Resolve a host Mach-O OpenSSL dependency to its concrete .dylib file on disk."""
    dep_name = Path(dep_path.replace("\\", "/")).name
    candidates: list[Path] = []

    if dep_path.startswith("@rpath/"):
        rel = dep_path[len("@rpath/") :]
        for rp in rpaths or []:
            base = _expand_macho_token(rp, origin_file=origin_file, executable_path=executable_path)
            if base is not None:
                candidates.append(base / rel)
    else:
        direct = _expand_macho_token(dep_path, origin_file=origin_file, executable_path=executable_path)
        if direct is not None:
            candidates.append(direct)

    # Also check Python runtime lib directories as fallback if build-time paths differ
    default_dirs: list[Path] = []
    if use_default_python_dirs:
        default_dirs = [
            origin_file.resolve().parent.parent.parent,
            Path(sys.base_prefix) / "lib",
            Path(sys.prefix) / "lib",
            (executable_path or Path(sys.executable)).resolve().parent.parent / "lib",
            Path(f"/Library/Frameworks/Python.framework/Versions/{sys.version_info.major}.{sys.version_info.minor}/lib"),
        ]
    for d in list(fallback_lib_dirs or []) + default_dirs:
        candidates.append(d / dep_name)

    seen: set[str] = set()
    for cand in candidates:
        key = str(cand)
        if key in seen:
            continue
        seen.add(key)
        try:
            if _is_host_python_lib_candidate(cand):
                return cand.resolve()
        except OSError:
            continue
    return None


def discover_python_openssl_dylibs(
    extension_paths: list[Path],
    runner: CommandRunner = _default_runner,
    fallback_lib_dirs: Optional[list[Path]] = None,
) -> dict[str, tuple[str, Path]]:
    """
    Inspect host Python `_ssl` and `_hashlib` extensions to find the exact
    `libssl*.dylib` and `libcrypto*.dylib` built for the host interpreter.
    """
    found: dict[str, tuple[str, Path]] = {}

    def _inspect_binary(bin_path: Path, ignore_kind: Optional[str] = None) -> None:
        deps = parse_otool_deps(_run_checked(["otool", "-L", str(bin_path)], runner))
        rpaths = parse_otool_rpaths(_run_checked(["otool", "-l", str(bin_path)], runner))
        for dep in deps:
            kind = _classify_openssl_name(dep)
            if not kind or kind == ignore_kind or kind in found:
                continue
            resolved = resolve_host_dylib_path(
                dep,
                origin_file=bin_path,
                rpaths=rpaths,
                fallback_lib_dirs=fallback_lib_dirs,
            )
            if resolved is not None:
                found[kind] = (Path(dep).name, resolved)

    for ext_path in extension_paths:
        _inspect_binary(ext_path)

    # Ensure libssl's own libcrypto dependency is also discovered even if _hashlib wasn't linked directly
    if "ssl" in found and "crypto" not in found:
        _, ssl_real = found["ssl"]
        _inspect_binary(ssl_real, ignore_kind="ssl")

    if "ssl" not in found or "crypto" not in found:
        raise RuntimeError(
            f"Could not resolve host Python OpenSSL libraries from {extension_paths}. "
            f"Discovered: {found}"
        )
    return found


def resolve_frameworks_dir(bundle_or_root: Path) -> Path:
    """Locate Contents/Frameworks (or _internal) inside a built macOS bundle."""
    bundle_or_root = bundle_or_root.resolve()
    candidates = [
        bundle_or_root / "Contents" / "Frameworks",
        bundle_or_root / "_internal",
        bundle_or_root,
    ]
    for cand in candidates:
        if cand.is_dir() and (any(cand.glob("python*")) or cand.name == "Frameworks"):
            return cand
    raise FileNotFoundError(f"Could not locate Frameworks directory inside {bundle_or_root}")


def _collect_real_python_dynloads(fw_dir: Path) -> list[Path]:
    """Return deduplicated real paths to python*/lib-dynload/*.so inside Frameworks."""
    seen: set[Path] = set()
    results: list[Path] = []
    for py_dir in sorted(fw_dir.glob("python*")):
        if py_dir.is_symlink():
            continue
        dyn_dir = py_dir / "lib-dynload"
        if not dyn_dir.is_dir():
            continue
        for so_path in sorted(dyn_dir.glob("*.so")):
            if so_path.is_symlink():
                continue
            real = so_path.resolve()
            if real not in seen:
                seen.add(real)
                results.append(real)
    return results


def _make_writable(path: Path) -> None:
    try:
        mode = path.stat().st_mode
        path.chmod(mode | stat.S_IWUSR)
    except OSError:
        pass


def _resolve_target_arch() -> Optional[str]:
    raw = (os.environ.get("TARGET_ARCH") or platform.machine() or "").strip().lower()
    if raw in {"arm64", "aarch64"}:
        return "arm64"
    if raw in {"x86_64", "amd64"}:
        return "x86_64"
    return None


def _install_name_change(
    target: Path,
    old_dep: str,
    new_dep: str,
    runner: CommandRunner,
    target_arch: Optional[str] = None,
) -> None:
    """
    Update a Mach-O LC_LOAD_DYLIB dependency without calling `codesign --remove-signature`
    (which corrupts __LINKEDIT on universal2 binaries in newer Xcode toolchains).
    Falls back to thinning a universal2 binary to `target_arch` if needed.
    """
    cmd = ["install_name_tool", "-change", old_dep, new_dep, str(target)]
    res = runner(cmd)
    if res.returncode == 0:
        return

    arch = target_arch or _resolve_target_arch()
    if arch:
        archs_res = runner(["lipo", "-archs", str(target)])
        if archs_res.returncode == 0:
            archs = archs_res.stdout.split()
            if len(archs) > 1 and arch in archs:
                thin_tmp = target.with_name(f"{target.name}.{arch}.thin")
                try:
                    _run_checked(
                        ["lipo", str(target), "-thin", arch, "-output", str(thin_tmp)],
                        runner,
                    )
                    thin_tmp.replace(target)
                    _make_writable(target)
                    _run_checked(cmd, runner)
                    return
                finally:
                    if thin_tmp.exists():
                        thin_tmp.unlink(missing_ok=True)

    detail = (res.stderr or res.stdout or "").strip()
    raise RuntimeError(f"Command failed ({res.returncode}): {' '.join(cmd)}\n{detail}")


def patch_bundle_openssl(
    app_bundle: Path,
    openssl_dylibs: dict[str, tuple[str, Path]],
    runner: CommandRunner = _default_runner,
    verify_otool: bool = True,
    target_arch: Optional[str] = None,
) -> dict[str, object]:
    """
    Copy Python's libssl and libcrypto into Contents/Frameworks/ and rewrite
    python*/lib-dynload/*.so (including _ssl and _hashlib) to load them cleanly via
    @loader_path. Also validates all resulting OpenSSL Mach-O load references.
    """
    fw_dir = resolve_frameworks_dir(app_bundle)
    ssl_name, ssl_src = openssl_dylibs["ssl"]
    crypto_name, crypto_src = openssl_dylibs["crypto"]

    dst_crypto = fw_dir / crypto_name
    dst_ssl = fw_dir / ssl_name

    # Stage libcrypto first, then libssl linked strictly to its sibling libcrypto.
    # Leave LC_ID_DYLIB intact and do not invoke `codesign --remove-signature`;
    # downstream `codesign --force --deep --sign -` re-signs the whole bundle cleanly.
    for src, dst in ((crypto_src, dst_crypto), (ssl_src, dst_ssl)):
        if dst.exists() or dst.is_symlink():
            _make_writable(dst)
            dst.unlink()
        shutil.copy2(src, dst)
        _make_writable(dst)

    ssl_deps = parse_otool_deps(_run_checked(["otool", "-L", str(dst_ssl)], runner))
    ssl_crypto_changes = list(
        dict.fromkeys(
            (dep, f"@loader_path/{crypto_name}")
            for dep in ssl_deps
            if _classify_openssl_name(dep) == "crypto" and dep != f"@loader_path/{crypto_name}"
        )
    )
    for old_dep, new_dep in ssl_crypto_changes:
        _install_name_change(dst_ssl, old_dep, new_dep, runner, target_arch=target_arch)

    dynloads = _collect_real_python_dynloads(fw_dir)
    patched_files: list[str] = []
    ssl_so_found = False
    hashlib_so_found = False

    for so_path in dynloads:
        if so_path.name.startswith("_ssl"):
            ssl_so_found = True
        elif so_path.name.startswith("_hashlib"):
            hashlib_so_found = True

        deps = parse_otool_deps(_run_checked(["otool", "-L", str(so_path)], runner))
        rel_parts = so_path.parent.relative_to(fw_dir).parts
        prefix = "@loader_path" if not rel_parts else "@loader_path/" + "/".join([".."] * len(rel_parts))

        changes: list[tuple[str, str]] = []
        for dep in deps:
            kind = _classify_openssl_name(dep)
            if kind == "ssl":
                new_ref = f"{prefix}/{ssl_name}"
                if dep != new_ref:
                    changes.append((dep, new_ref))
            elif kind == "crypto":
                new_ref = f"{prefix}/{crypto_name}"
                if dep != new_ref:
                    changes.append((dep, new_ref))

        if changes:
            _make_writable(so_path)
            for old_dep, new_dep in dict.fromkeys(changes):
                _install_name_change(so_path, old_dep, new_dep, runner, target_arch=target_arch)
            patched_files.append(so_path.name)

    if not ssl_so_found:
        raise RuntimeError(f"Expected _ssl*.so not found under {fw_dir}/python*/lib-dynload")

    if verify_otool:
        verify_bundle_openssl(
            fw_dir=fw_dir,
            ssl_name=ssl_name,
            crypto_name=crypto_name,
            dynloads=dynloads,
            hashlib_required=hashlib_so_found,
            runner=runner,
        )

    return {
        "frameworks_dir": str(fw_dir),
        "ssl_dylib": str(dst_ssl),
        "crypto_dylib": str(dst_crypto),
        "patched_dynloads": patched_files,
    }


def verify_bundle_openssl(
    fw_dir: Path,
    ssl_name: str,
    crypto_name: str,
    dynloads: Optional[list[Path]] = None,
    hashlib_required: bool = True,
    runner: CommandRunner = _default_runner,
) -> None:
    """Assert that bundled OpenSSL and Python extensions have clean @loader_path linkage."""
    dst_ssl = fw_dir / ssl_name
    dst_crypto = fw_dir / crypto_name
    if not dst_ssl.is_file() or not dst_crypto.is_file():
        raise RuntimeError(f"Missing bundled Python OpenSSL dylib(s) in {fw_dir}")

    ssl_deps = parse_otool_deps(_run_checked(["otool", "-L", str(dst_ssl)], runner))
    expected_ssl_crypto = f"@loader_path/{crypto_name}"
    crypto_deps_in_ssl = [d for d in ssl_deps if _classify_openssl_name(d) == "crypto"]
    if expected_ssl_crypto not in crypto_deps_in_ssl:
        raise RuntimeError(
            f"{dst_ssl.name} must load sibling {expected_ssl_crypto}; actual deps: {ssl_deps}"
        )

    checked_dynloads = dynloads if dynloads is not None else _collect_real_python_dynloads(fw_dir)
    saw_ssl_dep = False
    for so_path in checked_dynloads:
        deps = parse_otool_deps(_run_checked(["otool", "-L", str(so_path)], runner))
        rel_parts = so_path.parent.relative_to(fw_dir).parts
        prefix = "@loader_path" if not rel_parts else "@loader_path/" + "/".join([".."] * len(rel_parts))

        for dep in deps:
            if any(bad in dep for bad in FORBIDDEN_REF_SUBSTRINGS):
                raise RuntimeError(
                    f"Forbidden dynamic library reference in {so_path}: {dep}"
                )
            kind = _classify_openssl_name(dep)
            if kind == "ssl":
                expected = f"{prefix}/{ssl_name}"
                if dep != expected:
                    raise RuntimeError(f"{so_path.name} expected ssl={expected}, got {dep}")
                if so_path.name.startswith("_ssl"):
                    saw_ssl_dep = True
            elif kind == "crypto":
                expected = f"{prefix}/{crypto_name}"
                if dep != expected:
                    raise RuntimeError(f"{so_path.name} expected crypto={expected}, got {dep}")

    if not saw_ssl_dep:
        raise RuntimeError("No _ssl*.so libssl dependency verified in bundle")
    if hashlib_required and not any(p.name.startswith("_hashlib") for p in checked_dynloads):
        raise RuntimeError("Expected _hashlib*.so missing from bundle")


def _active_python_ssl_extensions() -> list[Path]:
    import _hashlib
    import _ssl

    paths: list[Path] = []
    for mod in (_ssl, _hashlib):
        fp = getattr(mod, "__file__", None)
        if fp:
            paths.append(Path(fp))
    return paths


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Fix macOS .app Python OpenSSL linkage")
    parser.add_argument("app_bundle", help="Path to built .app bundle (e.g. dist/ExamScan OCR.app)")
    args = parser.parse_args(argv)

    ext_paths = _active_python_ssl_extensions()
    openssl_dylibs = discover_python_openssl_dylibs(ext_paths)
    info = patch_bundle_openssl(Path(args.app_bundle), openssl_dylibs)
    print(
        f"[PASS] Python OpenSSL isolated in {info['frameworks_dir']}: "
        f"ssl={Path(str(info['ssl_dylib'])).name}, "
        f"crypto={Path(str(info['crypto_dylib'])).name}, "
        f"patched={info['patched_dynloads']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
