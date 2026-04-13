from unittest.mock import patch


def test_find_local_shell_prefers_powershell_on_windows(monkeypatch):
    from tools.environments import local

    monkeypatch.setattr(local, "_IS_WINDOWS", True)

    def fake_which(name):
        if name == "powershell":
            return r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
        if name == "pwsh":
            return r"C:\Program Files\PowerShell\7\pwsh.exe"
        return None

    monkeypatch.setattr(local.shutil, "which", fake_which)

    assert local._find_local_shell().endswith("powershell.exe")


def test_build_shell_args_uses_powershell_flags_on_windows(monkeypatch):
    from tools.environments import local

    monkeypatch.setattr(local, "_IS_WINDOWS", True)

    args = local._build_shell_args("powershell", "Get-Location", login=False, interactive=False)

    assert args[:2] == ["powershell", "-NoLogo"]
    assert "-NoProfile" in args
    assert "-NonInteractive" in args
    assert args[-2:] == ["-Command", "Get-Location"]


def test_local_environment_wraps_command_with_powershell_when_windows(monkeypatch):
    from tools.environments.local import LocalEnvironment

    monkeypatch.setattr("tools.environments.local._IS_WINDOWS", True)
    with patch.object(LocalEnvironment, "init_session", autospec=True, return_value=None):
        env = LocalEnvironment(cwd=r"C:\work", timeout=10)

    env._snapshot_ready = True
    wrapped = env._wrap_command("Write-Output 'hello'", r"C:\work")

    assert "Set-Location -LiteralPath" in wrapped
    assert "Invoke-Expression" in wrapped
    assert "ConvertTo-Json" in wrapped
    assert "source " not in wrapped

