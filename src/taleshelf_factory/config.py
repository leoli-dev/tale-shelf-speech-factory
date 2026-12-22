"""只读取语音工厂的网络配置，不执行 .env 文件或导出其中的值。"""

import argparse
import ipaddress
import json
from pathlib import Path
import re

ENV = Path(__file__).resolve().parents[2] / ".env"
KEYS = {"TSF_API_PORT", "TSF_HTTPS_PORT", "TSF_HTTPS_BIND", "TSF_ALLOWED_IPS"}


def read_env(path):
    values = {}
    if not path.exists():
        return values
    for number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        key = key.strip()
        if not sep or key not in KEYS or key in values:
            raise ValueError(f"Unknown, malformed or duplicate network setting on .env line {number}")
        value = re.split(r"\s+#", value, maxsplit=1)[0].strip()
        if len(value) >= 2 and value[0] in "\"'" and value[-1] == value[0]:
            value = value[1:-1].strip()
        values[key] = value
    return values


def network(path=ENV, *, https=False):
    values = read_env(path)

    def port(key, default):
        raw = values.get(key, str(default))
        if not re.fullmatch(r"[1-9][0-9]{0,4}", raw) or int(raw) > 65535:
            raise ValueError(f"Invalid {key}")
        return int(raw)

    api = port("TSF_API_PORT", 8786)
    public = port("TSF_HTTPS_PORT", 8787)
    if api == public:
        raise ValueError("API and HTTPS ports must differ")
    cfg = {"api_port": api, "https_port": public}
    bind = values.get("TSF_HTTPS_BIND", "")
    raw = values.get("TSF_ALLOWED_IPS", "")
    if not bind and not raw and not https:
        return cfg
    clients = [entry.strip() for entry in raw.split(",")]
    addresses = [bind, *clients]
    private = [ipaddress.ip_network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]
    for value in addresses:
        try:
            ip = ipaddress.IPv4Address(value)
        except ValueError:
            raise ValueError(
                "Set TSF_HTTPS_BIND and TSF_ALLOWED_IPS to individual IPv4 addresses"
            ) from None
        if not any(ip in net for net in private):
            raise ValueError("Use private IPv4 addresses only")
    if len(set(addresses)) != len(addresses):
        raise ValueError("All addresses must differ")
    return dict(cfg, bind=bind, client=clients)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--https", action="store_true")
    try:
        print(json.dumps(network(https=parser.parse_args().https)))
    except (ValueError, OSError) as error:
        parser.error(str(error))
