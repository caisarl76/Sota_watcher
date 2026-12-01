"""과제 카드 + (선택) 판정 절차 + 입력 조립. 조건 사이에 달라지는 것은 절차 절 하나뿐이다."""
import hashlib
import json
import re
from pathlib import Path

_DIR = Path(__file__).parent / "prompts"
TEACHER_DIR = _DIR


def _dump(obj) -> str:
    # bytes 값(teacher files)은 hex 문자열로 직렬화한다.
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
                      default=lambda o: o.hex() if isinstance(o, bytes) else TypeError(o))


def input_hash(inputs: dict) -> str:
    return hashlib.sha256(_dump(inputs).encode()).hexdigest()[:8]


def load_schema(name: str) -> dict:
    return json.loads((_DIR / "schemas" / f"{name}.json").read_text(encoding="utf-8"))


def card_text() -> str:
    return (_DIR / "task_card.md").read_text(encoding="utf-8")


def prompt_hash(card: str, procedure: str | None, schema: dict) -> str:
    return hashlib.sha256(f"{card}\n{procedure or ''}\n{_dump(schema)}".encode()).hexdigest()[:8]


def _card(section: str) -> str:
    """task_card.md 의 공통 절 + 지정한 절(`# 상태 판정` / `# 변경 분류`)."""
    parts = re.split(r"(?m)^(?=# )", card_text())
    picked = [p for p in parts if p.startswith(f"# {section}")]
    if not picked:
        raise ValueError(f"task card section not found: {section}")
    return "".join(p for p in parts if p.startswith("# 과제 카드")).rstrip() + "\n\n" + picked[0].rstrip()


def _procedure(procedure: str | None) -> str:
    return f"\n\n## 판정 절차\n{procedure}" if procedure else ""


def build_state_prompt(bundle: dict, procedure: str | None) -> str:
    return f"{_card('상태 판정')}{_procedure(procedure)}\n\n## 증거 묶음\n{_dump(bundle)}\n"


def build_change_prompt(prev: dict, cur: dict, diff: dict, prev_state: dict, procedure: str | None) -> str:
    return (
        f"{_card('변경 분류')}{_procedure(procedure)}\n\n"
        f"## 이전 묶음\n{_dump(prev)}\n\n## 현재 묶음\n{_dump(cur)}\n\n"
        f"## 차이\n{_dump(diff)}\n\n## 이전 상태\n{_dump(prev_state)}\n"
    )
