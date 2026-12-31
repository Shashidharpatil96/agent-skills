"""Nightly import."""
import csv
import logging
import time

log = logging.getLogger(__name__)
BATCH = 500


class Importer:
    def __init__(self, db, clock=time.time):
        self.db = db
        self.clock = clock

    @retry(times=5, backoff=2.0)
    def load(self, path, dry_run=False):
        rows = []
        with open(path, newline="", encoding="utf-8-sig") as handle:
            for row in csv.DictReader(handle):
                if not row.get("sku"):
                    log.warning("skipping row without sku: %r", row)
                    continue
                row["price"] = round(float(row["price"]), 2)
                rows.append(row)
        if dry_run:
            return len(rows)
        with self.db.transaction():
            for start in range(0, len(rows), BATCH):
                self.db.insert_many("items", rows[start:start + BATCH])
            self.db.execute("UPDATE meta SET imported_at = ?", (self.clock(),))
        log.info("imported %d rows", len(rows))
        return len(rows)
