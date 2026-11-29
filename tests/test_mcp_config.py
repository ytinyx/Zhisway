from pathlib import Path

from zhisway.mcp.config import load_config


def test_mcp_config_merges_and_expands_only_values(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    (home / ".zhisway").mkdir(parents=True)
    (home / ".zhisway/config.yaml").write_text(
        "mcp_servers:\n  demo:\n    type: stdio\n    command: ignored\n"
        "  user-only:\n    type: stdio\n    command: python\n",
        encoding="utf-8",
    )
    (tmp_path / ".zhisway.yaml").write_text(
        "mcp_servers:\n  demo:\n    type: http\n    url: http://localhost:9000/mcp\n"
        "    headers:\n      Authorization: 'Bearer ${ZHISWAY_TEST_MCP_TOKEN}'\n"
        "      Missing: '${ZHISWAY_TEST_MCP_UNSET}'\n"
        "  process:\n    type: stdio\n    command: '${KEEP_COMMAND}'\n"
        "    args: ['${KEEP_ARGS}']\n"
        "  invalid:\n    type: stdio\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("ZHISWAY_TEST_MCP_TOKEN", "placeholder")
    monkeypatch.delenv("ZHISWAY_TEST_MCP_UNSET", raising=False)
    config = load_config(tmp_path, user_home=home)
    assert sorted(config.servers) == ["demo", "process", "user-only"]
    demo = config.servers["demo"]
    assert demo.type == "http" and not demo.command
    assert demo.headers == {"Authorization": "Bearer placeholder", "Missing": ""}
    assert config.servers["process"].command == "${KEEP_COMMAND}"
    assert config.servers["process"].args == ["${KEEP_ARGS}"]
    warnings = capsys.readouterr().err
    assert "invalid" in warnings and "ZHISWAY_TEST_MCP_UNSET" in warnings
    assert "placeholder" not in warnings


def test_mcp_config_bad_layer_leaves_other_servers(tmp_path, capsys):
    home = tmp_path / "home"
    (home / ".zhisway").mkdir(parents=True)
    (home / ".zhisway/config.yaml").write_text("bad: [", encoding="utf-8")
    (tmp_path / ".zhisway.yaml").write_text(
        "mcp_servers:\n  demo:\n    type: http\n    url: https://mcp.example.com/mcp\n",
        encoding="utf-8",
    )
    assert list(load_config(tmp_path, user_home=home).servers) == ["demo"]
    assert "权限" not in capsys.readouterr().err


def test_shipped_mcp_example_loads_without_credentials(tmp_path, capsys):
    repo = Path(__file__).resolve().parents[1]
    example = repo / "docs/superpowers/sprint-06-MCP/mcp-servers.example.yaml"
    (tmp_path / ".zhisway.yaml").write_bytes(example.read_bytes())

    config = load_config(tmp_path, user_home=tmp_path / "home")

    assert set(config.servers) == {"qinghe-local"}
    server = config.servers["qinghe-local"]
    assert server.type == "stdio" and server.command == "python"
    assert server.args == ["examples/mcp_qinghe.py"]
    assert (repo / server.args[0]).is_file()
    assert not server.env and not server.headers and not server.secrets
    assert not capsys.readouterr().err
