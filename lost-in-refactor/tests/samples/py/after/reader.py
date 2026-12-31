import csv
import logging

log = logging.getLogger(__name__)


def read_rows(path):
    records = []
    with open(path, newline="", encoding="utf-8") as handle:
        for record in csv.DictReader(handle):
            if not record.get("sku"):
                continue
            record["price"] = round(
                float(record["price"]), 2)
            records.append(record)
    return records
