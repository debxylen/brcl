import os
import re
import sys
import time
import signal
import base64
import ctypes
import inspect
import argparse
import subprocess
import json as jsonlib
from pathlib import Path
from typing import get_args
from datetime import datetime
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from config import APP_DIR, PID_FILE, load_config, save_config

BRIDGE_PORT = int(load_config()["port"])
BACKEND_URL = f"http://127.0.0.1:{BRIDGE_PORT}"

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

COMMANDS = {}
COMMAND_GROUPS = {"macro": "Manage user macros.", "config": "Manage BrCl configuration."}

def command(description: str, path: str | None = None):
    def register(func):
        name = tuple(path.split()) if path else (func.__name__.split("_")[-1],)
        COMMANDS[name] = (func, description)
        return func
    return register

# ==================================================
# macros
# ==================================================

def read_macro(path: str) -> dict[str, str]:
    metadata = {}

    if not Path(path).exists():
        raise FileNotFoundError(...)

    lines = Path(path).read_text(encoding="utf-8").splitlines()
    body_start = len(lines)

    for i, line in enumerate(lines):
        if not line.strip(): continue

        match = re.fullmatch(r"\s*//\s*brcl:(name|signature|description)\s+(.+?)\s*", line)
        if match is None: body_start = i; break

        metadata[match.group(1)] = match.group(2)

    missing = [key for key in ("name", "signature", "description") if not metadata.get(key)]
    if missing: raise ValueError(f"Missing header fields: {', '.join(missing)} (in {path})")

    if not re.fullmatch(r"[A-Za-z_]\w*", metadata["name"]): raise ValueError(f"Macro name must be a valid JS identifier (in {path}).")

    metadata["path"] = path
    metadata["template"] = "\n".join(lines[body_start:]).lstrip()

    return metadata

def get_macros() -> dict[str, dict[str, str]]:
    macros = {}
    for name, entry in load_config()["macros"].items():

        try: macro = read_macro(entry["path"])
        except FileNotFoundError: raise FileNotFoundError(f"Macro `{name}` points to missing file `{entry['path']}`.")

        if macro["name"] != name: raise ValueError(f"Macro name `{macro['name']}` does not match registered name `{name}` (in {entry['path']}).")
        macros[name] = macro

    return macros

def expand_macros(code: str) -> str:
    pattern = re.compile(r"\bmacro::(?P<name>\w+)\(")
    last_index = 0

    macros = get_macros()
    result = ""

    for match in pattern.finditer(code):
        start = match.start()
        result += code[last_index:start]

        name = match.group("name")

        depth = 0
        i = match.end() - 1

        while i < len(code):
            if code[i] == "(": depth += 1
            if code[i] == ")": depth -= 1
            if code[i] == ")" and depth == 0: break

            i += 1

        if depth != 0: raise ValueError(f"Unbalanced parentheses in macro::{name}")

        entry = macros.get(name)
        if not entry: raise ValueError(f"Unknown macro `{name}`")

        result += entry["template"].replace("ARG_RAW", code[match.end():i])
        last_index = i + 1

    result += code[last_index:]
    return result

# ==================================================
# helpers
# ==================================================

def request(method: str, path: str, json: dict | None = None, timeout: float = 10.0) -> dict:
    body = jsonlib.dumps(json or {}).encode()
    headers = {"Content-Type": "application/json"}

    try:
        req = Request(f"{BACKEND_URL}{path}", data=body, headers=headers, method=method)
        with urlopen(req, timeout=timeout) as response:
            return jsonlib.loads(response.read())

    except HTTPError as e:
        try: detail = jsonlib.loads(e.read()).get("detail")
        except Exception: detail = None
        return {"error": detail or f"Bridge returned HTTP {e.code}"}

    except URLError as e:
        return {"error": f"URLError on port {BRIDGE_PORT}: {e.reason}"}

    except Exception as e: return {"error": str(e)}

