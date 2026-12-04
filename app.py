"""个人单词本服务启动入口。

默认读取项目根目录下的 config.json；可通过 --host / --port / --db-path 临时覆盖，
便于本地调试或多实例验证。
"""

import argparse
from pathlib import Path
import signal
import sys

from backend.config import load_config
from backend.db import VocabStore
from backend.lookup import LookupService
from backend.server import VocabAppContext, create_server


BASE_DIR = Path(__file__).resolve().parent


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="个人单词本 Web 服务")
    parser.add_argument("--config", default=str(BASE_DIR / "config.json"), help="配置文件路径")
    parser.add_argument("--host", default=None, help="临时覆盖监听地址")
    parser.add_argument("--port", type=int, default=None, help="临时覆盖监听端口")
    parser.add_argument("--db-path", default=None, help="临时覆盖 SQLite 数据库路径")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    cfg = load_config(args.config)
    host = args.host or cfg.host
    port = args.port if args.port is not None else cfg.port
    raw_db_path = args.db_path or cfg.db_path
    db_path = Path(raw_db_path)
    if not db_path.is_absolute():
        db_path = BASE_DIR / db_path

    store = VocabStore(db_path)
    lookup_service = LookupService(timeout_sec=cfg.lookup_timeout_sec)
    ctx = VocabAppContext(
        store=store,
        lookup_service=lookup_service,
        static_dir=BASE_DIR / "static",
        tts_timeout_sec=cfg.lookup_timeout_sec,
        access_token=cfg.access_token,
    )
    server = create_server(host, port, ctx)
    actual_port = server.server_address[1]

    def handle_sigterm(_signum: int, _frame: object) -> None:
        # 在独立线程调用 shutdown 以避免在信号处理器内死锁。
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, handle_sigterm)
    print(
        f"[vocab-book] 服务已启动: http://{host}:{actual_port} (DB: {db_path})",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[vocab-book] 正在关闭服务...", flush=True)
        server.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
