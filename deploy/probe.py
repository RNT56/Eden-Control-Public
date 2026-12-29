"""Portable read-only discovery probe, runnable as Python 3.8+ over SSH stdin.

No repository import, writes, port scanning, environment inventory, logs or
network contacts. Local engine APIs are explicitly pinned to Unix/named pipes.
Use --labels only when the operator wants bounded local service names returned.
"""

import argparse
import ctypes
from datetime import datetime
import hashlib
import ipaddress
import sys
import json
import math
import os
from pathlib import Path
import platform
import re
import selectors
import shutil
import subprocess
import time
import threading

SCHEMA = "eden.discovery/v1"
MAX_OUTPUT = 256 * 1024
MAX_COMMAND = 96 * 1024
MAX_CONTAINERS = 64
MAX_SERVICES = 64
MAX_RUNTIME = 12
HEX_ID = re.compile(r"[a-f0-9]{64}")
SAFE_LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_. -]{0,79}")
SECRET_LABEL = re.compile(
    r"(?i)(?:password|secret|credential|gh[pousr]_|github_pat_|private.key|api.key|access.token|[A-Z0-9._%+-]+@[A-Z0-9.-]+|(?:\d{1,3}\.){3}\d{1,3})"
)
STATUS = {"running", "paused", "restarting", "created", "removing", "exited", "dead", "unknown"}
HEALTH = {"healthy", "unhealthy", "starting", "not-configured", "unknown"}
ERRORS = {
    "memory-unavailable",
    "disk-unavailable",
    "uptime-unavailable",
    "docker-unavailable",
    "docker-invalid",
    "podman-unavailable",
    "podman-invalid",
    "services-unavailable",
    "runtime-limit",
    "unsupported-platform",
}
LIMITS = ("memory_bytes", "memory_swap_bytes", "nano_cpus", "cpu_quota", "cpu_period", "pids")
FORMAT = (
    '{"id":{{json .Id}},"name":{{json .Name}},"status":{{json .State.Status}},'
    '"running":{{json .State.Running}},"started_at":{{json .State.StartedAt}},'
    '"restarts":{{json .RestartCount}},"health":{{if .State.Health}}{{json .State.Health.Status}}{{else}}null{{end}},'
    '"project":{{json (index .Config.Labels "com.docker.compose.project")}},'
    '"service":{{json (index .Config.Labels "com.docker.compose.service")}},'
    '"limits":{"memory_bytes":{{json .HostConfig.Memory}},"memory_swap_bytes":{{json .HostConfig.MemorySwap}},'
    '"nano_cpus":{{json .HostConfig.NanoCpus}},"cpu_quota":{{json .HostConfig.CpuQuota}},'
    '"cpu_period":{{json .HostConfig.CpuPeriod}},"pids":{{json .HostConfig.PidsLimit}}}}'
)

# Podman compose uses both its own labels and Docker-compatible labels. Its
# healthcheck state is tolerated when the compatible Health field is absent.
PODMAN_FORMAT = (
    FORMAT.replace(
        "{{if .State.Health}}{{json .State.Health.Status}}{{else}}null{{end}}",
        "{{if .State.Health}}{{json .State.Health.Status}}{{else if .State.Healthcheck}}{{json .State.Healthcheck.Status}}{{else}}null{{end}}",
    )
    .replace(
        '{{json (index .Config.Labels "com.docker.compose.project")}}',
        '{{if index .Config.Labels "com.docker.compose.project"}}{{json (index .Config.Labels "com.docker.compose.project")}}{{else}}{{json (index .Config.Labels "io.podman.compose.project")}}{{end}}',
    )
    .replace(
        '{{json (index .Config.Labels "com.docker.compose.service")}}',
        '{{if index .Config.Labels "com.docker.compose.service"}}{{json (index .Config.Labels "com.docker.compose.service")}}{{else}}{{json (index .Config.Labels "io.podman.compose.service")}}{{end}}',
    )
)


def _number(value, optional=True, integer=True):
    if value is None and optional:
        return None
    if (
        type(value) not in ((int,) if integer else (int, float))
        or not math.isfinite(value)
        or not 0 <= value <= 2**63 - 1
    ):
        raise ValueError("invalid bounded discovery number")
    return value


def _label(value, fallback):
    if isinstance(value, str):
        value = value.removeprefix("/") if hasattr(value, "removeprefix") else value.lstrip("/")
        if SAFE_LABEL.fullmatch(value) and not SECRET_LABEL.search(value):
            return value
    return fallback


def _stable(prefix, value):
    return prefix + "-" + hashlib.sha256(value.encode("utf-8", errors="replace")).hexdigest()[:12]


def _read(path, maximum=65536):
    try:
        with open(str(path), "r", encoding="utf-8") as stream:
            data = stream.read(maximum + 1)
        return data if len(data) <= maximum else None
    except (OSError, UnicodeError):
        return None


