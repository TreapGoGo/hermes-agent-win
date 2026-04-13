from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]


def _read(relpath: str) -> str:
    return (REPO_ROOT / relpath).read_text(encoding="utf-8")


def test_windows_installers_point_to_fork():
    ps1 = _read("scripts/install.ps1")
    cmd = _read("scripts/install.cmd")

    assert "TreapGoGo/hermes-agent-win" in ps1
    assert "TreapGoGo/hermes-agent-win" in cmd
    assert "NousResearch/hermes-agent" not in cmd


def test_bash_installer_windows_hint_points_to_fork():
    install_sh = _read("scripts/install.sh")
    assert "TreapGoGo/hermes-agent-win" in install_sh
    assert "irm https://raw.githubusercontent.com/TreapGoGo/hermes-agent-win/windows-main/scripts/install.ps1 | iex" in install_sh


def test_readme_advertises_windows_preview():
    readme = _read("README.md")

    assert "Windows Preview" in readme
    assert "install.ps1" in readme


def test_windows_installer_verifies_and_launches_hermes():
    ps1 = _read("scripts/install.ps1")

    assert '[string]$Branch = "windows-main"' in ps1
    assert "function Resolve-GitBashPath" in ps1
    assert "HERMES_GIT_BASH_PATH" in ps1
    assert "function Test-HermesStartup" in ps1
    assert "& $hermesCmd version" in ps1
    assert "Launch Hermes in this PowerShell window now?" in ps1
    assert "This PowerShell window is ready right now" in ps1


def test_windows_ci_runs_hermes_cli_smoke():
    workflow = _read(".github/workflows/tests.yml")

    assert "windows-smoke:" in workflow
    assert ".\\.venv\\Scripts\\hermes.exe version" in workflow
    assert ".\\.venv\\Scripts\\python.exe -m hermes_cli.main --version" in workflow


def test_windows_dependencies_include_menu_and_qr_support():
    pyproject = _read("pyproject.toml")

    assert "windows-curses>=2.4.0,<3; sys_platform == 'win32'" in pyproject
    assert "qrcode>=8.2,<9" in pyproject
