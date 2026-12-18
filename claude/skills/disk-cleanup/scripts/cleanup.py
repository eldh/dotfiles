#!/usr/bin/env python3
"""Preview or clear the agreed macOS cache groups A-F.

Without arguments, the script previews all groups and changes nothing.
To clear caches, give --apply and one selection argument, for example ACE.
"""

import argparse
import errno
import json
import os
import pwd
import re
import shutil
import stat
import subprocess
import sys

GROUP_TITLES = {
    "A": "Blender Metal shader caches",
    "B": "Docker build cache in Colima",
    "C": "pnpm cache",
    "D": "npm, Gradle, Bun, Homebrew and pip caches",
    "E": "Browser caches",
    "F": "Simulator dyld shared caches",
}

BLENDER_DIR = "org.blenderfoundation.blender"
BLENDER_CACHES = ("com.apple.gpuarchiver", "com.apple.metalfe", "com.apple.metal")

# Paths are relative to the home directory of the current user.
HOME_CACHES = {
    "C": ("Library/Caches/pnpm",),
    "D": (
        ".npm/_cacache",
        ".gradle/caches",
        ".bun/install/cache",
        "Library/Caches/Homebrew",
        "Library/Caches/pip",
    ),
    "E": tuple(
        "Library/Caches/" + name
        for name in (
            "Google/Chrome",
            "Google/Chrome for Testing",
            "Google/Chrome-headless",
            "Arc",
            "company.thebrowser.Browser",
            "BraveSoftware/Brave-Browser",
            "com.brave.Browser",
            "Firefox",
            "Dia",
            "company.thebrowser.dia",
        )
    ),
}
# Top-level entries that the script keeps in a cache directory.
KEEP_NAMES = {"Library/Caches/Homebrew": frozenset({"Backup"})}

DOCKER_CONTEXT = "colima"
DOCKER_DATA = "/var/lib/docker"
FINISHED_BUILD_STATES = {"Completed", "Error", "Canceled"}
DYLD_CACHE = "/Library/Developer/CoreSimulator/Caches/dyld"
USER_CACHE_PATTERN = re.compile(r"/private/var/folders/[^/]+/[^/]+/C")
PNPM_STORE_VERSION = re.compile(r"v\d+")
LIST_LIMIT = 25


class Report:
    """Collect skipped and failed items for the final summary."""

    def __init__(self):
        self.skipped = []
        self.failed = []

    def skip(self, item, reason):
        self.skipped.append((item, reason))

    def fail(self, item, reason):
        self.failed.append((item, reason))


def run(cmd, timeout=120):
    """Run a command without a shell. Return None if it cannot start or times out."""
    try:
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            errors="surrogateescape",
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def ok(result):
    return result is not None and result.returncode == 0


def last_line(text):
    lines = [line for line in (text or "").strip().splitlines() if line.strip()]
    return lines[-1].strip() if lines else ""


def human(size):
    value = float(size)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if value < 1024:
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TiB"


def item(size, label, note=""):
    print(f"  {size:>10}  {label}" + (f"  ({note})" if note else ""))


# --- Environment ---------------------------------------------------------------


def parse_args():
    parser = argparse.ArgumentParser(
        allow_abbrev=False,
        description=(
            "Preview or clear the agreed macOS cache groups. "
            "Without arguments, the script previews groups A-F and changes nothing."
        ),
        epilog="Groups: "
        + "; ".join(f"{key} = {title}" for key, title in GROUP_TITLES.items())
        + ". Example: cleanup.py --apply ACE",
    )
    parser.add_argument(
        "groups",
        nargs="?",
        help="One argument with group letters, for example ACE. Use ABCDEF or A-F for all groups.",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Clear the selected groups. This option needs an explicit selection.",
    )
    return parser.parse_args()


