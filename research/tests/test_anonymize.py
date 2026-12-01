import json

from research.anonymize import anonymize, anonymize_diff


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


def test_domain_and_path_words_survive():
    u = "https://huggingface.co/huggingface/smol/resolve/main/w.bin"
    out = anonymize({"sample_id": "s", "items": [{"kind": "asset", "url": u, "data": {}}]},
                    {"org": ["huggingface"], "repo": ["main"]})
    assert out["items"][0]["url"] == "https://huggingface.co/ORG_1/smol/resolve/REPO_1/w.bin"


def test_name_cut_by_cap_does_not_survive():
    full = {"sample_id": "s", "items": [{"kind": "readme", "data": {"text": "a" * 8185 + " OpenOrg-Model"}}]}
    out = anonymize(full, {"org": ["OpenOrg-Model"]})
    assert "OpenO" not in out["items"][0]["data"]["text"] and out["truncated"] == {}
    full["items"][0]["data"]["text"] = "a" * 9000 + " OpenOrg"
    assert anonymize(full, {"org": ["OpenOrg"]})["truncated"] == {"readme": 9006}


def test_anonymize_diff():
    d = {"assets": {"added": ["OpenOrg-7b.bin"]}, "readme_diff": "+see https://github.com/OpenOrg/x"}
    out = anonymize_diff(d, {"org": ["openorg"]})
    assert out["assets"]["added"] == ["ORG_1-7b.bin"] and "github.com/ORG_1/x" in out["readme_diff"]
