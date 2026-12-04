"""应用配置加载模块。

所有业务运行参数统一从项目根目录 config.json 读取，避免隐式环境变量覆盖。
"""

from dataclasses import dataclass
import json
from pathlib import Path


DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config.json"


@dataclass(frozen=True)
class AppConfig:
    """服务运行配置。"""

    host: str = "0.0.0.0"
    port: int = 8765
    db_path: str = "data/vocab.db"
    lookup_timeout_sec: float = 5.0
    access_token: str = ""


def load_config(config_path: str | Path | None = None) -> AppConfig:
    """从 JSON 配置文件加载服务参数；缺失字段回退到安全默认值。"""
    target = Path(config_path) if config_path else DEFAULT_CONFIG_PATH
    if not target.exists():
        return AppConfig()

    raw = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"配置文件格式错误，顶层必须是 JSON 对象: {target}")

    port = int(raw.get("port", 8765))
    if port <= 0 or port > 65535:
        raise ValueError(f"非法端口号: {port}")

    timeout = float(raw.get("lookup_timeout_sec", 5.0))
    if timeout <= 0:
        raise ValueError(f"lookup_timeout_sec 必须大于 0: {timeout}")

    db_path = str(raw.get("db_path", "data/vocab.db")).strip() or "data/vocab.db"
    host = str(raw.get("host", "0.0.0.0")).strip() or "0.0.0.0"
    access_token = str(raw.get("access_token", "")).strip()
    return AppConfig(
        host=host,
        port=port,
        db_path=db_path,
        lookup_timeout_sec=timeout,
        access_token=access_token,
    )
