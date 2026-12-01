from research.bundle_diff import bundle_diff
from research.view import draft_labels, render


def bundle_with(tree=None, assets=None, readme=None, hf=None, releases=None):
    items = []
    if tree is not None:
        items.append({"id": "github.tree", "kind": "tree", "evidence_type": "server", "available_since": None, "data": {"paths": tree}})
    for i, n in enumerate(assets or []):
        items.append({"id": f"github.releases[0].assets[{i}]", "kind": "asset", "evidence_type": "server", "available_since": None, "data": {"name": n}})
    for i, t in enumerate(releases or []):
        items.append({"id": f"github.releases[{i}]", "kind": "release", "evidence_type": "server", "available_since": None, "data": {"tag": t}})
    if readme is not None:
        items.append({"id": "github.readme", "kind": "readme", "evidence_type": "server", "available_since": None, "data": {"text": readme}})
    if hf is not None:
        items.append({"id": "hf.files", "kind": "hf_files", "evidence_type": "server", "available_since": None, "data": {"files": hf}})
    return {"items": items}


def test_diff_ignores_truncation_shift():
    prev = bundle_with(tree=[f"f{i:03d}.py" for i in range(300)])
    cur = bundle_with(tree=["a_new.py"] + [f"f{i:03d}.py" for i in range(300)])
    d = bundle_diff(prev, cur)
    assert d["tree"]["added"] == ["a_new.py"] and d["tree"]["removed"] == []


def test_diff_detects_added_asset():
    d = bundle_diff(bundle_with(assets=[]), bundle_with(assets=["m-13b.safetensors"]))
    assert d["assets"]["added"] == ["m-13b.safetensors"]


def test_diff_hf_releases_readme():
    d = bundle_diff(bundle_with(hf=["a"], releases=["v1"], readme="a\nb\n"),
                    bundle_with(hf=["a", "w.bin"], releases=["v1", "v2"], readme="a\nc\n"))
    assert d["hf_files"]["added"] == ["w.bin"] and d["releases"]["added"] == ["v2"]
    assert "+c" in d["readme_diff"] and "-b" in d["readme_diff"]


def test_diff_output_is_truncated_after_computing():
    d = bundle_diff(bundle_with(tree=[]), bundle_with(tree=[f"f{i}" for i in range(250)], readme="x\n" * 5000))
    assert len(d["tree"]["added"]) == 100 and d["truncated"]["tree.added"] == 250
    assert len(d["readme_diff"].encode()) <= 4096 and "readme_diff" in d["truncated"]


def test_draft_marks_need_confirmation():
    assert draft_labels(bundle_with(assets=["m.safetensors"]))["model_release"] == "released?"
    d = draft_labels(bundle_with(tree=["src/infer_x.py", "train.py"], hf=["w.gguf"]))
    assert d["inference_code"] == "released?" and d["training_code"] == "released?" and d["model_release"] == "released?"
    assert draft_labels(bundle_with(tree=["a.md"])) == {}


def test_render_table():
    out = render(bundle_with(assets=["m.bin"]))
    assert "github.releases[0].assets[0] | asset | server" in out and "m.bin" in out
