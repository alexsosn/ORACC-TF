import json
from oracc_tf import paths


def test_pinned_ebla_real_bilingual_source():
    root = paths.DATA / "dcclt/ebla"
    manifest = json.loads((root / "corpus.json").read_text())
    assert manifest["project"] == "dcclt/ebla"
    assert len(manifest["members"]) == 156
    assert sum((root / rel).stat().st_size == 0 for rel in manifest["members"].values()) == 47
    stack = [json.loads((root / manifest["members"]["P241398"]).read_text())]
    tags = set()
    while stack:
        node = stack.pop()
        stack.extend(node.get("cdl", []))
        if node.get("node") == "l":
            tags.add(node["f"]["lang"])
    assert {"akk-x-earakk", "sux"} <= tags
