#!/usr/bin/env python3
"""Offline x86 helper build against the locked upstream TSK binary and headers.

The output directory must be new. No device is opened by this builder.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tarfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "tools/native/fat32_scan.cpp"
IO_SOURCE = ROOT / "tools/native/test_fat32_io.cpp"
IO_RUNNER = ROOT / "tools/native/test_fat32_io.py"
DEPENDENCIES = ("libewf.dll", "libvhdi.dll", "libvmdk.dll", "zlib.dll")


def sha(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def toolchain() -> tuple[Path, dict[str, str]]:
    installer = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
    vswhere = installer / "Microsoft Visual Studio/Installer/vswhere.exe"
    location = subprocess.check_output([
        str(vswhere), "-latest", "-products", "*", "-requires",
        "Microsoft.VisualStudio.Component.VC.Tools.x86.x64", "-property", "installationPath",
    ], text=True, encoding="utf-8").strip()
    if not location:
        raise ValueError("MSVC x86 build tools are required")
    vcvars = Path(location) / "VC/Auxiliary/Build/vcvarsall.bat"
    # Only initialize the compiler environment; no filesystem action is passed to cmd.
    command_shell = os.environ.get("COMSPEC", "cmd.exe")
    result = subprocess.run(f'"{command_shell}" /d /s /c ""{vcvars}" x86 >nul && set"', check=True,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    env = dict(os.environ)
    for line in result.stdout.decode("mbcs").splitlines():
        key, separator, value = line.partition("=")
        if separator and key:
            env[key] = value
    compiler = Path(env["VCToolsInstallDir"]) / "bin/Hostx86/x86/cl.exe"
    if not compiler.is_file():
        raise ValueError("MSVC x86 compiler was not found")
    return compiler, env


def build(tsk_root: Path, output: Path, cache: Path) -> Path:
    tsk_root, output, cache = tsk_root.resolve(), output.resolve(), cache.resolve()
    if output.exists():
        raise ValueError("Helper output must be a new directory")
    lock_path = ROOT / "tools/runtime-lock.json"
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    entries = {item["filename"]: item for item in lock["archives"]}
    archives = {}
    for name in ("sleuthkit-4.15.0-win32.zip", "sleuthkit-4.15.0.tar.gz"):
        path, expected = cache / name, entries[name]
        if path.stat().st_size != expected["size"] or sha(path) != expected["sha256"]:
            raise ValueError(f"Locked archive mismatch: {name}")
        archives[name] = path
    binary = archives["sleuthkit-4.15.0-win32.zip"]
    # Reject a modified TSK installation before copying or linking any part of it.
    inputs = {"tools/native/fat32_scan.cpp": sha(SOURCE),
              "tools/build_fat32_helper.py": sha(Path(__file__)),
              "tools/native/test_fat32_io.cpp": sha(IO_SOURCE),
              "tools/native/test_fat32_io.py": sha(IO_RUNNER),
              "tests/fat32_fixture.py": sha(ROOT / "tests/fat32_fixture.py"),
              "tools/runtime-lock.json": sha(lock_path)}
    binary_files = []
    prefix = entries[binary.name]["prefix"]
    with zipfile.ZipFile(binary) as archive:
        for member in archive.infolist():
            if member.is_dir() or not member.filename.startswith(prefix):
                continue
            relative = member.filename[len(prefix):]
            if not (relative.startswith("bin/") or relative == "lib/libtsk.lib"):
                continue
            if ".." in PurePosixPath(relative).parts or "\\" in relative or ":" in relative:
                raise ValueError("Unsafe binary archive path")
            expected = hashlib.sha256(archive.read(member)).hexdigest()
            path = tsk_root / relative
            if sha(path) != expected:
                raise ValueError(f"TSK installation differs from locked archive: {relative}")
            inputs["vendor/tsk/" + relative] = expected
            binary_files.append(relative)
    if not all("bin/" + name in binary_files for name in (*DEPENDENCIES, "fls.exe", "icat.exe")):
        raise ValueError("Locked TSK binary tools/dependencies missing")
    if "lib/libtsk.lib" not in binary_files:
        raise ValueError("Locked TSK static library missing")
    compiler, env = toolchain()
    tools = {name: compiler.with_name(name + ".exe") for name in ("cl", "link", "lib", "dumpbin")}
    output.mkdir(parents=True)
    (output / "bin").mkdir()
    (output / "imports").mkdir()
    (output / "headers").mkdir()
    (output / "source").mkdir()
    shutil.copy2(SOURCE, output / "source/fat32_scan.cpp")
    shutil.copy2(IO_SOURCE, output / "source/test_fat32_io.cpp")
    shutil.copy2(IO_RUNNER, output / "source/test_fat32_io.py")
    shutil.copy2(Path(__file__), output / "source/build_fat32_helper.py")
    for relative in binary_files:
        if relative.startswith("bin/"):
            shutil.copy2(tsk_root / relative, output / relative)
    env["PATH"] = str(output / "bin") + os.pathsep + env["PATH"]
    with tarfile.open(archives["sleuthkit-4.15.0.tar.gz"]) as archive:
        for member in archive:
            parts = PurePosixPath(member.name).parts
            if not member.isfile() or len(parts) < 3 or parts[1] != "tsk" or not member.name.endswith(".h"):
                continue
            if ".." in parts or "\\" in member.name or ":" in member.name:
                raise ValueError("Unsafe source archive path")
            destination = output / "headers" / Path(*parts[1:])
            destination.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(member) as source, destination.open("xb") as target:
                shutil.copyfileobj(source, target)
            inputs["headers/" + "/".join(parts[1:])] = sha(destination)

    commands = []

    def run(arguments: list[str], *, check: bool = True) -> str:
        result = subprocess.run(arguments, cwd=output, env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT)
        try:
            decoded = result.stdout.decode("utf-8")
        except UnicodeDecodeError:
            decoded = result.stdout.decode("mbcs", errors="replace")
        commands.append({"argv": arguments, "returncode": result.returncode, "output": decoded})
        (output / "build-log.json").write_text(json.dumps(commands, ensure_ascii=False, indent=2) + "\n",
                                                encoding="utf-8")
        if check and result.returncode:
            raise RuntimeError(f"Build command failed ({result.returncode}); see {output / 'build-log.json'}")
        return decoded

    compiler_version = run([str(compiler), "/Bv"], check=False)
    import_libraries = []
    for dll in DEPENDENCIES:
        exports = run([str(tools["dumpbin"]), "/nologo", "/exports", str(output / "bin" / dll)])
        names = re.findall(r"^\s*\d+\s+[0-9A-Fa-f]+\s+[0-9A-Fa-f]{8}\s+([A-Za-z_][A-Za-z_0-9@?$]*)\s*$",
                           exports, re.MULTILINE)
        if not names:
            raise ValueError(f"No supported exports found: {dll}")
        definition = output / "imports" / (Path(dll).stem + ".def")
        definition.write_text(f"LIBRARY {dll}\nEXPORTS\n" + "\n".join(names) + "\n", encoding="ascii")
        library = definition.with_suffix(".lib")
        run([str(tools["lib"]), "/nologo", "/machine:x86", "/def:" + str(definition), "/out:" + str(library)])
        import_libraries.append(str(library))
    executable = output / "bin/fat32-scan.exe"
    run([str(compiler), "/nologo", "/O2", "/MD", "/EHsc", "/std:c++17", "/utf-8",
         "/DNOMINMAX", "/D_CRT_SECURE_NO_WARNINGS", "/I" + str(output / "headers"),
         str(output / "source/fat32_scan.cpp"), "/Fo" + str(output / "fat32_scan.obj"),
         "/Fe" + str(executable), "/link", "/Brepro", "/INCREMENTAL:NO",
         str(tsk_root / "lib/libtsk.lib"), *import_libraries,
         "ws2_32.lib", "uuid.lib", "advapi32.lib", "ole32.lib"])
    version = run([str(executable), "--version"]).strip()
    fls_version = run([str(output / "bin/fls.exe"), "-V"]).strip()
    if version != fls_version or version != "The Sleuth Kit ver 4.15.0":
        raise ValueError("Helper version disagrees with locked TSK")
    capabilities = run([str(executable), "--capabilities"]).strip()
    if capabilities != "fat32-recovery-v3":
        raise ValueError("Helper recovery capabilities missing")
    harness = output / "io-test/test-fat32-io.exe"
    harness.parent.mkdir()
    for dependency in (output / "bin").glob("*.dll"):
        shutil.copy2(dependency, harness.parent / dependency.name)
    run([str(compiler), "/nologo", "/O2", "/MD", "/EHsc", "/std:c++17", "/utf-8",
         "/DNOMINMAX", "/D_CRT_SECURE_NO_WARNINGS", "/I" + str(output / "headers"),
         str(output / "source/test_fat32_io.cpp"), "/Fo" + str(output / "test_fat32_io.obj"),
         "/Fe" + str(harness), "/link", "/Brepro", "/INCREMENTAL:NO",
         str(tsk_root / "lib/libtsk.lib"), *import_libraries,
         "ws2_32.lib", "uuid.lib", "advapi32.lib", "ole32.lib"])
    gate_result = output / "io-test-result.json"
    run([sys.executable, "-B", str(IO_RUNNER), "--harness", str(harness), "--result", str(gate_result)])
    gate = json.loads(gate_result.read_text(encoding="utf-8"))
    if not gate.get("passed"):
        raise ValueError("Native I/O fault gate failed")
    if sha(SOURCE) != inputs["tools/native/fat32_scan.cpp"] or sha(output / "source/fat32_scan.cpp") != inputs["tools/native/fat32_scan.cpp"]:
        raise ValueError("Helper source changed during build")
    for relative in binary_files:
        if sha(tsk_root / relative) != inputs["vendor/tsk/" + relative]:
            raise ValueError("TSK input changed during build")
    manifest = {"schema_version": 1, "architecture": "x86", "runtime_library": "/MD",
                "version": version, "capabilities": capabilities,
                "io_gate": {"passed": True, "cases": 51, "harness": harness.relative_to(output).as_posix(),
                            "harness_sha256": sha(harness), "result": gate_result.name,
                            "result_sha256": sha(gate_result)},
                "tsk_root": str(tsk_root), "compiler_version": compiler_version,
                "toolchain": {name: {"path": str(path), "sha256": sha(path)} for name, path in tools.items()},
                "archives": {name: sha(path) for name, path in archives.items()}, "inputs": inputs,
                "outputs": {path.relative_to(output).as_posix(): sha(path) for path in sorted((output / "bin").iterdir()) if path.is_file()}}
    (output / "build-manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return executable


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tsk-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts/native-fat32-helper-20261026")
    parser.add_argument("--cache", type=Path, default=ROOT / "artifacts/downloads")
    args = parser.parse_args()
    print(build(args.tsk_root, args.output, args.cache))
