"""What two-truths predicts for Shapes.java. Compared with the real Jackson in test_two_truths.py."""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "scripts"))
from java_side import JavaSide  # noqa: E402


def predict():
    path = os.path.join(HERE, "Shapes.java")
    with open(path, encoding="utf-8") as f:
        side = JavaSide([(path, f.read())], {})
    out = {}
    for cls in side.types:
        if cls.name in ("Shapes", "Base", "Address"):
            continue
        written = side.resolve((cls.name, ()), cls, {})
        if "values" in written:
            out[cls.name] = {"values": written["values"]}
            continue
        read = side.resolve((cls.name, ()), cls, {}, reading=True)
        aliases = [a for p in read["fields"].values() for a in p.aliases]
        out[cls.name] = {"writes": sorted(written["fields"]), "reads": sorted(list(read["fields"]) + aliases)}
    return out


def candidates():
    """Every name worth offering to Jackson: both the predictions and the plain Java names."""
    import re
    with open(os.path.join(HERE, "Shapes.java"), encoding="utf-8") as f:
        text = f.read()
    names = {n for s in predict().values() for k in ("writes", "reads") for n in s.get(k, [])}
    names |= set(re.findall(r"(\w+)(?: = [^;]*)?;", text)) | set(re.findall(r'"([a-z_A-Z]+)"', text))
    for getter in re.findall(r"\b(?:get|set|is)([A-Z]\w*)\(", text):
        names |= {getter, getter[0].lower() + getter[1:], getter.lower()}
    return sorted(names)
