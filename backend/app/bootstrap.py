"""Tek seferlik açılış adımı: migration'ları uygular, ardından seed.json'u yükler.

docker compose'daki `migrate` servisi çalıştırır; API kopyaları bu adım
başarıyla bitince açılır.
"""
from pathlib import Path

from alembic import command
from alembic.config import Config

from app import seed
from app.config import SEED_PATH

BACKEND_DIR = Path(__file__).resolve().parent.parent


def main() -> None:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    command.upgrade(cfg, "head")
    seed.load(Path(SEED_PATH))


if __name__ == "__main__":
    main()
