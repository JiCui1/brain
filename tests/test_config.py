from brain.config import load_config
import pytest


def test_project_resolution(tmp_path):
    (tmp_path / "config.toml").write_text(
        """
[projects.acme-website]
aliases = ["acme", "acme-co"]
jira = ["ACME"]
bitbucket = ["acme-website"]
donedone = [12345]
basecamp = [67890]
notion = []
"""
    )
    config = load_config(tmp_path)
    assert config.resolve_project("ACME-WEBSITE") == "acme-website"
    assert config.resolve_project("aCmE") == "acme-website"
    assert config.resolve_project("12345") == "acme-website"
    assert config.project_for_source_id("jira", "acme") == "acme-website"
    with pytest.raises(ValueError, match="Known projects: acme-website"):
        config.resolve_project("missing")
