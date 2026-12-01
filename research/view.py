"""라벨링용 표 출력과 과거 샘플 초안."""
WEIGHT_EXT = (".safetensors", ".bin", ".pt", ".ckpt", ".gguf")


def _summary(it: dict) -> str:
    d = it["data"]
    for k in ("name", "tag", "status", "version", "avail"):
        if d.get(k):
            return str(d[k])
    if "paths" in d:
        return f"{len(d['paths'])} paths"
    if "files" in d:
        return f"{len(d['files'])} files"
    return (d.get("text") or "")[:60].replace("\n", " ")


def render(bundle: dict) -> str:
    rows = ["id | kind | evidence_type | available_since | summary"]
    rows += [f"{it['id']} | {it['kind']} | {it['evidence_type']} | {it.get('available_since')} | {_summary(it)}"
             for it in bundle["items"]]
    return "\n".join(rows)


def draft_labels(bundle: dict) -> dict[str, str]:
    """초안. 값 끝의 `?` 는 사람이 확정하라는 표시 (라벨 파일에 남으면 validate_labels 가 거부)."""
    names, paths = [], []
    for it in bundle["items"]:
        if it["kind"] == "asset":
            names.append(it["data"]["name"])
        elif it["kind"] == "hf_files":
            names += it["data"]["files"]
        elif it["kind"] == "tree":
            paths += it["data"]["paths"]
    base = lambda p: p.rsplit("/", 1)[-1].lower()  # noqa: E731
    out = {}
    if any(n.lower().endswith(WEIGHT_EXT) for n in names):
        out["model_release"] = "released?"
    if any(base(p).startswith(("infer", "demo")) or "inference/" in p.lower() for p in paths):
        out["inference_code"] = "released?"
    if any(base(p).startswith("train") for p in paths):
        out["training_code"] = "released?"
    return out