class Runner:
    def __init__(self, budget=MAX_RUNTIME):
        self.deadline = time.monotonic() + budget
        self.truncated = False

    def __call__(self, argv, timeout=2):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("runtime limit")
        # Never inherit engine contexts, remote endpoints, agent settings or credentials.
        environment = {"PATH": os.defpath, "LANG": "C", "LC_ALL": "C"}
        process = subprocess.Popen(
            argv,
            shell=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=environment,
            close_fds=True,
        )
        try:
            if os.name == "nt":
                output = bytearray()
                failure = []

                def read_pipe():
                    try:
                        while True:
                            chunk = process.stdout.read(8192)
                            if not chunk:
                                return
                            if len(output) + len(chunk) > MAX_COMMAND:
                                failure.append("output-bound")
                                return
                            output.extend(chunk)
                    except OSError:
                        failure.append("read-failed")

                reader = threading.Thread(target=read_pipe, daemon=True)
                reader.start()
                reader.join(min(timeout, remaining))
                if reader.is_alive():
                    raise TimeoutError("command timeout")
                if failure:
                    self.truncated = True
                    raise ValueError("command output bound")
                process.wait(timeout=1)
                raw = bytes(output)
            else:
                output = bytearray()
                with selectors.DefaultSelector() as selector:
                    selector.register(process.stdout, selectors.EVENT_READ)
                    until = time.monotonic() + min(timeout, remaining)
                    while selector.get_map():
                        if time.monotonic() >= until:
                            raise TimeoutError("command timeout")
                        for key, _ in selector.select(0.05):
                            chunk = os.read(key.fileobj.fileno(), 8192)
                            if not chunk:
                                selector.unregister(key.fileobj)
                            elif len(output) + len(chunk) > MAX_COMMAND:
                                self.truncated = True
                                raise ValueError("command output bound")
                            else:
                                output.extend(chunk)
                process.wait(timeout=max(0.01, until - time.monotonic()))
                raw = bytes(output)
            if process.returncode:
                raise OSError("read-only command unavailable")
            return raw.decode("utf-8", errors="replace").strip()
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=1)
            process.stdout.close()


def _tool(name):
    found = shutil.which(name)
    if found:
        return found
    for folder in ("/usr/bin", "/bin", "/usr/sbin", "/sbin", "/usr/local/bin", "/opt/homebrew/bin"):
        path = Path(folder) / name
        if path.is_file() and os.access(str(path), os.X_OK):
            return str(path)
    return None


def _sysctl(run, name):
    tool = _tool("sysctl")
    if not tool:
        return None
    try:
        return run([tool, "-n", name])
    except (OSError, ValueError, TimeoutError, subprocess.SubprocessError):
        return None


def _int_text(value):
    try:
        return _number(int(value)) if value is not None and str(value).strip().isdigit() else None
    except (ValueError, OverflowError):
        return None


def _linux(memory, system, run, at):
    raw = _read("/proc/meminfo")
    if raw:
        entries = {}
        for line in raw.splitlines():
            match = re.fullmatch(r"(MemTotal|MemAvailable|SwapTotal|SwapFree):\s+(\d+)\s+kB", line)
            if match:
                entries[match[1]] = int(match[2]) * 1024
        for key, source in (
            ("total_bytes", "MemTotal"),
            ("available_bytes", "MemAvailable"),
            ("swap_total_bytes", "SwapTotal"),
            ("swap_free_bytes", "SwapFree"),
        ):
            memory[key] = entries.get(source)
        memory["source"] = "proc-meminfo"
    uptime = _read("/proc/uptime", 128)
    if uptime:
        try:
            system["uptime_seconds"] = int(float(uptime.split()[0]))
        except (ValueError, IndexError, OverflowError):
            pass
    cpu = _read("/proc/stat", MAX_COMMAND)
    if cpu:
        first = cpu.splitlines()[0].split() if cpu.splitlines() else []
        if first and first[0] == "cpu" and len(first) >= 5 and all(value.isdigit() for value in first[1:9]):
            # Linux guest/guest_nice are already included in user/nice. Sum only
            # user,nice,system,idle,iowait,irq,softirq,steal, with iowait idle.
            ticks = [int(value) for value in first[1:9]]
            total, idle = sum(ticks), ticks[3] + (ticks[4] if len(ticks) > 4 else 0)
            if total <= 2**63 - 1:
                system["cpu_ticks_total"], system["cpu_ticks_idle"] = total, idle
    release = _read("/etc/os-release", 16384)
    if release:
        for line in release.splitlines():
            if line.startswith("ID="):
                system["distribution"] = _label(line[3:].strip('"'), "linux")
                break


def _darwin_cpu(system):
    # HOST_CPU_LOAD_INFO returns four cumulative natural_t counters in ticks.
    # The independent history collector treats wraparound as an unknown rate.
    try:
        library = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
        library.mach_host_self.restype = ctypes.c_uint
        library.host_statistics.argtypes = [
            ctypes.c_uint,
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_uint),
        ]
        library.host_statistics.restype = ctypes.c_int
        ticks = (ctypes.c_uint * 4)()
        count = ctypes.c_uint(4)
        status = library.host_statistics(
            library.mach_host_self(),
            3,
            ctypes.cast(ticks, ctypes.POINTER(ctypes.c_int)),
            ctypes.byref(count),
        )
        if status == 0 and count.value == 4:
            system["cpu_ticks_total"], system["cpu_ticks_idle"] = sum(ticks), int(ticks[2])
    except (OSError, AttributeError, ValueError, TypeError):
        pass