def parse_selection(text, apply):
    """Return the selected group letters in A-F order, or stop with an error."""
    if text is None:
        if apply:
            sys.exit(
                "Error: --apply needs an explicit selection, for example ACE or A-F."
            )
        return list(GROUP_TITLES)
    text = text.strip().upper()
    if text == "A-F":
        return list(GROUP_TITLES)
    if not re.fullmatch(r"[A-F]+", text):
        sys.exit(
            f"Error: selection {text!r} is not valid. Use only letters A-F, for example ACE."
        )
    if len(set(text)) != len(text):
        sys.exit(f"Error: selection {text!r} contains a letter more than one time.")
    return [key for key in GROUP_TITLES if key in text]


def check_platform():
    if sys.platform != "darwin":
        sys.exit("Error: this script runs only on macOS.")
    if os.geteuid() == 0 or os.getuid() == 0:
        sys.exit("Error: do not run this script as root or with sudo.")


def home_dir():
    """Return the home directory from the user database, after safety checks."""
    home = pwd.getpwuid(os.getuid()).pw_dir
    if not home.startswith("/") or home == "/":
        sys.exit(f"Error: home directory {home!r} is not safe.")
    if os.path.realpath(home) != home:
        sys.exit(f"Error: home directory {home} contains a symlink.")
    info = os.lstat(home)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        sys.exit(f"Error: home directory {home} is not a directory that you own.")
    return home


def user_cache_dir():
    """Return the real per-user cache directory, or None with a reason."""
    result = run(["getconf", "DARWIN_USER_CACHE_DIR"])
    if not ok(result) or not result.stdout.strip():
        return None, "getconf DARWIN_USER_CACHE_DIR failed"
    # /var is a system symlink to /private/var. Resolve it once here.
    path = os.path.normpath(result.stdout.strip())
    if path.startswith("/var/"):
        path = "/private" + path
    if os.path.realpath(path) != path:
        return None, "cache path contains a symlink"
    if not USER_CACHE_PATTERN.fullmatch(path):
        return None, f"unexpected user cache directory {path}"
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        return None, f"user cache directory {path} is not a directory that you own"
    return path, None


def show_df(path):
    """Print df output for path and return the available bytes."""
    result = run(["df", "-h", path])
    print((result.stdout if ok(result) else "  df failed\n").rstrip())
    result = run(["df", "-k", "-P", path])
    if not ok(result):
        return None
    try:
        return int(last_line(result.stdout).split()[3]) * 1024
    except (IndexError, ValueError):
        return None


def open_paths():
    """Return the paths that processes of this user hold open, or None on failure."""
    result = run(["lsof", "-nP", "-u", str(os.getuid()), "-F0n"], timeout=60)
    if not ok(result):
        return None
    paths = {
        os.path.normpath(
            "/private" + field[1:] if field.startswith("n/var/") else field[1:]
        )
        for field in result.stdout.split("\0")
        if field.startswith("n/")
    }
    return paths or None


def open_path_under(root, paths):
    prefix = root + "/"
    for path in paths:
        if path.casefold() == root.casefold() or path.casefold().startswith(
            prefix.casefold()
        ):
            return path
    return None


# --- Cache directories ---------------------------------------------------------


def root_problem(path, base):
    """Return why the script must not touch the cache root, or None if it is safe."""
    if path in ("/", base) or not path.startswith(base + "/"):
        return "path is outside the allowlist"
    if not os.path.lexists(path):
        return "not present"
    if os.path.realpath(path) != path:
        return "path contains a symlink"
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode):
        return "not a directory"
    if info.st_uid != os.getuid():
        return "not owned by the current user"
    if info.st_dev != os.lstat(base).st_dev:
        return "on a different volume"
    directory = path
    while True:
        if os.path.lexists(os.path.join(directory, ".git")):
            return "inside a Git checkout"
        if directory == base:
            return None
        directory = os.path.dirname(directory)


