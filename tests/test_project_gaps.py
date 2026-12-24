import json
import pytest
from oracc_tf import project, corpus, paths


def test_ugarit_only_explicit_empty_files_may_be_excluded(tmp_path):
    source = paths.DATA / "aemw/ugarit"
    root = tmp_path / "input"
    (root / "corpusjson").mkdir(parents=True)
    manifest = json.loads((source / "corpus.json").read_text())
    empty = "P347863"
    good = next(k for k,v in manifest["members"].items() if (source/v).stat().st_size > 10000)
    manifest["members"] = {k: manifest["members"][k] for k in (empty, good)}
    for rel in (*manifest["members"].values(), "catalogue.json"):
        (root/rel).write_bytes((source/rel).read_bytes())
    (root/"corpus.json").write_text(json.dumps(manifest))
    out = tmp_path / "result"
    def build(skip):
        return project.build_project(out, source_dir=root, project="aemw/ugarit", exclude_empty=skip)
    for skip in [(), (good,), (empty, "P999999")]:
        with pytest.raises(project.ProjectSourceError):
            build(skip)
        assert not out.exists()
    report = build((empty,))
    assert (report.source_members, report.documents, report.unreadable_source_members) == (2,1,1)
    assert report.source_hazards[0].path.name == empty+".json"
    api = corpus.load_tf(out)
    assert [api.F.text_id.v(n) for n in api.F.otype.s("document")] == [good]


def test_damage_bracket_in_sig_normalization_is_literal():
    from oracc_tf.lexemes import parse_sig, LexemeError
    sig = "@aemw/ugarit%akk-x-mbperi:ta-aq-te-ba-aš-šu₂=qabû[say//say]V'V$taqtebâššu["
    for marker in "[]":
        parsed, = parse_sig(sig[:-1]+marker)
        assert parsed.cf == "qabû"
        assert parsed.norm == "taqtebâššu"+marker
    with pytest.raises(LexemeError):
        parse_sig(sig.replace("say]", "say"))
