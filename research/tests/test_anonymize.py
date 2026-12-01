import json

from research.anonymize import anonymize


def test_anonymize_case_and_urls():
    b = {"items": [{"url": "https://huggingface.co/OpenOrg/Foo-7B", "data": {"text": "openorg releases foo"}}]}
    out = anonymize(b, {"org": ["openorg"], "repo": ["foo"], "title": "", "authors": []})
    s = json.dumps(out).lower()
    assert "openorg" not in s and "foo" not in s and "huggingface.co" in s
    assert out["form"] == "anonymized"


def test_longest_first_and_labels(tmp_path):
    b = {"sample_id": "foo@x", "items": [{"data": {"t": "Foo-Bar by A. Kim: Big Paper"}}]}
    names = {"org": [], "repo": ["foo", "foo-bar"], "title": "Big Paper", "authors": ["A. Kim"]}
    out = anonymize(b, names, out_dir=tmp_path)
    assert out["items"][0]["data"]["t"] == "REPO_2 by AUTHOR_1: TITLE"
    assert out["sample_id"] == "foo@x"  # 식별자는 유지
    assert json.loads((tmp_path / "foo@x.anonymized.json").read_text()) == out