def clear_tree(path, device, apply, report, keep=frozenset(), parent=None):
    """Walk relative to open directories. Never follow a replaced directory link."""
    flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW_ANY", os.O_NOFOLLOW)
    fd = os.open(
        path if parent is None else os.path.basename(path), flags, dir_fd=parent
    )
    total = 0
    try:
        info = os.fstat(fd)
        if info.st_dev != device or (apply and info.st_uid != os.getuid()):
            report.skip(path, "different volume or owner")
            return 0
        names = os.listdir(fd)
        if any(name.casefold() == ".git" for name in names):
            report.skip(path, "Git checkout")
            return 0
        if os.path.basename(path) == ".pnpm-store" or any(
            PNPM_STORE_VERSION.fullmatch(name)
            and os.path.isdir(os.path.join(path, name, "files"))
            for name in names
        ):
            report.skip(path, "pnpm store")
            return 0
        for name in names:
            if name in keep or name == ".pnpm-store":
                continue
            child = os.path.join(path, name)
            try:
                entry = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if stat.S_ISDIR(entry.st_mode):
                    if entry.st_dev != device:
                        report.skip(child, "mount point")
                        continue
                    total += clear_tree(child, device, apply, report, parent=fd)
                    if apply and entry.st_uid == os.getuid():
                        try:
                            os.rmdir(name, dir_fd=fd)
                        except OSError as error:
                            if error.errno != errno.ENOTEMPTY:
                                raise
                else:
                    if apply:
                        os.unlink(name, dir_fd=fd)
                    total += entry.st_blocks * 512
            except FileNotFoundError:
                continue
            except OSError as error:
                report.fail(child, error.strerror)
        return total
    finally:
        os.close(fd)


def cache_targets(group, home, user_cache):
    """Return (path, base, keep) tuples for a file cache group."""
    if group == "A":
        base = os.path.join(user_cache, BLENDER_DIR)
        return [
            (os.path.join(base, name), user_cache, frozenset())
            for name in BLENDER_CACHES
        ]
    return [
        (os.path.join(home, rel), home, KEEP_NAMES.get(rel, frozenset()))
        for rel in HOME_CACHES[group]
    ]


def cache_group(targets, apply, report, preview_paths):
    total = 0
    for path, base, keep in targets:
        problem = root_problem(path, base)
        if problem == "not present":
            item("-", path, problem)
            continue
        if problem:
            report.skip(path, problem)
            item("skip", path, problem)
            continue
        # Apply mode checks open files again just before it clears each cache.
        paths = open_paths() if apply else preview_paths
        busy = open_path_under(path, paths) if paths is not None else None
        if apply and (paths is None or busy):
            reason = "open-file check failed" if paths is None else f"in use: {busy}"
            report.skip(path, reason)
            item("skip", path, reason)
            continue
        note = ""
        if paths is None:
            note = "open-file check failed, apply will skip it"
        elif busy:
            note = "in use now, apply will skip it"
        try:
            size = clear_tree(path, os.lstat(base).st_dev, apply, report, keep)
        except OSError as error:
            report.fail(path, error.strerror)
            continue
        if not note:
            total += size
        item(human(size), path, note or ("cleared" if apply else ""))
    item(human(total), "total" + (" cleared" if apply else " estimate"))


# --- Group B: Docker build cache -----------------------------------------------


def docker_disk_problem(colima):
    """Return why fstrim must not run, or None for a dedicated Docker disk."""

    def mount(target):
        result = run(
            [
                colima,
                "ssh",
                "--profile",
                "default",
                "--",
                "findmnt",
                "-J",
                "-T",
                target,
            ],
            timeout=60,
        )
        if not ok(result):
            return None
        try:
            found = json.loads(result.stdout)["filesystems"][0]
        except (ValueError, KeyError, IndexError, TypeError):
            return None
        return found["target"], found["source"].split("[")[0]

    def disk(device):
        result = run(
            [
                colima,
                "ssh",
                "--profile",
                "default",
                "--",
                "lsblk",
                "-ndo",
                "PKNAME",
                device,
            ],
            timeout=60,
        )
        if not ok(result):
            return None
        return result.stdout.strip() or os.path.basename(device)

    docker_mount, root_mount = mount(DOCKER_DATA), mount("/")
    if docker_mount is None or root_mount is None:
        return "cannot read VM mounts"
    if docker_mount[0] != DOCKER_DATA:
        return f"{DOCKER_DATA} is not a separate mount"
    if not docker_mount[1].startswith("/dev/"):
        return f"{DOCKER_DATA} source {docker_mount[1]} is not a block device"
    docker_disk, root_disk = disk(docker_mount[1]), disk(root_mount[1])
    if docker_disk is None or root_disk is None:
        return "cannot read VM disks"
    if docker_disk == root_disk:
        return f"{DOCKER_DATA} is on the VM root disk {root_disk}"
    return None


