import os

import uvicorn

from .config import AppConfig
from .web import create_app


def main() -> None:
    os.umask(0o077)
    config = AppConfig.from_env()
    # Pyrogram may create diagnostic files in the process working directory.
    # Keep them inside the writable data directory (systemd uses ProtectSystem=strict).
    os.chdir(config.data_dir)
    app = create_app(config)
    uvicorn.run(
        app,
        host=config.host,
        port=config.port,
        proxy_headers=True,
        forwarded_allow_ips="127.0.0.1",
        log_level=config.log_level.lower(),
        server_header=False,
    )


if __name__ == "__main__":
    main()