def _bsd_cpu(system, run, family):
    # These BSD variants expose user,nice,system,interrupt,idle through cp_time.
    # Other variants keep unknown counters until a compatible API is verified.
    if family not in ("FreeBSD", "NetBSD", "DragonFly"):
        return
    raw = _sysctl(run, "kern.cp_time")
    fields = raw.split() if raw else []
    if len(fields) == 5 and all(value.isdigit() for value in fields):
        ticks = [int(value) for value in fields]
        if sum(ticks) <= 2**63 - 1:
            system["cpu_ticks_total"], system["cpu_ticks_idle"] = sum(ticks), ticks[4]


def _unix_memory(memory, system, run, family, at):
    total = _int_text(_sysctl(run, "hw.memsize" if family == "Darwin" else "hw.physmem"))
    if total is None and family != "Darwin":
        total = _int_text(_sysctl(run, "hw.physmem64"))
    memory["total_bytes"] = total
    memory["source"] = "sysctl" if total is not None else "unavailable"
    boot = _sysctl(run, "kern.boottime")
    if boot:
        match = re.search(r"sec\s*=\s*(\d+)", boot)
        if match and 0 < int(match[1]) <= at:
            system["uptime_seconds"] = at - int(match[1])
    if family == "Darwin":
        _darwin_cpu(system)
        tool = _tool("vm_stat")
        if tool:
            try:
                output = run([tool])
                page = re.search(r"page size of (\d+) bytes", output)
                if page:
                    entries = {
                        name: int(value)
                        for name, value in re.findall(
                            r"(Pages free|Pages inactive|Pages speculative):\s+(\d+)\.", output
                        )
                    }
                    if len(entries) == 3:
                        memory["available_bytes"] = sum(entries.values()) * int(page[1])
                        memory["source"] = "vm-stat-reclaimable-estimate"
            except (OSError, ValueError, TimeoutError, subprocess.SubprocessError):
                pass
        swap = _sysctl(run, "vm.swapusage")
        if swap:
            entries = {}
            for key, value, unit in re.findall(r"(total|free)\s*=\s*([0-9.]+)([KMG])", swap):
                entries[key] = int(float(value) * {"K": 1024, "M": 1024**2, "G": 1024**3}[unit])
            memory["swap_total_bytes"], memory["swap_free_bytes"] = (
                entries.get("total"),
                entries.get("free"),
            )
    elif family == "FreeBSD":
        page = _int_text(_sysctl(run, "hw.pagesize"))
        parts = [
            _int_text(_sysctl(run, "vm.stats.vm.v_" + key + "_count"))
            for key in ("free", "inactive", "cache")
        ]
        if page is not None and all(item is not None for item in parts):
            memory["available_bytes"] = sum(parts) * page
            memory["source"] = "sysctl-reclaimable-estimate"
    if family != "Darwin":
        _bsd_cpu(system, run, family)