def ensure_bridge():
    divider = False

    status = request("GET", "/status", timeout=1)
    if "error" in status:
        print(browser_start()); divider = True

    deadline = time.monotonic() + 10
    next_assurance = time.monotonic() + 2

    while time.monotonic() < deadline:
        status = request("GET", "/status", timeout=1)

        if "error" not in status:
            if status.get("name") != "brcl_bridge": raise RuntimeError(f"Something is already running on port {BRIDGE_PORT}, but it's not the bridge.")
            if status.get("ws_connected") == True: return print("-" * 40) if divider else None

        if time.monotonic() >= next_assurance:
            print("Waiting for the browser extension to connect..."); divider = True
            next_assurance += 2

        time.sleep(0.1)

    raise RuntimeError("The bridge is running, but the browser extension hasn't connected yet.")

# ==================================================
# commands
# ==================================================

@command("List all open tabs (ID, URL, Title).")
def browser_list() -> str:
    ensure_bridge()

    data = request("GET", "/tabs")
    if "error" in data: return f"Error: {data['error']}"

    tabs = data.get("tabs", [])
    lines = [ f"- [{t['id']}] {t['title']} ({t['url']})" for t in tabs ]

    return f"Found {len(tabs)} tabs:\n" + "\n".join(lines)

@command("Navigate a specific tab to given URL.")
def browser_navigate(tab_id: int, url: str) -> dict:
    ensure_bridge()

    payload = { "tab_id": tab_id, "url": url }
    return request("POST", "/navigate", json=payload)

@command("Open a new tab with given URL.")
def browser_open(url: str, gain_focus: bool = True) -> dict:
    ensure_bridge()

    payload = { "url": url, "active": gain_focus }
    return request("POST", "/new_tab", json=payload)

@command("Close a specific tab.")
def browser_close(tab_id: int) -> dict:
    ensure_bridge()

    payload = { "tab_id": tab_id }
    return request("POST", "/close", json=payload)

@command("List registered macros.", path="macro list")
def macro_list() -> str:
    macros = get_macros()
    if not macros: return "No macros registered."

    lines = []
    for name, entry in macros.items():
        lines.append(f"- {name}: {entry.get('description', '')}\n")
        if entry.get("signature"): lines[-1] += f"    macro::{entry['signature']}\n"

    return "\n".join(lines).rstrip("\n")

@command("Register a macro from a file with brcl:name, brcl:signature, and brcl:description headers.", path="macro register")
def macro_register(file_path: str) -> str:
    macro_path = Path(file_path).expanduser().resolve()
    if not macro_path.is_file(): raise ValueError(f"Macro file not found: {macro_path}")

    macro = read_macro(str(macro_path))

    config = load_config()
    config["macros"][macro["name"]] = {"path": str(macro_path)}
    save_config(config)

    return f"Registered macro `{macro['name']}` @ {macro_path}"

@command("Unregister a user macro.", path="macro unregister")
def macro_unregister(name: str) -> str:
    config = load_config()
    if name not in config["macros"]: raise ValueError(f"No macro registered as `{name}`.")

    del config["macros"][name]
    save_config(config)

    return f"Removed macro `{name}`"

@command("Show a macro and its info.", path="macro show")
def macro_show(name: str) -> str:
    entry = get_macros().get(name)
    if not entry: raise ValueError(f"Unknown macro `{name}`.")

    labels = {
        "name": entry['name'],
        "file": entry['path'],
        "usage": f"macro::{entry['signature']}",
    }

    width = max(len(key) for key in labels)

    lines = [f"{(key + ':').ljust(width + 1)} {value}" for key, value in labels.items()]
    lines.append("\n" + entry['template'])

    return "\n".join(lines).rstrip("\n")

@command("Show or set the bridge port.", path="config port")
def config_port(port: int | None = None) -> str:
    config = load_config()

    if port is None: return f"Current bridge port: {config['port']}"
    if not 1 <= port <= 65535: raise ValueError("Port must be between 1 and 65535.")

    config["port"] = port
    save_config(config)

    return f"Port set to {port}. Restart the bridge for it to take effect."

