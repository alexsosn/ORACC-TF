import json
import pytest
from oracc_tf import project, corpus, paths


def test_tcma_pilot_keeps_all_eight_qualified_editions(tmp_path):
    root = paths.DATA / "tcma"
    out = tmp_path / "pilot"
    report = project.build_tcma(out, source_dir=root, pilot=True)
    assert (report.documents, report.words) == (8, 916)
    api = corpus.load_tf(out)
    docs = [api.F.document_key.v(n) for n in api.F.otype.s("document")]
    assert len(set(docs)) == 8
    emar = next(n for n in api.F.otype.s("document")
                if api.F.document_key.v(n) == "tcma/emar:P531203")
    markers = json.loads(api.F.source_markers_json.v(emar))
    assert any(event["marker"].get("ref") == "P531203.41.f1" and
               event["marker"]["type"] == "field-start" for event in markers)
    for site, count in (("ugarit",5), ("emar",2), ("nuzi",1)):
        assert sum(k.startswith(f"tcma/{site}:") for k in docs) == count


def test_tcma_missing_site_stops_before_writing(tmp_path):
    root = tmp_path / "exports"
    root.mkdir()
    with pytest.raises(project.ProjectSourceError):
        project.build_tcma(tmp_path / "out", source_dir=root)
    assert not (tmp_path / "out").exists()


def test_nineveh_number_spelling_does_not_duplicate_a_slot():
    from oracc_tf import gdl
    number = {"gg": "diszless", "form": "600", "utf8": "X",
              "group": [{"t": "600"}, {"v": "1(gešʾu)", "utf8": "𒐞"}]}
    assert len(list(gdl.signs([number], word_id="P282465.l00329"))) == 1
    with pytest.raises(gdl.UnknownGDLShape):
        list(gdl.signs([{"t": "600"}], word_id="invalid"))


def test_replacement_nineveh_must_match_pinned_members(tmp_path):
    replacement = tmp_path / "replacement"
    replacement.mkdir()
    (replacement / "corpus.json").write_text('{"members": {}}')
    with pytest.raises(project.ProjectSourceError, match="membership changed"):
        project.build_tcma(tmp_path / "out", source_dir=paths.DATA / "tcma",
                           nineveh_dir=replacement)
    assert not (tmp_path / "out").exists()
