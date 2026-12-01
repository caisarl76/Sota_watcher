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


def _url(u, names):
    return anonymize({"sample_id": "s", "items": [{"kind": "page_text", "data": {"text": ""}, "url": u}]}, names)["items"][0]["url"]


def test_org_in_platform_subdomain_and_custom_domain():
    assert _url("https://openorg.github.io/x", {"org": ["OpenOrg"]}) == "https://ORG_1.github.io/x"
    assert _url("https://openorg.ai/x", {"org": ["OpenOrg"]}) == "https://ORG_1.ai/x"
    assert _url("https://huggingface.co/huggingface/smol", {"org": ["huggingface"]}) == "https://huggingface.co/ORG_1/smol"


def test_structural_fields_not_rewritten():
    full = {"sample_id": "s", "items": [{"id": "github.releases[0]", "kind": "release", "source": "github",
                                         "evidence_type": "server",
                                         "data": {"text": "x" * 9000 + " release"}}]}
    out = anonymize(full, {"repo": ["release", "github"]})
    it = out["items"][0]
    assert (it["id"], it["kind"], it["source"], it["evidence_type"]) == ("github.releases[0]", "release", "github", "server")
    assert it["data"]["text"].endswith("REPO_1") and "REPO_1" in it["data"]["text"]
    # kind 가 치환되면 상한이 건너뛰어진다: repo 이름이 "readme" 여도 README 는 잘려야 한다
    rd = {"sample_id": "s", "items": [{"id": "github.readme", "kind": "readme", "data": {"text": "y" * 9000}}]}
    out = anonymize(rd, {"repo": ["readme"]})
    assert out["truncated"] == {"readme": 9000} and len(out["items"][0]["data"]["text"]) == 8192
