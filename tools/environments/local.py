"""Local execution environment — spawn-per-call with session snapshot."""

import os
import platform
import shutil
import signal
import subprocess
import tempfile

from tools.environments.base import BaseEnvironment, _pipe_stdin

_IS_WINDOWS = platform.system() == "Windows"


# Hermes-internal env vars that should NOT leak into terminal subprocesses.
_HERMES_PROVIDER_ENV_FORCE_PREFIX = "_HERMES_FORCE_"


def _build_provider_env_blocklist() -> frozenset:
    """Derive the blocklist from provider, tool, and gateway config."""
    blocked: set[str] = set()

    try:
        from hermes_cli.auth import PROVIDER_REGISTRY
        for pconfig in PROVIDER_REGISTRY.values():
            blocked.update(pconfig.api_key_env_vars)
            if pconfig.base_url_env_var:
                blocked.add(pconfig.base_url_env_var)
    except ImportError:
        pass

    try:
        from hermes_cli.config import OPTIONAL_ENV_VARS
        for name, metadata in OPTIONAL_ENV_VARS.items():
            category = metadata.get("category")
            if category in {"tool", "messaging"}:
                blocked.add(name)
            elif category == "setting" and metadata.get("password"):
                blocked.add(name)
    except ImportError:
        pass

    blocked.update({
        "OPENAI_BASE_URL",
        "OPENAI_API_KEY",
        "OPENAI_API_BASE",
        "OPENAI_ORG_ID",
        "OPENAI_ORGANIZATION",
        "OPENROUTER_API_KEY",
        "ANTHROPIC_BASE_URL",
        "ANTHROPIC_TOKEN",
        "CLAUDE_CODE_OAUTH_TOKEN",
        "LLM_MODEL",
        "GOOGLE_API_KEY",
        "DEEPSEEK_API_KEY",
        "MISTRAL_API_KEY",
        "GROQ_API_KEY",
        "TOGETHER_API_KEY",
        "PERPLEXITY_API_KEY",
        "COHERE_API_KEY",
        "FIREWORKS_API_KEY",
        "XAI_API_KEY",
        "HELICONE_API_KEY",
        "PARALLEL_API_KEY",
        "FIRECRAWL_API_KEY",
        "FIRECRAWL_API_URL",
        "TELEGRAM_HOME_CHANNEL",
        "TELEGRAM_HOME_CHANNEL_NAME",
        "DISCORD_HOME_CHANNEL",
        "DISCORD_HOME_CHANNEL_NAME",
        "DISCORD_REQUIRE_MENTION",
        "DISCORD_FREE_RESPONSE_CHANNELS",
        "DISCORD_AUTO_THREAD",
        "SLACK_HOME_CHANNEL",
        "SLACK_HOME_CHANNEL_NAME",
        "SLACK_ALLOWED_USERS",
        "WHATSAPP_ENABLED",
        "WHATSAPP_MODE",
        "WHATSAPP_ALLOWED_USERS",
        "SIGNAL_HTTP_URL",
        "SIGNAL_ACCOUNT",
        "SIGNAL_ALLOWED_USERS",
        "SIGNAL_GROUP_ALLOWED_USERS",
        "SIGNAL_HOME_CHANNEL",
        "SIGNAL_HOME_CHANNEL_NAME",
        "SIGNAL_IGNORE_STORIES",
        "HASS_TOKEN",
        "HASS_URL",
        "EMAIL_ADDRESS",
        "EMAIL_PASSWORD",
        "EMAIL_IMAP_HOST",
        "EMAIL_SMTP_HOST",
        "EMAIL_HOME_ADDRESS",
        "EMAIL_HOME_ADDRESS_NAME",
        "GATEWAY_ALLOWED_USERS",
        "GH_TOKEN",
        "GITHUB_APP_ID",
        "GITHUB_APP_PRIVATE_KEY_PATH",
        "GITHUB_APP_INSTALLATION_ID",
        "MODAL_TOKEN_ID",
        "MODAL_TOKEN_SECRET",
        "DAYTONA_API_KEY",
    })
    return frozenset(blocked)


_HERMES_PROVIDER_ENV_BLOCKLIST = _build_provider_env_blocklist()