def _windows_cpu(system):
    class FileTime(ctypes.Structure):
        _fields_ = [("low", ctypes.c_uint32), ("high", ctypes.c_uint32)]

    try:
        function = ctypes.windll.kernel32.GetSystemTimes
        function.argtypes = [ctypes.POINTER(FileTime)] * 3
        function.restype = ctypes.c_int
        idle, kernel, user = FileTime(), FileTime(), FileTime()
        if function(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
            values = [int(item.high) * 2**32 + int(item.low) for item in (idle, kernel, user)]
            # Windows kernel time includes idle. FILETIME counters use100ns units.
            total = values[1] + values[2]
            if values[0] <= total <= 2**63 - 1:
                system["cpu_ticks_total"], system["cpu_ticks_idle"] = total, values[0]
    except (OSError, AttributeError, ValueError, TypeError):
        pass


def _windows(memory, system):
    class Status(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong)] + [
            (name, ctypes.c_ulonglong)
            for name in (
                "ullTotalPhys",
                "ullAvailPhys",
                "ullTotalPageFile",
                "ullAvailPageFile",
                "ullTotalVirtual",
                "ullAvailVirtual",
                "ullAvailExtendedVirtual",
            )
        ]

    try:
        info = Status()
        info.dwLength = ctypes.sizeof(Status)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(info)):
            memory["total_bytes"], memory["available_bytes"] = (
                int(info.ullTotalPhys),
                int(info.ullAvailPhys),
            )
            memory["source"] = "windows-memory-status"
        ctypes.windll.kernel32.GetTickCount64.restype = ctypes.c_ulonglong
        system["uptime_seconds"] = int(ctypes.windll.kernel32.GetTickCount64() // 1000)
    except (OSError, AttributeError, ValueError):
        pass
    _windows_cpu(system)


def _counter(path):
    if path.is_symlink():
        return None
    return _int_text(_read(path, 4096))


def _cgroups(cid, root):
    for directory in (
        root / "system.slice" / ("docker-" + cid + ".scope"),
        root / "system.slice" / ("libpod-" + cid + ".scope"),
        root / "docker" / cid,
        root / "libpod" / cid,
    ):
        if directory.is_symlink():
            continue
        memory = _counter(directory / "memory.current")
        raw = _read(directory / "cpu.stat", 4096)
        cpu = None
        if raw:
            pairs = re.findall(r"^usage_usec (\d+)$", raw, re.MULTILINE)
            if len(pairs) == 1:
                cpu = int(pairs[0]) * 1000
        if memory is not None or cpu is not None:
            return memory, cpu, "cgroup-v2"
    memory = _counter(root / "memory/docker" / cid / "memory.usage_in_bytes")
    cpu = _counter(root / "cpuacct/docker" / cid / "cpuacct.usage")
    return memory, cpu, "cgroup-v1" if memory is not None or cpu is not None else "unavailable"


def _engine_argv(engine, family):
    tool = _tool(engine)
    if not tool:
        return None
    if family == "Windows":
        return [tool, "--host", "npipe:////./pipe/docker_engine"] if engine == "docker" else None
    uid = os.getuid() if hasattr(os, "getuid") else 0
    home = Path.home()
    candidates = (
        [
            Path("/var/run/docker.sock"),
            Path("/run/user") / str(uid) / "docker.sock",
            home / ".docker/run/docker.sock",
        ]
        if engine == "docker"
        else [
            Path("/run/podman/podman.sock"),
            Path("/run/user") / str(uid) / "podman/podman.sock",
            home / ".local/share/containers/podman/machine/podman.sock",
        ]
    )
    for path in candidates:
        try:
            if path.exists() and path.is_socket():
                return (
                    [tool, "--host", "unix://" + str(path)]
                    if engine == "docker"
                    else [tool, "--remote", "--url", "unix://" + str(path)]
                )
        except (OSError, AttributeError):
            pass
    return None


def _containers(engine, prefix, run, include_labels, at, clock, root):
    ids = run(prefix + ["ps", "-q", "--no-trunc"]).split()
    truncated = len(ids) > MAX_CONTAINERS
    if len(ids) != len(set(ids)) or any(not HEX_ID.fullmatch(item) for item in ids):
        raise ValueError("invalid container IDs")
    ids = ids[:MAX_CONTAINERS]
    if not ids:
        return [], truncated
    template = PODMAN_FORMAT if engine == "podman" else FORMAT
    raw = run(prefix + ["inspect", "--type", "container", "--format", template] + ids)
    rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
    if len(rows) != len(ids) or set(item["id"] for item in rows) != set(ids):
        raise ValueError("container identity mismatch")
    containers = []
    for item in rows:
        cid = item["id"]
        name = item["name"]
        if not isinstance(name, str) or len(name) > 256:
            raise ValueError("invalid container name")
        identifier = _stable(engine, name)
        project_raw = item.get("project") or name
        service_raw = item.get("service") or name
        if (
            not isinstance(project_raw, str)
            or not isinstance(service_raw, str)
            or len(project_raw) > 256
            or len(service_raw) > 256
        ):
            raise ValueError("invalid grouping")
        project = _stable("project", engine + ":" + project_raw)
        service = _stable("service", engine + ":" + service_raw)
        start = None
        try:
            moment = datetime.fromisoformat(item["started_at"].replace("Z", "+00:00"))
            if moment.utcoffset() is not None and 0 < int(moment.timestamp()) <= at:
                start = int(moment.timestamp())
        except (KeyError, ValueError, AttributeError, OverflowError):
            pass
        limits = {}
        for key in LIMITS:
            value = item["limits"].get(key)
            if value is not None and (type(value) is not int or value < -1):
                raise ValueError("invalid resource limit")
            limits[key] = value if value is not None and value > 0 else None
        memory, cpu, source = _cgroups(cid, root)
        containers.append(
            {
                "id": identifier,
                "instance": cid[:12],
                "engine": engine,
                "project": project,
                "project_label": _label(project_raw, "Project " + project[-6:])
                if include_labels
                else "Project " + project[-6:],
                "service": service,
                "service_label": _label(service_raw, "Service " + service[-6:])
                if include_labels
                else "Service " + service[-6:],
                "label": _label(name, "Container " + identifier[-6:])
                if include_labels
                else "Container " + identifier[-6:],
                "status": item.get("status") if item.get("status") in STATUS else "unknown",
                "health": item.get("health")
                if item.get("health") in HEALTH
                else "not-configured"
                if item.get("health") is None
                else "unknown",
                "started_at": start,
                "age_seconds": at - start if start is not None else None,
                "restarts": _number(item["restarts"], optional=False),
                "limits": limits,
                "usage": {
                    "memory_bytes": memory,
                    "cpu_usage_ns": cpu,
                    "cpu_pct": None,
                    "clock_ns": clock,
                    "source": source,
                },
            }
        )
    return containers, truncated


def _service_name(line, family):
    fields = line.split()
    if family == "Linux":
        return fields[0] if fields else None
    if family == "Darwin":
        return fields[2] if len(fields) == 3 and fields[0].isdigit() else None
    if family in ("FreeBSD", "OpenBSD", "NetBSD", "DragonFly"):
        return Path(line.strip()).name if line.strip().startswith("/") else None
    if family == "Windows":
        return line.split(":", 1)[1].strip() if line.strip().startswith("SERVICE_NAME:") else None
    return None


def _services(family, run, include_labels):
    options = {
        "Linux": (
            "systemctl",
            ["list-units", "--type=service", "--state=running", "--no-legend", "--no-pager", "--plain"],
        ),
        "Darwin": ("launchctl", ["list"]),
        "FreeBSD": ("service", ["-e"]),
        "OpenBSD": ("service", ["-e"]),
        "NetBSD": ("service", ["-e"]),
        "DragonFly": ("service", ["-e"]),
        "Windows": ("sc.exe", ["query", "type=", "service", "state=", "active"]),
    }
    name, arguments = options.get(family, (None, None))
    tool = _tool(name) if name else None
    if not tool:
        raise OSError("no supported local service manager")
    names = []
    lines = run([tool] + arguments).splitlines()
    if family == "Windows":
        pending = None
        for line in lines:
            name = _service_name(line, family)
            if name:
                pending = name
            elif pending and re.match(r"\s*STATE\s*:\s*4\s+RUNNING", line):
                if len(pending) <= 256 and pending not in names:
                    names.append(pending)
                pending = None
    else:
        for line in lines:
            name = _service_name(line, family)
            if name and len(name) <= 256 and name not in names:
                names.append(name)
    values = []
    for name in names[:MAX_SERVICES]:
        identifier = _stable("service", family + ":" + name)
        values.append(
            {
                "id": identifier,
                "label": _label(name, "Service " + identifier[-6:])
                if include_labels
                else "Service " + identifier[-6:],
                "state": "running"
                if family not in ("FreeBSD", "OpenBSD", "NetBSD", "DragonFly")
                else "enabled",
                "health": "unknown",
                "kind": "service",
            }
        )
    return values, len(names) > MAX_SERVICES


def collect(include_labels=False, runner=None, family=None, now=None, cgroup_root=None):
    started = time.monotonic()
    at = int(time.time()) if now is None else now
    clock = time.monotonic_ns()
    family = family or platform.system()
    run = runner or Runner()
    known = family in ("Linux", "Darwin", "Windows", "FreeBSD", "OpenBSD", "NetBSD", "DragonFly")
    system = {
        "family": family if known else "Other",
        "distribution": {"Darwin": "macos", "Windows": "windows"}.get(
            family, family.lower() if known else "other"
        ),
        "version": _label(platform.release(), "unknown"),
        "architecture": _label(platform.machine(), "unknown"),
        "cpu_count": os.cpu_count(),
        "cpu_ticks_total": None,
        "cpu_ticks_idle": None,
        "uptime_seconds": None,
        "load1": None,
        "load5": None,
        "load15": None,
    }
    memory = {
        "total_bytes": None,
        "available_bytes": None,
        "swap_total_bytes": None,
        "swap_free_bytes": None,
        "source": "unavailable",
    }
    disk = {"total_bytes": None, "available_bytes": None, "inodes_total": None, "inodes_available": None}
    result = {
        "schema": SCHEMA,
        "at": at,
        "clock_ns": clock,
        "labels_included": include_labels,
        "system": system,
        "memory": memory,
        "disk": disk,
        "engines": [],
        "services": [],
        "errors": [],
        "duration_ms": 0,
        "truncated": False,
    }
    if not known:
        result["errors"].append("unsupported-platform")
    try:
        loads = os.getloadavg()
        system.update(zip(("load1", "load5", "load15"), loads))
    except (OSError, AttributeError):
        pass
    if family == "Linux":
        _linux(memory, system, run, at)
    elif family in ("Darwin", "FreeBSD", "OpenBSD", "NetBSD", "DragonFly"):
        _unix_memory(memory, system, run, family, at)
    elif family == "Windows":
        _windows(memory, system)
    if memory["total_bytes"] is None:
        result["errors"].append("memory-unavailable")
    if system["uptime_seconds"] is None:
        result["errors"].append("uptime-unavailable")
    try:
        root = os.path.abspath(os.sep)
        capacity = shutil.disk_usage(root)
        disk.update(total_bytes=capacity.total, available_bytes=capacity.free)
        if hasattr(os, "statvfs"):
            inode = os.statvfs(root)
            disk.update(
                inodes_total=inode.f_files or None,
                inodes_available=inode.f_favail if inode.f_files else None,
            )
    except OSError:
        result["errors"].append("disk-unavailable")
    for engine in ("docker", "podman"):
        prefix = _engine_argv(engine, family)
        entry = {"id": engine, "status": "unavailable", "containers": []}
        if prefix:
            try:
                values, truncated = _containers(
                    engine,
                    prefix,
                    run,
                    include_labels,
                    at,
                    clock,
                    Path(cgroup_root) if cgroup_root else Path("/sys/fs/cgroup"),
                )
                entry.update(status="observed", containers=values)
                result["truncated"] |= truncated
            except (OSError, TimeoutError, subprocess.SubprocessError):
                result["errors"].append(engine + "-unavailable")
            except (ValueError, KeyError, TypeError):
                result["errors"].append(engine + "-invalid")
        result["engines"].append(entry)
    if not any(item["containers"] for item in result["engines"]):
        try:
            result["services"], truncated = _services(family, run, include_labels)
            result["truncated"] |= truncated
        except (OSError, TimeoutError, ValueError, subprocess.SubprocessError):
            result["errors"].append("services-unavailable")
    result["duration_ms"] = int((time.monotonic() - started) * 1000)
    if isinstance(run, Runner):
        result["truncated"] |= run.truncated
        if time.monotonic() > run.deadline:
            result["errors"].append("runtime-limit")
    return sanitize(result)


def _platform(source):
    family = source["family"]
    if family not in {"Linux", "Darwin", "Windows", "FreeBSD", "OpenBSD", "NetBSD", "DragonFly", "Other"}:
        raise ValueError("unknown platform")
    system = {
        "family": family,
        "distribution": _label(source["distribution"], "unknown"),
        "version": _label(source["version"], "unknown"),
        "architecture": _label(source["architecture"], "unknown"),
        "cpu_count": _number(source["cpu_count"]),
        "cpu_ticks_total": _number(source.get("cpu_ticks_total")),
        "cpu_ticks_idle": _number(source.get("cpu_ticks_idle")),
        "uptime_seconds": _number(source["uptime_seconds"]),
    }
    total, idle = system["cpu_ticks_total"], system["cpu_ticks_idle"]
    if (total is None) != (idle is None) or (total is not None and idle > total):
        raise ValueError("invalid CPU counter pair")
    system.update({key: _number(source[key], integer=False) for key in ("load1", "load5", "load15")})
    return system


def _memory(value):
    memory = {
        key: _number(value["memory"][key])
        for key in ("total_bytes", "available_bytes", "swap_total_bytes", "swap_free_bytes")
    }
    if (
        memory["total_bytes"] is not None
        and memory["available_bytes"] is not None
        and memory["available_bytes"] > memory["total_bytes"]
    ):
        raise ValueError("invalid memory capacity")
    if (
        memory["swap_total_bytes"] is not None
        and memory["swap_free_bytes"] is not None
        and memory["swap_free_bytes"] > memory["swap_total_bytes"]
    ):
        raise ValueError("invalid swap capacity")
    memory_source = value["memory"]["source"]
    if memory_source not in {
        "unavailable",
        "proc-meminfo",
        "sysctl",
        "vm-stat-reclaimable-estimate",
        "sysctl-reclaimable-estimate",
        "windows-memory-status",
    }:
        raise ValueError("unknown memory source")
    memory["source"] = memory_source
    return memory


def _disk(value):
    disk = {
        key: _number(value["disk"][key])
        for key in ("total_bytes", "available_bytes", "inodes_total", "inodes_available")
    }
    for total, free in (("total_bytes", "available_bytes"), ("inodes_total", "inodes_available")):
        if disk[total] is not None and disk[free] is not None and disk[free] > disk[total]:
            raise ValueError("invalid disk capacity")
    return disk


def _container(item, name, identities, at, clock, labels):
    identifier = item["id"]
    if (
        not isinstance(identifier, str)
        or not re.fullmatch(name + r"-[a-f0-9]{12}", identifier)
        or identifier in identities
    ):
        raise ValueError("invalid container alias")
    identities.add(identifier)
    if (
        item["engine"] != name
        or not re.fullmatch(r"[a-f0-9]{12}", item["instance"])
        or not re.fullmatch(r"project-[a-f0-9]{12}", item["project"])
        or not re.fullmatch(r"service-[a-f0-9]{12}", item["service"])
    ):
        raise ValueError("invalid service grouping")
    if item["status"] not in STATUS or item["health"] not in HEALTH:
        raise ValueError("invalid status")
    start = _number(item["started_at"])
    age = _number(item["age_seconds"])
    if (start is None) != (age is None) or (start is not None and (start > at or age != at - start)):
        raise ValueError("invalid service age")
    usage = item["usage"]
    if usage["cpu_pct"] is not None or usage["source"] not in {
        "cgroup-v1",
        "cgroup-v2",
        "unavailable",
    }:
        raise ValueError("single-sample CPU rate must be unknown")
    usage = {
        "memory_bytes": _number(usage["memory_bytes"]),
        "cpu_usage_ns": _number(usage["cpu_usage_ns"]),
        "cpu_pct": None,
        "clock_ns": _number(usage["clock_ns"], optional=False),
        "source": usage["source"],
    }
    if usage["clock_ns"] != clock:
        raise ValueError("counter time mismatch")
    limits = {key: _number(item["limits"][key]) for key in LIMITS}
    generic = "Container " + identifier[-6:]
    return {
        "id": identifier,
        "instance": item["instance"],
        "engine": name,
        "project": item["project"],
        "project_label": _label(item["project_label"], "Project " + item["project"][-6:])
        if labels
        else "Project " + item["project"][-6:],
        "service": item["service"],
        "service_label": _label(item["service_label"], "Service " + item["service"][-6:])
        if labels
        else "Service " + item["service"][-6:],
        "label": _label(item["label"], generic) if labels else generic,
        "status": item["status"],
        "health": item["health"],
        "started_at": start,
        "age_seconds": age,
        "restarts": _number(item["restarts"], optional=False),
        "limits": limits,
        "usage": usage,
    }


def _engines(value, identities, at, clock, labels):
    engines = value["engines"]
    if not isinstance(engines, list) or len(engines) > 2:
        raise ValueError("invalid engine count")
    output = []
    seen = set()
    for engine in engines:
        name = engine["id"]
        if (
            name not in {"docker", "podman"}
            or name in seen
            or engine["status"] not in {"observed", "unavailable"}
        ):
            raise ValueError("invalid engine")
        seen.add(name)
        rows = engine["containers"]
        if (
            not isinstance(rows, list)
            or len(rows) > MAX_CONTAINERS
            or (engine["status"] == "unavailable" and rows)
        ):
            raise ValueError("invalid container collection")
        items = []
        for item in rows:
            items.append(_container(item, name, identities, at, clock, labels))
        output.append({"id": name, "status": engine["status"], "containers": items})
    return output


def _service_rows(value, identities, labels):
    services = value["services"]
    if not isinstance(services, list) or len(services) > MAX_SERVICES:
        raise ValueError("invalid service count")
    service_rows = []
    for item in services:
        identifier = item["id"]
        if (
            not isinstance(identifier, str)
            or not re.fullmatch(r"service-[a-f0-9]{12}", identifier)
            or identifier in identities
        ):
            raise ValueError("invalid service identity")
        identities.add(identifier)
        if (
            item["state"] not in {"running", "enabled"}
            or item["health"] != "unknown"
            or item["kind"] != "service"
        ):
            raise ValueError("unproven service health")
        generic = "Service " + identifier[-6:]
        service_rows.append(
            {
                "id": identifier,
                "label": _label(item["label"], generic) if labels else generic,
                "state": item["state"],
                "health": "unknown",
                "kind": "service",
            }
        )
    return service_rows


def _sanitize(value):
    if (
        not isinstance(value, dict)
        or value.get("schema") != SCHEMA
        or type(value.get("labels_included")) is not bool
        or type(value.get("truncated")) is not bool
    ):
        raise ValueError("invalid discovery schema")
    labels = value["labels_included"]
    at = _number(value["at"], optional=False)
    clock = _number(value["clock_ns"], optional=False)
    system = _platform(value["system"])
    memory = _memory(value)
    disk = _disk(value)
    identities = set()
    output = _engines(value, identities, at, clock, labels)
    service_rows = _service_rows(value, identities, labels)
    errors = value["errors"]
    if (
        not isinstance(errors, list)
        or len(errors) > len(ERRORS)
        or len(set(errors)) != len(errors)
        or any(error not in ERRORS for error in errors)
    ):
        raise ValueError("invalid diagnostic codes")
    return {
        "schema": SCHEMA,
        "at": at,
        "clock_ns": clock,
        "labels_included": labels,
        "system": system,
        "memory": memory,
        "disk": disk,
        "engines": output,
        "services": service_rows,
        "errors": list(errors),
        "duration_ms": _number(value["duration_ms"], optional=False),
        "truncated": value["truncated"],
    }


def sanitize(value):
    try:
        output = _sanitize(value)
        if len(json.dumps(output, allow_nan=False).encode()) > MAX_OUTPUT:
            raise ValueError("discovery output bound")
        return output
    except (KeyError, TypeError, AttributeError, OverflowError) as error:
        raise ValueError("invalid discovery record") from error


validate = sanitize
discover = collect


def _socket_endpoint(field, proc):
    if proc:
        address, port = field.split(":")
        # Linux exposes each 32-bit word in the host byte order.
        raw = bytes.fromhex(address)
        if len(raw) not in (4, 16):
            raise ValueError("address width")
        if sys.byteorder == "little":
            raw = b"".join(raw[i : i + 4][::-1] for i in range(0, len(raw), 4))
        ip, port = ipaddress.ip_address(raw), int(port, 16)
    else:
        address, port = field.rsplit(
            ":" if field.startswith("[") or field.count(":") == 1 and "." in field else ".", 1
        )
        ip = ipaddress.ip_address(address.strip("[]").split("%")[0])
        port = int(port)
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if ip.is_loopback or ip.is_unspecified or ip.is_link_local or ip.is_multicast or not 1 <= port <= 65535:
        raise ValueError("non-routable endpoint")
    return str(ip), port


def _established(rows, proc=True):
    for line in rows:
        fields = line.split()
        try:
            if proc:
                if len(fields) < 4 or fields[3] != "01":
                    continue
                ends = fields[1:3]
            elif len(fields) >= 4 and fields[0].lower().startswith("tcp") and "ESTABLISHED" in fields:
                stop = fields.index("ESTABLISHED")
                ends = fields[stop - 2 : stop]
            else:
                continue
            yield tuple(_socket_endpoint(field, proc) for field in ends)
        except (ValueError, IndexError, OverflowError):
            continue


def _flow_key(nonce, parts):
    # A new random key for every observation. Only reciprocal endpoints from
    # that round can match. No peer addresses or ports leave this process.
    return hashlib.blake2s(repr(parts).encode("ascii"), key=nonce, digest_size=16).hexdigest()


def _transport():
    # Ignore the SSH connection carrying this observation, including custom ports.
    try:
        client, cp, server, sp = os.environ.get("SSH_CONNECTION", "").split()
        return {(str(ipaddress.ip_address(client)), int(cp)), (str(ipaddress.ip_address(server)), int(sp))}
    except ValueError:
        return set()


def _membership(instances, run, family):
    partial = False
    networks, processes = {}, {}
    for engine, ids in instances.items():
        if not ids:
            continue
        if (
            engine not in ("docker", "podman")
            or len(ids) > 128
            or any(not re.fullmatch(r"[a-f0-9]{12}", i) for i in ids)
        ):
            raise ValueError("unapproved instance")
        prefix = _engine_argv(engine, family)
        if not prefix:
            partial = True
            continue
        # The format selects the instance, namespace owner and attached network IDs only.
        fmt = "{{.Id}} {{.State.Pid}} {{range .NetworkSettings.Networks}}{{if .EndpointID}}{{.NetworkID}} {{end}}{{end}}"
        try:
            lines = run(prefix + ["inspect", "--type", "container", "--format", fmt] + ids).splitlines()
            found = set()
            for line in lines:
                cid, pid, *memberships = line.split()
                if not HEX_ID.fullmatch(cid) or cid[:12] not in ids or not pid.isdigit():
                    raise ValueError("unexpected instance")
                instance = cid[:12]
                found.add(instance)
                if int(pid) > 0:
                    processes[instance] = int(pid)
                for network in memberships[:32]:
                    if HEX_ID.fullmatch(network):
                        networks.setdefault((engine, network), set()).add(instance)
            partial |= len(found) != len(ids)
        except (OSError, ValueError, TimeoutError, subprocess.SubprocessError):
            partial = True
    groups = sorted(set(tuple(sorted(group)) for group in networks.values() if len(group) > 1))
    return groups[:128], processes, partial or len(groups) > 128


def connection_sample(key, instances, runner=None, family=None):
    """Fixed, passive observation. Never read payloads, logs or process command lines."""
    nonce = bytes.fromhex(key)
    if len(nonce) != 32:
        raise ValueError("invalid round")
    family = family or platform.system()
    run = runner or Runner(budget=5)
    groups, processes, partial = _membership(instances, run, family)
    seen = set()
    tunnel = _transport()
    tables = 0
    limit = time.monotonic() + 3

    def add(rows, instance, proc=True):
        nonlocal partial
        for left, right in _established(rows, proc):
            if len(seen) >= 4096 or time.monotonic() > limit:
                partial = True
                break
            if left == right or {left, right} == tunnel:
                continue
            pair = tuple(sorted((left, right)))
            seen.add((_flow_key(nonce, pair), int(left > right), instance))

    if family == "Linux":
        namespaces = {}
        sources = [("", Path("/proc/net"))]
        try:
            host_ns = os.stat("/proc/self/ns/net").st_ino
            for instance, pid in processes.items():
                root = Path("/proc") / str(pid)
                try:
                    namespace = (root / "ns/net").stat().st_ino
                    if namespace != host_ns:
                        namespaces.setdefault(namespace, []).append((instance, root))
                except OSError:
                    partial = True
            for namespace, owners in namespaces.items():
                if len(owners) != 1:
                    # Multiple containers sharing a namespace cannot be distinguished.
                    partial = True
                    continue
                instance, root = owners[0]
                try:
                    if (root / "ns/net").stat().st_ino == namespace:
                        sources.append((instance, root / "net"))
                except OSError:
                    partial = True
        except OSError:
            partial = True
        for instance, root in sources:
            if len(seen) >= 4096 or time.monotonic() > limit:
                partial = True
                break
            readable = False
            for name in ("tcp", "tcp6"):
                try:
                    with (root / name).open("r", encoding="ascii") as stream:
                        raw = stream.read(512 * 1024 + 1)
                    if len(raw) > 512 * 1024:
                        partial = True
                        raw = raw[: 512 * 1024].rsplit("\n", 1)[0]
                    add(raw.splitlines(), instance)
                    readable = True
                except FileNotFoundError:
                    pass
                except (OSError, UnicodeError):
                    partial = True
            if readable:
                tables += 1
            else:
                partial = True
    elif family in ("Darwin", "FreeBSD", "OpenBSD", "NetBSD", "DragonFly", "Windows"):
        partial |= bool(processes)
        tool = _tool("netstat.exe" if family == "Windows" else "netstat")
        if tool:
            try:
                lines = run([tool, "-an", "-p", "tcp"]).splitlines()
                add(lines, "", False)
                tables = 1
            except (OSError, ValueError, TimeoutError, subprocess.SubprocessError):
                partial = True
    return {
        "schema": "eden.sockets/v1",
        "round": _flow_key(nonce, "round"),
        "tables": tables,
        "partial": partial or not tables,
        "memberships": groups,
        "sockets": sorted(seen),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--labels", action="store_true", help="Include bounded sanitized local service names"
    )
    options = parser.parse_args()
    print(json.dumps(collect(include_labels=options.labels), sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    if "_EDEN_SAMPLE" in globals():
        print(json.dumps(connection_sample(*globals()["_EDEN_SAMPLE"]), separators=(",", ":")))
    else:
        main()
