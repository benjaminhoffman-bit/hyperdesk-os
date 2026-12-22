#!/usr/bin/env python3
"""Agent OS: thin controller for HyperDesk.

Stdlib only. Usage: agent-os doctor | install | smoke | context
"""
import sys

if sys.version_info < (3, 12):
    sys.exit("Agent OS needs Python 3.12 or newer.")

import argparse
import ast
import collections
import contextlib
import csv
import ctypes
import datetime
import functools
import hashlib
import importlib.util
import io
import ipaddress
import json
import os
import re
import shutil
import socket
import socketserver
import sqlite3
import subprocess
import tempfile
import threading
import time
import tomllib
import traceback
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PASS, WARN, FAIL = "PASS", "WARN", "FAIL"
# Under pythonw (the home base app, the scheduled update) there is no console, so every console tool we start
# would pop up its own window. Keep them hidden then; with a console they simply share it.
# Ask for the console itself: a pythonw whose stdout is a pipe (improve's test run) has a stdout but no console,
# and the old `sys.stdout is None` test let its git calls flash ~35 Terminal windows (2026-10-11).
NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == "nt" and not ctypes.windll.kernel32.GetConsoleWindow() else 0
# Requests to 127.0.0.1 must never be sent through a system proxy.
_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def load_config(path: Path | None = None) -> dict:
    with open(path or ROOT / "config.toml", "rb") as f:
        return tomllib.load(f)


def fresh_path() -> str:
    """PATH as a new terminal would see it. Installers update the registry, not this process."""
    parts = [os.environ.get("PATH", "")]
    if os.name == "nt":
        import winreg
        for hive, key in ((winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
                          (winreg.HKEY_CURRENT_USER, "Environment")):
            try:
                with winreg.OpenKey(hive, key) as k:
                    parts.append(os.path.expandvars(str(winreg.QueryValueEx(k, "Path")[0])))
            except OSError:
                pass
    return os.pathsep.join(parts)


def find_tool(name: str) -> str | None:
    """Full path of a tool: PATH first, then uv's tool folder (its shims are not always on PATH)."""
    path = shutil.which(name, path=fresh_path())
    if path or name == "uv":
        return path
    uv = shutil.which("uv", path=fresh_path())
    if not uv:
        return None
    try:
        bin_dir = subprocess.run([uv, "tool", "dir", "--bin"], capture_output=True, text=True, errors="replace",
                                 timeout=20, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW).stdout.strip()
    except (subprocess.TimeoutExpired, OSError):
        return None
    return shutil.which(name, path=bin_dir) if bin_dir else None


def kill_tree(pid: int) -> None:
    """End a process and everything it started. Never raises."""
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True, timeout=30,
                       stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)


STOP_POLL = 15  # seconds between a long run's stop() checks (each one a tasklist)


def run_tree(args: list[str], timeout: float, input: str | None = None, stop=None, **kw) -> subprocess.CompletedProcess:
    """subprocess.run with captured output that ends the whole tree on a timeout: an npm .cmd shim (opencode, codex)
    starts the real exe as a grandchild that holds the pipes, and subprocess.run kills only cmd.exe, then waits.
    `stop`: asked every 15 s; true ends the run early, as a timeout (a game started under a local model, say)."""
    stdin = subprocess.DEVNULL if input is None else subprocess.PIPE
    end = time.monotonic() + timeout
    with subprocess.Popen(args, stdin=stdin, stdout=subprocess.PIPE, stderr=kw.pop("stderr", subprocess.PIPE),
                          creationflags=NO_WINDOW, **kw) as p:
        try:
            while True:
                try:
                    out, err = p.communicate(input, timeout=max(0.1, min(STOP_POLL, end - time.monotonic())) if stop
                                             else timeout)
                    break
                except subprocess.TimeoutExpired:
                    input = None  # already written: communicate refuses it a second time
                    if not stop or time.monotonic() >= end or stop():
                        raise
        except subprocess.TimeoutExpired:
            kill_tree(p.pid)
            p.kill()
            out = err = None
            with contextlib.suppress(subprocess.TimeoutExpired):
                out, err = p.communicate(timeout=30)  # what it printed before the kill: the only record of a hung run
            raise subprocess.TimeoutExpired(args, timeout, out, err)
    return subprocess.CompletedProcess(args, p.returncode, out, err)


def run(cmd: list[str], timeout: float = 20, cwd: Path | None = None) -> tuple[int, str]:
    """Run a tool without a shell. Returns (exit code, output); 127 if the tool cannot be found."""
    exe = cmd[0] if os.path.isabs(cmd[0]) else find_tool(cmd[0])
    if not exe:
        return 127, ""
    try:
        # UTF-8, not the locale codec (cp1252 here): git, Graphify, npm, uv and winget write UTF-8, and until 2026-11-11
        # a curly quote in a diff reached the implementer and the reviewer as three wrong characters. No caller needs
        # the locale: tasklist, netstat, schtasks and nvidia-smi are parsed for ASCII only (image names, ports, pids,
        # dates), and their other characters come in the console's OEM codepage, which cp1252 never read right either.
        p = run_tree([exe, *cmd[1:]], timeout, cwd=cwd, text=True, encoding="utf-8", errors="replace")
    except (subprocess.TimeoutExpired, OSError) as e:
        return 124, str(e)
    return p.returncode, (p.stdout.strip() or p.stderr.strip())


def first_line(text: str) -> str:
    return text.splitlines()[0] if text else ""


def write_atomic(path: Path, text: str, encoding: str = "utf-8") -> None:
    """Write the whole file or leave the old one: a kill mid-write (Stop AI.bat, a shutdown) would leave half a file
    for the next reader. The text goes to a temp file beside the target, which then takes its place. Makes the folder."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # ponytail: one temp name per target, so a kill leaves at most one stray file and the next write clears it;
    # two writers of the same file in the same instant can clash, and the loser raises
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding=encoding)
    os.replace(tmp, path)


def get_json(url: str, timeout: float = 3):
    with _NO_PROXY.open(url, timeout=timeout) as r:
        return json.load(r)


class _Process(ctypes.Structure):  # PROCESSENTRY32W
    _fields_ = [("size", ctypes.c_ulong), ("usage", ctypes.c_ulong), ("pid", ctypes.c_ulong), ("heap", ctypes.c_size_t),
                ("module", ctypes.c_ulong), ("threads", ctypes.c_ulong), ("parent", ctypes.c_ulong),
                ("priority", ctypes.c_long), ("flags", ctypes.c_ulong), ("name", ctypes.c_wchar * 260)]


def running_processes() -> list[str]:
    """Lower-case image names of every running process. Windows' own snapshot: `tasklist` took a second on each of
    HyperDesk's 4-second polls, and on its first answer, which the whole window waits for."""
    kernel = ctypes.WinDLL("kernel32")
    kernel.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    handle = ctypes.c_void_p(kernel.CreateToolhelp32Snapshot(2, 0))  # 2: processes
    entry, names = _Process(size=ctypes.sizeof(_Process)), []
    try:
        more = kernel.Process32FirstW(handle, ctypes.byref(entry))
        while more:
            names.append(entry.name.lower())
            more = kernel.Process32NextW(handle, ctypes.byref(entry))
    finally:
        kernel.CloseHandle(handle)
    return names


def game_running(cfg: dict, names: list[str] | None = None) -> str:
    """Name of a running game from the guard list, or ''. Pass `names` to reuse one running_processes() reading."""
    names = running_processes() if names is None else names
    return next((g for g in cfg["gpu"]["games"] if any(g.lower() in n for n in names)), "")


# Adapters: one function per tier. Each returns {ok, data, seconds, usage, error} and never raises.

# Stripped from every agent CLI and test run. The two Google names (2026-11-11): opencode or a test that found one
# would bill Ben's Google project; HyperDesk's own Gemini call reads state\gemini.key, never the environment.
PAID_KEYS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "CODEX_API_KEY", "GEMINI_API_KEY",
             "GOOGLE_API_KEY")


def result(start: float, data=None, usage: dict | None = None, error: str = "", session: str = "") -> dict:
    """session: an agent session a follow-up call can resume ('' if none)."""
    return {"ok": not error, "data": data, "seconds": round(time.monotonic() - start, 1), "usage": usage or {},
            "error": error, "session": session}


_CTX: dict[str, int] = {}


def model_ctx(cfg: dict, alias: str) -> int:
    """An Ollama alias's context window in tokens (its Modelfile's num_ctx), or 0 when Ollama does not say."""
    if alias not in _CTX:
        request = urllib.request.Request(cfg["ollama"]["url"] + "/api/show", data=json.dumps({"model": alias}).encode(),
                                         headers={"Content-Type": "application/json"})
        try:
            with _NO_PROXY.open(request, timeout=10) as r:
                m = re.search(r"num_ctx\s+(\d+)", str(json.load(r).get("parameters") or ""))
        except (OSError, ValueError, AttributeError):
            return 0  # not cached: Ollama may just be starting
        _CTX[alias] = int(m.group(1)) if m else 0
    return _CTX[alias]


def fit(prompt: str, ctx: int, reserve: int) -> str:
    """`prompt` cut in the middle to fit `ctx` tokens less `reserve` (the reply, schema, template), so a long one is
    answered instead of refused (Ollama 0.40 answers 400 past the window); the instructions at both ends stay."""
    room = (ctx - reserve) * 3  # ponytail: 3 chars a token holds for English and code; tokenize exactly if it cuts short
    if ctx <= reserve or len(prompt) <= room:
        return prompt
    half = room // 2 - 100
    return (f"{prompt[:half]}\n\n[... {len(prompt) - 2 * half} characters cut here to fit this model's {ctx}-token "
            f"window ...]\n\n{prompt[-half:]}")