def _sanitize_subprocess_env(base_env: dict | None, extra_env: dict | None = None) -> dict:
    """Filter Hermes-managed secrets from a subprocess environment."""
    try:
        from tools.env_passthrough import is_env_passthrough as _is_passthrough
    except Exception:
        _is_passthrough = lambda _: False  # noqa: E731

    sanitized: dict[str, str] = {}

    for key, value in (base_env or {}).items():
        if key.startswith(_HERMES_PROVIDER_ENV_FORCE_PREFIX):
            continue
        if key not in _HERMES_PROVIDER_ENV_BLOCKLIST or _is_passthrough(key):
            sanitized[key] = value

    for key, value in (extra_env or {}).items():
        if key.startswith(_HERMES_PROVIDER_ENV_FORCE_PREFIX):
            real_key = key[len(_HERMES_PROVIDER_ENV_FORCE_PREFIX):]
            sanitized[real_key] = value
        elif key not in _HERMES_PROVIDER_ENV_BLOCKLIST or _is_passthrough(key):
            sanitized[key] = value

    # Per-profile HOME isolation for background processes (same as _make_run_env).
    from hermes_constants import get_subprocess_home
    _profile_home = get_subprocess_home()
    if _profile_home:
        sanitized["HOME"] = _profile_home
        if _IS_WINDOWS:
            sanitized["USERPROFILE"] = _profile_home

    return sanitized


def _find_local_shell() -> str:
    """Find the default local shell for command execution."""
    if not _IS_WINDOWS:
        return (
            shutil.which("bash")
            or ("/usr/bin/bash" if os.path.isfile("/usr/bin/bash") else None)
            or ("/bin/bash" if os.path.isfile("/bin/bash") else None)
            or os.environ.get("SHELL")
            or "/bin/sh"
        )

    custom = os.environ.get("HERMES_WINDOWS_SHELL")
    if custom and os.path.isfile(custom):
        return custom

    for name in ("powershell", "pwsh"):
        found = shutil.which(name)
        if found:
            return found

    raise RuntimeError(
        "PowerShell not found. Hermes Agent requires Windows PowerShell or PowerShell 7 on Windows."
    )


def _build_shell_args(
    shell: str,
    cmd_string: str,
    *,
    login: bool = False,
    interactive: bool = False,
) -> list[str]:
    """Build argv for the platform-native local shell."""
    if _IS_WINDOWS:
        args = [shell, "-NoLogo", "-ExecutionPolicy", "Bypass"]
        if not login:
            args.append("-NoProfile")
        if not interactive:
            args.append("-NonInteractive")
        args.extend(["-Command", cmd_string])
        return args

    if interactive:
        return [shell, "-lic", cmd_string]
    if login:
        return [shell, "-l", "-c", cmd_string]
    return [shell, "-c", cmd_string]


def _powershell_quote(value: str) -> str:
    """Quote a string as a PowerShell single-quoted literal."""
    return "'" + str(value).replace("'", "''") + "'"


def _windows_cwd_expression(cwd: str) -> str:
    """Return a PowerShell expression that resolves *cwd*."""
    normalized = str(cwd or "").strip()
    if normalized in {"", "."}:
        return "(Get-Location).ProviderPath"
    if normalized == "~":
        return "$HOME"
    if normalized.startswith("~/") or normalized.startswith("~\\"):
        suffix = normalized[2:].replace("/", "\\")
        return f"(Join-Path $HOME {_powershell_quote(suffix)})"
    return _powershell_quote(normalized)


# Backward compat — process_registry.py imports these names
_find_bash = _find_local_shell
_find_shell = _find_local_shell


# Standard PATH entries for environments with minimal PATH.
_SANE_PATH = (
    "/opt/homebrew/bin:/opt/homebrew/sbin:"
    "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
)
_WINDOWS_SANE_PATH_ENTRIES = (
    os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32"),
    os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "WindowsPowerShell", "v1.0"),
    os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WindowsApps"),
)