def docker_group(home, apply, report):
    def stop(reason):
        report.skip("group B", reason)
        item("skip", "Docker build cache", reason)

    docker, colima = shutil.which("docker"), shutil.which("colima")
    if not docker or not colima:
        return stop("docker or colima command not found")

    socket_path = os.path.join(home, ".colima", "default", "docker.sock")
    result = run([docker, "context", "inspect", DOCKER_CONTEXT])
    try:
        host = json.loads(result.stdout)[0]["Endpoints"]["docker"]["Host"]
    except (AttributeError, ValueError, KeyError, IndexError, TypeError):
        return stop(f"cannot read Docker context {DOCKER_CONTEXT}")
    if not ok(result) or host != "unix://" + socket_path:
        return stop(
            f"context {DOCKER_CONTEXT} points to {host}, not the local Colima socket"
        )
    try:
        info = os.lstat(socket_path)
    except OSError:
        return stop("Colima socket is not present. Colima may be stopped.")
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
        return stop("Colima socket is not a socket that you own")

    base = [docker, "--context", DOCKER_CONTEXT]
    if not ok(run(base + ["info", "--format", "{{.ServerVersion}}"], timeout=30)):
        return stop("Docker is not ready")

    size = None
    result = run(base + ["system", "df", "--format", "json"], timeout=60)
    if ok(result):
        for line in result.stdout.splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get("Type") == "Build Cache":
                if str(row.get("Active")) != "0":
                    return stop("build cache is active or its status is unknown")
                size = row.get("Reclaimable")
    if not size:
        return stop("cannot verify build cache usage")
    item(size, "Docker build cache", "reported by docker system df")

    result = run(
        base
        + ["buildx", "history", "ls", "--builder", DOCKER_CONTEXT, "--format", "json"],
        timeout=60,
    )
    if not ok(result):
        return stop("cannot read build history, so active builds are unknown")
    active = []
    for line in result.stdout.splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            return stop("cannot parse build history")
        if record.get("status") not in FINISHED_BUILD_STATES:
            active.append(record.get("name") or record.get("ref") or "unnamed build")
    if active:
        return stop("active builds: " + ", ".join(active))

    if not apply:
        return

    result = run(base + ["builder", "prune", "--all", "--force"], timeout=1800)
    if not ok(result):
        reason = last_line(result.stderr) if result else "command did not finish"
        report.fail("docker builder prune", reason)
        item("failed", "docker builder prune", reason)
        return
    item("done", "docker builder prune", last_line(result.stdout))

    disk_problem = docker_disk_problem(colima)
    if disk_problem:
        report.skip("fstrim " + DOCKER_DATA, disk_problem)
        return
    result = run(
        [
            colima,
            "ssh",
            "--profile",
            "default",
            "--",
            "sudo",
            "-n",
            "fstrim",
            "-v",
            DOCKER_DATA,
        ],
        timeout=600,
    )
    if not ok(result):
        reason = last_line(result.stderr) if result else "command did not finish"
        report.fail("fstrim " + DOCKER_DATA, reason)
        item("failed", "fstrim " + DOCKER_DATA, reason)
        return
    item("done", "fstrim " + DOCKER_DATA, last_line(result.stdout))


# --- Group F: Simulator dyld caches --------------------------------------------


