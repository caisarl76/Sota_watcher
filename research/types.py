from dataclasses import dataclass
from datetime import datetime
from typing import Literal

Avail = Literal["yes", "no", "unclear"]
RepoStatus = Literal["absent", "unclear", "public"]
EvidenceType = Literal["server", "archive", "observed", "author"]
CATEGORIES = ("model_release", "inference_code", "training_code", "dataset", "demo_space")


@dataclass(frozen=True)
class Item:            # 묶음의 증거 항목 하나
    id: str            # 예: "github.releases[0].assets[1]"  (프롬프트의 evidence.ref 가 이 값)
    source: str        # github | hf | arxiv | page | link
    kind: str          # repo | release | asset | tree | readme | commit | hf_files | arxiv_version | page_text | link_probe
    evidence_type: EvidenceType
    available_since: datetime | None
    url: str
    data: dict
