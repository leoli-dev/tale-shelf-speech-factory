import pytest
from taleshelf_factory.config import network


def test_defaults(tmp_path):
    env = tmp_path / ".env"
    assert network(env) == {"api_port": 8786, "https_port": 8787}
    with pytest.raises(ValueError):
        network(env, https=True)


def test_network_settings(tmp_path):
    env = tmp_path / ".env"
    env.write_text(
        "# comment\nTSF_API_PORT = 18786\nTSF_HTTPS_PORT='18787' # port\n"
        "TSF_HTTPS_BIND=10.0.0.1\nTSF_ALLOWED_IPS=10.0.0.2, 10.0.0.3\n",
        encoding="utf-8-sig",
    )
    assert network(env, https=True) == dict(
        api_port=18786, https_port=18787, bind="10.0.0.1", client=["10.0.0.2", "10.0.0.3"]
    )


@pytest.mark.parametrize(
    "content",
    [
        "TSF_API_PORT=0",
        "TSF_API_PORT=65536",
        "TSF_API_PORT=8787",
        "TSF_API_PORT=1\nTSF_API_PORT=2",
        "TSF_API_PORT=$(whoami)",
        "TSF_UNKNOWN=abc",
        "TSF_HTTPS_BIND=10.0.0.1",
        "TSF_ALLOWED_IPS=*",
        "TSF_HTTPS_BIND=0.0.0.0\nTSF_ALLOWED_IPS=10.0.0.1",
        "TSF_HTTPS_BIND=10.0.0.1\nTSF_ALLOWED_IPS=10.0.0.2,",
        "TSF_HTTPS_BIND=10.0.0.1\nTSF_ALLOWED_IPS=10.0.0.2,10.0.0.2",
    ],
)
def test_reject_bad_config(tmp_path, content):
    env = tmp_path / ".env"
    env.write_text(content)
    with pytest.raises(ValueError):
        network(env)
