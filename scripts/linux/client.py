"""把 Linux 本地试读和上传选项传给公用的校验接收端。"""

import argparse
import os
from pathlib import Path
import sys
import uuid

import httpx

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
from taleshelf_factory.client import receiver
from taleshelf_factory.speedlab.profiles import ENGINES
from taleshelf_factory.config import network
from taleshelf_factory.linux import api_owner, service_key


def main(command, argv):
    parser = argparse.ArgumentParser(prog=f"{command}.sh")
    parser.add_argument("--port", type=int)
    parser.add_argument(
        "--task-id", type=uuid.UUID, default=uuid.uuid4(), help="用于继续已有任务的 UUIDv4"
    )
    models = {profile.name: model for model, profile in ENGINES.items()}
    if command == "demo":
        parser.add_argument("--model", choices=models, default="qwen")
        parser.add_argument(
            "--example", choices=("section", "reading", "letter", "ferry"), default="reading"
        )
    else:
        for name in ("config", "text", "reference"):
            parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args(argv)
    if args.task_id.version != 4:
        parser.error("Use a UUIDv4 task ID.")
    port = args.port if args.port is not None else network()["api_port"]
    if not 1 <= port <= 65535:
        parser.error("Port must be between 1 and 65535.")
    if command == "demo":
        config = ROOT / "examples" / f"{args.example}.json"
        reference = ROOT / ".runtime/sample-pcm16.wav"
        if not reference.is_file():
            parser.error("Install a speech profile with ./scripts/linux/setup.sh first.")
        options = ["--model", models[args.model]]
    else:
        config, reference = args.config, args.reference
        options = ["--text", str(args.text.resolve())]
    if not api_owner(port):
        parser.error("No local API for this checkout and port. Check scripts/linux/status.sh.")
    if not os.environ.get("FACTORY_TOKEN"):
        try:
            os.environ["FACTORY_TOKEN"] = service_key(ROOT / "data")
        except FileNotFoundError:
            parser.error("Missing service key. Supply the same FACTORY_TOKEN as the API.")
    tid = str(args.task_id)
    print(f"Submitting task {tid}. Resume with --task-id {tid} and the same inputs.", flush=True)
    receiver.main(
        [
            str(config.resolve()),
            str(reference.resolve()),
            str(ROOT / "outputs" / tid),
            "--id",
            tid,
            "--port",
            str(port),
            *options,
        ]
    )


if __name__ == "__main__":
    try:
        main(sys.argv[1], sys.argv[2:])
    except (OSError, ValueError, httpx.HTTPError) as error:
        raise SystemExit(
            f"Request failed ({type(error).__name__}). Check the inputs and API status."
        ) from None