def _make_run_env(env: dict) -> dict:
    """Build a run environment with a sane PATH and provider-var stripping."""
    try:
        from tools.env_passthrough import is_env_passthrough as _is_passthrough
    except Exception:
        _is_passthrough = lambda _: False  # noqa: E731

    merged = dict(os.environ | env)
    run_env = {}
    for k, v in merged.items():
        if k.startswith(_HERMES_PROVIDER_ENV_FORCE_PREFIX):
            real_key = k[len(_HERMES_PROVIDER_ENV_FORCE_PREFIX):]
            run_env[real_key] = v
        elif k not in _HERMES_PROVIDER_ENV_BLOCKLIST or _is_passthrough(k):
            run_env[k] = v
    existing_path = run_env.get("PATH", "")
    if _IS_WINDOWS:
        path_entries = [p for p in existing_path.split(";") if p]
        normalized = {os.path.normcase(p) for p in path_entries}
        for entry in _WINDOWS_SANE_PATH_ENTRIES:
            if entry and os.path.normcase(entry) not in normalized:
                path_entries.append(entry)
                normalized.add(os.path.normcase(entry))
        if path_entries:
            run_env["PATH"] = ";".join(path_entries)
    else:
        if "/usr/bin" not in existing_path.split(":"):
            run_env["PATH"] = f"{existing_path}:{_SANE_PATH}" if existing_path else _SANE_PATH

    # Per-profile HOME isolation: redirect system tool configs (git, ssh, gh,
    # npm …) into {HERMES_HOME}/home/ when that directory exists.  Only the
    # subprocess sees the override — the Python process keeps the real HOME.
    from hermes_constants import get_subprocess_home
    _profile_home = get_subprocess_home()
    if _profile_home:
        run_env["HOME"] = _profile_home
        if _IS_WINDOWS:
            run_env["USERPROFILE"] = _profile_home

    return run_env