def ask_local(cfg: dict, alias: str, prompt: str, schema: dict | None = None, tools: list | None = None,
              keep_alive=None, timeout: float = 120, num_predict: int = 512) -> dict:
    """One chat turn against an Ollama alias. `schema` forces JSON of that shape; `tools` offers tool calls."""
    # num_predict: at temperature 0 a small model can loop forever inside a JSON string (measured on code and fast);
    # the cap turns a 120 s hang into a ~5 s invalid reply. HyperDesk's wrap-up raises it for its longer note.
    prompt = fit(prompt, model_ctx(cfg, alias), num_predict + 1000)
    body = {"model": alias, "messages": [{"role": "user", "content": prompt}], "stream": False,
            "think": False, "options": {"temperature": 0, "num_predict": num_predict}}
    if schema:
        body["format"] = schema
    if tools:
        body["tools"] = tools
    if keep_alive is not None:
        body["keep_alive"] = keep_alive
    start = time.monotonic()
    request = urllib.request.Request(cfg["ollama"]["url"] + "/api/chat", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
    try:
        with _NO_PROXY.open(request, timeout=timeout) as r:
            reply = json.load(r)
        message = reply["message"]
        data = message.get("tool_calls") if tools else json.loads(message["content"]) if schema else message["content"]
    except urllib.error.HTTPError as e:
        return result(start, error=f"HTTP {e.code}: {e.read().decode(errors='replace')[:300]}")
    except (OSError, ValueError, KeyError) as e:
        return result(start, error=repr(e)[:300])
    return result(start, data, {"in": reply.get("prompt_eval_count"), "out": reply.get("eval_count")})


FREE_KEY = ROOT / "state" / "free.key"  # the free tier's API key (OmniRoute's, or a provider's); Ben saves it in HyperDesk


def free_unavailable(cfg: dict) -> str:
    """Why the free cloud tier ([free] in config.toml) cannot take a request now, or ''."""
    free = cfg.get("free") or {}
    if not free.get("url") or not free.get("model"):
        return "no [free] url and model in config.toml"
    if not FREE_KEY.is_file():
        return "no API key saved (Settings, Connections)"
    host = urllib.parse.urlsplit(free["url"])
    if host.hostname in ("127.0.0.1", "localhost") and not port_open(host.port or 80):
        return "OmniRoute is not running"
    return ""


def ask_free(cfg: dict, messages: list[dict], timeout: float = 180, max_tokens: int = 4000) -> dict:
    """One chat completion on the free cloud tier: any OpenAI-compatible endpoint, normally OmniRoute on 127.0.0.1,
    whose combo falls back across free providers (Gemini, Groq, OpenRouter :free, NVIDIA NIM...) on a 429.
    Not counted in the daily cap: it costs nothing. data: the reply text; usage also names the model that answered."""
    free, start = cfg["free"], time.monotonic()
    key = FREE_KEY.read_text(encoding="utf-8").strip()
    body = {"model": free["model"], "messages": messages, "stream": False, "max_tokens": max_tokens}
    request = urllib.request.Request(free["url"].rstrip("/") + "/chat/completions", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
    try:
        with _NO_PROXY.open(request, timeout=timeout) as r:
            reply = json.load(r)
        text = reply["choices"][0]["message"]["content"] or ""
    except urllib.error.HTTPError as e:
        return result(start, error=f"HTTP {e.code}: {e.read().decode(errors='replace')[:300]}")
    except (OSError, ValueError, KeyError, IndexError, TypeError) as e:
        return result(start, error=repr(e)[:300])
    u = reply.get("usage") or {}
    return result(start, text, {"in": u.get("prompt_tokens"), "out": u.get("completion_tokens"),
                                "model": str(reply.get("model") or free["model"])})


def ask_agent(cmd: list[str], cwd: Path, stdin_text: str = "", timeout: float = 300,
              extra_env: dict | None = None, stop=None) -> tuple[int, str, str]:
    """Run an agent CLI with paid-API keys removed from its environment, so it uses the subscription sign-in.
    `stop()`: a reason to end it early (see run_tree), or ''."""
    exe = find_tool(cmd[0])
    if not exe:
        return 127, "", f"{cmd[0]} is not installed"
    env = {k: v for k, v in os.environ.items() if k not in PAID_KEYS} | (extra_env or {})
    why = []
    try:
        p = run_tree([exe, *cmd[1:]], timeout, stdin_text, stop=stop and (lambda: why.append(stop()) or why[-1]),
                     cwd=cwd, env=env, text=True, encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired as e:
        return 124, e.output or "", f"stopped: {why[-1]}" if why and why[-1] else f"timed out after {timeout:.0f}s"
    except OSError as e:
        return 126, "", str(e)
    return p.returncode, p.stdout, p.stderr


def failure(agent: str, code: int, out: str, err: str) -> str:
    """Full output of a failed agent call goes to logs\\agents\\; the error keeps a short tail and that path."""
    path = ROOT / "logs" / "agents" / f"{time.strftime('%Y%m%d-%H%M%S')}-{agent}.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"exit {code}\n--- stderr\n{err}\n--- stdout\n{out}\n", encoding="utf-8")
    return f"exit {code}: {(err or out).strip()[-300:]} (full output: {path})"


def ask_claude(prompt: str, schema: dict, cwd: Path, timeout: float = 300, write: bool = False,
               session: str = "", dirs: list[Path] | tuple = (), deny: list[str] | tuple = ()) -> dict:
    """Headless Claude Code. Read-only, or with write: file edits inside cwd plus the unittest command.
    Anything else that would need a permission prompt is denied. The prompt goes in on stdin (no 32K argv limit).
    Lean: no MCP servers, no skills, only the built-in tools the role needs, and read-only roles run --restricted.
    Measured 2026-10-05: fixed overhead 54.6K -> 7.7K input tokens (write) / 4.9K (read-only).
    A write session is kept, so a repair can --resume it and reuse the cached context.
    `dirs`: more folders its file tools may use (--restricted confines them to cwd plus these); `deny`: permission
    deny rules on top, e.g. for secrets inside those folders."""
    start = time.monotonic()
    # On Windows Claude Code runs commands through its PowerShell tool, elsewhere through Bash: allow the tests in both.
    allowed = ["Read", "Glob", "Grep"] + (["Edit", "Write", "Bash(python -m unittest:*)",
                                           "PowerShell(python -m unittest:*)"] if write else [])
    builtins = "Read,Glob,Grep" + (",Edit,Write,Bash,PowerShell" if write else "")
    cmd = ["claude", "-p", "--output-format", "json", "--json-schema", json.dumps(schema),
           "--permission-mode", "acceptEdits" if write else "dontAsk", "--permission-prompts", "none",
           "--setting-sources", "user", "--strict-mcp-config", "--disable-slash-commands", "--tools", builtins,
           "--settings", json.dumps({"bashOutputMaxChars": 8000, **({"permissions": {"deny": [*deny]}} if deny else {})}),
           "--allowedTools", *allowed, *(["--add-dir", *map(str, dirs)] if dirs else []), "--max-turns", "40" if write else "10"]
    cmd += (["--resume", session] if session else []) + ([] if write else ["--restricted", "--no-session-persistence"])
    code, out, err = ask_agent(cmd, cwd, stdin_text=prompt, timeout=timeout)
    try:
        reply = json.loads(out)
        data = reply.get("structured_output")
    except (ValueError, AttributeError):
        return result(start, error=failure("claude", code, out, err))
    usage = reply.get("usage") or {}
    tokens_in = sum(usage.get(k) or 0 for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
    # cost_est_usd is Claude Code's own estimate at API prices; on a subscription it is usage, not a charge.
    usage = {"in": tokens_in, "out": usage.get("output_tokens"), "cost_est_usd": reply.get("total_cost_usd")}
    if code != 0 or reply.get("is_error") or not isinstance(data, dict):
        return result(start, data, usage, error=failure("claude", code, out, f"{err}\n{reply.get('result') or ''}"))
    return result(start, data, usage, session=(reply.get("session_id") or "") if write else "")


# Codex features that add tool definitions a headless coding call never uses. Measured 2026-10-05: switching them
# off cut the fixed overhead from 19.9K to 12.4K input tokens. Set with -c, which ignores names a newer Codex
# dropped; --disable would refuse to start on an unknown name.
CODEX_OFF = ("apps", "browser_use", "browser_use_external", "computer_use", "image_generation", "plugins",
             "multi_agent", "goals", "skill_search", "tool_suggest", "in_app_browser")


@functools.lru_cache(maxsize=1)
def codex_mcp_off() -> tuple[str, ...]:
    """-c overrides that switch off every enabled MCP server Codex lets us switch off, for headless calls (Codex has
    no --strict-mcp-config). Each override is tried once, because Codex refuses to start on one that names a server
    missing from config.toml, and its bundled servers (cua_repl, node_repl) are listed but not in that file."""
    try:
        names = [s["name"] for s in json.loads(run(["codex", "mcp", "list", "--json"], timeout=60)[1]) if s.get("enabled")]
    except (ValueError, TypeError, KeyError):
        return ()
    flags = [f"mcp_servers.{n}.enabled=false" for n in names]
    return tuple(x for f in flags if run(["codex", "-c", f, "mcp", "list", "--json"], timeout=60)[0] == 0
                 for x in ("-c", f))


def ask_codex(prompt: str, schema: dict, cwd: Path, timeout: float = 300, write: bool = False,
              session: str = "") -> dict:
    """Headless Codex in its read-only sandbox, or workspace-write (writes inside cwd only, no network).
    The prompt goes in on stdin, the answer comes back in a file. A write session is kept for a repair to resume."""
    start = time.monotonic()
    with tempfile.TemporaryDirectory() as d:
        schema_file, answer_file = Path(d) / "schema.json", Path(d) / "answer.json"
        schema_file.write_text(json.dumps(schema), encoding="utf-8")
        # sandbox_mode via -c: `exec resume` has no --sandbox flag
        cmd = ["codex", "exec", *(["resume", session] if session else []), "--json", "--output-schema",
               str(schema_file), "-o", str(answer_file), "--skip-git-repo-check",
               "-c", f'sandbox_mode="{"workspace-write" if write else "read-only"}"',
               "-c", "tool_output_token_limit=4000", *[x for f in CODEX_OFF for x in ("-c", f"features.{f}=false")],
               *codex_mcp_off()]
        cmd += [] if write and not session else ["--ephemeral"]
        if os.name == "nt":
            cmd += ["-c", "windows.sandbox=unelevated"]  # never the admin-level sandbox setup
        code, out, err = ask_agent([*cmd, "-"], cwd, stdin_text=prompt, timeout=timeout)
        try:
            data = json.loads(answer_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
    usage, thread = {}, ""
    for line in out.splitlines():
        with contextlib.suppress(ValueError, AttributeError):
            event = json.loads(line)
            if event.get("type") == "turn.completed":
                usage = event.get("usage") or {}
            elif event.get("type") == "thread.started":
                thread = event.get("thread_id") or ""
    usage = {"in": usage.get("input_tokens"), "out": usage.get("output_tokens")}
    if code != 0 or not isinstance(data, dict):
        return result(start, data, usage, error=failure("codex", code, out, err))
    return result(start, data, usage, session=thread if write and not session else session)


OPENCODE_CONFIG = ROOT / "opencode.json"  # models (OmniRoute's free combo, Ollama) and permissions: edits, unittest, git
# run_task's step between the free tier and Claude: opencode on this PC's qwen-agent (opencode.json: ~11 GB VRAM)
# ponytail: one VRAM need for every ollama/ opencode model; per model if another one is added
LOCAL_AGENT, LOCAL_AGENT_MIB = "local:qwen-agent", 11500


def last_json(text: str) -> dict | None:
    """The last JSON object in a reply that also holds prose and code: tried from the last '{' backwards."""
    end = text.rfind("}")
    for i in reversed([m.start() for m in re.finditer(r"\{", text[:end])]):
        with contextlib.suppress(ValueError):
            if isinstance(data := json.loads(text[i:end + 1]), dict):
                return data
    return None


def ollama_unload(cfg: dict, name: str) -> None:
    """Free the VRAM one Ollama model holds (keep_alive 0, nothing generated). Only a loaded one: a request for a
    model that is not in memory would load it first (11.5 GB for qwen-agent, maybe as a game starts). Never raises."""
    with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
        if not {name, f"{name}:latest"} & {m.get("name") for m in get_json(cfg["ollama"]["url"] + "/api/ps")["models"]}:
            return
        request = urllib.request.Request(cfg["ollama"]["url"] + "/api/generate", data=json.dumps(
            {"model": name, "keep_alive": 0}).encode(), headers={"Content-Type": "application/json"})
        with _NO_PROXY.open(request, timeout=60) as r:
            r.read()


def ask_opencode(cfg: dict, prompt: str, cwd: Path, timeout: float = 1200, session: str = "", model: str = "") -> dict:
    """Headless opencode as implementer, on the free cloud tier ([agents] opencode_model, normally omniroute/free)
    or `model` (ollama/... runs on this PC): no cap, no subscription. Its permissions come from opencode.json (edits
    allowed; shell only the unittest and git status/diff commands; no web). The prompt goes in on stdin. It has no
    schema flag, so it is asked to end with the JSON and parsed leniently: the controller judges the change by
    running the tests itself anyway."""
    start = time.monotonic()
    model = model or cfg["agents"].get("opencode_model", "omniroute/free")
    if model.startswith("omniroute/") and (why := free_unavailable(cfg)):
        return result(start, error=f"opencode: free cloud tier unavailable ({why})")
    if model.startswith("ollama/") and (why := local_unavailable(cfg, LOCAL_AGENT_MIB)):
        return result(start, error=f"opencode: local tier unavailable ({why})")
    # Ben's global CLAUDE.md and ~80 Claude skills were 24K of qwen-agent's 32K window on every request: it compacted
    # in a loop until it forgot the task (2026-11-12, measured 30,872 -> 6,814 tokens). CONFIG_CONTENT outranks the
    # worktree's own opencode.json (the agent can edit it), so that file can never widen the permissions.
    # (OPENCODE_DISABLE_PROJECT_CONFIG does that too, but then the worktree's own folders read as external: refused.)
    env = {"OPENCODE_CONFIG": str(OPENCODE_CONFIG), "OPENCODE_DISABLE_AUTOUPDATE": "1",
           "OPENCODE_DISABLE_CLAUDE_CODE_PROMPT": "1", "OPENCODE_DISABLE_CLAUDE_CODE_SKILLS": "1",
           "OPENCODE_DISABLE_EXTERNAL_SKILLS": "1", "OPENCODE_CONFIG_CONTENT": json.dumps(
               {"permission": json.loads(OPENCODE_CONFIG.read_text(encoding="utf-8"))["permission"]})}
    if FREE_KEY.is_file():
        env["AGENT_OS_FREE_KEY"] = FREE_KEY.read_text(encoding="utf-8").strip()  # opencode.json: {env:AGENT_OS_FREE_KEY}
    ask = (prompt + "\n\nWhen you are done, end your reply with one JSON object with these keys: " + ", ".join(
        AGENT_SCHEMA["required"]) + ' (verdict "done" or "blocked").') if not session else prompt
    # --title: with a title set, opencode never asks a small model to name the session (an unguarded local load)
    # --dir: without it opencode took an inherited folder (Agent OS's own) over its own cwd, so in another repo's
    # worktree every file it needed read as "external" and was refused (2026-11-13)
    code, out, err = ask_agent(["opencode", "run", "--format", "json", "-m", model, "--title", "agent-os",
                                "--dir", str(cwd),
                                *(["--session", session] if session else [])], cwd, ask, timeout, env,
                               stop=(lambda: (g := game_running(cfg)) and f"game running: {g}")
                               if model.startswith("ollama/") else None)
    if model.startswith("ollama/"):
        ollama_unload(cfg, model.removeprefix("ollama/"))
    # a plugin in .opencode\ runs as code in the next run here (the repair round): the agent may never write one
    if re.search(r"(?m)^...(?:.*/)?(?:\.opencode/|opencode\.jsonc?$)", run(["git", "-C", str(cwd), "status",
                                                                          "--porcelain"])[1]):
        return result(start, error="opencode: the agent changed opencode's own config (opencode.json or .opencode\\); "
                                   "refused")
    texts, tokens, sid = [], {"in": 0, "out": 0}, ""
    for line in out.splitlines():
        with contextlib.suppress(ValueError, AttributeError, TypeError):
            event = json.loads(line)
            sid = event.get("sessionID") or sid
            part = event.get("part") or {}
            if event.get("type") == "text":
                texts.append(part.get("text", ""))
            elif event.get("type") == "step_finish":
                tokens["in"] += (part.get("tokens") or {}).get("input") or 0
                tokens["out"] += (part.get("tokens") or {}).get("output") or 0
            elif event.get("type") == "error":
                err += f"\n{json.dumps(event.get('error') or event)[:500]}"
    text = "\n".join(texts)
    found = last_json(text) or {}
    # no final JSON at all: the model ended its turn before it was done (run_task gives it the repair round)
    data = {"summary": text.strip()[-1000:], "findings": [], "plan": [], "risks": [], "files_changed": [],
            "verdict": "done" if isinstance(found.get("verdict"), str) else "unfinished", "confidence": 0.5}
    # (a quoted {"in": 0} mid-plan is not the final object: only one with a verdict ends the turn)
    data |= {k: v for k, v in found.items() if k in data and type(v) is type(data[k])}  # a free model's types vary
    if code != 0 or not texts or "error" in err.lower() and not tokens["out"]:
        return result(start, data, tokens, error=failure("opencode", code, out, err))
    return result(start, data, tokens, session=sid)


# Research agent: Claude Code with web search and fetch, plus a Playwright-driven Edge in a fresh in-memory profile
# (no cookies, no sign-ins). Reading is automatic; anything that acts on a page goes to Ben through desk_mcp.py and
# HyperDesk (Approve / Deny), and is denied when nobody answers. Everything else is switched off.
# Two walls keep it on the public internet, both found necessary by the 2026-10-05 review:
# - desk_mcp.py checks every address WebFetch, browser_navigate and browser_tabs are given (http/https to a public
#   host only), so a page cannot make the agent "navigate" to javascript:... and run code without approval;
# - every request the browser itself makes (pages, redirects, images, websockets) goes through GuardProxy, which
#   refuses anything that resolves to this PC, the LAN or another non-public address. Playwright's --blocked-origins
#   is not a wall (its own help says so; redirects and *.localhost pass), so it is not used.
BROWSER_READ = ("browser_navigate_back", "browser_snapshot", "browser_find", "browser_wait_for", "browser_close")
BROWSER_BY_ADDRESS = ("browser_navigate", "browser_tabs")  # desk_mcp.py allows a public http(s) address, no Ben needed
BROWSER_ASK = ("browser_click", "browser_type", "browser_fill_form", "browser_select_option", "browser_press_key",
               "browser_hover", "browser_drag", "browser_handle_dialog")
BROWSER_NEVER = ("browser_evaluate", "browser_run_code_unsafe", "browser_file_upload", "browser_drop",
                 "browser_network_request", "browser_network_requests", "browser_console_messages",
                 "browser_emulate_media", "browser_resize", "browser_take_screenshot")


NAT64 = ipaddress.ip_network("64:ff9b::/96")


def public_address(host: str, port: int):
    """Where to connect for host:port if every address the host resolves to is on the public internet, else None.
    Connecting to exactly the address that was checked means a second DNS answer cannot point it at this PC."""
    host = (host or "").strip("[]").rstrip(".").lower()
    if not host or host == "localhost" or host.endswith(".localhost"):
        return None
    try:
        found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        ips = [ipaddress.ip_address(a[4][0].split("%")[0]) for a in found]
        # multicast counts as global to Python; 64:ff9b::/96 (NAT64) can wrap a private IPv4 address
        if ips and all(i.is_global and not i.is_multicast and i not in NAT64 for i in ips):
            return found[0][4][:2]
    except (OSError, ValueError, UnicodeError):
        pass
    return None


class GuardProxy(socketserver.ThreadingTCPServer):
    """The research browser's only way out: a forward proxy on 127.0.0.1 that reaches public addresses and nothing
    else. Playwright sends loopback traffic through a configured proxy too (it adds <-loopback> to the bypass list)."""
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _Guard)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"


class _Guard(socketserver.StreamRequestHandler):
    rbufsize = 0  # unbuffered: nothing the browser sent after the headers may be stranded in a buffer
    timeout = 300  # an idle connection closes after five minutes

    def handle(self) -> None:
        try:
            method, target, version = self.rfile.readline(8192).decode("latin-1").split()
        except ValueError:
            return
        headers = []
        while (line := self.rfile.readline(8192)) not in (b"\r\n", b"\n", b""):
            headers.append(line)
        url = urllib.parse.urlsplit(target)
        if method == "CONNECT":  # https and websockets: a tunnel to host:port
            host, _, port = target.rpartition(":")
        else:  # plain http: GET http://host/path HTTP/1.1
            host, port = (url.hostname or "", url.port or 80) if url.scheme == "http" else ("", 0)
        address = public_address(host, int(port)) if str(port).isdigit() else None
        if not address:
            self.wfile.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            return
        with socket.create_connection(address, timeout=30) as upstream:
            upstream.settimeout(self.timeout)
            if method == "CONNECT":
                self.wfile.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            else:  # one request per connection, path-only request line, no proxy headers
                path = (url.path or "/") + (f"?{url.query}" if url.query else "")
                kept = [h for h in headers if not h.lower().startswith((b"proxy-", b"connection:", b"keep-alive:"))]
                upstream.sendall(f"{method} {path} {version}\r\n".encode("latin-1") + b"".join(kept)
                                 + b"Connection: close\r\n\r\n")
            back = threading.Thread(target=_pump, args=(upstream, self.connection), daemon=True)
            back.start()
            _pump(self.connection, upstream)
            back.join()


def _pump(src: socket.socket, dst: socket.socket) -> None:
    with contextlib.suppress(OSError):
        while data := src.recv(65536):
            dst.sendall(data)
    with contextlib.suppress(OSError):
        dst.shutdown(socket.SHUT_WR)


RESEARCH_SCHEMA = {"type": "object", "additionalProperties": False,
                   "required": ["answer", "sources", "confidence", "follow_ups"],
                   "properties": {"answer": {"type": "string"},
                                  "sources": {"type": "array", "items": {
                                      "type": "object", "additionalProperties": False, "required": ["title", "url"],
                                      "properties": {"title": {"type": "string"}, "url": {"type": "string"}}}},
                                  "confidence": {"type": "number"},
                                  "follow_ups": {"type": "array", "items": {"type": "string"}}}}


def ask_researcher(prompt: str, cwd: Path, task_id: str, show_browser: bool = False, timeout: float = 1200) -> dict:
    """Headless Claude Code as a read-only web researcher. This is the one call that uses --permission-prompts host:
    its prompts go to desk_mcp.py, which asks Ben and denies on no answer, so it can never hang on a prompt."""
    start = time.monotonic()
    node = ROOT.parent / "tools" / "node"
    playwright = node / "node_modules" / "@playwright" / "mcp" / "cli.js"
    # This variable would make Playwright stop sending loopback traffic through the proxy; it must not reach the browser.
    os.environ.pop("PLAYWRIGHT_DISABLE_FORCED_CHROMIUM_PROXIED_LOOPBACK", None)
    guard = GuardProxy()
    servers = {"desk": {"command": str(Path(sys.executable).with_name("python.exe")), "args": [str(ROOT / "desk_mcp.py")],
                        "env": {"AGENT_OS_TASK": task_id, "PYTHONIOENCODING": "utf-8"}}}
    if playwright.is_file():  # without it the agent still has web search and fetch
        servers["browser"] = {"command": str(node / "node.exe"), "args": [
            str(playwright), "--browser", "msedge", "--isolated", "--no-webmcp", "--image-responses", "omit",
            "--output-dir", str(cwd), "--proxy-server", guard.url, *([] if show_browser else ["--headless"])]}
    browser = lambda names: [f"mcp__browser__{t}" for t in names]  # noqa: E731
    cmd = ["claude", "-p", "--output-format", "json", "--json-schema", json.dumps(RESEARCH_SCHEMA),
           "--permission-mode", "manual", "--permission-prompts", "host", "--permission-prompt-tool", "mcp__desk__approve",
           "--setting-sources", "user", "--strict-mcp-config", "--mcp-config", json.dumps({"mcpServers": servers}),
           "--disable-slash-commands", "--tools", "WebSearch,WebFetch", "--restricted", "--no-session-persistence",
           "--settings", json.dumps({"bashOutputMaxChars": 8000}),
           "--allowedTools", "WebSearch", *browser(BROWSER_READ),  # WebFetch and navigation: desk_mcp checks the address
           "--disallowedTools", *browser(BROWSER_NEVER), "--max-turns", "40"]
    try:
        code, out, err = ask_agent(cmd, cwd, stdin_text=prompt, timeout=timeout)
    finally:
        guard.shutdown()
        guard.server_close()
    try:
        reply = json.loads(out)
        data = reply.get("structured_output")
    except (ValueError, AttributeError):
        return result(start, error=failure("claude", code, out, err))
    usage = reply.get("usage") or {}
    usage = {"in": sum(usage.get(k) or 0 for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")),
             "out": usage.get("output_tokens"), "cost_est_usd": reply.get("total_cost_usd")}
    if code != 0 or reply.get("is_error") or not isinstance(data, dict):
        return result(start, data, usage, error=failure("claude", code, out, f"{err}\n{reply.get('result') or ''}"))
    return result(start, data, usage)


# Context builder: deterministic evidence for a task, highest signal first, packed into a token budget. No model.

STOPWORDS = frozenset(
    "find this that with from into what when where which should would could make sure please there their have does "
    "work works project code repo repository file files function method class issue problem error errors broken "
    "wrong fixed".split())


# One frame of a logged stack: a Python traceback's, or the page's own as HyperDesk's /api/clienterror rewrites its
# address ("at renderStatus (hyperdesk.html:508:13)", "assets/studio.js:12:5"). The page's is searched for anywhere
# in a line, so its name parts are bounded: open-ended, the search took 0.02 s on one 3,000-character word and 0.22 s
# on one of 10,000 (measured 2026-11-11), and an error message can quote far more than that.
FRAME = re.compile(r'\s*File "(.+)", line (\d+)(?:, in (.+))?')
PAGE_FRAME = re.compile(r"(?:([^\s()]{1,80}) \()?(hyperdesk\.html|assets/[\w.-]{1,80}\.js):(\d+):\d+")


def repo_frame(line: str) -> str:
    """'file:line in function' if a logged stack line names a file of this repo (its path from the repo's top), else
    '': the standard library, an installed package and "<frozen codecs>" hold no code a task here can change."""
    if m := FRAME.match(line):
        name, n, fn = m.groups()
        if not Path(name).is_relative_to(ROOT):
            return ""
        name = Path(name).relative_to(ROOT).as_posix()
    elif m := PAGE_FRAME.search(line):
        fn, name, n = m.groups()
    else:
        return ""
    return f"{name}:{n}" + (f" in {fn}" if fn else "")


def search_terms(task: str) -> list[str]:
    """Identifier-like words of the task, plus a 4-letter stem of long ones ('authentication' also gives 'auth').
    What names code outright goes first, so a sentence cannot use up the 12 slots: the file and function of each stack
    frame the task quotes (this repo's before the standard library's, innermost first), then failing test ids. The
    fixed text of a self-check task is skipped: it names no code, and "agent", "unit" and "test" match everywhere."""
    for said in (SELF_FIX, OLD_FIX, FIX_IT, "Traceback (most recent call last):"):
        task = task.replace(said, "")
    frames, prose = [], []  # frames: (not ours, file, function)
    for line in task.splitlines():
        if m := FRAME.match(line):  # a Python traceback ends at its innermost frame; its path's folders name nothing
            frames.insert(0, (not repo_frame(line), m[1], m[3] or ""))
            continue
        if m := PAGE_FRAME.search(line):  # the page's stack starts there
            frames.append((False, m[2], m[1] or ""))
        prose.append(line)
    named = [x for _, file, fn in sorted(frames, key=lambda f: f[0]) if "<" not in file  # no "<frozen codecs>",
             for x in (Path(file).stem, fn.rpartition(".")[2])
             if "<" not in x and not x.startswith("__")]  # "<module>" or "__init__": they name no one place
    named += [x for test in re.findall(r"^(?:FAIL|ERROR): (\w+) \((\w+)", task, re.M) for x in test]  # test, module
    ident = lambda text: re.findall(r"[a-z_][a-z0-9_]{3,}", text.lower())  # noqa: E731
    words = [w for w in ident("\n".join(prose)) if w not in STOPWORDS]
    # ponytail: prefix stemming; have the local model suggest terms if real tasks show this is too blunt.
    return list(dict.fromkeys(ident(" ".join(named)) + words + [w[:4] for w in words if len(w) >= 7]))[:12]


def test_command(repo: Path) -> list[str]:
    # ponytail: Python unittest only; add a per-repo override once a non-Python repo is a target.
    # -t . only for a tests package: a plain tests folder (Agent OS's own) is "not importable" under it
    cmd = [sys.executable, "-m", "unittest", "discover", *(["-t", "."] if (repo / "tests" / "__init__.py").is_file() else [])]
    return cmd + ["-s", "tests"] if (repo / "tests").is_dir() else cmd


def run_tests(repo: Path, cmd: list[str], timeout: float = 600) -> tuple[int, str]:
    """The repo's own tests: no paid keys, no .pyc litter. Returns (exit code, stdout and stderr interleaved)."""
    # the child writes UTF-8 and is read as UTF-8: with the locale codec on both ends a test that printed an arrow
    # crashed, and under HyperDesk (which sets PYTHONIOENCODING itself) the output came back garbled (2026-11-11)
    env = {k: v for k, v in os.environ.items() if k not in PAID_KEYS} | {"PYTHONDONTWRITEBYTECODE": "1",
                                                                         "PYTHONIOENCODING": "utf-8"}
    try:  # run_tree: a hung test's own children die with it, so the timeout holds
        p = run_tree(cmd, timeout, cwd=repo, env=env, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                     errors="replace")
    except subprocess.TimeoutExpired:
        return 124, f"tests timed out after {timeout:.0f}s"
    except OSError as e:
        return 127, str(e)
    if p.returncode == 5 and cmd[1:3] == ["-m", "unittest"]:  # Python 3.12: no test ran. Nothing failed, so a repo
        return 0, f"{p.stdout.strip()}\n(no tests ran: counted as passing)"  # without tests is not "tests fail"
    return p.returncode, p.stdout.strip()


def graph_facts(repo: Path, terms: list[str], budget: int) -> tuple[str, str]:
    """Graphify's code graph around the terms, EXTRACTED edges only. Returns (facts, provenance note)."""
    exe = find_tool("graphify")
    if not exe:
        return "", "Graphify not installed, skipped"
    # graphify-out/ is written into the repo; hide it from git without touching the repo's own .gitignore.
    code, path = run(["git", "-C", str(repo), "rev-parse", "--git-path", "info/exclude"])
    if code == 0:
        exclude = repo / path
        text = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
        if "graphify-out/" not in text.splitlines():
            exclude.parent.mkdir(parents=True, exist_ok=True)
            exclude.write_text(text + ("\n" if text and not text.endswith("\n") else "") + "graphify-out/\n",
                               encoding="utf-8")
    code, out = run([exe, "update", "."], timeout=300, cwd=repo)  # code only: AST parse, no LLM
    if code != 0:
        return "", f"graphify update failed: {first_line(out)}"
    _, out = run([exe, "query", " ".join(terms), "--budget", str(budget)], timeout=60, cwd=repo)
    lines = out.splitlines()
    facts = [l for l in lines if l.startswith("NODE ") or (l.startswith("EDGE ") and "[EXTRACTED" in l)]
    dropped = sum(l.startswith("EDGE ") for l in lines) - sum(l.startswith("EDGE ") for l in facts)
    return "\n".join(facts), f"graphify query {' '.join(terms)!r}, EXTRACTED edges only ({dropped} others dropped)"


def build_context(repo: Path, task: str, test_cmd: list[str], budget: int = 4000,
                  tests: tuple[int, str] | None = None) -> tuple[str, int]:
    """Evidence for an agent prompt, each section citing its source. Returns (text, exit code of the tests).
    tests: (exit code, output) of a run already made (run_task's baseline in the worktree), else they run here."""
    terms = search_terms(task)

    def git(*args: str) -> tuple[int, str]:
        return run(["git", "-C", str(repo), *args], timeout=60)

    tests_code, tests_out = tests or run_tests(repo, test_cmd)
    # Graph first: it hides graphify-out/ from git, so git status below stays clean.
    facts, graph_note = graph_facts(repo, terms, budget // 3) if terms else ("", "no search terms")
    state = []
    for args in (["status", "--short", "--branch"], ["log", "--oneline", "-5"], ["diff", "HEAD"]):
        code, out = git(*args)
        if code == 0 and out:
            state.append(f"$ git {' '.join(args)}\n{out}")
    files = git("ls-files")[1].splitlines()
    likely = [f for f in files if any(t in f.lower() for t in terms)]
    code, out = git("grep", "-n", "-I", "-i", "-F", *[x for t in terms for x in ("-e", t)]) if terms else (1, "")
    hits = out.splitlines() if code == 0 else []
    per_file = collections.Counter(h.split(":", 1)[0] for h in hits)
    hits.sort(key=lambda h: -per_file[h.split(":", 1)[0]])  # stable: line order kept within a file
    sections = [  # (title, source, text, keep the end instead of the start when cut)
        ("Tests", f"{' '.join(test_cmd[1:])}, exit {tests_code}", tests_out if tests_code else "all pass", True),
        ("Git state", "git status, log, diff", "\n\n".join(state), False),
        ("Likely files", "git ls-files matching the search terms", "\n".join(likely), False),
        ("Code graph", graph_note, facts, False),
        ("Text search", "git grep -i, files with most hits first", "\n".join(h[:200] for h in hits), False),
    ]
    # ponytail: 4 chars per token, close enough for a budget; each section gets at most a third of it.
    room, cap, parts = budget * 4, budget * 4 // 3, []
    for title, source, text, tail in sections:
        n = min(len(text), cap, max(room, 0))
        cut = text if n == len(text) else ("[...]\n" + text[len(text) - n:] if tail else text[:n] + "\n[...]")
        parts.append(f"## {title}\nsource: {source}\n{cut or '(none)'}")
        room -= n
    return f"# Context for: {task}\nsearch terms: {', '.join(terms) or '(none)'}\n\n" + "\n\n".join(parts), tests_code


# Each check returns (status, detail, fix). WARN = a tier is missing or degraded. FAIL = broken or unsafe.

def check_python():
    return PASS, sys.version.split()[0], ""


def check_git():
    code, out = run(["git", "--version"])
    return (PASS, first_line(out), "") if code == 0 else (FAIL, "not found", "Install Git for Windows.")


def check_ollama(cfg: dict):
    url = cfg["ollama"]["url"]
    try:
        version = get_json(f"{url}/api/version")["version"]
        have = {m["name"].removesuffix(":latest") for m in get_json(f"{url}/api/tags")["models"]}
    except (OSError, ValueError, KeyError):
        return (WARN, f"not running (no answer at {url})", "Press Start it, or open Ollama from the Start menu. Until then the "
                "AI on this PC can't answer.")
    missing = [a for a in cfg["ollama"]["aliases"] if a not in have]
    if missing and "share" in cfg:  # the shared build has no modelfiles folder: its installer makes the aliases
        return WARN, f"running, but a model is missing: {', '.join(missing)}", "Run Install.cmd from the HyperDesk OS zip again: it brings it back."
    if missing:  # an alias is built from its Modelfile, whose base model is local: `ollama pull` cannot bring it back
        files = ROOT.parent / "modelfiles"
        return (WARN, f"running, but these models are missing: {', '.join(missing)}", "  then  ".join(
            f"ollama create {x} -f {files / f'{x}.Modelfile'}" if (files / f"{x}.Modelfile").is_file()
            else f"no {x}.Modelfile in {files}: write one, or take {x} out of config.toml [ollama] aliases" for x in missing))
    return PASS, f"running (Ollama {version}) with {', '.join(cfg['ollama']['aliases'])}", ""


def check_ollama_bind(cfg: dict):
    return check_bind(urllib.parse.urlsplit(cfg["ollama"]["url"]).port,
                      "In Windows search, open \"Edit environment variables for your account\", add OLLAMA_HOST with the value "
                      "127.0.0.1:11434, then quit Ollama and start it again.")


def check_bind(port: int, fix: str):
    """FAIL if the port answers on any non-loopback IPv4 address of this machine."""
    try:
        ips = {i[4][0] for i in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)}
    except OSError:
        ips = set()
    exposed = []
    for ip in sorted(ip for ip in ips if not ip.startswith("127.")):
        try:
            socket.create_connection((ip, port), timeout=0.5).close()
            exposed.append(ip)
        except OSError:
            pass
    if exposed:
        return FAIL, f"other devices on your network can reach it (port {port} on {', '.join(exposed)})", fix
    return PASS, f"only this PC can reach it (port {port})", ""


def check_gpu(cfg: dict):
    code, out = run(["nvidia-smi", "--query-gpu=name,memory.total,memory.used", "--format=csv,noheader,nounits"])
    try:
        name, total, used = [x.strip() for x in first_line(out).split(",")]
        detail = f"{name}, {(int(total) - int(used)) / 1024:.1f} of {int(total) / 1024:.0f} GB free"
    except ValueError:
        if "share" in cfg:  # a friend's PC may have no NVIDIA card: Ollama runs anyway, as local_unavailable allows
            return PASS, "no NVIDIA card found: the AI works without one, only slower", ""
        return WARN, "the graphics card gives no reading", "The AI on this PC needs the NVIDIA driver: install it again from nvidia.com."
    game = game_running(cfg)
    if game:  # nothing for anyone to do, so no warning: both at once overflow VRAM, and the AI waits by itself
        return PASS, f"game running ({game}): the AI on this PC waits until you close it", ""
    return PASS, detail, ""


def check_game_guard(cfg: dict):
    """bin\\_guard.cmd (Ben's) is the only game check the ai-*.cmd launchers have: it must name every config.toml game."""
    guard = ROOT.parent / "bin" / "_guard.cmd"
    if not guard.is_file():
        return WARN, "bin\\_guard.cmd not found", "The ai-*.cmd launchers would load a model during a game."
    line = next((x.lower() for x in guard.read_text(errors="replace").splitlines() if "findstr" in x.lower()), "")
    if miss := [g for g in cfg["gpu"]["games"] if g.lower() not in line]:  # its findstr line, not a comment
        return (WARN, f"bin\\_guard.cmd does not warn for {', '.join(miss)}",
                f"Add {' '.join(miss)} to the findstr list in {guard} (bin is yours; Agent OS leaves it alone).")
    return PASS, "bin\\_guard.cmd warns for the same games as config.toml", ""


def check_disk():
    free_gb = shutil.disk_usage(ROOT).free / 2**30
    if free_gb < 20:
        return WARN, f"{free_gb:.0f} GB free on {ROOT.anchor}", "Free up some space on this drive: HyperDesk slows down or stops when it is full."
    return PASS, f"{free_gb:.0f} GB free on {ROOT.anchor}", ""


def check_claude():
    code, out = run(["claude", "--version"])
    if code != 0:
        return WARN, "not installed", "agent-os install   then press Sign in"
    version = first_line(out)
    code, out = run(["claude", "auth", "status"])
    try:
        method = json.loads(out).get("authMethod", "unknown")
    except (ValueError, AttributeError):
        method = "unknown"
    if code != 0:
        return WARN, f"{version}, not signed in", "Press Sign in (or run `claude` once) and use your Claude account."
    if method not in ("claude.ai", "oauth_token"):
        return WARN, f"{version}, signed in via {method}", "It would not use your Claude plan. Run `claude auth login` and pick your Claude account."
    return PASS, f"signed in with your Claude plan ({version})", ""


def check_codex():
    code, out = run(["codex", "--version"])
    if code != 0:
        return WARN, "not installed", "agent-os install   then press Sign in"
    version = first_line(out)
    code, out = run(["codex", "login", "status"])
    if code != 0 or "not logged in" in out.lower():
        return WARN, f"{version}, not signed in", "Press Sign in (or run `codex.cmd login`) and use your ChatGPT account."
    if "chatgpt" not in out.lower():
        return WARN, f"{version}, signed in with an API key", "It would bill your API key instead of your ChatGPT plan. Run `codex.cmd login` and choose ChatGPT."
    return PASS, f"signed in with your ChatGPT plan ({version})", ""


def check_api_keys():
    found = [k for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "CODEX_API_KEY") if os.environ.get(k)]
    if found:
        return (WARN, f"Windows holds {', '.join(found)} (values hidden)",
                "Claude and ChatGPT can bill these keys instead of using your plan. To stop that, open \"Edit environment variables "
                "for your account\" in Windows search and delete them.")
    return PASS, "none that could bill you in the background", ""


def check_graphify():
    code, out = run(["graphify", "--version"])
    return (PASS, first_line(out), "") if code == 0 else (WARN, "not installed (optional)", "agent-os install")


def check_browser():
    package = ROOT.parent / "tools" / "node" / "node_modules" / "@playwright" / "mcp" / "package.json"
    if not package.is_file():
        return WARN, "not installed, so research uses plain web search (Playwright MCP)", "agent-os install"
    edge = Path(os.path.expandvars(r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"))
    version = json.loads(package.read_text(encoding="utf-8"))["version"]
    if not edge.is_file():
        return WARN, f"Playwright MCP {version}, but Edge was not found", "The research browser uses the installed Edge."
    return PASS, f"Playwright MCP {version} on Edge, fresh profile each run", ""


def voice_python() -> str:
    """Open WebUI's own Python, which already ships faster-whisper: local speech-to-text without another install.
    A PC without Open WebUI uses the small venv silvades\\install.ps1 makes (state\\voice-venv, faster-whisper only)."""
    own = ROOT / "state" / "voice-venv" / "Scripts" / "python.exe"
    if own.is_file():
        return str(own)
    code, out = run(["uv", "tool", "dir"], 30)
    exe = Path(out.strip()) / "open-webui" / "Scripts" / "python.exe" if code == 0 and out else None
    return str(exe) if exe and exe.is_file() else ""


def check_voice():
    python = voice_python()
    if not python:
        return WARN, "the part that turns speech into text is missing", "It comes with Open WebUI: uv tool install open-webui"
    code, out = run([python, "-c", "import faster_whisper; print(faster_whisper.__version__)"], 60)
    if code != 0:
        return WARN, "the part that turns speech into text does not start", "It comes with Open WebUI. Install that again: uv tool install open-webui --force"
    return PASS, f"works on this PC (faster-whisper {first_line(out)})", ""


def check_state_db(db: Path | None = None):
    db = db or ROOT / "state" / "agent_os.db"
    if not db.exists():
        return PASS, "not created yet", ""
    try:
        with contextlib.closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as con:
            result = con.execute("PRAGMA integrity_check").fetchone()[0]
    except sqlite3.Error as e:
        result = str(e)
    if result != "ok":
        return (FAIL, f"integrity_check: {result}", 'Home Base, "Use the last good copy": it puts back the copy the daily '
                f"update made and keeps the damaged {db.name} beside it.")
    return PASS, "integrity ok", ""


def backup_ledger() -> str:
    """Copy the ledger to state\\agent_os.backup.db, once per update run: it holds every conversation and had no copy
    (2026-11-11). Only a ledger that passes its check is copied, through a temp name, so the copy is never a damaged
    or half-written one. Returns '' when copied, else why not."""
    db = ROOT / "state" / "agent_os.db"
    if not db.exists():
        return "no ledger yet"
    if (check := check_state_db(db))[0] != PASS:
        return check[1]
    tmp = db.with_name("agent_os.backup.db.tmp")
    try:
        tmp.unlink(missing_ok=True)  # a killed run's: sqlite would otherwise open it as a database
        with contextlib.closing(sqlite3.connect(db)) as src, contextlib.closing(sqlite3.connect(tmp)) as dst:
            src.backup(dst)  # sqlite's own copy: consistent even while HyperDesk writes
        os.replace(tmp, db.with_name("agent_os.backup.db"))
    except (sqlite3.Error, OSError) as e:
        return str(e)
    return ""


def restore_ledger() -> str:
    """Home Base's "Use the last good copy": move a damaged ledger aside (renamed, never deleted) and put the daily
    copy in its place. Returns what happened, for Ben."""
    db = ROOT / "state" / "agent_os.db"
    copy = db.with_name("agent_os.backup.db")
    if db.exists() and check_state_db(db)[0] == PASS:
        return "The ledger is not damaged. Nothing was changed."
    if not copy.is_file() or check_state_db(copy)[0] != PASS:
        return f"There is no good copy to use ({copy} is made by the daily update). Nothing was changed."
    aside = db.with_name(f"agent_os.damaged-{time.strftime('%Y%m%d-%H%M%S')}.db")
    kept = ""
    try:
        for tail in ("", "-journal", "-wal", "-shm"):  # its journal goes with it: sqlite would replay it into the copy
            if (old := db.with_name(db.name + tail)).exists():
                os.rename(old, aside.with_name(aside.name + tail))
                kept = f" The damaged one is kept as {aside.name}."
        shutil.copyfile(copy, db)
    except OSError as e:
        return f"The ledger could not be replaced ({e}). Close HyperDesk and try again.{kept}"
    made = time.strftime("%Y-%m-%d %H:%M", time.localtime(copy.stat().st_mtime))
    return f"The ledger is now the copy from {made}.{kept}"


def opencode_version() -> str:
    """What `opencode --version` prints ('' when it does not run): zero tokens."""
    code, out = run(["opencode", "--version"], 60)
    return first_line(out).strip() if code == 0 else ""


def check_opencode():
    if version := opencode_version():
        return PASS, version, ""
    return WARN, "opencode does not run, so self-repair (Fix, Improve HyperDesk) can't work", "agent-os install"


def check_repair_models(cfg: dict):
    """The two models a no-paid repair loads: opencode's implementer and the local reviewer."""
    need = [LOCAL_AGENT.removeprefix("local:"), "code"]
    try:
        have = {m["name"].removesuffix(":latest") for m in get_json(cfg["ollama"]["url"] + "/api/tags")["models"]}
    except (OSError, ValueError, KeyError, TypeError):
        return PASS, "not checked: Ollama is not answering (see ollama)", ""
    if missing := [m for m in need if m not in have]:
        files = ROOT.parent / "modelfiles"
        return (WARN, f"Ollama lacks {' and '.join(missing)}: a repair without paid AI cannot run on this PC",
                "  then  ".join(f"ollama create {x} -f {files / f'{x}.Modelfile'}" for x in missing))
    return PASS, f"{' and '.join(need)} are in Ollama", ""


PIP_NAMES = {"PIL": "pillow"}  # ponytail: pip's name is the module's unless listed here; add a pair when one differs


def helper_scripts(cfg: dict) -> list[Path]:
    """The scripts HyperDesk starts under the console Python (hyperdesk.pyw and pricing.py: PY, the python.exe beside
    the Python that runs this): the workspace tools that exist, and Ben's pricing helpers where pricing.py is."""
    work = ROOT.parent / "workspace"
    scripts = [p for p in (work / "site-monitor" / "sitemon.py", work / "lead-finder" / "leads.py",
                           work / "silvades-analytics" / "sda.py") if p.is_file()]
    if "share" not in cfg and (ROOT / "pricing.py").is_file():  # by name, as hyperdesk.pyw does: never shipped
        scripts += getattr(importlib.import_module("pricing"), "HELPERS", ())
    return scripts


def missing_modules(script: Path, folders: tuple = ()) -> list[str]:
    """Third-party modules the script imports that this Python cannot find. Not counted: the standard library, modules
    beside the script or in `folders`, and an import inside a try that catches ImportError (the script copes)."""
    tree = ast.parse(script.read_text(encoding="utf-8-sig", errors="replace"))
    caught = lambda t: t is None or any(  # noqa: E731
        getattr(n, "id", "") in ("ImportError", "ModuleNotFoundError", "Exception", "BaseException")
        for n in (t.elts if isinstance(t, ast.Tuple) else [t]))
    optional = {id(n) for t in ast.walk(tree) if isinstance(t, ast.Try) and any(caught(h.type) for h in t.handlers)
                for part in t.body for n in ast.walk(part)}
    names = []
    for node in ast.walk(tree):
        if id(node) in optional:
            continue
        if isinstance(node, ast.Import):
            names += [x.name for x in node.names]
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
            names.append(node.module)

    def found(top: str) -> bool:
        if top in sys.stdlib_module_names or any((d / f"{top}.py").exists() or (d / top).is_dir()
                                                 for d in (script.parent, *folders)):
            return True
        try:  # the top-level name only: asking for a.b would import a, and nothing of theirs runs here
            return importlib.util.find_spec(top) is not None
        except ValueError:  # already loaded without a spec: it is there
            return True
    return [top for top in dict.fromkeys(n.split(".")[0] for n in names) if not found(top)]


def check_helpers(cfg: dict):
    """Pillow was missing for a spawned script from 2026-10-21 to 11-10 and nothing noticed: the script failed on a
    click, in a child process. Looked up in this process, which is the same install the helpers run under.
    ponytail: sitemon.py and leads.py put silvades-analytics on sys.path to import sda and sync, so a module in any
    helper's folder counts as local; a script that adds some other folder would be reported wrongly."""
    python, lacks = Path(sys.executable).with_name("python.exe"), {}
    scripts = helper_scripts(cfg)
    folders = tuple(dict.fromkeys(s.parent for s in scripts))
    for script in scripts:
        try:
            if missing := missing_modules(script, folders):
                lacks[script.name] = missing
        except (OSError, SyntaxError) as e:  # a helper folder that moved, or a script that cannot start
            return WARN, f"{script.name} cannot be read: {e}", "Put the script back where HyperDesk starts it."
    if lacks:
        packages = dict.fromkeys(PIP_NAMES.get(m, m) for mods in lacks.values() for m in mods)
        return (WARN, "; ".join(f"{name} needs {', '.join(mods)}" for name, mods in lacks.items()),
                f'"{python}" -m pip install {" ".join(packages)}   in a normal Windows terminal, not a Claude session '
                "(an install made there lands in that app's private copy of AppData)")
    return PASS, f"{len(scripts)} helper script(s): every package they import is installed", ""


def check_source():
    """A syntax error in hyperdesk.pyw makes its shortcut do nothing at all, with no message: Python compiles the whole
    file before its first line (the crash hook) runs, and pythonw has nowhere to say so."""
    files = sorted(p for kind in ("*.py", "*.pyw") for p in ROOT.glob(kind))
    for p in files:
        try:
            compile(p.read_bytes(), p.name, "exec", dont_inherit=True)
        except (SyntaxError, ValueError, OSError) as e:
            return (FAIL, f"{p.name} line {getattr(e, 'lineno', None) or '?'}: {getattr(e, 'msg', None) or e}",
                    "That file cannot start. Put back its last good version (Home Base: Undo last update).")
    return PASS, f"all {len(files)} program files can start", ""


def left_over(name: str) -> bool:
    """ROOT/.git/<name> is over 15 minutes old: longer than a tested merge (92 s suite) or any commit takes."""
    try:
        return time.time() - (ROOT / ".git" / name).stat().st_mtime > 900
    except OSError:
        return False


def check_git_state():
    """An update that stopped halfway (a kill during Apply update's tested merge, or during a commit) leaves these
    behind, and each one blocks every checkpoint, so Fix, Apply and Undo all refuse."""
    git = ROOT / ".git"
    if not git.is_dir():
        return PASS, "no git folder here", ""

    if left := [n for n in ("MERGE_HEAD", "REVERT_HEAD", "index.lock") if left_over(n)]:
        return (FAIL, f"an update stopped halfway: {', '.join(left)} in .git, over 15 minutes old",
                'Press "Put it back". Until then HyperDesk can\'t fix, apply or undo a change.')
    return PASS, "no half-applied update", ""


def check_daily_update():
    log = ROOT / "logs" / "update.txt"
    try:
        with open(log, encoding="utf-8", errors="replace") as f:
            at = re.search(r"\d{4}-\d{2}-\d{2}( \d{2}:\d{2})?", f.readline())
        days = (datetime.date.today() - datetime.date.fromisoformat(at[0][:10])).days
    except (OSError, TypeError, ValueError):
        at = None
    fix = f'Press Update tools. If this comes back, look at "{UPDATE_TASK}" in Windows Task Scheduler: it should run every day.'
    if not at:
        return WARN, "never run", fix
    return (WARN, f"the last update ran {days} days ago ({at[0]})", fix) if days > 2 else (PASS, f"last run {at[0]}", "")


def check_self_repair():
    """What the last Test self-repair (smoke --no-paid) proved about the no-paid chain. No call is made here."""
    fix = "Press Test it: a few minutes, only free AI and the AI on this PC."
    try:
        last = json.loads((ROOT / "state" / "selfrepair.json").read_text(encoding="utf-8"))
        at, tested, steps = str(last["at"]), str(last["opencode"]), dict(last["steps"])
    except (OSError, ValueError, KeyError, TypeError):
        return WARN, "never tested", fix
    if bad := [f"{name} {text}" for name, text in steps.items() if not str(text).startswith(PASS)]:
        if any("VRAM free" in b for b in bad):  # the local step skipped: the cure is free memory, not another click
            fix = "Close apps that use the graphics card (DaVinci Resolve, Bambu Studio, a game). " + fix
        return WARN, f"tested {at}: {'; '.join(bad)}"[:400], fix
    if (now_ := opencode_version()) != tested:  # an update kept without its headless check shows here
        return WARN, f"tested {at} with opencode {tested or '?'}; {now_ or 'none'} is installed now", fix
    return PASS, f"all four steps passed {at} (opencode {tested})", ""


def desk_port() -> int:
    """HyperDesk's port: 8765, or the free one it took instead (its state file names it)."""
    try:
        return int(json.loads((ROOT / "state" / "hyperdesk.json").read_text(encoding="utf-8"))["port"])
    except (OSError, ValueError, KeyError, TypeError):
        return 8765


def doctor_checks(cfg: dict) -> list[tuple[str, str, str, str]]:
    """Every check as (name, status, detail, fix). Shared by `doctor` and the home base app."""
    report = "send logs\\doctor.txt to " + ("benjaminhoffman@silvades.com" if "share" in cfg else "Claude")
    checks = [
        ("python", check_python),
        ("git", check_git),
        ("ollama", lambda: check_ollama(cfg)),
        ("ollama-bind", lambda: check_ollama_bind(cfg)),
        # Plain `omniroute` binds 0.0.0.0 with the public secrets from its package .env.
        ("omni-bind", lambda: check_bind(20128, "Stop OmniRoute. Start it only with omniroute-local.cmd (127.0.0.1).")),
        ("gpu", lambda: check_gpu(cfg)),
        ("game-guard", lambda: check_game_guard(cfg)),
        ("disk", check_disk),
        ("claude", check_claude),
        ("codex", check_codex),
        ("api-keys", check_api_keys),
        ("graphify", check_graphify),
        ("browser", check_browser),
        ("voice", check_voice),
        ("free", lambda: (WARN, why, "Optional: it answers for free when Claude is at its limit.") if (
            why := free_unavailable(cfg)) else (PASS, f"{cfg['free']['model']} at {cfg['free']['url']}", "")),
        ("state-db", check_state_db),
        ("desk-bind", lambda: check_bind(desk_port(), f"Close HyperDesk and {report}: it must bind 127.0.0.1.")),
        # 2026-11-11: what self-repair without paid AI and the daily work depend on, none of it checked until now
        ("opencode", check_opencode),
        ("repair-models", lambda: check_repair_models(cfg)),
        ("helpers", lambda: check_helpers(cfg)),
        ("source", check_source),
        ("git-state", check_git_state),
        ("daily-update", check_daily_update),
        ("self-repair", check_self_repair),
    ]
    if "share" in cfg:  # a friend's PC has no git, cloud agents, OmniRoute, Ben's bin or Open WebUI: these only alarm
        checks = [c for c in checks if c[0] not in {"git", "omni-bind", "game-guard", "claude", "codex", "api-keys",
                                                   "graphify", "browser", "voice", "free", "opencode", "repair-models",
                                                   "helpers", "git-state", "daily-update", "self-repair"}]  # nor updates or repair
    results = []
    for name, check in checks:
        try:
            results.append((name, *check()))
        except Exception as e:  # a doctor that crashes on one check hides the other ten
            results.append((name, FAIL, f"the check itself failed: {e!r}", report[0].upper() + report[1:] + "."))
    return results


def write_doctor(results: list[tuple[str, str, str, str]]) -> Path:
    """logs\\doctor.txt from doctor_checks' results: `doctor` and HyperDesk's Health both leave the report there."""
    lines = [f"Agent OS doctor  {time.strftime('%Y-%m-%d %H:%M:%S')}"]
    for name, status, detail, fix in results:
        lines.append(f"{status}  {name:<13} {detail}")
        if fix:
            lines.append(f"      fix: {fix}")
    write_atomic(log := ROOT / "logs" / "doctor.txt", "\n".join(lines) + "\n")
    return log


def doctor(cfg: dict) -> int:
    results = doctor_checks(cfg)
    print(write_doctor(results).read_text(encoding="utf-8"), end="")
    return 1 if any(r[1] == FAIL for r in results) else 0


def npm_cmd() -> str:
    npm = ROOT.parent / "tools" / "node" / "npm.cmd"  # full path: bare `npm` breaks from other folders (RUNBOOK)
    return str(npm) if npm.is_file() else "npm"


def install_steps(cutoff: str) -> list[dict]:
    npm = npm_cmd()
    return [
        {"tool": "claude", "component": "Claude Code CLI", "source": "winget Anthropic.ClaudeCode",
         "cmd": ["winget", "install", "--id", "Anthropic.ClaudeCode", "-e", "--scope", "user", "--silent",
                 "--accept-package-agreements", "--accept-source-agreements", "--disable-interactivity"],
         "uninstall": "winget uninstall Anthropic.ClaudeCode", "reason": "cloud agent",
         "if_failed": "No-admin alternative from Anthropic, in PowerShell: irm https://claude.ai/install.ps1 | iex"},
        {"tool": "codex", "component": "Codex CLI", "source": "npm @openai/codex",
         "cmd": [npm, "install", "-g", "@openai/codex", "--before", cutoff],
         "uninstall": f"{npm} uninstall -g @openai/codex", "reason": "cloud agent and independent reviewer"},
        {"tool": "graphify", "component": "Graphify", "source": "PyPI graphifyy via uv",
         "cmd": ["uv", "tool", "install", "graphifyy", "--exclude-newer", cutoff],
         "uninstall": "uv tool uninstall graphifyy", "reason": "code-only structural graph for context"},
        # Added 2026-10-05 at Ben's request. Start it only through bin\omniroute-local.cmd (loopback, auth on), and
        # never connect a Claude or Codex subscription login to it.
        {"tool": "omniroute", "component": "OmniRoute", "source": "npm omniroute",
         "cmd": [npm, "install", "-g", "omniroute", "--before", cutoff],
         "uninstall": f"{npm} uninstall -g omniroute", "reason": "API gateway in front of Ollama (Ben's request)"},
        # Added 2026-10-05 at Ben's request: the research agent's browser. Drives the installed Edge in a fresh,
        # empty profile (--isolated), so it never sees Ben's sign-ins; no browser download.
        {"tool": "playwright-mcp", "component": "Playwright MCP", "source": "npm @playwright/mcp",
         "cmd": [npm, "install", "-g", "@playwright/mcp", "--before", cutoff],
         "uninstall": f"{npm} uninstall -g @playwright/mcp", "reason": "browser for the research agent (Ben's request)"},
        # Added 2026-10-06 at Ben's request: a coding agent that runs on the free cloud tier (OmniRoute) or local
        # models, so fixes need not spend the Claude/Codex cap.
        {"tool": "opencode", "component": "opencode", "source": "npm opencode-ai",
         "cmd": [npm, "install", "-g", "opencode-ai", "--before", cutoff],
         "uninstall": f"{npm} uninstall -g opencode-ai", "reason": "free-tier coding agent (Ben's request)"},
    ]


def read_manifest(path: Path) -> list:
    """install-manifest.json as a list; [] when there is none. One that cannot be read (cut in half by a kill) also
    counts as empty, so an update still runs; its bytes are kept beside it once, as install-manifest.broken.json."""
    try:
        if isinstance(manifest := json.loads(path.read_text(encoding="utf-8")), list):
            return manifest
    except FileNotFoundError:
        return []
    except (OSError, ValueError):
        pass
    with contextlib.suppress(OSError):
        if not (broken := path.with_name("install-manifest.broken.json")).exists():
            shutil.copyfile(path, broken)
    return []


def install() -> int:
    """Install the approved tools that are missing. User scope only; records each one in install-manifest.json."""
    # ponytail: fixed 7-day cooldown on npm/PyPI releases (supply-chain hygiene); move to config.toml if it ever needs tuning.
    cutoff = (datetime.date.today() - datetime.timedelta(days=7)).isoformat()
    manifest_path = ROOT / "install-manifest.json"
    manifest = read_manifest(manifest_path)
    env = dict(os.environ)
    if (ROOT.parent / ".uv-cache").is_dir():
        env["UV_CACHE_DIR"] = str(ROOT.parent / ".uv-cache")  # keep downloads off C:, same as the September setup
    lines: list[str] = []
    failed = False

    def say(text: str) -> None:
        print(text, flush=True)
        lines.append(text)

    say(f"Agent OS install  {time.strftime('%Y-%m-%d %H:%M:%S')}  (npm/PyPI releases up to {cutoff})")
    for step in install_steps(cutoff):
        name = step["component"]
        have = find_tool(step["tool"])
        if have:
            say(f"SKIP  {name}: already installed at {have}")
            continue
        # If our lookup misses (winget is a Windows app alias), hand the bare name to the OS to resolve.
        installer = step["cmd"][0] if os.path.isabs(step["cmd"][0]) else (find_tool(step["cmd"][0]) or step["cmd"][0])
        say(f"RUN   {' '.join(step['cmd'])}")
        try:
            code = subprocess.run([installer, *step["cmd"][1:]], env=env, timeout=1800, stdin=subprocess.DEVNULL).returncode
        except (subprocess.TimeoutExpired, OSError) as e:
            code = 127 if isinstance(e, FileNotFoundError) else 124
            say(f"      {e}")
        path = find_tool(step["tool"])
        if code != 0 or not path:
            say(f"FAIL  {name}: exit code {code}" + ("" if path else f", `{step['tool']}` not found afterwards"))
            if "if_failed" in step:
                say(f"      {step['if_failed']}")
            failed = True
            continue
        version = first_line(run([step["tool"], "--version"])[1]) or "unknown"
        manifest.append({"component": name, "version": version, "source": step["source"], "location": path,
                         "command": " ".join(step["cmd"]), "reason": step["reason"],
                         "date": time.strftime("%Y-%m-%d"), "uninstall": step["uninstall"]})
        write_atomic(manifest_path, json.dumps(manifest, indent=2) + "\n")
        say(f"OK    {name}: {version} at {path}")
    say("")
    say("Next, in a NEW terminal (sign-in is yours to do; nothing here touches credentials):")
    say("  1. claude         sign in through the browser prompt, then type /exit")
    # codex.cmd, not codex: PowerShell would pick npm's codex.ps1 shim, which the execution policy blocks.
    say("  2. codex.cmd login   choose ChatGPT. If Codex offers a sandbox setup that needs administrator rights, decline it")
    say("  3. agent-os doctor")
    (ROOT / "logs").mkdir(exist_ok=True)
    (ROOT / "logs" / "install.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 1 if failed else 0


SMOKE_PROMPT = "Reply with JSON only. Put the single word READY in the answer field."
SMOKE_SCHEMA = {"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"],
                "additionalProperties": False}
SMOKE_TOOLS = [{"type": "function", "function": {
    "name": "get_time", "description": "Get the current time in a timezone",
    "parameters": {"type": "object", "properties": {"zone": {"type": "string"}}, "required": ["zone"]}}}]


REVIEW_SAMPLE = ("Review this change. Verdict approve or request_changes.\n\nTask: say hello with a comma.\n\nDiff:\n"
                 '--- a/hello.py\n+++ b/hello.py\n@@ -1 +1 @@\n-print("hello world")\n+print("hello, world")\n\n'
                 "Test output (exit 0):\nOK")


def selftest(cfg: dict) -> int:
    """Test self-repair (`smoke --no-paid`): each link of the chain a Fix runs on, once, with no Claude, Codex or
    Gemini call: a free-tier answer, opencode on the free tier, opencode on this PC's model, a review by local `code`.
    Until 2026-11-11 that chain had never run on this PC. A link that cannot run now (OmniRoute off, a game, opencode
    missing, a vendor limit) is a WARN that says why; only a link that ran and failed is a FAIL. Writes
    logs\\selftest.txt and state\\selfrepair.json, which doctor's self-repair check reads."""
    lines, steps = [f"Agent OS self-repair test  {now()}  (free tier and this PC only)"], {}
    print(lines[0], flush=True)

    def step(name: str, r: dict | None, skipped: str = "", ok=None) -> None:
        # an opencode step is judged by r["ok"]: it answered in the event format ask_opencode reads
        if not skipped and not r["ok"] and (re.search("tier unavailable|stopped: game running", r["error"])
                                            or LIMIT_ERROR.search(r["error"])):
            skipped = r["error"]  # nothing could run it: this PC or the vendor's limit, not a broken link
        try:
            good = not skipped and r["ok"] and (ok is None or ok(r["data"]))
        except (KeyError, TypeError, AttributeError):
            good = False
        steps[name] = (f"WARN: skipped, {skipped[:200]}" if skipped else f"PASS: {r['seconds']}s" if good else
                       f"FAIL: {(r['error'] or 'unexpected reply: ' + json.dumps(r['data']))[:300]}")
        lines.append(f"{steps[name][:4]}  {name:<15} {steps[name][6:]}")
        print(lines[-1], flush=True)

    if why := free_unavailable(cfg):
        step("free", None, why)
    else:
        step("free", ask_free(cfg, [{"role": "user", "content": "Reply with the single word READY."}], 120),
             ok=lambda text: "READY" in text.upper())
    version = opencode_version()
    for name, model in (("opencode-free", ""), ("opencode-local", "ollama/" + LOCAL_AGENT.removeprefix("local:"))):
        if not version:
            step(name, None, "opencode does not run (agent-os install)")
            continue
        with tempfile.TemporaryDirectory() as d:  # empty and its own: opencode may edit where it runs
            step(name, ask_opencode(cfg, SMOKE_PROMPT, Path(d), 300, model=model))
    if why := local_unavailable(cfg):
        step("review", None, why)
    else:  # the call run_task's no-paid review makes, on a three-line diff
        step("review", ask_local(cfg, "code", REVIEW_SAMPLE, schema=AGENT_SCHEMA, keep_alive=0, timeout=300,
                                 num_predict=1500), ok=lambda data: data["verdict"] in ("approve", "request_changes"))
    write_atomic(ROOT / "logs" / "selftest.txt", "\n".join(lines) + "\n")
    write_atomic(ROOT / "state" / "selfrepair.json", json.dumps({"at": now(), "opencode": version, "steps": steps}))
    return 1 if any(s.startswith(FAIL) for s in steps.values()) else 0


def smoke(cfg: dict, no_paid: bool = False) -> int:
    """One tiny request per tier, checked against a schema. Proves each tier works end to end.
    no_paid: Test self-repair instead (selftest): the free tier and this PC only."""
    if no_paid:
        return selftest(cfg)
    lines = [f"Agent OS smoke  {time.strftime('%Y-%m-%d %H:%M:%S')}"]
    failed = False

    def record(name: str, r: dict, good) -> None:
        nonlocal failed
        try:
            ok = r["ok"] and bool(good(r["data"]))
        except (KeyError, IndexError, TypeError, AttributeError):
            ok = False
        missing = "is not installed" in r["error"]  # not endswith: failure() adds the log's path after it
        failed = failed or not (ok or missing)
        status = PASS if ok else WARN if missing else FAIL
        detail = json.dumps(r["data"])[:120] if ok else (r["error"] or f"unexpected reply: {json.dumps(r['data'])[:200]}")
        lines.append(f"{status}  {name:<17} {r['seconds']:>5}s  {json.dumps(r['usage'])}  {detail}")
        print(lines[-1], flush=True)

    def ready(data) -> bool:
        return "READY" in data["answer"].upper()

    print(lines[0], flush=True)
    game = game_running(cfg)
    for alias in cfg["ollama"]["local_tier"]:
        if game:
            lines.append(f"WARN  local:{alias:<11} skipped, game running: {game}")
            print(lines[-1], flush=True)
            continue
        record(f"local:{alias} json", ask_local(cfg, alias, SMOKE_PROMPT, schema=SMOKE_SCHEMA), ready)
        record(f"local:{alias} tools", ask_local(cfg, alias, "What time is it in UTC? Call the tool.",
                                                 tools=SMOKE_TOOLS, keep_alive=0),  # 0 = unload right after
               lambda calls: calls[0]["function"]["name"] == "get_time")
    workspace = ROOT.parent / "workspace"
    cwd = workspace if workspace.is_dir() else ROOT
    with contextlib.closing(ledger()) as con:  # inside the daily cap and counted in it, like any other agent call
        for agent, ask in (("claude", ask_claude), ("codex", ask_codex)):
            if refusal := cap_reached(con, cfg):
                lines.append(f"WARN  {agent:<17} skipped: {refusal}")
                print(lines[-1], flush=True)
                continue
            r = ask(SMOKE_PROMPT, SMOKE_SCHEMA, cwd)
            record_call(con, "smoke", "smoke", agent, r, "")
            record(agent, r, ready)
    (ROOT / "logs").mkdir(exist_ok=True)
    (ROOT / "logs" / "smoke.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 1 if failed else 0


# Updates: each tool moves to its newest release that is at least 7 days old (same supply-chain rule as install),
# is checked, and goes back to the version it had if the check fails. Ollama updates itself; Python, Node, Git,
# ComfyUI and the models are left to Ben.

# component (as in install-manifest.json), installer, package, command that must still run afterwards, and "verify":
# a doctor check that must still PASS if it passed before (zero tokens: the sign-in status, not a model call).
UPDATES = [
    {"name": "Claude Code CLI", "kind": "winget", "pkg": "Anthropic.ClaudeCode", "tool": "claude",
     "dates": "@anthropic-ai/claude-code", "verify": check_claude},  # winget has no publish dates; npm has
    {"name": "Codex CLI", "kind": "npm", "pkg": "@openai/codex", "tool": "codex", "verify": check_codex},
    {"name": "Qwen Code", "kind": "npm", "pkg": "@qwen-code/qwen-code", "tool": "qwen"},
    {"name": "OmniRoute", "kind": "npm", "pkg": "omniroute", "tool": "omniroute", "port": 20128},
    {"name": "Playwright MCP", "kind": "npm", "pkg": "@playwright/mcp", "tool": "playwright-mcp"},
    {"name": "opencode", "kind": "npm", "pkg": "opencode-ai", "tool": "opencode"},
    {"name": "Graphify", "kind": "uv", "pkg": "graphifyy", "tool": "graphify"},
    {"name": "Open WebUI", "kind": "uv", "pkg": "open-webui", "tool": None, "port": 8080,
     "verify": check_voice},  # voice input and Studio's transcription run in its environment
]
BUSY_STATES = ("RECEIVED", "CLASSIFIED", "CONTEXT_BUILDING", "PLANNING", "EXECUTING", "VALIDATING", "REVIEWING")
STALE_HOURS = 6  # a task busy for longer has nothing running it any more (its agent calls time out long before)


def version_key(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v)[:4])


def installed_version(u: dict) -> str:
    if u["kind"] == "npm":
        try:
            return json.loads(run([npm_cmd(), "ls", "-g", u["pkg"], "--depth", "0", "--json"], 60)[1])[
                "dependencies"][u["pkg"]]["version"]
        except (ValueError, KeyError, TypeError):
            return ""
    if u["kind"] == "uv":
        m = re.search(rf"^{re.escape(u['pkg'])} v(\S+)", run(["uv", "tool", "list"], 60)[1], re.M)
        return m.group(1) if m else ""
    m = re.search(r"\d+(\.\d+)+", run([u["tool"], "--version"], 60)[1])  # winget: ask the tool itself
    return m.group(0) if m else ""


def newest_release(u: dict, cutoff: str) -> str:
    """Newest stable release published before the cutoff date, or '' if that cannot be found out."""
    try:
        if u["kind"] == "uv":
            with urllib.request.urlopen(f"https://pypi.org/pypi/{u['pkg']}/json", timeout=30) as r:
                releases = json.load(r)["releases"]
            ok = [v for v, files in releases.items() if files and re.fullmatch(r"\d+(\.\d+)*", v)
                  and not any(f.get("yanked") for f in files) and min(f["upload_time_iso_8601"] for f in files) < cutoff]
        else:  # publish dates from npm. Not `npm view --before`: it ignores the date and reports today's latest
            times = json.loads(run([npm_cmd(), "view", u.get("dates", u["pkg"]), "time", "--json"], 60)[1])
            ok = [v for v, t in times.items() if re.fullmatch(r"\d+\.\d+\.\d+", v) and t < cutoff]
            if u["kind"] == "winget":  # only versions winget actually offers
                listed = run(["winget", "show", "--id", u["pkg"], "-e", "--versions", "--disable-interactivity"], 120)[1]
                ok = [v for v in ok if re.search(rf"^{re.escape(v)}\s*$", listed, re.M)]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return ""
    return max(ok, key=version_key, default="")


def uv_receipt(pkg: str) -> dict:
    """The [tool] table uv keeps for an installed tool: requirements (with extras), python, entrypoints."""
    try:
        receipt = Path(run(["uv", "tool", "dir"], 60)[1].strip()) / pkg / "uv-receipt.toml"
        return tomllib.loads(receipt.read_text(encoding="utf-8"))["tool"]
    except (OSError, ValueError, KeyError):
        return {}


def set_version(u: dict, version: str, cutoff: str) -> tuple[int, str]:
    """Install exactly this version (used both to update and to roll back)."""
    if u["kind"] == "npm":
        # --before holds its dependencies (caret ranges, no lockfile in a global install) to the 7-day rule too
        return run([npm_cmd(), "install", "-g", f"{u['pkg']}@{version}", "--before", cutoff], 1800)
    if u["kind"] == "uv":  # keep the Python (Open WebUI is pinned to 3.11) and the extras (graphifyy[mcp]) it has
        tool = uv_receipt(u["pkg"])
        python = tool.get("python")
        extras = next((r.get("extras") or [] for r in tool.get("requirements", []) if r.get("name") == u["pkg"]), [])
        spec = f"{u['pkg']}[{','.join(extras)}]" if extras else u["pkg"]
        return run(["uv", "tool", "install", f"{spec}=={version}", "--force", "--exclude-newer", cutoff,
                    *(["--python", python] if python else [])], 1800)
    return run(["winget", "install", "--id", u["pkg"], "-e", "--version", version, "--scope", "user", "--force",
                "--silent", "--accept-package-agreements", "--accept-source-agreements", "--disable-interactivity"], 1800)


def port_open(port: int) -> bool:
    try:
        socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
        return True
    except OSError:
        return False


def start_ollama() -> bool:
    """Ollama no longer starts at sign-in (Ben, 2026-10-07): opening HyperDesk or Home Base starts it. False: not installed."""
    home = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama"
    if port_open(11434):
        return True
    if (home / "ollama app.exe").exists():
        subprocess.Popen([str(home / "ollama app.exe")], cwd=home)  # not ours: it would hold the install folder open, so uninstall fails
    elif (home / "ollama.exe").exists():  # no tray app: the server alone, hidden, still in its own folder
        subprocess.Popen([str(home / "ollama.exe"), "serve"], cwd=home, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    else:
        return False
    return True


def present(services: dict) -> dict:
    return {name: s for name, s in services.items() if s[1].exists()}  # only what this PC has: the shared build ships none


# Local services the desktop apps (HyperDesk, Home Base) start, stop and open. Each binds 127.0.0.1 only.
SERVICES = present({  # name: (port, script that starts it in its own minimized window, address)
    "Open WebUI": (8080, ROOT.parent / "Start AI.bat", "http://127.0.0.1:8080"),
    "ComfyUI": (8188, ROOT.parent / "Start Images.bat", "http://127.0.0.1:8188"),
    "OmniRoute": (20128, ROOT.parent / "bin" / "omniroute-local.cmd", "http://127.0.0.1:20128"),
})
UPDATE_TASK = "AgentOS daily update"


def listening_pids(port: int) -> list[int]:
    rows = (line.split() for line in run(["netstat", "-ano", "-p", "TCP"], 20)[1].splitlines())
    return sorted({int(r[-1]) for r in rows if len(r) >= 5 and r[1].endswith(f":{port}") and r[3] == "LISTENING"})


def stop_service(name: str) -> str:
    if name == "OmniRoute":  # its own stop ends the supervisor first; killing the server alone gets it restarted
        try:  # run_tree: an npm .cmd shim, whose node.exe would hold the pipes past subprocess.run's timeout
            p = run_tree([str(ROOT.parent / "tools" / "node" / "omniroute.cmd"), "stop"], 60, text=True,
                         encoding="utf-8", errors="replace", env={**os.environ, "DATA_DIR": str(ROOT.parent / "omniroute-data")})
        except subprocess.TimeoutExpired:
            return "OmniRoute did not stop within 60 seconds. Try Stop again."
        except OSError as e:
            return f"OmniRoute could not be stopped: {e}"
        return (p.stdout + p.stderr).strip()
    pids = listening_pids(SERVICES[name][0])
    if not pids:
        return f"{name} is not running"
    return run(["taskkill", "/T", "/F", *[x for pid in pids for x in ("/PID", str(pid))]], 30)[1]


def schedule_info() -> str:
    code, out = run(["schtasks", "/Query", "/TN", UPDATE_TASK, "/FO", "LIST", "/V"], 20)
    if code != 0:
        return "Daily update task: not set up"
    info = dict(line.split(":", 1) for line in out.splitlines() if ":" in line)
    pick = lambda k: info.get(k, "?").strip()  # noqa: E731
    return (f"Daily update task: next run {pick('Next Run Time')}  |  last run {pick('Last Run Time')}  "
            f"(result {pick('Last Result')})")


def update(cfg: dict, check_only: bool = False) -> int | None:
    """Bring each tool in UPDATES to its newest release at least 7 days old. Writes logs\\update.txt."""
    cutoff = (datetime.date.today() - datetime.timedelta(days=7)).isoformat()
    if (ROOT.parent / ".uv-cache").is_dir():
        os.environ["UV_CACHE_DIR"] = str(ROOT.parent / ".uv-cache")  # keep downloads off C:, as install does
    lines = []

    def say(text: str) -> None:
        print(text, flush=True)
        lines.append(text)

    say(f"Agent OS update  {now()}  (releases published before {cutoff}){'  CHECK ONLY' if check_only else ''}")
    game = game_running(cfg)
    with contextlib.closing(ledger()) as con:
        task_busy = con.execute(f"select count(*) from tasks where state in ({','.join('?' * len(BUSY_STATES))}) "
                                "and created >= datetime('now', 'localtime', ?)",
                                (*BUSY_STATES, f"-{STALE_HOURS} hours")).fetchone()[0]
    if not check_only:  # one update at a time: Home Base, HyperDesk and the 11:00 task each guard only themselves
        import msvcrt  # Windows only, like winreg in fresh_path
        lock = open(ROOT / "state" / "update.lock", "a")  # held until update() returns; Windows frees it if we die
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            lock.close()
            say("SKIP  another agent-os update is running")
            return None  # its update.txt and history stay that run's, and it runs the self-check itself
    failed = False
    changed = []
    # One line per install, written before it starts and gone when the loop ends: the kill switch (Stop AI.bat) ends
    # this process mid-install, and its rollback and its log die with it. A leftover file names what was cut short.
    progress = ROOT / "state" / "update-progress.txt"
    if cut := (progress.read_text(encoding="utf-8", errors="replace").split("\n") if progress.is_file() else [])[-2:-1]:
        say(f"WARN  {cut[0]} install was cut short last time")  # [-2]: every line ends with a newline
    for u in UPDATES:
        have, want = installed_version(u), newest_release(u, cutoff)
        label = f"{u['name']:<16} {have or '?':>9} -> {want or '?':<9}"
        if not have or not want:
            say(f"WARN  {label} could not read the {'installed' if not have else 'newest'} version")
            continue
        if version_key(want) <= version_key(have):
            say(f"OK    {label} up to date")
            continue
        busy = ""
        if game:
            busy = f"game running: {game}"
        elif task_busy and u["tool"] in ("claude", "codex"):
            busy = "an agent task is running"
        elif u["tool"] == "opencode" and (task_busy or "opencode.exe" in running_processes()):  # npm: EBUSY mid-task
            busy = "opencode is running (an agent task, or one of yours)"
        elif u.get("port") and port_open(u["port"]):  # Windows locks the files of a running program
            busy = f"it is running (port {u['port']})"
        elif u["kind"] == "uv" and (exe := next((Path(e["install-path"]).name for e in uv_receipt(u["pkg"]).get(
                "entrypoints", []) if Path(e.get("install-path", "")).name.lower() in running_processes()), "")):
            busy = (f"{exe} is running (an open Codex or Claude Code session's MCP server: quit those apps, then "
                    "Settings, Health, Update tools)")  # 2026-10-06: graphify-mcp locked it
        if check_only or busy:
            say(f"{'SKIP' if busy else 'NEW '}  {label} {busy and 'skipped: ' + busy}".rstrip())
            continue
        check = u["verify"]() if u.get("verify") else None
        before = bool(check) and check[0] == PASS  # a check already failing must not undo every update
        if check and not before:  # but said: Claude Code updated unverified from 2026-11-06 without a line saying so
            say(f"WARN  {u['name']} not verified: {check[1]}")
        with open(progress, "a", encoding="utf-8") as f:
            f.write(f"{u['name']}\n")
        code, out = set_version(u, want, cutoff)
        works = installed_version(u) == want and (not u["tool"] or run([u["tool"], "--version"], 60)[0] == 0)
        if code == 0 and works and before and (check := u["verify"]())[0] != PASS:
            works, out = False, f"{check[0]} after the update: {check[1]}"
        if code == 0 and works:
            say(f"DONE  {label} updated{'; check PASS' if before else ''}")
            changed.append((u, have, want))
            continue
        failed = True
        back = set_version(u, have, cutoff)[0] == 0 and installed_version(u) == have
        say(f"FAIL  {label} exit {code}: {first_line(out)[:150]}; {'rolled back to ' + have if back else 'ROLLBACK FAILED'}")
    if not check_only:
        progress.unlink(missing_ok=True)

    # opencode must still answer headless (a release could change the `run --format json` events ask_opencode reads).
    # Claude and Codex were checked by their sign-in status above: no paid call here. This is one free-tier or local
    # call, in an empty folder since opencode may edit where it runs.
    for u, old, new in changed:
        if u["tool"] == "opencode":
            with tempfile.TemporaryDirectory() as d:
                r = ask_opencode(cfg, SMOKE_PROMPT, Path(d), 300)
                # Any failure on the free tier (off, a rejected key, a 5xx, a limit) may be the tier's own: this PC's
                # model decides before the release is blamed. r["ok"] is the proof: opencode answered in the event
                # format ask_opencode reads. (Until 2026-11-11 the word READY was looked for in fields the parser can
                # drop, and a good release was rolled back when OmniRoute's combo failed.)
                if not r["ok"]:
                    free = r["error"]
                    r = ask_opencode(cfg, SMOKE_PROMPT, Path(d), 300, model="ollama/" + LOCAL_AGENT.removeprefix("local:"))
            if r["ok"]:
                say(f"OK    {u['name']} answers headless after the update")
            elif re.search("tier unavailable|stopped: game running", r["error"]) or LIMIT_ERROR.search(r["error"]):
                # nothing could run it (or a game started under it): not the release's fault
                say(f"WARN  {u['name']} not checked headless (kept: --version works): "
                    + "; ".join(dict.fromkeys((free[:120], r["error"][:120]))))
            else:
                failed = True
                back = set_version(u, old, cutoff)[0] == 0 and installed_version(u) == old
                say(f"FAIL  {u['name']} no longer answers headless: {r['error'][:150]}; "
                    f"{'rolled back to ' + old if back else 'ROLLBACK FAILED'}")
                continue
        record = ROOT / "install-manifest.json"  # keep the recorded version true
        manifest = read_manifest(record)
        if not (entry := next((m for m in manifest if m["component"] == u["name"]), None)):  # Open WebUI, Qwen Code
            manifest.append(entry := {"component": u["name"], "source": f"{u['kind']} {u['pkg']}"})
        entry.update(version=new, date=time.strftime("%Y-%m-%d"))  # the version checked above
        write_atomic(record, json.dumps(manifest, indent=2) + "\n")
    if failed:
        notify("Update problem", "; ".join(x for x in lines if x.startswith("FAIL"))[:300])
    if not check_only:  # a check streams to its console; it must not erase the last real run's FAIL lines
        if why := backup_ledger():
            say(f"WARN  the ledger was not copied to state\\agent_os.backup.db: {why}")
        # the log first, the usage bookkeeping after it: a kill during ccusage (up to 9 minutes) lost the run's log
        write_atomic(ROOT / "logs" / "update.txt", "\n".join(lines) + "\n")
        with open(ROOT / "logs" / "update-history.txt", "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n\n")
        if not failed:  # this run got through: what stopped an earlier one is no longer a finding
            (ROOT / "logs" / "agent-os-crash.txt").unlink(missing_ok=True)
        # daily, so token counts reach the ledger before Claude Code's 30-day cleanup deletes their logs
        for kind, report in KEPT_USAGE:
            keep_usage(kind, report, ccusage(kind, report))
        msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)  # the next update may start
        lock.close()
    return 1 if failed else 0


# Task runner: one task = one ledger row, one worktree, one implementer call, at most one repair round,
# and a review by the other vendor when the change is large or security-sensitive. Merging stays human.

STATES = ("RECEIVED", "CLASSIFIED", "CONTEXT_BUILDING", "PLANNING", "AWAITING_APPROVAL", "EXECUTING",
          "VALIDATING", "REVIEWING", "COMPLETED", "FAILED", "ROLLED_BACK")
PROMPTS = Path(__file__).resolve().parent / "prompts"
CONTEXT_BUDGET = 6000  # tokens; well under the 32K local ceiling, and keeps cloud prompts lean
REVIEW_OVER_LINES = 40
RISKY = re.compile(r"auth|passw|token|session|crypt|secret|permission|login", re.I)
LEVEL_RULES = [  # first match wins, so the more demanding level takes precedence; no match: the local model decides
    (3, re.compile(r"\b(design|architect\w*|migrat\w*|redesign\w*|restructur\w*|rewrite)\b")),
    (2, re.compile(r"\b(fix\w*|implement\w*|add(s|ed|ing)?|remov\w*|refactor\w*|renam\w*|chang\w*|updat\w*|"
                   r"creat\w*|write|delet\w*|repair\w*|debug\w*)\b")),
    (1, re.compile(r"\b(explain\w*|summar\w*|describ\w*|why|how|what|where|which)\b")),
    (0, re.compile(r"\b(run|search|grep|list|show|count)\b")),
]
CLASSIFY_PROMPT = ("Classify this coding task. 0: needs only search or running tests. 1: a read-only question a small "
                   "model can answer from evidence. 2: a code change one agent can make. 3: needs a design before code."
                   " Give the reason in one short sentence.\n\nTask: {task}")
ANSWER_PROMPT = ("Answer in at most three sentences, using only the evidence below and citing file:line. If it is not "
                 "enough, say so.\n\nQuestion: {task}\n\n{context}")
LEVEL_SCHEMA = {"type": "object", "properties": {"level": {"type": "integer", "enum": [0, 1, 2, 3]},
                                                 "reason": {"type": "string"}},
                "required": ["level", "reason"], "additionalProperties": False}
AGENT_SCHEMA = {"type": "object", "additionalProperties": False,  # every field required: Codex's strict mode needs it
                "required": ["summary", "findings", "plan", "risks", "files_changed", "verdict", "confidence"],
                "properties": {"summary": {"type": "string"},
                               "findings": {"type": "array", "items": {"type": "string"}},
                               "plan": {"type": "array", "items": {"type": "string"}},
                               "risks": {"type": "array", "items": {"type": "string"}},
                               "files_changed": {"type": "array", "items": {"type": "string"}},
                               "verdict": {"type": "string", "enum": ["done", "blocked", "approve", "request_changes"]},
                               "confidence": {"type": "number"}}}


def now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def ledger() -> sqlite3.Connection:
    db = ROOT / "state" / "agent_os.db"
    db.parent.mkdir(exist_ok=True)
    con = sqlite3.connect(db)
    con.executescript("""
        create table if not exists tasks(id text primary key, created text, task text, repo text, level int,
            reason text, agent text, state text, worktree text, branch text, base text, tests_before int,
            tests_after int, diff_stat text, review text, context text, error text, error_class text);
        create table if not exists events(task text, at text, state text, detail text);
        create table if not exists calls(task text, at text, role text, agent text, ok int, seconds real,
            tokens_in int, tokens_out int, cost_est_usd real, prompt_version text, error text, data text);
        create table if not exists actions(at text, what text, detail text);
        create table if not exists jobs(id text primary key, created text, input text, kind text, route text,
            why text, state text, output text, error text, task text, files text, seconds real);
        create table if not exists summaries(thread text, upto int, summary text, primary key (thread, upto));
        create table if not exists usage_log(source text, key text, tokens int, data text, primary key (source, key));""")
    # HyperDesk conversations; said = the whole input typed, attach = files Ben attached (added after the table shipped)
    for column in ("thread", "batch", "said", "attach"):
        with contextlib.suppress(sqlite3.OperationalError):
            con.execute(f"alter table jobs add column {column} text")
    return con


def update_task(con: sqlite3.Connection, task_id: str, **fields) -> None:
    con.execute(f"update tasks set {', '.join(f'{k} = ?' for k in fields)} where id = ?", [*fields.values(), task_id])
    con.commit()


def set_state(con: sqlite3.Connection, task_id: str, state: str, detail: str = "", **fields) -> None:
    """Committed at once, so after a crash the ledger shows the last state reached and its evidence.
    A task that now needs Ben (waiting for his merge, or failed) also raises a Windows notification."""
    assert state in STATES, state
    con.execute("insert into events values (?, ?, ?, ?)", (task_id, now(), state, detail))
    update_task(con, task_id, state=state, **fields)
    print(f"[{task_id}] {state:<17} {detail}", flush=True)
    if state in ("AWAITING_APPROVAL", "FAILED"):
        task = con.execute("select task from tasks where id = ?", (task_id,)).fetchone()[0]
        notify("A change is ready for you to apply" if state == "AWAITING_APPROVAL" else "A change did not work",
               f"{task}\n{detail}")


# Windows notifications. The AppUserModelID is set on the HyperDesk Start-menu shortcut (make-shortcuts.ps1), so
# Windows shows HyperDesk's name and logo (and a click should launch that shortcut).
TOAST_APP = "SILVADES.HyperDesk"
NOTIFY = True  # the tests switch this off


def notify(title: str, body: str) -> None:
    """Fire and forget: a missing notification must never stop a task."""
    if not NOTIFY or os.name != "nt":
        return
    import html
    logo = (ROOT / "assets" / "hyperdesk-256.png").as_uri()
    xml = (f'<toast><visual><binding template="ToastGeneric"><text>{html.escape(title[:120])}</text>'
           f'<text>{html.escape(body[:300])}</text><image placement="appLogoOverride" src="{logo}"/>'
           '</binding></visual></toast>')
    script = ("[void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime];"
              "[void][Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom, ContentType=WindowsRuntime];"
              "$x = New-Object Windows.Data.Xml.Dom.XmlDocument; $x.LoadXml($env:AGENT_OS_TOAST);"
              f"[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{TOAST_APP}')"
              ".Show([Windows.UI.Notifications.ToastNotification]::new($x))")
    with contextlib.suppress(OSError):  # the XML goes in through the environment: no quoting to get wrong
        subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                         env={**os.environ, "AGENT_OS_TOAST": xml}, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)


def record_call(con: sqlite3.Connection, task_id: str, role: str, agent: str, r: dict, version: str) -> None:
    u = r["usage"]
    con.execute("insert into calls values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (task_id, now(), role, agent, int(r["ok"]), r["seconds"], u.get("in"), u.get("out"),
                 u.get("cost_est_usd"), version, r["error"], json.dumps(r["data"])))
    con.commit()


def load_prompt(name: str) -> tuple[str, str]:
    """A role prompt and its version (content hash), which goes into the ledger with every call."""
    text = (PROMPTS / f"{name}.md").read_text(encoding="utf-8")
    return text, hashlib.sha1(text.encode()).hexdigest()[:8]


def cap_reached(con: sqlite3.Connection, cfg: dict) -> str:
    """The refusal if today's claude -p plus codex exec calls have reached the cap, else ''."""
    cap = cfg["agents"]["max_calls_per_day"]
    used = con.execute("select count(*) from calls where agent in ('claude', 'codex') "
                       "and at >= date('now', 'localtime')").fetchone()[0]
    return f"daily cap of {cap} agent calls reached (config.toml [agents])" if used >= cap else ""


def call_agent(con: sqlite3.Connection, cfg: dict, task_id: str, role: str, agent: str, prompt: str,
               version: str, cwd: Path, write: bool = False, session: str = "") -> dict:
    """One claude -p or codex exec call (refused past the daily cap) or opencode on the free tier or this PC
    (LOCAL_AGENT; neither capped). Recorded in the ledger."""
    if agent in ("opencode", LOCAL_AGENT):  # implementer only: no read-only mode or schema, so it never reviews or plans
        r = ask_opencode(cfg, prompt, cwd, session=session,
                         model="ollama/" + LOCAL_AGENT.removeprefix("local:") if agent == LOCAL_AGENT else "")
    elif agent not in ("claude", "codex"):  # a typo in config.toml must not become a Codex call
        return result(time.monotonic(), error=f"unknown agent {agent!r}: not installed here (claude, codex or opencode)")
    elif refusal := cap_reached(con, cfg):
        return result(time.monotonic(), error=refusal)
    else:
        r = (ask_claude if agent == "claude" else ask_codex)(prompt, AGENT_SCHEMA, cwd,
                                                             timeout=1200 if write else 600, write=write, session=session)
    record_call(con, task_id, role, agent, r, version)
    return r


def error_class(error: str) -> str:
    if "daily cap" in error:
        return "USER_ACTION_REQUIRED"
    if "timed out" in error:
        return "TRANSIENT"
    if "tier unavailable" in error or "stopped: game running" in error:  # OmniRoute off, a game, little VRAM: this PC
        return "ENVIRONMENT"
    return "TOOL" if "not installed" in error else "MODEL"


def vram_free_mib(cfg: dict) -> int | None:
    """VRAM a local model can use now, or None without a reading. VRAM Ollama already holds counts as free:
    it keeps one model loaded and swaps it on demand."""
    code, out = run(["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"])
    if code != 0 or not first_line(out).strip().isdigit():
        return None
    try:
        held = sum(m.get("size_vram", 0) for m in get_json(cfg["ollama"]["url"] + "/api/ps")["models"]) // 2**20
    except (OSError, ValueError, KeyError):
        held = 0
    return int(first_line(out)) + held


def local_unavailable(cfg: dict, need_mib: int = 0) -> str:
    """Why the local tier must be skipped right now, or ''. need_mib: a model's VRAM need above the usual floor."""
    game = game_running(cfg)
    if game:
        return f"game running: {game}"
    try:  # before nvidia-smi: a down or empty Ollama needs no VRAM reading
        if not get_json(cfg["ollama"]["url"] + "/api/tags")["models"]:
            return "Ollama lists no models (wrong OLLAMA_MODELS folder?): quit Ollama from the tray and start it again"
    except (OSError, ValueError, KeyError, TypeError):
        return f"Ollama is not answering at {cfg['ollama']['url']}"
    free = vram_free_mib(cfg)
    # ponytail: one floor for all local models (config.toml); per-alias numbers if the tier ever mixes very different sizes.
    floor = max(need_mib, cfg["gpu"]["min_free_vram_mib"])
    return f"only {free} MiB VRAM free, {floor} needed" if free is not None and free < floor else ""


def classify(cfg: dict, task: str) -> tuple[int, str]:
    """Rule table first. Only when no rule matches does the local model decide; failing that, level 2."""
    for level, rule in LEVEL_RULES:
        if m := rule.search(task.lower()):
            return level, f"rule '{m.group(0)}'"
    why = local_unavailable(cfg)
    if not why:
        alias = cfg["ollama"]["classify_model"]
        r = ask_local(cfg, alias, CLASSIFY_PROMPT.format(task=task), schema=LEVEL_SCHEMA)
        if r["ok"] and r["data"].get("level") in (0, 1, 2, 3):
            return r["data"]["level"], f"local:{alias}: {r['data'].get('reason', '')[:200]}"
        why = r["error"] or "unexpected reply"
    return 2, f"no rule matched, local model unavailable ({why}); default"


FAILED_TEST = re.compile(r"^(?:FAIL|ERROR): (\S+) \(([^)\s]+)\)", re.M)


def failed_tests(out: str) -> set[str]:
    """Test ids from unittest's "FAIL: name (id)" lines. 3.12 puts the whole id in the brackets, older ones the class."""
    return {i if i.endswith("." + n) else f"{i}.{n}" for n, i in FAILED_TEST.findall(out)}


def red_note(wt) -> Path:
    """Where a task's worktree keeps the tests that already failed before its change: inside its git folder, so never
    committed, and Apply judges a later merge by the same rule the task passed under."""
    p = Path(run(["git", "-C", str(wt), "rev-parse", "--git-path", "agent-os-red"])[1])
    return p if p.is_absolute() else Path(wt) / p


def still_green(code: int, out: str, was_red: set[str], before_out: str) -> bool:
    """The gate: green, or the baseline was already red and nothing failed that passed before. A run that went from
    some tests to none (discovery broken, tests\\ deleted) is never green, though unittest's exit 5 is (run_tests)."""
    if "(no tests ran" in out and "(no tests ran" not in before_out:
        return False
    if code == 0:
        return True
    now_red = failed_tests(out)
    return bool(was_red and now_red) and code not in (124, 127) and now_red <= was_red


def guarded(con: sqlite3.Connection, task_id: str, body) -> int:
    """body(), but a crash or Ctrl+C marks the task FAILED first, so no row stays busy for good (one sat in
    CONTEXT_BUILDING from 2026-10-19 on)."""
    try:
        return body()
    except BaseException as e:
        with contextlib.suppress(Exception):  # the ledger itself may be what broke
            if con.execute("select state from tasks where id = ?", (task_id,)).fetchone()[0] in BUSY_STATES:
                set_state(con, task_id, "FAILED", f"TOOL: {e!r}"[:300], error=repr(e), error_class="TOOL")
        raise


def outside_file(task: str, repo: Path) -> str:
    """The first existing file a typed task names by absolute path outside repo, else ''.
    ponytail: only short tasks; Improve's long generated ones quote tracebacks full of outside paths."""
    if len(task) > 400:
        return ""
    for m in re.finditer(r"[A-Za-z]:[\\/][^\s\"'`<>|*?]+", task):
        p = Path(m.group().rstrip(".,;:)"))
        with contextlib.suppress(OSError):
            if p.is_file() and not p.resolve().is_relative_to(repo):
                return str(p)
    return ""


def run_task(cfg: dict, task: str, repo: Path, level: int | None = None, no_paid: bool = False) -> int:
    """no_paid: the free tier and this PC only (opencode, then the local reviewer); no Claude or Codex call.
    A change to Agent OS itself is always no_paid (Ben, 2026-10-23: self-repair without paid AI)."""
    con = ledger()
    task_id = time.strftime("%Y%m%d-%H%M%S") + f"-{time.time_ns() // 1_000_000 % 1000:03d}"
    code, top = run(["git", "-C", str(repo), "rev-parse", "--show-toplevel"], timeout=120)
    own = code == 0 and Path(top).resolve() == ROOT
    con.execute("insert into tasks (id, created, task, repo) values (?, ?, ?, ?)", (task_id, now(), task, str(repo)))
    set_state(con, task_id, "RECEIVED", task + (" [Agent OS itself: free tier and this PC only, no paid calls]"
                                                if own else ""))
    return guarded(con, task_id, lambda: _run_task(con, task_id, cfg, task, repo, level, no_paid or own))


def _run_task(con: sqlite3.Connection, task_id: str, cfg: dict, task: str, repo: Path, level: int | None,
              no_paid: bool) -> int:
    def git(where: Path, *args: str) -> tuple[int, str]:
        return run(["git", "-C", str(where), *args], timeout=120)

    def fail(error: str, cls: str, **fields) -> int:
        set_state(con, task_id, "FAILED", f"{cls}: {error}", error=error, error_class=cls, **fields)
        return 1

    code, top = git(repo, "rev-parse", "--show-toplevel")
    if code != 0:
        return fail(f"not a git repository: {repo}", "ENVIRONMENT")
    repo, workspace = Path(top).resolve(), (ROOT.parent / "workspace").resolve()
    if not (repo.is_relative_to(workspace) or repo == ROOT):  # Agent OS itself: its worktree lives in workspace too
        return fail(f"{repo} is outside {workspace}, the approved agent boundary", "PERMISSION")
    if outside := outside_file(task, repo):  # the agent's worktree can't reach it: 25 wasted minutes, twice (2026-11-12)
        return fail(f"{outside} is outside {repo.name}, so the agent can't open it (it works in a copy of "
                    f"{repo.name} only). Edit that file yourself, or name a file inside {repo.name}.",
                    "USER_ACTION_REQUIRED")
    level, reason = (level, "--level") if level is not None else classify(cfg, task)
    if no_paid and level == 3:  # the architect is a paid call
        level, reason = 2, f"{reason}; level 3 runs as 2 without paid calls"
    set_state(con, task_id, "CLASSIFIED", f"level {level}, {reason}", level=level, reason=reason, repo=str(repo))
    if level >= 2 and git(repo, "status", "--porcelain")[1]:
        return fail("the repo has uncommitted changes; commit or stash them (the worktree starts from HEAD)",
                    "USER_ACTION_REQUIRED")

    set_state(con, task_id, "CONTEXT_BUILDING")
    test_cmd = test_command(repo)
    if level <= 1:
        context, tests_before = build_context(repo, task, test_cmd, CONTEXT_BUDGET)
        update_task(con, task_id, context=context, tests_before=tests_before)
    if level == 0:
        print(context)
        set_state(con, task_id, "COMPLETED", "deterministic evidence only, no model")
        return 0
    if level == 1:
        if why := local_unavailable(cfg):
            return fail(f"local tier unavailable ({why}); run again later, or with --level 2", "ENVIRONMENT")
        alias = cfg["ollama"]["answer_model"]
        r = ask_local(cfg, alias, ANSWER_PROMPT.format(task=task, context=context), schema=SMOKE_SCHEMA)  # {answer}
        record_call(con, task_id, "answer", f"local:{alias}", r, "")
        if not r["ok"]:
            return fail(r["error"], "MODEL")
        print(r["data"]["answer"])
        set_state(con, task_id, "COMPLETED", f"answered by local:{alias}", agent=f"local:{alias}")
        return 0

    implementer = "opencode" if no_paid else cfg["agents"]["implementer"]
    other = "codex" if implementer == "claude" else "claude"  # opencode's fallback and reviewer: Claude
    # no_paid (self-repair): opencode on the free tier, then on this PC. Otherwise the free tier, then the other vendor:
    # this PC's 11.5 GB qwen-agent runs only where HyperDesk holds its GPU lane for it (self-changes).
    on_free = implementer == "opencode" and cfg["agents"].get("opencode_model", "omniroute/free").startswith("omniroute/")
    chain = [implementer, *([LOCAL_AGENT] if on_free and no_paid else []), *([] if no_paid else [other])]

    # The worktree comes first and the baseline is measured in it: a test that passes only in the live folder (it
    # read a file beside the repo) failed every self-repair while a live baseline showed nothing (2026-11-11).
    base = git(repo, "rev-parse", "HEAD")[1]
    branch, wt = f"agent-os/{task_id}", workspace / "worktrees" / f"{repo.name}-{task_id}"
    code, out = git(repo, "worktree", "add", "-q", "-b", branch, str(wt), base)
    if code != 0:
        return fail(f"git worktree add: {out}", "TOOL")
    update_task(con, task_id, worktree=str(wt), branch=branch, base=base)

    def fail_clean(error: str, cls: str, **fields) -> int:  # an untouched worktree is no evidence: remove it
        if not git(wt, "status", "--porcelain")[1] and git(wt, "rev-parse", "HEAD")[1] == base:
            drop_worktree(str(repo), str(wt), branch, merged=False)
            return fail(error, cls, worktree=None, branch=None, **fields)
        return fail(error, cls, **fields)

    tests_before, before_out = run_tests(wt, test_cmd)
    if tests_before == 124:
        return fail_clean(f"the tests timed out before any change ({before_out}); nothing was asked of a model",
                          "ENVIRONMENT", tests_before=tests_before)
    was_red = failed_tests(before_out) if tests_before else set()
    already = (f"{len(was_red)} test{'s' * (len(was_red) != 1)} already failed before the change: "
               + ", ".join(sorted(was_red))[:600]) if was_red else ""
    # the tests the task names must pass; ponytail: a name match, so "test_add" in the text also names T.test_add
    named = {t for t in was_red if t in task or re.search(rf"\b{re.escape(t.rsplit('.', 1)[-1])}\b", task)}
    with contextlib.suppress(OSError):  # for Apply's merge test; without it Apply is strict (green only)
        red_note(wt).write_text("\n".join([*(["(no tests ran)"] if "(no tests ran" in before_out else []),
                                           *sorted(was_red)]), encoding="utf-8")

    def passes(code: int, out: str) -> bool:
        """Green, or (the baseline already red) no new failure and every named test that failed now passes."""
        return still_green(code, out, was_red, before_out) and not named & failed_tests(out)

    context, _ = build_context(repo, task, test_cmd, CONTEXT_BUDGET, tests=(tests_before, before_out))
    update_task(con, task_id, context=context, tests_before=tests_before)
    plan = ""
    if level == 3:
        set_state(con, task_id, "PLANNING", f"architect: {other}")
        text, version = load_prompt("architect")
        r = call_agent(con, cfg, task_id, "architect", other, f"{text}\n\nTask: {task}\n\n{context}", version, repo)
        if not r["ok"]:
            return fail_clean(f"{other}: {r['error']}", error_class(r["error"]))
        plan = "\n".join(f"{i}. {step}" for i, step in enumerate(r["data"]["plan"], 1))
    text, version = load_prompt("implementer")
    prompt = (f"{text}\n\nTask: {task}\nTest command: python {' '.join(test_cmd[1:])}\n"
              + (f"\nPlan from the architect:\n{plan}\n" if plan else "") + f"\n{context}")

    kept = None  # the last free or local reply that ended fine but changed nothing
    for i, agent in enumerate(chain):  # each fallback starts from a clean worktree
        if i and agent == LOCAL_AGENT and local_unavailable(cfg, LOCAL_AGENT_MIB):
            agent = chain[i - 1]  # refused before it ran: the attempt before keeps its edits and its error
            continue
        if i:
            git(wt, "reset", "-q", "--hard", base)
            git(wt, "clean", "-fdq")
        set_state(con, task_id, "EXECUTING", f"implementer: {agent}, worktree {wt}", agent=agent)
        r = call_agent(con, cfg, task_id, "implementer", agent, prompt, version, wt, write=True)
        if error_class(r["error"]) == "USER_ACTION_REQUIRED" and not kept or r["ok"] and (
                agent not in ("opencode", LOCAL_AGENT) or git(wt, "status", "--porcelain")[1]):
            break  # a free or local reply that changed no file moves on; a paid agent gets its one attempt
        kept = (agent, r) if r["ok"] else kept
    else:  # no later step could run (local tier off, say) and left nothing behind: the empty reply gets the repair
        if kept and not r["ok"] and not git(wt, "status", "--porcelain")[1]:
            agent, r = kept
            update_task(con, task_id, agent=agent)
    if not r["ok"]:
        return fail_clean(f"{agent}: {r['error']}", error_class(r["error"]))

    def validate() -> tuple[list[str], int, int, str]:
        """Commit whatever the agent left, then the controller runs the tests itself."""
        git(wt, "add", "-A")
        git(wt, *GIT_ID, "commit", "-q", "-m", f"agent-os {task_id}: {task[:72]}")
        rows = [line.split("\t") for line in git(wt, "diff", "--numstat", base)[1].splitlines()]
        lines = sum(int(row[0]) + int(row[1]) for row in rows if row[0].isdigit() and row[1].isdigit())
        set_state(con, task_id, "VALIDATING", f"{len(rows)} files, {lines} lines changed" + (f"; {already}" * bool(already)))
        return [row[-1] for row in rows], lines, *run_tests(wt, test_cmd)

    files, lines, tests_after, test_out = validate()
    unfinished = not files and (r["data"] or {}).get("verdict") == "unfinished"  # ended its turn before its final JSON
    if files and not passes(tests_after, test_out) or unfinished:
        fix = ("You stopped before changing any file. Make the change now, then run the test command." if unfinished
               else f"Your change is committed, but the tests fail:\n{test_out[-6000:]}\n\nFix that.")
        # Resuming the implementer's session reuses its cached context: only the failure is sent again.
        set_state(con, task_id, "EXECUTING", f"repair round by {agent}" + (" (resumed)" if r["session"] else ""))
        repair = call_agent(con, cfg, task_id, "repair", agent, fix if r["session"] else f"{prompt}\n\n{fix}", version,
                            wt, write=True, session=r["session"])
        files, lines, tests_after, test_out = validate()
        if not repair["ok"] and not (files and passes(tests_after, test_out)):  # its own error, not "tests fail"
            error = f"{agent}: {repair['error']}"
            return fail(error, error_class(repair["error"]), tests_after=tests_after) if files else \
                fail_clean(error, error_class(repair["error"]))
    stat = git(wt, "diff", "--stat", base)[1]
    if not files:
        return fail_clean(f"{agent} changed nothing: {(r['data'] or {}).get('summary', '')[:300]}", "MODEL")
    if not passes(tests_after, test_out):
        return fail(f"tests still fail after one repair round (exit {tests_after})", "VALIDATION",
                    tests_after=tests_after, diff_stat=stat)

    review, findings = "skipped: small change, nothing security-sensitive", []
    # the size rule saves paid calls only: this PC's review costs nothing, so a no-paid change always gets one
    if no_paid or lines > REVIEW_OVER_LINES or RISKY.search(task + " " + " ".join(files)):
        local = "local:code"  # this PC's coding model (32K context: the ~65K-char prompt below fits)
        reviewer = local if no_paid else other if agent in (implementer, LOCAL_AGENT) else \
            implementer if implementer != "opencode" else "codex"
        set_state(con, task_id, "REVIEWING", f"reviewer: {reviewer} (sees task, diff, tests; not the implementer's notes)")
        text, rversion = load_prompt("reviewer")
        diff = git(wt, 'diff', base)[1]
        diff = diff[:60000] + (f"\n[diff cut: {len(diff) - 60000} more characters you have not seen; say so in risks]"
                               if len(diff) > 60000 else "")
        ask = (f"{text}\n\nTask: {task}\n\nDiff:\n{diff}\n\n"
               f"Test output (exit {tests_after}):\n{test_out[-4000:]}")
        r = None if no_paid else call_agent(con, cfg, task_id, "reviewer", reviewer, ask, rversion, wt)
        if r is None:  # --no-paid: this PC reviews (HyperDesk holds the GPU lane for self-changes; a workspace task has
            if why := local_unavailable(cfg):  # none, so a failed paid review there stays "failed", not a local load)
                mine = result(time.monotonic(), error=f"local tier unavailable ({why})")
            else:
                mine = ask_local(cfg, local.removeprefix("local:"), ask, schema=AGENT_SCHEMA, keep_alive=0,
                                 timeout=600, num_predict=1500)
                record_call(con, task_id, "reviewer", local, mine, rversion)
            reviewer, r = local, mine
        review = f"{reviewer}: {r['data']['verdict']}" if r["ok"] else f"{reviewer} failed: {r['error'][:200]}"
        findings = r["data"]["findings"] + r["data"]["risks"] if r["ok"] else []
    gate = "tests pass" if tests_after == 0 else f"no test fails that passed before ({already})"
    set_state(con, task_id, "AWAITING_APPROVAL", f"{gate}; review {review}", tests_after=tests_after, diff_stat=stat,
              review=json.dumps({"verdict": review, "findings": findings}))
    print(f"\n{stat}\ntests: exit {tests_before} before, {tests_after} after\nreview: {review}")
    for f in findings:
        print(f"  - {f}")
    print(f"branch {branch} in {wt}\n  merge:   agent-os merge {task_id}\n  discard: agent-os rollback {task_id}")
    return 0


def research(cfg: dict, question: str, show_browser: bool = False) -> int:
    """One web question: a ledger task (repo 'web'), one researcher call, the answer with its sources."""
    con = ledger()
    task_id = time.strftime("%Y%m%d-%H%M%S") + f"-{time.time_ns() // 1_000_000 % 1000:03d}"
    con.execute("insert into tasks (id, created, task, repo) values (?, ?, ?, 'web')", (task_id, now(), question))
    set_state(con, task_id, "RECEIVED", question)
    return guarded(con, task_id, lambda: _research(con, task_id, cfg, question, show_browser))


def _research(con: sqlite3.Connection, task_id: str, cfg: dict, question: str, show_browser: bool) -> int:
    if refusal := cap_reached(con, cfg):
        set_state(con, task_id, "FAILED", f"USER_ACTION_REQUIRED: {refusal}", error=refusal,
                  error_class="USER_ACTION_REQUIRED")
        return 1
    work = ROOT / "state" / "research" / task_id  # the browser's downloads and snapshots, if any
    work.mkdir(parents=True, exist_ok=True)
    set_state(con, task_id, "EXECUTING", f"researcher: claude, browser {'shown' if show_browser else 'hidden'}",
              agent="claude")
    text, version = load_prompt("researcher")
    r = ask_researcher(f"{text}\n\nQuestion: {question}", work, task_id, show_browser)
    record_call(con, task_id, "researcher", "claude", r, version)
    if not r["ok"]:
        set_state(con, task_id, "FAILED", f"{error_class(r['error'])}: {r['error'][:300]}", error=r["error"],
                  error_class=error_class(r["error"]))
        return 1
    print(f"\n{r['data']['answer']}\n")
    for s in r["data"]["sources"]:
        print(f"  - {s['title']}: {s['url']}")
    set_state(con, task_id, "COMPLETED", f"answered with {len(r['data']['sources'])} sources")
    notify("Research done", question)
    return 0


# Ledger commands. merge and rollback are Ben's to run; the controller never calls them itself.

def find_task(con: sqlite3.Connection, ref: str) -> str:
    """Task id from an exact id, any unique part of one, or 'last'. '' (and a message) if none or ambiguous."""
    sql = "select id from tasks order by id desc limit 1" if ref == "last" else "select id from tasks where id like ?"
    ids = [i for (i,) in con.execute(sql, () if ref == "last" else (f"%{ref}%",))]
    if len(ids) != 1:
        print(f"no task matches {ref!r}" if not ids else f"{ref!r} matches {len(ids)} tasks: {', '.join(ids[:5])}")
        return ""
    return ids[0]


def print_table(con: sqlite3.Connection, sql: str, args: tuple = ()) -> None:
    cur = con.execute(sql, args)
    rows = [["" if v is None else str(v) for v in row] for row in cur.fetchall()]
    heads = [d[0] for d in cur.description]
    widths = [max(map(len, col)) for col in zip(heads, *rows)]
    for row in (heads, *rows):
        print("  ".join(v.ljust(w) for v, w in zip(row, widths)).rstrip())


def drop_worktree(repo: str, wt: str, branch: str, merged: bool) -> str:
    """Remove a task's worktree and branch. Returns '' or the error. -d (safe) after a merge, -D for a rollback."""
    run(["git", "-C", repo, "worktree", "remove", "--force", wt], timeout=120)
    run(["git", "-C", repo, "worktree", "prune"])
    code, out = run(["git", "-C", repo, "branch", "-d" if merged else "-D", branch])
    still_there = run(["git", "-C", repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"])[0] == 0
    return out if code != 0 and still_there else ""


GIT_ID = ["-c", "user.name=Agent OS", "-c", "user.email=agent-os@localhost"]


def clean_tree(repo: str) -> str:
    """'' when the repo's tree is clean, else why not. Agent OS itself first saves Ben's edits and the daily
    update's install-manifest.json as a recoverable version (self_edit's checkpoint): Ben does not use git."""
    if Path(repo).resolve() == ROOT:
        import self_edit  # lazy: it imports this module
        try:
            self_edit.checkpoint(ROOT)
        except ValueError as e:
            return str(e)
        return ""
    return f"{repo} has uncommitted changes; commit or stash them first" if run(
        ["git", "-C", repo, "status", "--porcelain"])[1] else ""


def merge_task(con: sqlite3.Connection, task_id: str) -> int:
    state, repo, wt, branch = con.execute("select state, repo, worktree, branch from tasks where id = ?",
                                          (task_id,)).fetchone()
    if state != "AWAITING_APPROVAL":
        print(f"{task_id} is {state}; only a task AWAITING_APPROVAL can be merged")
        return 1
    if why := clean_tree(repo):
        print(why)
        return 1
    how, target = "fast-forwarded", run(["git", "-C", repo, "rev-parse", "--abbrev-ref", "HEAD"])[1]
    code, out = run(["git", "-C", repo, "merge", "--ff-only", "-q", branch], timeout=120)
    if code != 0:  # the repo moved on since the task began. The merge and its tests happen in the task's worktree and
        how = "merged"  # the repo only fast-forwards: a kill mid-test (Game Mode's kill switch) leaves nothing staged
        if not wt or not Path(wt).is_dir():
            print(f"The task's folder {wt} is gone, so it cannot be applied. Discard it and ask again.")
            return 1
        # The merge is made on a detached HEAD, never on the task branch: a kill during its tests then leaves the
        # branch as the task made it, and the next Apply cannot fast-forward the live folder to an untested merge
        # (review, 2026-11-11). A merge a kill left half done in the worktree is ended first.
        note = red_note(wt)  # a task from before the note (2026-11-11): judged as a repo without tests was
        before = note.read_text(encoding="utf-8") if note.is_file() else "(no tests ran)"
        was_red = {t for t in before.splitlines() if t and not t.startswith("(")}
        ours = target if target != "HEAD" else run(["git", "-C", repo, "rev-parse", "HEAD"])[1]  # detached: the commit
        run(["git", "-C", wt, "merge", "--abort"], timeout=120)
        run(["git", "-C", wt, "checkout", "-q", "-f", "--detach", branch], timeout=120)
        code, out = run(["git", "-C", wt, *GIT_ID, "merge", "--no-edit", "-q", ours], timeout=120)
        why = "This change clashes with changes made after it was prepared"
        if code != 0:
            run(["git", "-C", wt, "merge", "--abort"], timeout=120)
        else:
            code, out = run_tests(Path(wt), test_command(Path(wt)))
            if still_green(code, out, was_red, before):  # the task already passed with these red; nothing new may fail
                merged = run(["git", "-C", wt, "rev-parse", "HEAD"])[1]  # refused only if the repo moved again meanwhile
                code, out = run(["git", "-C", repo, "merge", "--ff-only", "-q", merged], timeout=120)
            else:
                code, why = code or 1, "With the changes made after it was prepared, tests fail that passed before"
        run(["git", "-C", wt, "checkout", "-q", "-f", branch], timeout=120)  # back on the task branch, untouched
        if code != 0:
            print(f"{why}, so nothing was applied. Discard it and ask again.\n{out[-1500:]}")
            return 1
    error = drop_worktree(repo, wt, branch, merged=True)
    set_state(con, task_id, "COMPLETED", f"{how} {target}" + (f"; cleanup: {error}" if error else ""))
    return 0


def undo_task(con: sqlite3.Connection, task_id: str) -> int:
    """Undo an applied task: new commits revert its own (found by their subject), so nothing is deleted."""
    state, repo = con.execute("select state, repo from tasks where id = ?", (task_id,)).fetchone()
    if state != "COMPLETED":
        print(f"{task_id} is {state}; only an applied (COMPLETED) task can be undone")
        return 1
    prefix = f"agent-os {task_id}:"
    code, out = run(["git", "-C", repo, "log", "--format=%H %s", "--fixed-strings", f"--grep={prefix}"], timeout=120)
    shas = [sha for sha, _, subject in (line.partition(" ") for line in out.splitlines())  # newest first
            if subject.startswith(prefix)] if code == 0 else []
    if not shas:
        print(f"{task_id} has no commits in {repo}: nothing to undo")
        return 1
    if why := clean_tree(repo):
        print(why)
        return 1
    code, out = run(["git", "-C", repo, *GIT_ID, "revert", "--no-edit", *shas], timeout=120)
    if code != 0:
        run(["git", "-C", repo, "revert", "--abort"], timeout=120)
        print(f"Later changes touch the same lines, so {task_id} cannot be undone by itself. Your files are "
              f"unchanged.\n{first_line(out)}")
        return 1
    set_state(con, task_id, "ROLLED_BACK", f"undone: reverted {len(shas)} commit(s)")
    return 0


def last_merged(con: sqlite3.Connection, repo: str = "") -> str:
    """The newest applied task (in `repo` when given), or ''."""
    row = con.execute("select t.id from tasks t join events e on e.task = t.id where e.state = 'COMPLETED' and "
                      "t.state = 'COMPLETED' and "  # an undone task keeps its event: skip it, so Undo reaches the one before
                      "(e.detail like 'fast-forwarded%' or e.detail like 'merged%') and (? = '' or t.repo = ?) "
                      "order by e.rowid desc limit 1", (repo, repo)).fetchone()  # applied last, not created last
    return row[0] if row else ""


def rollback_task(con: sqlite3.Connection, task_id: str) -> int:
    state, repo, wt, branch, created = con.execute("select state, repo, worktree, branch, created from tasks "
                                                   "where id = ?", (task_id,)).fetchone()
    if state == "COMPLETED":
        print(f"{task_id} is COMPLETED. If it was merged, undo it with: agent-os undo {task_id}")
        return 1
    if state == "ROLLED_BACK":
        print(f"{task_id} is already rolled back")
        return 0
    stale = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - STALE_HOURS * 3600))
    if state in BUSY_STATES and created > stale:  # discarding under a running agent would leave it half-written
        print(f"{task_id} is {state} and may still be running; it can be discarded after {STALE_HOURS} hours")
        return 1
    error = drop_worktree(repo, wt, branch, merged=False) if branch else ""
    if error:
        print(f"could not delete branch {branch}: {error}")
        return 1
    set_state(con, task_id, "ROLLED_BACK", f"removed worktree and branch {branch}" if branch else "nothing to remove")
    return 0


def rollback_stale(con: sqlite3.Connection, only: str = "") -> int:
    """Discard every task stale_tasks() lists, one line each; one that cannot be discarded does not stop the rest.
    only: the comma-separated ids Ben saw in the confirm box, so a task that went stale since is not taken too."""
    keep = {i for i in only.split(",") if i}
    stale, failed = [(i, s) for i, s in stale_tasks(con) if not keep or i in keep], 0
    if not stale:
        print("No stale tasks to discard.")
    for task_id, state in stale:
        said = io.StringIO()
        try:
            with contextlib.redirect_stdout(said):
                code = rollback_task(con, task_id)
        except Exception as e:  # a row that cannot be read must not stop the others
            code = 1
            said.write(repr(e))
        last = (said.getvalue().strip().splitlines() or ["no reason given"])[-1]
        print(f"{task_id}: discarded ({state})" if code == 0 else f"{task_id}: not discarded: {last}")
        failed += code != 0
    return 1 if failed else 0


def merge_abort() -> int:
    """Put back what an update or undo that stopped halfway left in Agent OS's folder (Ben's click: Settings, Health,
    "Put it back"). Exit 0 when something was put back and when there was nothing to put back."""
    git, done = ROOT / ".git", []
    if left_over("index.lock"):  # a git killed mid-write; every other git write refuses while it is there
        try:
            (git / "index.lock").unlink()
        except OSError as e:
            print(f"Could not clear the lock a stopped update left in {git}: {e}")
            return 1
        done.append("cleared the lock a stopped update left")
    for head, cmd, what in (("MERGE_HEAD", "merge", "update"), ("REVERT_HEAD", "revert", "undo")):
        if (git / head).exists():
            code, out = run(["git", "-C", str(ROOT), *GIT_ID, cmd, "--abort"], timeout=120)
            if code != 0:
                print(f"Could not put back the {what} that stopped halfway: {first_line(out)}")
                return 1
            done.append(f"put back the {what} that stopped halfway")
    if not done:
        print("Nothing to put back: no update or undo stopped halfway.")
    else:
        said = " and ".join(done)
        print(said[0].upper() + said[1:] + (", so the app files are as they were before it." if "put back" in said else "."))
    return 0


def inspect_task(con: sqlite3.Connection, task_id: str) -> None:
    cur = con.execute("select * from tasks where id = ?", (task_id,))
    task = dict(zip([d[0] for d in cur.description], cur.fetchone()))
    context = task.pop("context") or ""
    for k, v in task.items():
        print(f"{k:<12} {v}")
    print()
    print_table(con, "select at, state, detail from events where task = ? order by rowid", (task_id,))
    print()
    print_table(con, "select at, role, agent, ok, seconds, tokens_in, tokens_out, cost_est_usd, prompt_version, error "
                     "from calls where task = ? order by rowid", (task_id,))
    for role, agent, data in con.execute("select role, agent, data from calls where task = ? order by rowid", (task_id,)):
        reply = json.loads(data) if data else None
        if isinstance(reply, dict):
            print(f"\n{role} ({agent}): {reply.get('verdict') or ''} {reply.get('summary') or reply.get('answer', '')}")
            for line in (x for k in ("findings", "risks", "plan") if isinstance(reply.get(k), list) for x in reply[k]):
                print(f"  - {line}")  # isinstance: older free-model replies stored a string here
    print(f"\ncontext given to the agents ({len(context)} chars):\n{context}")


def show_status(con: sqlite3.Connection, cfg: dict) -> None:
    print_table(con, "select id, state, level, agent, substr(task, 1, 60) task from tasks where state not in "
                     "('COMPLETED', 'ROLLED_BACK') and not (state = 'FAILED' and worktree is null) order by id")
    used = con.execute("select count(*) from calls where agent in ('claude', 'codex') "
                       "and at >= date('now', 'localtime')").fetchone()[0]
    print(f"\nagent calls today: {used} of {cfg['agents']['max_calls_per_day']}")


def show_usage(con: sqlite3.Connection, days: int) -> None:
    print_table(con, "select date(at) day, case when agent like 'local:%' then 'local' when agent in ('free', 'opencode') "
                     "then 'free' when agent = 'gemini' or agent like 'api:%' then 'API' else 'subscription' end kind, "
                     "agent, count(*) calls, sum(ok) ok, round(sum(seconds), 1) seconds, sum(tokens_in) tokens_in, "
                     "sum(tokens_out) tokens_out, round(sum(cost_est_usd), 2) api_rate_usd from calls "
                     "where at >= date('now', 'localtime', ?) group by day, agent order by day, agent",
                (f"-{days - 1} days",))
    print("\napi_rate_usd is Claude Code's own estimate at API prices; on the subscription it is usage, not a charge."
          "\nGemini API billing is controlled by your Google project; Gemini cost is not estimated here.")


KEPT_USAGE = (("claude", "daily"), ("codex", "daily"), ("claude", "session"))  # what HyperDesk's Activity page reads


def ccusage(kind: str, report: str) -> list[dict]:
    """ccusage's reading of the local Claude Code / Codex logs (every session, not only Agent OS's); [] if it fails.
    Not --offline: its bundled price table values every model newer than this ccusage at $0 (1.4 billion Fable 5.2 tokens
    read $0 until 2026-11-16), so it fetches the current public price list, one GET that sends nothing of ours."""
    # ponytail: with no internet ccusage falls back to the bundled table without saying so, and that count's $0 stays
    # in the ledger until the next count online; compare costs in keep_usage if that ever shows
    try:
        data = json.loads(run(["ccusage", kind, report, "--json"], 180)[1])
    except ValueError:
        return []
    return data.get({"daily": "daily", "session": "sessions", "blocks": "blocks"}[report]) or []


def paid_on() -> bool:
    """Ben's Paid API switch (HyperDesk's top bar, state\\paid.json): off stops every call billed to one of his own API
    keys (Gemini direct here, the lead finder's Claude look-ups through its own copy of this check). Subscription
    sign-ins, the free tier and local models are not paid API. Never switched: on, as before the switch existed."""
    try:
        return bool(json.loads((ROOT / "state" / "paid.json").read_text(encoding="utf-8"))["on"])
    except OSError:
        return True
    except (ValueError, KeyError, TypeError):  # a damaged switch must not spend
        return False


def keep_usage(kind: str, report: str, rows: list[dict]) -> list[dict]:
    """Store ccusage's days or sessions in the ledger and return every one ever kept, oldest first, so the totals outlive
    Claude Code's 30-day log cleanup. A count only grows: a day whose logs were partly cleaned keeps its bigger count."""
    source = f"{kind} {report}"
    keyed = [(r.get("key") or r.get("date") or f"{r.get('projectPath')}/{r.get('sessionId')}", r) for r in rows]
    with contextlib.closing(ledger()) as con:
        con.executemany("insert into usage_log values (?, ?, ?, ?) on conflict (source, key) do update set "
                        "tokens = excluded.tokens, data = excluded.data where excluded.tokens >= usage_log.tokens",
                        [(source, k, r.get("totalTokens") or 0, json.dumps(r)) for k, r in keyed])
        con.commit()
        return [json.loads(d) for (d,) in con.execute("select data from usage_log where source = ? order by key",
                                                       (source,))]


# Local-tier benchmark: the two jobs the local model really does, with the production prompts.
BENCH_CLASSIFY = [  # (expected level, task); none matches the rule table, since only rule misses reach the model
    (0, "Find every TODO comment"), (0, "Locate all calls to check_password"), (0, "Do the unit tests pass?"),
    (1, "Give an overview of the auth module"), (1, "Is the password hashing salted?"),
    (1, "Does logout invalidate the token?"),
    (2, "Session tokens never expire; make them expire after an hour"), (2, "Users can log in with any password"),
    (2, "Lower the PBKDF2 iterations to 50,000"), (2, "Expired sessions are still accepted"),
    (3, "Move session storage from memory to SQLite"),
    (3, "Split the auth module into a package with separate session and user services"),
    (3, "Introduce OAuth login next to passwords"),
]
BENCH_ANSWER = [  # (question about workspace\authdemo, strings the answer must contain, any case)
    ("Which function decides whether a session is still valid, and in which file?", ["is_session_valid", "auth.py"]),
    ("How many seconds does a session last?", ["3600"]),
    ("Which key-derivation function protects stored passwords?", ["pbkdf2"]),
    ("Which tests fail right now?", ["test_expired_session_is_rejected", "test_fresh_session_identifies_user"]),
]


def bench(cfg: dict) -> int:
    """Each local-tier candidate on classification tie-breaks and evidence answers. Writes logs\\bench.txt."""
    if why := local_unavailable(cfg):
        print(f"local tier unavailable: {why}")
        return 1
    repo = ROOT.parent / "workspace" / "authdemo"
    if not repo.is_dir():
        print(f"the answer cases need the fixture repo {repo}")
        return 1
    assert not any(rule.search(t.lower()) for _, t in BENCH_CLASSIFY for _, rule in LEVEL_RULES)
    contexts = [build_context(repo, q, test_command(repo), CONTEXT_BUDGET)[0] for q, _ in BENCH_ANSWER]
    lines = [f"Agent OS local bench  {now()}  ({len(BENCH_CLASSIFY)} classify, {len(BENCH_ANSWER)} answer cases)"]
    for alias in cfg["ollama"]["local_tier"]:
        ask_local(cfg, alias, "Reply OK.")  # load first, so no case is timed cold
        seconds, misses, invalid, right = [], [], 0, {"classify": 0, "answer": 0}
        cases = [("classify", CLASSIFY_PROMPT.format(task=t), LEVEL_SCHEMA, level, t) for level, t in BENCH_CLASSIFY]
        cases += [("answer", ANSWER_PROMPT.format(task=q, context=c), SMOKE_SCHEMA, want, q)
                  for (q, want), c in zip(BENCH_ANSWER, contexts)]
        for kind, prompt, schema, want, label in cases:
            r = ask_local(cfg, alias, prompt, schema=schema)
            seconds.append(r["seconds"])
            got = r["data"].get("level" if kind == "classify" else "answer") if isinstance(r["data"], dict) else None
            if got is None:
                invalid += 1
                misses.append(f"{kind}: {label} -> invalid reply {r['error'][:80]}")
            elif (got == want) if kind == "classify" else all(w.lower() in str(got).lower() for w in want):
                right[kind] += 1
            else:
                misses.append(f"{kind}: {label} -> {str(got)[:120]!r}")
        ask_local(cfg, alias, "Reply OK.", keep_alive=0)  # unload: the GPU is shared with games
        lines.append(f"{alias:<6} classify {right['classify']}/{len(BENCH_CLASSIFY)}  answer {right['answer']}/"
                     f"{len(BENCH_ANSWER)}  invalid JSON {invalid}  median {sorted(seconds)[len(seconds) // 2]}s  "
                     f"max {max(seconds)}s")
        lines += [f"         miss  {m}" for m in misses]
        print("\n".join(lines[-1 - len(misses):]), flush=True)
    (ROOT / "logs").mkdir(exist_ok=True)
    (ROOT / "logs" / "bench.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0


IMPROVE_DAYS = 7
# doctor checks whose WARN the self-check lists next to the FAILs: the repair chain and the daily work stop without them
GUARDS = ("opencode", "repair-models", "helpers", "self-repair", "daily-update", "claude", "codex")
LIMIT_ERROR = re.compile(r"session limit|usage limit|rate limit|at capacity|quota|\b429\b", re.I)
# Ben's to act on, not a bug (his uncommitted work, a guard that refused, a tier that is off), the repair run's own
# verdict (a Fix for it would only run the same loop again), a helper package this PC lacks or his account's credit,
# billing or key: shown, no Fix task
NOT_CODE = re.compile(r"USER_ACTION_REQUIRED|tier unavailable|not installed|not answering|not on this PC|game running|"
                      r"not running|cancelled or cleared|timed out|being prepared|needs? review|daily cap|"
                      r"changed nothing|tests still fail|could not read|no longer answers headless|No module named|"
                      r"permission requested: .*auto-rejecting|"  # opencode's wall held (2026-11-12): not a bug
                      r"credit balance|purchase credits|\bbilling\b|payment required|"
                      r"(?:invalid|incorrect) (?:x-)?api.key|authentication_error", re.I)  # 2026-12-18: out of credit
# How every self-check task opens. Until 2026-11-11 it named three files, which sent the model to the wrong place
# (the finding of 11-10 had its cause in a fourth); tasks merged before then still open with OLD_FIX.
SELF_FIX = "In Agent OS (this repo), "
OLD_FIX = "In Agent OS (this repo: agent_os.py, hyperdesk.pyw, hyperdesk.html), "
FIX_IT = "Find the cause and fix it, with a unit test that reproduces it."
# 14 server-log entries on 2026-11-08 and 11-10 had exactly this cause, and their traces named no file of the repo
READER_HINT = ("The error is in the thread the standard library starts to read a child process's output, so no frame "
               "names this repo's code. The cause is a subprocess call (subprocess.run, Popen or run_tree) that decodes "
               'the output (text=True or encoding=) without errors="replace". Find those calls in the repo\'s .py and '
               '.pyw files and add errors="replace".')


def pip_hint(error: str) -> str:
    """For an error that says a helper package is missing, which no code change cures: how Ben installs it. Else ''."""
    if not (m := re.search(r"No module named '?(\w+)", error)):
        return ""
    # ponytail: pip's name is the module's, except Pillow (the one that was missing here, 2026-10-21 to 11-10);
    # add a pair when another differs
    package = {"PIL": "Pillow"}.get(m[1], m[1])
    return (f"{m[1]} is a helper package this PC lacks, not a code bug. Install it from a normal Windows terminal: "
            f"python -m pip install {package}\nAn install made inside a Claude session lands in that app's private "
            "copy of AppData, where HyperDesk never sees it.")


def code_changed() -> str:
    """When this repo's code last changed, as the ledger writes times ('' with no code here): the newest of the
    top-level Python files, the page and its scripts."""
    times = [p.stat().st_mtime for kind in ("*.py", "*.pyw", "hyperdesk.html", "assets/*.js") for p in ROOT.glob(kind)]
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(max(times))) if times else ""


def trace_evidence(trace: str, cap: int = 1200) -> tuple[str, str]:
    """A logged traceback as evidence a small model can act on, and 'file:line in function' of its innermost frame in
    this repo ('' when no frame is ours). Whole lines only, about `cap` characters: frames go outermost first, the
    standard library's before ours; the Traceback line, our innermost frame, the last frame and the exception stay.
    (Until 2026-11-11 it was the last 500 characters: the finding of 11-10 began ", line 1075, in _bootstrap_inner",
    and a handler's own outer frames were the ones cut.) A page error's stack is innermost first with the error
    last, and short: it passes whole."""
    blocks = []  # [text, 0 theirs | 1 ours | 2 not a frame]: a frame with its source line under it
    for line in trace.splitlines():
        if not line.strip(" ^~"):  # blank, or the marks Python draws under a source line
            continue
        if FRAME.match(line):
            blocks.append([line, int(bool(repo_frame(line)))])
        elif line[0].isspace() and blocks:
            blocks[-1][0] += "\n" + line
        else:
            blocks.append([line, 2])
    frames = [i for i, b in enumerate(blocks) if b[1] < 2]
    own = [i for i in frames if blocks[i][1]]
    if frames:  # a traceback ends at its innermost frame; without one this is the page's stack, which starts there
        where = repo_frame(blocks[own[-1]][0]) if own else ""
    else:
        where = next(filter(None, map(repo_frame, trace.splitlines())), "")
    size = sum(len(b[0]) + 1 for b in blocks)
    for i in sorted(frames, key=lambda i: blocks[i][1]):  # stable: within a kind, the outermost goes first
        if size <= cap:
            break
        if i not in (frames[-1], *own[-1:]):
            size -= len(blocks[i][0]) + 1
            blocks[i][0] = None
    text = "\n".join(b[0] for b in blocks if b[0] is not None)
    if len(text) > cap:  # a message of many lines, or one endless line: its start, and the line the group is named by
        last = text[text.rfind("\n") + 1:][:300]
        head = text[:cap - len(last)]
        text = head[:head.rfind("\n") + 1] + "[...]\n" + last
    return text, where


def stale_tasks(con: sqlite3.Connection) -> list[tuple[str, str]]:
    """(id, state) of the tasks nothing runs any more: busy for over STALE_HOURS, or failed with its worktree kept
    for a look. Ben's to discard; the self-check names them."""
    return con.execute(f"select id, state from tasks where (state in ({','.join('?' * len(BUSY_STATES))}) or "
                       "state = 'FAILED' and worktree is not null) and created < datetime('now', 'localtime', ?) "
                       "order by id", (*BUSY_STATES, f"-{STALE_HOURS} hours")).fetchall()


def improve(cfg: dict) -> int:
    """Self-check with no model calls: what failed, was asked again, or cost cloud tokens in the last week; where code
    can fix it, with a ready task Ben can run on Agent OS itself (HyperDesk: Settings, Health; `run --repo` this folder,
    ends at his merge). The daily update runs it, so the list is fresh each morning. Writes logs\\improve.md,
    state\\improve.json: each finding is {what, evidence, task}, say (what Ben can do, where no code fix helps) and, where a
    button without a model fits, actions.
    A task's text stays the same from one self-check to the next (counts and thread names go in `what` only):
    HyperDesk refuses a second Fix by comparing it with the tasks already waiting or applied."""
    found, since = [], f"-{IMPROVE_DAYS} days"

    times = lambda n: "once" if n == 1 else f"{n} times"  # noqa: E731

    def add(what: str, evidence: str, task: str = "", **more) -> None:  # 1700: a trace_evidence and the hint under it
        found.append({"what": what, "evidence": evidence.strip("\n")[:1700], "task": task and SELF_FIX + task, **more})

    code, out = (0, "") if "share" in cfg else run_tests(ROOT, test_command(ROOT))  # the shared zip ships no tests
    if code == 124:  # nothing says a test fails, so there is no task: a model cannot repair a busy PC
        add("HyperDesk's own tests took too long", f"{out}, so nothing says a test fails.",
            say="Press Look again when the PC is less busy. If it happens every time, a test hangs.")
    elif code:  # the names go in the task too: after a flake, run_task's own test run passes and shows nothing
        names = "\n".join(re.findall(r"^(?:FAIL|ERROR): .*", out, re.M)) or out[-300:]
        if run_tests(ROOT, test_command(ROOT))[0] == 0:  # ponytail: one re-run tells a flake from a break
            add("One of HyperDesk's own tests fails now and then", f"{names}\n{out[-400:]}", f"these unit tests failed once and passed on a "
                f"re-run:\n{names}\nFind the race or order dependence in them and make them deterministic without "
                "weakening them.")
        else:
            add("HyperDesk's own tests fail", f"{names}\n{out[-400:]}",
                f"make the failing unit tests pass without weakening them:\n{names}")
    for name, status, detail, fix in doctor_checks(cfg):  # this PC's setup: Ben's to fix, never a code task
        if status == FAIL:  # a half-applied update is the one he can end from the list, with no model
            add(f"doctor: {name} fails", f"{detail}. {fix}", **({"actions": [{
                "label": "Put it back", "do": "merge.abort", "confirm": "End the update that stopped halfway and put "
                "the code back as it was before it started?"}]} if name == "git-state" else {}))
        elif status == WARN and name in GUARDS:
            add(f"doctor: {name} warns", f"{detail}. {fix}")
    log = ROOT / "logs" / "update.txt"
    if bad := [x for x in (log.read_text(encoding="utf-8").splitlines() if log.is_file() else []) if x.startswith("FAIL")]:
        # an install that failed or was rolled back: this PC's tools, which no change to this repo's code cures
        add("The last tool update did not finish", "\n".join(bad), say="Press Update tools to run it again.")
    hist = ROOT / "logs" / "update-history.txt"
    runs = [b for b in (hist.read_text(encoding="utf-8", errors="replace").split("\n\n") if hist.is_file() else [])
            if b.startswith("Agent OS update")][-3:]
    for u in UPDATES:  # one skip is the lock-safety rule working; three in a row and that tool never updates
        if len(runs) == 3 and len(skips := [x for b in runs for x in b.splitlines()
                                            if x.startswith(f"SKIP  {u['name']} ")]) == 3:
            add(f"{u['name']} was skipped by the last 3 updates", skips[-1],  # Ben's setup, not code
                say="Close the program named under Details, then press Update tools.")
    with contextlib.closing(ledger()) as con:
        q = lambda sql: con.execute(sql, (since,)).fetchall()  # noqa: E731
        # Fixes Ben merged (and did not undo): a failure their task quotes is not offered again unless it recurs.
        merged = [(t, at) for t, at in con.execute(
            "select t.task, max(e.at) from tasks t join events e on e.task = t.id where t.state = 'COMPLETED' and "
            "e.state = 'COMPLETED' and (e.detail like 'fast-forwarded%' or e.detail like 'merged%') group by t.id")
            if (t or "").startswith((SELF_FIX, OLD_FIX))]
        fixed = lambda text, last: any(repr(text) in t and at > last for t, at in merged)  # noqa: E731
        # The code changed after a group's newest failure and it has not happened since (2026-11-10: a cause fixed by
        # hand at 23:22, two minutes after its last entry, would have kept its Fix for a week): left out, and back by
        # itself if it recurs. Dropped before the cut to the biggest few, so an old group never hides a new one.
        changed = code_changed()
        fresh = lambda groups, newest, top: [(k, n) for k, n in groups.most_common()  # noqa: E731
                                             if newest[k][0] >= changed and not fixed(k, newest[k][0])][:top]
        errlog, cut = ROOT / "logs" / "hyperdesk-errors.txt", con.execute(
            "select datetime('now', 'localtime', ?)", (since,)).fetchone()[0]
        crashes, newest, job_trace = collections.Counter(), {}, {}
        for entry in re.split(r"^=== ", errlog.read_text(encoding="utf-8", errors="replace")
                              if errlog.is_file() else "", flags=re.M)[1:]:  # "=== <at> <where>\n<traceback>"
            head, _, trace = entry.partition("\n")
            if head[:19] >= cut and trace.strip():
                # ponytail: grouped by the exception line; one with ids never groups
                crash, place = trace.strip().splitlines()[-1][:200], head[20:].strip()
                if place.startswith("job "):  # HyperDesk logs a failed job's traceback: evidence for that job's
                    job_trace[crash] = trace  # finding below, never a second finding next to it
                    continue
                crashes[crash] += 1
                newest[crash] = (head[:19], place, trace)
        jobs, seen = collections.Counter(), {}  # seen: the newest time, and the first example (the task text stays)
        for error, sample, at in q("select error, input, created from jobs where state = 'failed' "
                                   "and created >= datetime('now', 'localtime', ?) order by created, rowid"):
            error = re.sub(r"^\[[^\]]*\]\s+FAILED\s+", "", error or "")[:160]  # a task id prefix makes each one unique
            jobs[error] += 1
            seen[error] = (at, seen[error][1] if error in seen else (sample or "")[:160])
        for error, n in fresh(jobs, seen, 5):
            sample = seen[error][1]  # the ledger keeps "Type: message"; the log's line may carry the module before it
            text, at = trace_evidence(next((t for line, t in job_trace.items() if error and error in line), ""))
            add(f"Something you asked for failed {times(n)}",
                "\n".join(filter(None, (error, f"e.g. {sample!r}", text, pip_hint(error)))),
                "" if NOT_CODE.search(error) else f"HyperDesk jobs failed{f' at {at}' if at else ''} with: {error!r} "
                f"(e.g. on {sample!r}). " + (f"Traceback:\n{text}\n" if text else "") + FIX_IT)
        for crash, n in fresh(crashes, newest, 3):
            _, place, trace = newest[crash]
            if n < 2:  # once can be a fluke; again is a bug
                continue
            text, at = trace_evidence(trace)
            where, missing, hint = f" at {at}" if at else "", pip_hint(crash), ""
            if place.split(" ")[0] == "page":  # the page's own error (/api/clienterror), whatever view was open
                kind, task = "page", (
                    f"the HyperDesk page raised this JavaScript error{where}: {crash!r}. Stack, innermost first:\n"
                    f"{text}\nFind the cause and fix it. tests\\hyperdesk_page.test.js runs the page's script against "
                    "a fake DOM: add the case there if it can show it.")
            else:
                if not at and "UnicodeDecodeError" in crash and re.search(
                        r'subprocess\.py", line \d+, in _readerthread', trace):
                    hint = READER_HINT
                thread = re.sub(r"Thread-\d+ *", "", place)  # a thread's serial name differs every time: title only
                kind, task = "server", (f"HyperDesk's server logged this error{where} ({thread}): {crash!r}. "
                                        f"{hint and hint + ' '}Traceback:\n{text}\n{FIX_IT}")
            add(f"HyperDesk's {kind} failed {n} times ({at or place})", "\n".join(filter(None, (text, hint, missing))),
                "" if missing else task)
        for name, what, note, lead, rule in (  # each note is deleted by the next run that works
                ("hyperdesk-crash.txt", "HyperDesk could not start", "Home Base can undo the last applied update.",
                 "HyperDesk fails to start", ""),
                ("agent-os-crash.txt", "The last scheduled run crashed", "Update tools runs it again.",
                 "the scheduled run (agent_os.py update under pythonw, no window) crashed",
                 " Do not run the update itself: it changes installed tools.")):
            if (note_file := ROOT / "logs" / name).is_file():
                text, at = trace_evidence(note_file.read_text(encoding="utf-8", errors="replace"))
                missing = pip_hint(text[text.rfind("\n") + 1:])
                add(what, "\n".join(filter(None, (text, note, missing))), "" if missing else
                    f"{lead}{f' at {at}' if at else ''} with:\n{text}\n{FIX_IT}{rule}")
        failed, limits, last_call = collections.Counter(), collections.Counter(), {}
        for agent, error, at in q("select agent, error, at from calls where ok = 0 and "
                                  "at >= datetime('now', 'localtime', ?) order by at, rowid"):
            if "daily cap" in error:
                continue
            if m := LIMIT_ERROR.search(error):
                limits[(agent, m.group(0).lower())] += 1
            else:  # one log file per call: group without it; as for jobs, the newest time and the first one's text
                whole = re.sub(r"\s*\(full output: [^)]*\)", "", error).strip()
                key = (agent, whole[-200:].strip())
                failed[key] += 1
                last_call[key] = (at, last_call[key][1] if key in last_call else whole[-1500:])
        if limits:  # the vendor's quota, not a bug: nothing to fix in code
            add(f"An online AI hit its limit {times(sum(limits.values()))}", "\n".join(
                f"- {agent} x{n}: {e[:160]}" for (agent, e), n in limits.most_common(4)),
                say="Nothing to do. Free online AI answers when Claude is out, and changes wait for the reset.")
        for (agent, error), n in failed.most_common(4):
            at, whole = last_call[(agent, error)]
            if fixed(error, at):
                continue
            # the stored error goes in the task itself: the worktree a model works in has no logs or state folder
            if re.search(r"credit balance|purchase credits", error, re.I):
                add("Paid AI is out of credit", f"{agent} x{n}: {error}", say="Add credit to the account behind your API "
                    "key, or switch paid AI off so nothing tries to use it.",
                    actions=[{"label": "Switch paid AI off", "do": "paid.toggle"}])
                continue
            who = {"claude": "Claude", "codex": "ChatGPT", "opencode": "The repair tool", "free": "Free online AI"}.get(
                agent, "Paid Claude" if agent.startswith("api:") else agent)
            add(f"{who} failed {times(n)}", "\n".join(filter(None, (error, pip_hint(error)))),
                "" if NOT_CODE.search(error) else f"{agent} calls failed with: {error!r}. "
                + (f"The whole error:\n{whole}\n" if len(whole) > len(error) else "") + FIX_IT)
        again = q("select input, group_concat(route, ' then ') from (select input, route, coalesce(thread, id) t from "
                  "jobs where kind = 'answer' and created >= datetime('now', 'localtime', ?) order by created) "
                  "group by t, input having count(*) > 1 limit 12")
        if again:
            lines = "\n".join(f"- {text[:120]!r}: {routes}" for text, routes in again)
            add(f"You asked {len(again)} question{'s' * (len(again) > 1)} again on another AI", lines,
                "these questions were asked again on a different model, so answer_route sent them to the wrong one "
                f"first:\n{lines}\nAdjust the word lists or thresholds in hyperdesk.pyw so similar questions go where "
                "they were answered the second time, and add them to the routing test.")
        if slow := q("select substr(route, 14), count(*), round(avg(seconds)) from jobs where route like 'answer:local:%' "
                     "and seconds > 90 and created >= datetime('now', 'localtime', ?) group by 1 order by 2 desc"):
            add(f"Answers on this PC took over 90 seconds {times(sum(n for _, n, _ in slow))}", "\n".join(
                f"- {model} x{n}, avg {s:.0f} s" for model, n, s in slow),
                say="Pick a smaller model (AI models marks the ones too big for your graphics card), or close apps that use the card.")
        spent = q("select count(*), coalesce(sum(tokens_in), 0) from calls where agent = 'claude' and role = 'answer' "
                  "and at >= datetime('now', 'localtime', ?)")[0]
        if spent[0] and (why := free_unavailable(cfg)):
            add(f"{spent[0]} Claude answer{'s' * (spent[0] > 1)} could have been free",
                f"{spent[1] // 1000}K input tokens. Free online AI is off: {why}.", say="Start the free AI router in Connections "
                "before asking." if "not running" in why else "Set up free online AI in Connections.")
        if stale := stale_tasks(con):  # one click discards them all, once Ben has read which (a delete is his to make)
            add(f"{len(stale)} unfinished change{'s' * (len(stale) > 1)} left over", "\n".join(f"agent-os rollback {i}   ({s})" for i, s in stale[:10]) +
                "\nEach removes that task's worktree and branch; the repo is untouched.",
                actions=[{"label": "Discard them", "do": "rollback", "task": "stale",
                          "only": ",".join(i for i, _ in stale), "confirm":
                          f"Throw away {len(stale)} unfinished change{'s' * (len(stale) > 1)}?\n" + "\n".join(f"{i} ({s})" for i, s in stale)
                          + "\nTheir half-made copies are removed. Your project files stay as they are."}])
    lines = [f"# Agent OS: improve  {now()}  (last {IMPROVE_DAYS} days, no model calls)", ""]
    for f in found or [{"what": "Nothing to improve: tests pass, no failures or re-asks this week.", "evidence": "",
                        "task": ""}]:
        lines += [f"## {f['what']}", f["evidence"], *([f"Task: {f['task']}"] if f["task"] else []), ""]
    print("\n".join(lines))
    write_atomic(ROOT / "logs" / "improve.md", "\n".join(lines))
    write_atomic(ROOT / "state" / "improve.json", json.dumps({"at": now(), "found": found}))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="agent-os", description="Thin controller for local and cloud coding agents.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("doctor", help="check every tool the controller depends on; writes logs\\doctor.txt")
    sub.add_parser("install", help="install the missing agent CLIs and Graphify (user scope); writes install-manifest.json")
    sub.add_parser("smoke", help="one tiny schema-checked request per tier (local, claude, codex); writes logs\\smoke.txt"
                   ).add_argument("--no-paid", action="store_true", help="test self-repair instead: free tier, opencode "
                                  "on it and on this PC, local review; no Claude or Codex call; writes logs\\selftest.txt")
    c = sub.add_parser("context", help="print the evidence an agent would get for a task (runs the repo's tests)")
    c.add_argument("task")
    c.add_argument("--repo", type=Path, default=Path.cwd())
    c.add_argument("--budget", type=int, default=4000, help="tokens")
    r = sub.add_parser("run", help="run a task: classify, build context, implement in a worktree, test, review")
    r.add_argument("task")
    r.add_argument("--repo", type=Path, default=Path.cwd(), help="a git repo inside the workspace folder")
    r.add_argument("--agent", choices=["claude", "codex", "opencode"],
                   help="implementer for this task (default: config.toml); opencode runs on the free tier, uncapped")
    r.add_argument("--level", type=int, choices=range(4), help="skip classification: 0 no model, 1 local, "
                   "2 one agent, 3 plan then implement")
    r.add_argument("--no-paid", action="store_true", help="free tier and this PC only, no Claude or Codex call: "
                   "opencode implements, the local code model reviews, level 3 runs as 2")
    q = sub.add_parser("research", help="answer a question from the web: search, fetch, read-only browser; clicks "
                       "and typing ask you in HyperDesk")
    q.add_argument("question")
    q.add_argument("--show-browser", action="store_true", help="show the browser window instead of running it hidden")
    for name, text in (("merge", "apply a task AWAITING_APPROVAL to the repo (fast-forward, else a tested merge), "
                                 "then remove its worktree; 'abort': put back an update or undo that stopped halfway"),
                       ("rollback", "discard a task: remove its worktree and branch; the repo is untouched; "
                                    "'stale': every task the self-check lists as stale"),
                       ("undo", "undo an applied task with new commits that revert its own; 'last': the newest applied"),
                       ("inspect", "everything recorded for one task, including the context its agents got")):
        p = sub.add_parser(name, help=text)
        p.add_argument("task", help="task id, any unique part of it, or 'last'")
        if name == "rollback":
            p.add_argument("--only", default="", help="with 'stale': only these comma-separated task ids")
    sub.add_parser("update", help="update the agent tools to their newest release at least 7 days old, check, roll "
                   "back on failure; writes logs\\update.txt").add_argument("--check", action="store_true",
                                                                             help="only show what would change")
    sub.add_parser("improve", help="self-check, no model calls: failures, re-asks and cloud spend this week, each with a "
                   "task to run on Agent OS itself; writes logs\\improve.md")
    sub.add_parser("bench", help="local-tier candidates on classification and evidence answers; writes logs\\bench.txt")
    sub.add_parser("status", help="open tasks and today's agent calls")
    sub.add_parser("history", help="recent tasks").add_argument("-n", type=int, default=20)
    sub.add_parser("usage", help="model calls per day: local vs subscription").add_argument("--days", type=int, default=7)
    args = ap.parse_args(argv)
    if args.cmd == "install":
        return install()
    if args.cmd == "context":
        code, top = run(["git", "-C", str(args.repo), "rev-parse", "--show-toplevel"])
        if code != 0:
            print(f"not a git repository: {args.repo}")
            return 2
        repo = Path(top)
        print(build_context(repo, args.task, test_command(repo), args.budget)[0])
        return 0
    if args.cmd == "update":
        if "share" in load_config():  # update() is Ben's toolchain policy (npm, uv, his agents): not on a friend's PC
            print("Updates are off in the shared build: install a newer HyperDesk OS zip.")
            return 0
        code = update(load_config(), args.check)
        if code is None:  # another update holds the lock and runs the self-check after itself
            return 0
        if not args.check:  # the daily task: a fresh self-check each morning, no model calls
            improve(load_config())
        return code
    if args.cmd == "improve":
        return improve(load_config())
    if args.cmd == "research":
        return research(load_config(), args.question, args.show_browser)
    if args.cmd == "run":
        cfg = load_config()
        cfg["agents"]["implementer"] = args.agent or cfg["agents"]["implementer"]
        return run_task(cfg, args.task, args.repo, args.level, args.no_paid)
    if args.cmd == "merge" and args.task == "abort":
        return merge_abort()
    if args.cmd in ("merge", "rollback", "undo", "inspect", "status", "history", "usage"):
        with contextlib.closing(ledger()) as con:
            if args.cmd == "rollback" and args.task == "stale":
                return rollback_stale(con, args.only)
            if args.cmd == "status":
                show_status(con, load_config())
            elif args.cmd == "history":
                print_table(con, "select id, created, state, level, agent, tests_before before, tests_after after, "
                                 "substr(task, 1, 60) task from tasks order by id desc limit ?", (args.n,))
            elif args.cmd == "usage":
                show_usage(con, args.days)
            elif args.cmd == "undo" and args.task == "last" and not last_merged(con):
                print("no applied task to undo")
                return 1
            elif not (task_id := last_merged(con) if args.cmd == "undo" and args.task == "last"
                      else find_task(con, args.task)):
                return 1
            elif args.cmd == "inspect":
                inspect_task(con, task_id)
            else:
                return {"merge": merge_task, "rollback": rollback_task, "undo": undo_task}[args.cmd](con, task_id)
        return 0
    if args.cmd == "smoke":
        return smoke(load_config(), args.no_paid)
    return {"doctor": doctor, "bench": bench}[args.cmd](load_config())


def crashed(kind, err, tb) -> None:
    """The script's excepthook under pythonw, which has no stderr: what stopped a scheduled run would vanish (no
    update was logged on 2026-11-05 and nothing says why). Keep the traceback where the self-check lists it."""
    with contextlib.suppress(OSError):
        write_atomic(ROOT / "logs" / "agent-os-crash.txt", "".join(traceback.format_exception(kind, err, tb)))


if __name__ == "__main__":
    if sys.stderr is None:  # pythonw: the scheduled update
        sys.excepthook = crashed
    if sys.stdout:  # None under pythonw (scheduled update): print() then writes nothing, reports still go to logs\
        sys.stdout.reconfigure(errors="replace")  # an odd character in a tool's output must not crash the report
    sys.exit(main())
