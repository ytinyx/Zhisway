import sys
from pathlib import Path

import pytest
import yaml


def write_yaml(tmp_path: Path, data: object) -> Path:
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return path


def provider(**fields: object) -> dict[str, object]:
    return {
        "name": "Claude",
        "protocol": "anthropic",
        "api_key": "dummy-key",
        "model": "claude-example",
        **fields,
    }


def test_load_preserves_provider_order(tmp_path: Path) -> None:
    from zhisway.config import load

    path = write_yaml(
        tmp_path,
        {
            "providers": [
                provider(thinking=True),
                provider(
                    name="兼容模型",
                    protocol="openai",
                    api_key="other-dummy-key",
                    model="example-chat",
                    base_url="https://api.example.com/v1",
                ),
            ]
        },
    )

    cfg = load(str(path))

    assert [item.name for item in cfg.providers] == ["Claude", "兼容模型"]
    assert [item.protocol for item in cfg.providers] == ["anthropic", "openai"]
    assert cfg.providers[0].thinking is True
    assert cfg.providers[1].base_url == "https://api.example.com/v1"
    assert cfg.providers[1].model == "example-chat"
    assert cfg.providers[1].api_key == "other-dummy-key"
    assert "other-dummy-key" not in repr(cfg)


def test_defaults_are_none_and_false(tmp_path: Path) -> None:
    from zhisway.config import load

    path = write_yaml(tmp_path, {"providers": [provider(), provider(base_url=" \t ")]})

    assert all(
        (item.base_url, item.thinking) == (None, False) for item in load(path).providers
    )


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://127.0.0.1:8080/proxy/v1/",
        "https://fixture.test/proxy%3Fpath/v1",
        "http://[::1]:9090/api",
        "https://模型.test/v1",
    ],
)
def test_config_preserves_absolute_endpoint_paths(tmp_path, endpoint):
    from zhisway.config import load

    path = write_yaml(tmp_path, {"providers": [provider(base_url=f" {endpoint} ")]})
    assert load(path).providers[0].base_url == endpoint


@pytest.mark.parametrize(
    "endpoint",
    [
        "local-fixture/v1",
        "ftp://fixture.test/v1",
        "http:///fixture-v1",
        "http://[fixture-secret-in-invalid-authority",
        "https://fixture.test:invalid-port/v1",
        "https://fixture.test:65536/v1",
        "https://fixture.test/v1?fixture-route=secret",
        "https://fixture.test/v1?",
    ],
)
def test_config_rejects_invalid_endpoint_without_echoing_it(tmp_path, endpoint):
    from zhisway.config import ConfigError, load

    path = write_yaml(tmp_path, {"providers": [provider(base_url=endpoint)]})
    with pytest.raises(ConfigError, match=r"providers\[0\]\.base_url") as error:
        load(path)
    assert endpoint not in str(error.value)
    assert "fixture-secret-in-invalid-authority" not in str(error.value)


@pytest.mark.parametrize(
    ("data", "field"),
    [
        ("scalar", "配置"),
        ({"providers": []}, "providers"),
        ({"providers": [None]}, "providers[0]"),
        ({"providers": [provider(), provider(api_key=" ")]}, "providers[1].api_key"),
        (
            {
                "providers": [
                    provider(),
                    {"name": "No key", "protocol": "openai", "model": "example"},
                ]
            },
            "providers[1].api_key",
        ),
        ({"providers": [provider(protocol="unknown")]}, "providers[0].protocol"),
        ({"providers": [provider(model=123)]}, "providers[0].model"),
        ({"providers": [provider(base_url=123)]}, "providers[0].base_url"),
        ({"providers": [provider(thinking="false")]}, "providers[0].thinking"),
    ],
)
def test_config_error_is_readable(tmp_path: Path, data: object, field: str) -> None:
    from zhisway.config import ConfigError, load

    with pytest.raises(ConfigError) as error:
        load(write_yaml(tmp_path, data))

    assert field in str(error.value)


def test_config_missing_or_unreadable(tmp_path: Path) -> None:
    from zhisway.config import ConfigError, load

    missing = tmp_path / "missing.yaml"
    with pytest.raises(ConfigError, match="配置文件不存在"):
        load(missing)
    with pytest.raises(ConfigError, match="无法读取配置文件"):
        load(tmp_path)


def test_yaml_error_hides_secret(tmp_path: Path) -> None:
    from zhisway.config import ConfigError, load

    path = tmp_path / "config.yaml"
    path.write_text('providers:\n  - api_key: "fake-secret-in-yaml\n', encoding="utf-8")

    with pytest.raises(ConfigError) as error:
        load(path)

    assert "YAML" in str(error.value)
    assert "fake-secret-in-yaml" not in str(error.value)


@pytest.mark.parametrize("scalar", ["2026-02-31", "!!timestamp invalid-date"])
def test_cli_handles_invalid_yaml_scalar_without_traceback(
    tmp_path, monkeypatch, capsys, scalar
):
    from zhisway.cli import main

    path = tmp_path / ".zhisway" / "config.yaml"
    path.parent.mkdir()
    path.write_text(
        f"providers:\n  - name: {scalar}\n    api_key: yaml-fixture-secret\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["zhisway"])
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 1
    messages = capsys.readouterr()
    assert messages.out == ""
    assert "config.yaml" in messages.err and "YAML" in messages.err
    assert scalar not in messages.err and "yaml-fixture-secret" not in messages.err
    assert "Traceback" not in messages.err