class LocalEnvironment(BaseEnvironment):
    """Run commands directly on the host machine.

    Spawn-per-call: every execute() spawns a fresh bash process.
    Session snapshot preserves env vars across calls.
    CWD persists via file-based read after each command.
    """

    def __init__(self, cwd: str = "", timeout: int = 60, env: dict = None):
        super().__init__(cwd=cwd or os.getcwd(), timeout=timeout, env=env)
        if _IS_WINDOWS:
            temp_dir = self.get_temp_dir()
            self._snapshot_path = os.path.join(temp_dir, f"hermes-snap-{self._session_id}.json")
            self._cwd_file = os.path.join(temp_dir, f"hermes-cwd-{self._session_id}.txt")
        self.init_session()

    def get_temp_dir(self) -> str:
        """Return a shell-safe writable temp dir for local execution.

        Termux does not provide /tmp by default, but exposes a POSIX TMPDIR.
        Prefer POSIX-style env vars when available, keep using /tmp on regular
        Unix systems, and only fall back to tempfile.gettempdir() when it also
        resolves to a POSIX path.

        Check the environment configured for this backend first so callers can
        override the temp root explicitly (for example via terminal.env or a
        custom TMPDIR), then fall back to the host process environment.
        """
        for env_var in ("TMPDIR", "TMP", "TEMP"):
            candidate = self.env.get(env_var) or os.environ.get(env_var)
            if _IS_WINDOWS:
                if candidate and os.path.isdir(candidate):
                    return candidate
            elif candidate and candidate.startswith("/"):
                return candidate.rstrip("/") or "/"

        if os.path.isdir("/tmp") and os.access("/tmp", os.W_OK | os.X_OK):
            return "/tmp"

        candidate = tempfile.gettempdir()
        if _IS_WINDOWS:
            return candidate
        if candidate.startswith("/"):
            return candidate.rstrip("/") or "/"

        return "/tmp"

    def init_session(self):
        """Capture the starting shell environment for later commands."""
        if not _IS_WINDOWS:
            return super().init_session()

        bootstrap = (
            "$__hermes_env = @{}; "
            "Get-ChildItem Env: | ForEach-Object { $__hermes_env[$_.Name] = $_.Value }; "
            f"$__hermes_env | ConvertTo-Json -Compress | Set-Content -LiteralPath {_powershell_quote(self._snapshot_path)} -Encoding utf8; "
            f"$__hermes_pwd = (Get-Location).ProviderPath; "
            f"Set-Content -LiteralPath {_powershell_quote(self._cwd_file)} -Value $__hermes_pwd -Encoding utf8; "
            'Write-Output ""; '
            f'Write-Output ("{self._cwd_marker}{{0}}{self._cwd_marker}" -f $__hermes_pwd)'
        )
        try:
            proc = self._run_bash(bootstrap, login=True, timeout=self._snapshot_timeout)
            result = self._wait_for_process(proc, timeout=self._snapshot_timeout)
            self._snapshot_ready = True
            self._update_cwd(result)
        except Exception:
            self._snapshot_ready = False

    def _wrap_command(self, command: str, cwd: str) -> str:
        """Build the platform-native wrapper script for a command."""
        if not _IS_WINDOWS:
            return super()._wrap_command(command, cwd)

        escaped_command = command.replace("'", "''")
        cwd_expr = _windows_cwd_expression(cwd)
        parts = []
        if self._snapshot_ready:
            parts.append(f"$__hermes_snapshot_path = {_powershell_quote(self._snapshot_path)}")
            parts.append(
                "if (Test-Path $__hermes_snapshot_path) { "
                "try { "
                "$__hermes_saved = Get-Content $__hermes_snapshot_path -Raw | ConvertFrom-Json -AsHashtable; "
                "$__hermes_keep = @{}; "
                "foreach ($__hermes_entry in $__hermes_saved.GetEnumerator()) { "
                "$__hermes_keep[$__hermes_entry.Key] = $true; "
                "Set-Item -Path ('Env:' + $__hermes_entry.Key) -Value ([string]$__hermes_entry.Value) "
                "} "
                "Get-ChildItem Env: | ForEach-Object { "
                "if (-not $__hermes_keep.ContainsKey($_.Name)) { "
                "Remove-Item -Path ('Env:' + $_.Name) -ErrorAction SilentlyContinue "
                "} "
                "} "
                "} catch {} "
                "}"
            )
        parts.append(
            f"try {{ Set-Location -LiteralPath {cwd_expr} }} catch {{ exit 126 }}"
        )
        parts.append(f"Invoke-Expression {_powershell_quote(escaped_command)}")
        parts.append(
            "if ($null -ne $global:LASTEXITCODE) { $__hermes_ec = [int]$global:LASTEXITCODE } "
            "elseif ($?) { $__hermes_ec = 0 } "
            "else { $__hermes_ec = 1 }"
        )
        if self._snapshot_ready:
            parts.append(
                "$__hermes_out = @{}; "
                "Get-ChildItem Env: | ForEach-Object { $__hermes_out[$_.Name] = $_.Value }; "
                f"$__hermes_out | ConvertTo-Json -Compress | Set-Content -LiteralPath {_powershell_quote(self._snapshot_path)} -Encoding utf8"
            )
        parts.append("$__hermes_pwd = (Get-Location).ProviderPath")
        parts.append(
            f"Set-Content -LiteralPath {_powershell_quote(self._cwd_file)} -Value $__hermes_pwd -Encoding utf8"
        )
        parts.append('Write-Output ""')
        parts.append(
            f'Write-Output ("{self._cwd_marker}{{0}}{self._cwd_marker}" -f $__hermes_pwd)'
        )
        parts.append("exit $__hermes_ec")
        return "\n".join(parts)

    def _run_bash(self, cmd_string: str, *, login: bool = False,
                  timeout: int = 120,
                  stdin_data: str | None = None) -> subprocess.Popen:
        shell = _find_local_shell()
        args = _build_shell_args(shell, cmd_string, login=login, interactive=False)
        run_env = _make_run_env(self.env)

        proc = subprocess.Popen(
            args,
            text=True,
            env=run_env,
            encoding="utf-8",
            errors="replace",
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.PIPE if stdin_data is not None else subprocess.DEVNULL,
            preexec_fn=None if _IS_WINDOWS else os.setsid,
        )

        if stdin_data is not None:
            _pipe_stdin(proc, stdin_data)

        return proc

    def _kill_process(self, proc):
        """Kill the entire process group (all children)."""
        try:
            if _IS_WINDOWS:
                subprocess.run(
                    ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                    capture_output=True,
                    timeout=5,
                )
            else:
                pgid = os.getpgid(proc.pid)
                os.killpg(pgid, signal.SIGTERM)
                try:
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    os.killpg(pgid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            try:
                proc.kill()
            except Exception:
                pass

    def _update_cwd(self, result: dict):
        """Read CWD from temp file (local-only, no round-trip needed)."""
        try:
            cwd_path = open(self._cwd_file).read().strip()
            if cwd_path:
                self.cwd = cwd_path
        except (OSError, FileNotFoundError):
            pass

        # Still strip the marker from output so it's not visible
        self._extract_cwd_from_output(result)

    def cleanup(self):
        """Clean up temp files."""
        for f in (self._snapshot_path, self._cwd_file):
            try:
                os.unlink(f)
            except OSError:
                pass
