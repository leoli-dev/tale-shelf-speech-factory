"""只启动指定组件，避免加载其他模型的依赖。"""

import sys
import runpy

COMMANDS = {
    "api": "api.server",
    "https": "gateway.server",
    "certificates": "gateway.tls",
    "receive": "client.receiver",
    "gpu": "workers.gpu",
    "asr": "workers.asr",
}


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        raise SystemExit("Choose a component: " + ", ".join(COMMANDS))
    target = COMMANDS[sys.argv.pop(1)]
    runpy.run_module("taleshelf_factory." + target, run_name="__main__")


if __name__ == "__main__":
    main()