def measure_dyld():
    if not os.path.lexists(DYLD_CACHE):
        return "-", "not present"
    if os.path.realpath(DYLD_CACHE) != DYLD_CACHE or not os.path.isdir(DYLD_CACHE):
        return "skip", "path contains a symlink or is not a directory"
    probe = Report()
    try:
        size = clear_tree(DYLD_CACHE, os.lstat(DYLD_CACHE).st_dev, False, probe)
    except OSError as error:
        return "skip", error.strerror
    note = f"partial, {len(probe.failed)} items unreadable" if probe.failed else ""
    return human(size), note


def simulator_group(apply, report):
    size, note = measure_dyld()
    item(size, DYLD_CACHE, note)
    if not apply:
        item("", "xcrun simctl", "preview does not run simctl")
        return

    def stop(reason):
        report.skip("group F", reason)
        item("skip", "simctl dyld_shared_cache remove", reason)

    if size == "-":
        return
    if note:
        return stop(note)
    xcrun = shutil.which("xcrun")
    if not xcrun:
        return stop("xcrun command not found")
    if not ok(run(["xcodebuild", "-checkFirstLaunchStatus"])):
        return stop("Xcode requires setup")
    result = run([xcrun, "simctl", "list", "--json", "devices", "booted"], timeout=120)
    try:
        if not ok(result):
            return stop("cannot read simulator state")
        runtimes = json.loads(result.stdout)["devices"].values()
    except (AttributeError, ValueError, KeyError, TypeError):
        return stop("cannot read simulator state")
    booted = [
        d.get("name", "?")
        for devices in runtimes
        for d in devices
        if d.get("state") == "Booted"
    ]
    if booted:
        return stop("booted simulators: " + ", ".join(booted))

    result = run(
        [xcrun, "simctl", "runtime", "dyld_shared_cache", "remove", "--all"],
        timeout=1800,
    )
    if not ok(result):
        reason = last_line(result.stderr) if result else "command did not finish"
        report.fail("simctl dyld_shared_cache remove", reason)
        item("failed", "simctl dyld_shared_cache remove", reason)
        return
    size, note = measure_dyld()
    item("done", "simctl dyld_shared_cache remove", f"now {size} {note}".strip())


# --- Main ----------------------------------------------------------------------


def print_list(title, entries):
    if not entries:
        return
    print(f"\n{title} ({len(entries)}):")
    for name, reason in entries[:LIST_LIMIT]:
        print(f"  {name}: {reason}")
    if len(entries) > LIST_LIMIT:
        print(f"  ... and {len(entries) - LIST_LIMIT} more")


def main():
    args = parse_args()
    groups = parse_selection(args.groups, args.apply)
    check_platform()
    home = home_dir()
    report = Report()

    mode = "APPLY" if args.apply else "PREVIEW (no changes)"
    print(f"Mode: {mode}. Groups: {''.join(groups)}. Sizes are estimates.\n")
    print("Disk before:")
    free_before = show_df(home)

    preview_paths = None
    if not args.apply and any(g in "ACDE" for g in groups):
        preview_paths = open_paths()

    for group in groups:
        print(f"\n{group}  {GROUP_TITLES[group]}")
        if group == "B":
            docker_group(home, args.apply, report)
        elif group == "F":
            simulator_group(args.apply, report)
        else:
            user_cache = None
            if group == "A":
                user_cache, problem = user_cache_dir()
                if problem:
                    report.skip("group A", problem)
                    item("skip", "Blender caches", problem)
                    continue
            cache_group(
                cache_targets(group, home, user_cache),
                args.apply,
                report,
                preview_paths,
            )

    if args.apply:
        print("\nDisk after:")
        free_after = show_df(home)
        if free_before is not None and free_after is not None:
            change = free_after - free_before
            sign = "+" if change >= 0 else "-"
            print(f"Free space change: {sign}{human(abs(change))}")

    print_list("Skipped", report.skipped)
    print_list("Failed", report.failed)
    return 1 if report.failed else 0


if __name__ == "__main__":
    sys.exit(main())
