"""data/raw の生JSONファイルから DB レコードを作り直す（Yahoo! API は呼ばない）。

抽出ルール（app/extraction.py）を改良したあとに、保存済みの生JSONで再抽出するのに使う。
docker compose run --rm app python scripts/ingest_raw.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.logging_setup import setup_logging  # noqa: E402
from app.main import get_service  # noqa: E402


def main() -> int:
    setup_logging()
    service = get_service()
    files = list(service.raw.iter_files())
    ok = failed = 0
    for path in files:
        try:
            _, products = service.ingest_file(path)
            ok += 1
            print(f"ingested {service.raw.relative(path)} ({len(products)} items)")
        except Exception as e:  # noqa: BLE001  1ファイルの失敗で全体を止めない
            failed += 1
            print(f"FAILED {service.raw.relative(path)}: {type(e).__name__}")
    print(f"files={len(files)} ok={ok} failed={failed}")
    print(f"storage: {service.repo.stats()}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