@command("Execute JS in a specific tab. Supports macros using `macro::name(args)` in code.")
def browser_execute(tab_id: int, code: str, timeout: int = 60) -> str | dict:
    ensure_bridge()

    try: code = expand_macros(code)
    except Exception as e: return f"Macro failed: {str(e)}"

    payload = {"code": code, "tab_id": tab_id, "timeout": timeout}
    return request("POST", "/execute", json=payload, timeout=timeout+10)

@command("Grab a screenshot of a specific tab.")
def browser_screenshot(tab_id: int, timeout: int = 10):
    ensure_bridge()

    shot_dir = "./screenshots"
    os.makedirs(shot_dir, exist_ok=True)

    payload = {"tab_id": tab_id, "timeout": timeout}
    result = request("POST", "/screenshot", json=payload, timeout=timeout+10)

    if "error" in result: return f"Error: {result['error']}"

    if result.get("status") == "success" and "data" in result:
        try:
            filename = f"screenshot_{datetime.now():%Y-%m-%d_%H-%M-%S}.png"
            filepath = os.path.join(shot_dir, filename)

            img_data = base64.b64decode(result["data"])
            with open(filepath, 'wb') as f: f.write(img_data)

            return f"Screenshot saved to {filepath}"

        except Exception as e:
            return f"Error: Failed to process image: {str(e)}"

    return result

@command("Start the browser bridge.")
def browser_start() -> str:
    status = request("GET", "/status", timeout=1)

    if "error" not in status:
        if status.get("name") == "brcl_bridge": return "Bridge is already running."
        else: return f"Something is already running on port {BRIDGE_PORT}, but it's not the bridge."

    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    process = subprocess.Popen(
        [sys.executable, os.path.join(BASE_DIR, "bridge.py")],
        cwd=BASE_DIR,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
        start_new_session=os.name != "nt"
    )

    APP_DIR.mkdir(parents=True, exist_ok=True)
    with open(PID_FILE, "w", encoding="utf-8") as f: f.write(str(process.pid))

    deadline = time.time() + 10
    last_error = None

    while time.time() < deadline:
        response = request("GET", "/status", timeout=1)
        issue = None

        if "error" in response: issue = response["error"]
        if response.get("name") != "brcl_bridge": issue = f"Something is already running on port {BRIDGE_PORT}, but it's not the bridge."

        if not issue: return f"Bridge started successfully."
        else: last_error = issue

        time.sleep(0.1)

    return f"Attempted to start the bridge process, but did not get a healthy status response yet." if not last_error else \
           f"Attempted to start the bridge process, but encountered an error: {last_error}"

@command("Stop the browser bridge.")
def browser_stop() -> str:
    if not os.path.exists(PID_FILE): return "Bridge is already not running."

    with open(PID_FILE, "r", encoding="utf-8") as f: pid = int(f.read())

    try: os.kill(pid, signal.SIGTERM)
    except ProcessLookupError: pass

    os.remove(PID_FILE)
    return "Bridge stopped."

@command("Show bridge status.")
def browser_status() -> dict | str:
    status = request("GET", "/status", timeout=0.2)
    if "error" not in status: return status

    try: f = open(PID_FILE, "r", encoding="utf-8"); pid = int(f.read()); f.close()
    except (OSError, ValueError): return "Bridge is not running yet."

    if os.name != "nt":
        try: os.kill(pid, 0); running = True
        except ProcessLookupError: running = False
        except PermissionError: running = True

    else:
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if not handle: return "Bridge is not running yet."

        try:
            code = ctypes.c_ulong()
            running = bool(ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code)) and code.value == 259)

        finally: ctypes.windll.kernel32.CloseHandle(handle)

    if running: return f"Bridge process is running, but status failed: {status['error']}"
    else: return "Bridge is not running yet."

# ==================================================
# cli
# ==================================================

