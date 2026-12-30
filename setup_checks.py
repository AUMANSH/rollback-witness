"""Install a copy of Rollback Witness or run the official Chainguard CLI."""
import argparse
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request


HERE = Path(__file__).resolve().parent
FILES = (".chainguard/ci.yaml", "checks/witness.py")
DIST = "https://dl.enforce.dev/chainctl/latest/"


@contextmanager
def git_path():
    """Expose a Windows Git installation to this process and its children only."""
    previous = os.environ.get("PATH")
    if shutil.which("git"):
        yield
        return
    candidates = []
    if sys.platform == "win32":
        for var, folder in (("ProgramFiles", "Git"), ("LOCALAPPDATA", "Programs/Git")):
            if os.environ.get(var):
                candidates.append(Path(os.environ[var]) / folder / "cmd")
        candidates.append(Path.home() / ".cache/codex-runtimes/codex-primary-runtime/dependencies/native/git/cmd")
    folder = next((d for d in candidates if d.is_absolute() and (d / "git.exe").is_file()), None)
    if folder is None:
        raise ValueError("Git was not found. Install Git and open a new terminal before retrying.")
    print(f"Using Git from {folder} for this command only.", flush=True)
    os.environ["PATH"] = str(folder) + os.pathsep + (previous or "")
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("PATH", None)
        else:
            os.environ["PATH"] = previous


def install(target):
    """Preflight both destinations. Never overwrite a project's custom CI."""
    root = Path(target).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Choose an existing repository directory.")
    pending = []
    for rel in FILES:
        dest = root / rel
        data = (HERE / rel).read_bytes()
        if (dest.is_symlink() or dest.parent.is_symlink()
                or not dest.resolve().is_relative_to(root)):
            raise ValueError(f"Choose a regular destination for {rel}.")
        if dest.exists():
            if not dest.is_file() or dest.read_bytes() != data:
                raise ValueError(f"{rel} already exists and differs. Merge it manually.")
        else:
            pending.append((dest, data))
    for dest, data in pending:
        dest.parent.mkdir(exist_ok=True)
        with dest.open("xb") as stream:
            stream.write(data)
    return len(pending)


def release(manifest, system, machine):
    """Select only the native executable, never a package or a URL from the index."""
    cpu = {"amd64": "x86_64", "aarch64": "arm64"}.get(machine.lower(), machine.lower())
    osname = system.lower()
    if osname not in ("windows", "linux", "darwin") or cpu not in ("x86_64", "arm64"):
        raise ValueError("Unsupported platform. Install chainctl manually first.")
    stem = f"chainctl_{osname}_{cpu}"
    names = [stem + ".exe", stem] if osname == "windows" else [stem]
    entries = {}
    for line in manifest.splitlines():
        match = re.fullmatch(r"([0-9a-fA-F]{64})\s+\*?(\S+)", line.strip())
        if match and match[2] in names:
            if match[2] in entries:
                raise ValueError("Duplicate entry in the release checksum list.")
            entries[match[2]] = match[1].lower()
    for name in names:
        if name in entries:
            return name, entries[name]
    raise ValueError(f"Found no official binary for {osname}/{cpu}. Install chainctl first.")


def download(directory):
    with urllib.request.urlopen(DIST + "chainctl_checksums.txt", timeout=30) as response:
        manifest = response.read(256 * 1024).decode("utf8")
    name, expected = release(manifest, platform.system(), platform.machine())
    path = Path(directory) / ("chainctl.exe" if sys.platform == "win32" else "chainctl")
    print(f"Checking {name} against the release checksum.", flush=True)
    with urllib.request.urlopen(DIST + name, timeout=90) as src, path.open("xb") as dest:
        shutil.copyfileobj(src, dest)
    with path.open("rb") as src:
        if hashlib.file_digest(src, "sha256").hexdigest() != expected:
            raise ValueError("CLI checksum mismatch. Nothing was executed.")
    path.chmod(0o700)
    return path


def cleanup_cli(directory):
    """Retry transient Windows sharing locks after chainctl exits."""
    for delay in (0.1, 0.2, 0.4, 0.8, 1.6):
        try:
            directory.cleanup()
            return
        except OSError as exc:
            if getattr(exc, "winerror", None) != 32:
                raise
            time.sleep(delay)
    directory.cleanup()


@contextmanager
def cli():
    existing = shutil.which("chainctl")
    if existing:
        yield Path(existing).resolve()
    else:
        temp = tempfile.TemporaryDirectory(prefix="rollback-witness-")
        try:
            yield download(temp.name)
        finally:
            cleanup_cli(temp)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    copy = commands.add_parser("install", help="Copy the two required files to another repo offline.")
    copy.add_argument("target", type=Path)
    validate = commands.add_parser("validate", help="Validate the configuration without signing in.")
    validate.add_argument("target", nargs="?", type=Path, default=HERE)
    activate = commands.add_parser("activate", help="Validate, then open interactive Starter enrollment.")
    activate.add_argument("organization", help="Name or UID of your existing Chainguard organization.")
    args = parser.parse_args(argv)
    try:
        if args.command == "install":
            n = install(args.target)
            print(f"Copied {n} file(s). Run python -I -B checks/witness.py --all in the target.")
            return 0
        if args.command == "activate":
            if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", args.organization):
                raise ValueError("Use the name or UID of an existing organization.")
            if not sys.stdin.isatty():
                raise ValueError("Activation needs an interactive terminal and a browser.")
        target = getattr(args, "target", HERE).resolve(strict=True)
        if not (target / FILES[0]).is_file():
            raise ValueError("The target is missing .chainguard/ci.yaml.")
        with git_path(), cli() as binary:
            subprocess.run([binary, "checks", "validate", "."], cwd=target, check=True)
            if args.command == "activate":
                print("Sign in to the account that owns your repository. Review the Starter terms.")
                print("Keep repository access scoped. Skip the optional Chainguard Develop connection.")
                subprocess.run([binary, "develop", "init", "--parent", args.organization],
                               cwd=target, check=True)
        return 0
    except subprocess.CalledProcessError as exc:
        print(f"chainctl exited with code {exc.returncode}. Check its message above.", file=sys.stderr)
        return 1
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
