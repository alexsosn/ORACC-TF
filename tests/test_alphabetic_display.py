import json
import pytest
from oracc_tf import corpus, paths, project
from oracc_tf.alphabetic import render


@pytest.mark.parametrize("text,expected", [
    ("mrzḥ", "𐎎𐎗𐎇𐎈"), ("⸢ʾi⸣sʿ", "⸢𐎛⸣𐎒𐎓"),
    ("⸢m⸣[lk]", "⸢𐎎⸣[𐎍𐎋]"), ("nk<šy>", "𐎐𐎋<𐎌𐎊>"),
    ("[(...)]x42/½", "[(...)]x42/½"), ("ʾaʾiʾuǵś", "𐎀𐎛𐎜𐎙𐎝"),
    ("s̄s̱ẖʾĪ", "s̄s̱ẖʾĪ"), ("ṯḫ", "𐎘𐎃"),
])
def test_editorial_rendering(text, expected):
    assert render(text) == expected


def test_script_and_mixed_reading(tmp_path):
    root = paths.DATA / "aemw/ugarit"
    fixture = tmp_path / "source"
    (fixture / "corpusjson").mkdir(parents=True)
    manifest = json.loads((root / "corpus.json").read_bytes())
    ids = ["P250729", "P520790", "P520863", "P347850", "P521374"]
    manifest["members"] = {k: manifest["members"][k] for k in ids}
    for path in ["catalogue.json", *manifest["members"].values()]:
        (fixture / path).write_bytes((root / path).read_bytes())
    (fixture / "corpus.json").write_text(json.dumps(manifest))
    out = tmp_path / "tf"
    project.build_project(out, source_dir=fixture, project="aemw/ugarit")
    api = corpus.load_tf(out)
    F = api.F
    scripts = set()
    for w in F.otype.s("word"):
        raw = json.loads(F.word_json.v(w))
        if F.lang.v(w).endswith("-040"):
            scripts.add(F.lang.v(w))
            expected = render(raw["frag"])
            assert F.ugaritic.v(w) == expected
            assert api.T.text(w, descend=True).strip() == expected
            assert api.T.text(w, fmt="text-orig-unicode", descend=True).strip() == expected
            for slot in api.L.d(w, otype="sign"):
                assert not F.utf8.v(slot)
        else:
            assert F.ugaritic.v(w) is None
            assert api.T.text(w, descend=True) == api.T.text(w, fmt="text-source-full", descend=True)
    assert scripts == {"uga-040", "hit-040", "xhu-040"}
    word = next(w for w in F.otype.s("word") if F.source_id.v(w) == "P250729.l01e17")
    line, = api.E.word_line.f(word)
    assert "𐎎𐎗𐎇𐎈" in api.T.text(line, descend=True)
    assert "mrzḥ" in api.T.text(line, fmt="text-trans-full", descend=True)
