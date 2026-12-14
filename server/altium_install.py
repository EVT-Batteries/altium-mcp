"""Where Altium Designer (X2.EXE) is installed.

Every Altium installer records its build under HKLM\\SOFTWARE\\Altium\\Builds,
wherever the program went (another drive, a custom folder), so the registry
is asked first. A running Altium names its own executable. Scanning
C:\\Program Files\\Altium is the last resort, for an install the registry
does not list. Nothing here asks the user anything.
"""
import glob
import os
import re

import win_processes

BUILDS_KEY = r"SOFTWARE\Altium\Builds"
PROGRAM_FILES_ALTIUM = r"C:\Program Files\Altium"


def _version_key(version: str) -> tuple:
    """'26.11.1.5' -> (26, 11, 1, 5), for sorting builds newest first."""
    return tuple(int(n) for n in re.findall(r"\d+", str(version or "")))


def _read_builds() -> list:
    """The values of every build key in the registry, as dictionaries."""
    try:
        import winreg
    except ImportError:
        return []
    access = winreg.KEY_READ | winreg.KEY_WOW64_64KEY
    try:
        root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, BUILDS_KEY, 0, access)
    except OSError:
        return []
    builds = []
    with root:
        index = 0
        while True:
            try:
                name = winreg.EnumKey(root, index)
            except OSError:
                break
            index += 1
            values = {}
            try:
                with winreg.OpenKey(root, name, 0, access) as key:
                    for value in ("ProgramsInstallPath", "Version", "Installed"):
                        try:
                            values[value] = winreg.QueryValueEx(key, value)[0]
                        except OSError:
                            pass
            except OSError:
                continue
            builds.append(values)
    return builds


def registry_installs(builds=None) -> list:
    """X2.EXE paths of the installed builds in the registry, newest first.

    The program folder name says little about the version (AD25 holds
    26.11 after an in-place update), so the build's Version value orders
    them.
    """
    if builds is None:
        builds = _read_builds()
    found = []
    for build in builds:
        folder = str(build.get("ProgramsInstallPath") or "")
        if not folder or str(build.get("Installed", "True")).lower() == "false":
            continue
        found.append((_version_key(build.get("Version")), os.path.join(folder, "X2.EXE")))
    found.sort(key=lambda item: item[0], reverse=True)
    return [exe for _, exe in found]


def running_installs() -> list:
    """X2.EXE paths of the Altium instances running now."""
    paths = (win_processes.image_path(pid) for pid in win_processes.pids_by_name("X2.EXE"))
    return [path for path in paths if path]


def scanned_installs(base: str = PROGRAM_FILES_ALTIUM) -> list:
    """X2.EXE paths under base\\AD<n>, highest <n> first."""
    def ad_number(folder):
        match = re.search(r"AD(\d+)", os.path.basename(folder))
        return int(match.group(1)) if match else 0

    folders = sorted(glob.glob(os.path.join(base, "AD*")), key=ad_number, reverse=True)
    return [os.path.join(folder, "X2.EXE") for folder in folders]


ENV_VAR = "ALTIUM_MCP_EXE"


def exe_from_env(env=None) -> tuple:
    """(X2.EXE path, problem) from ALTIUM_MCP_EXE: the executable or its
    install folder. ('', '') when the variable is not set; ('', why) when it
    names nothing usable."""
    env = os.environ if env is None else env
    value = str(env.get(ENV_VAR, "") or "").strip().strip('"')
    if not value:
        return "", ""
    path = os.path.join(value, "X2.EXE") if os.path.isdir(value) else value
    if os.path.isfile(path):
        return os.path.abspath(path), ""
    return "", f"{ENV_VAR}={value!r} names no X2.EXE (give the executable or its install folder)"


def exe_version(exe: str) -> tuple:
    """(major, minor, patch, build) of an X2.EXE from its version resource,
    e.g. (26, 12, 2, 9); () when it cannot be read."""
    if not exe or not os.path.isfile(exe):
        return ()
    try:
        import ctypes
        from ctypes import wintypes

        version = ctypes.WinDLL("version", use_last_error=True)
        size = version.GetFileVersionInfoSizeW(exe, None)
        if not size:
            return ()
        buf = ctypes.create_string_buffer(size)
        if not version.GetFileVersionInfoW(exe, 0, size, buf):
            return ()
        info = ctypes.c_void_p()
        length = wintypes.UINT()
        if not version.VerQueryValueW(buf, "\\", ctypes.byref(info), ctypes.byref(length)):
            return ()
        # VS_FIXEDFILEINFO: dwSignature, dwStrucVersion, dwFileVersionMS, dwFileVersionLS
        fields = ctypes.cast(info, ctypes.POINTER(wintypes.DWORD * 4)).contents
        ms, ls = fields[2], fields[3]
        return (ms >> 16, ms & 0xFFFF, ls >> 16, ls & 0xFFFF)
    except (OSError, AttributeError):
        return ()


def _same_path(a: str, b: str) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def running_instead_of(saved: str) -> str:
    """X2.EXE of a running Altium to use instead of saved, or '' to keep saved.

    With several builds installed side by side (an update to a new folder
    leaves the old one in place), a saved path can name an install other than
    the Altium the user is running. Launching it would start a second Altium
    instead of reaching the open one, so a running install wins over saved.
    """
    try:
        running = [exe for exe in running_installs() if os.path.isfile(exe)]
    except OSError:
        return ""
    if not running or (saved and any(_same_path(saved, exe) for exe in running)):
        return ""
    return running[0]


def find_altium_exe() -> str:
    """X2.EXE of the newest Altium found, or '' if there is none."""
    for source in (registry_installs, running_installs, scanned_installs):
        try:
            candidates = source()
        except OSError:
            continue
        for exe in candidates:
            if os.path.isfile(exe):
                return exe
    return ""
