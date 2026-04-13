from unittest.mock import MagicMock, patch


def test_format_banner_version_label_without_git_state():
    from hermes_cli import banner

    with patch.object(banner, "get_git_banner_state", return_value=None):
        value = banner.format_banner_version_label()

    assert value == f"Hermes Agent v{banner.VERSION} ({banner.RELEASE_DATE})"


def test_format_banner_version_label_on_official_main():
    from hermes_cli import banner

    with patch.object(
        banner,
        "get_git_banner_state",
        return_value={
            "origin_slug": "NousResearch/hermes-agent",
            "branch": "main",
            "base_label": "NousResearch/hermes-agent",
            "base": "b2f477a3",
            "local": "b2f477a3",
            "ahead": 0,
            "is_fork": False,
        },
    ):
        value = banner.format_banner_version_label()

    assert value.endswith("· main b2f477a3")
    assert "upstream" not in value


def test_format_banner_version_label_on_fork_branch():
    from hermes_cli import banner

    with patch.object(
        banner,
        "get_git_banner_state",
        return_value={
            "origin_slug": "TreapGoGo/hermes-agent-win",
            "branch": "windows-main",
            "base_label": "upstream",
            "base": "b2f477a3",
            "local": "af8aad31",
            "ahead": 3,
            "is_fork": True,
        },
    ):
        value = banner.format_banner_version_label()

    assert "upstream b2f477a3" in value
    assert "TreapGoGo/hermes-agent-win windows-main af8aad31" in value
    assert "+3 carried commits" in value


def test_get_git_banner_state_reads_fork_identity(tmp_path):
    from hermes_cli import banner

    repo_dir = tmp_path / "repo"
    (repo_dir / ".git").mkdir(parents=True)

    results = {
        ("git", "rev-parse", "--short=8", "upstream/main"): MagicMock(returncode=0, stdout="b2f477a3\n"),
        ("git", "rev-parse", "--short=8", "HEAD"): MagicMock(returncode=0, stdout="af8aad31\n"),
        ("git", "rev-list", "--count", "upstream/main..HEAD"): MagicMock(returncode=0, stdout="3\n"),
        ("git", "branch", "--show-current"): MagicMock(returncode=0, stdout="windows-main\n"),
        ("git", "remote", "get-url", "origin"): MagicMock(
            returncode=0, stdout="https://github.com/TreapGoGo/hermes-agent-win.git\n"
        ),
    }

    def fake_run(cmd, **kwargs):
        key = tuple(cmd)
        if key not in results:
            raise AssertionError(f"unexpected command: {cmd}")
        return results[key]

    with patch("hermes_cli.banner.subprocess.run", side_effect=fake_run):
        state = banner.get_git_banner_state(repo_dir)

    assert state == {
        "origin_slug": "TreapGoGo/hermes-agent-win",
        "branch": "windows-main",
        "base_label": "upstream",
        "base": "b2f477a3",
        "local": "af8aad31",
        "ahead": 3,
        "is_fork": True,
    }