def print_help(path: tuple[str, ...] = ()):
    if not path:
        print("BrCl: control your browser from the command line.\n")
        print("commands:")

        for command_path, (_, description) in COMMANDS.items():
            if len(command_path) == 1: print(f"  {command_path[0]:<14} {description}")

        for name, description in COMMAND_GROUPS.items():
            print(f"  {name:<14} {description}")

        print()
        return

    if len(path) == 1 and path[0] in COMMAND_GROUPS:
        print(f"{COMMAND_GROUPS[path[0]]}\n")
        print("commands:")

        for command_path, (_, description) in COMMANDS.items():
            if command_path[0] == path[0]: print(f"  {command_path[-1]:<12} {description}")

        print()
        return

    func, description = COMMANDS[path]
    usage = ["brcli", *path]

    for param in inspect.signature(func).parameters.values():
        arg = param.name.replace("_", "-")

        if param.annotation is bool and param.default is True: usage.append(f"[--no-{arg}]")
        elif param.annotation is bool: usage.append(f"[--{arg}]")
        elif param.default is None: usage.append(f"[<{arg}>]")
        elif param.default is inspect.Parameter.empty: usage.append(f"<{arg}>")
        else: usage.append(f"[--{arg} {param.default}]")

    print(f"{description}\n")
    print(f"usage: {' '.join(usage)}\n")

def format_result(data):
    if not isinstance(data, dict): return str(data)

    result = data.get("result")
    error = data.get("error")

    output = []

    if result is not None:
        if not isinstance(result, dict): output.append(f"result: {result}")
        else: output.extend(f"{key}: {value if not isinstance(value, dict) else jsonlib.dumps(value, indent=4)}" for key, value in result.items())

    if error is not None:
        if output: output.append("---")
        output.append(f"error: {error}")

    if not output:
        output.extend(f"{key}: {value}" for key, value in data.items())

    return "\n".join(output)

class CLIParser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(2, f"{self.prog}: error: {message}\n\n")

def main():
    sys.stdout.reconfigure(encoding="utf-8") # type:ignore
    sys.stderr.reconfigure(encoding="utf-8") # type:ignore

    argv = sys.argv[1:]

    if not argv or argv in (["-h"], ["--help"]):
        print_help()
        return 0

    path = (argv[0],)
    if path[0] in COMMAND_GROUPS and len(argv) > 1:
        subcommand = (path[0], argv[1])
        if subcommand in COMMANDS: path = subcommand

    if not (path in COMMANDS or path[0] in COMMAND_GROUPS):
        print(f"brcli: unknown command `{argv[0]}`\n", file=sys.stderr)
        return 2

    rest = argv[len(path):]
    if "-h" in rest or "--help" in rest or (path not in COMMANDS and not rest):
        print_help(path)
        return 0

    if path not in COMMANDS:
        print(f"brcli: unknown subcommand `{' '.join(rest)}` for {path[0]}\n", file=sys.stderr)
        return 2

    func, _ = COMMANDS[path]
    parser = CLIParser(prog=" ".join(("brcli", *path)), add_help=False)

    for param in inspect.signature(func).parameters.values():
        arg = param.name.replace("_", "-")
        kind = param.annotation if param.annotation is not inspect.Parameter.empty else str

        if kind is bool:
            if param.default is True: parser.add_argument(f"--no-{arg}", action="store_false", dest=param.name, default=True)
            else: parser.add_argument(f"--{arg}", action="store_true", dest=param.name, default=False)

        elif param.default is None:
            arg_type = next((item for item in get_args(kind) if item is not type(None)), str)
            parser.add_argument(param.name, type=arg_type, nargs="?", metavar=f"<{arg}>")

        elif param.default is not inspect.Parameter.empty: parser.add_argument(f"--{arg}", type=kind, default=param.default)
        else: parser.add_argument(param.name, type=kind, metavar=f"<{arg}>")

    try:
        args = parser.parse_args(rest)
        result = func(**vars(args))

    except Exception as e:
        print(f"brcli: {e}\n", file=sys.stderr)
        return 1

    print(format_result(result) + "\n")
    return 0

if __name__ == "__main__": raise SystemExit(main())
