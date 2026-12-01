# 스킬 증류 연구 트랙 구현 계획

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 공개 상태 판정 연구(정답셋 → teacher 궤적 → 스킬 컴파일 → executor 평가)를 돌리는 `research/` 코드를 만든다. 모든 단위는 네트워크 없이 테스트된다.

**Architecture:** `research/` 는 `release_watcher/` 를 import 해서 쓰지만(HTTP 헬퍼, GitHub collector, config) 그 반대는 없다. 시점 판정은 순수 함수(`timeline.py`)로 두고, 묶음 생성기와 라벨링 뷰어가 같은 함수를 쓴다. 유료 실행(teacher CLI, Genon)은 얇은 실행기 뒤에 두고, 실행기는 주입 가능한 `run`/`client` 로 테스트한다.

**Tech Stack:** Python 3.12, httpx, trafilatura, huggingface_hub, typer, pyyaml, pytest + respx. 외부 도구: `bwrap`, `claude` CLI, `codex` CLI 0.172.

**Spec:** `docs/superpowers/specs/2026-11-30-skill-distillation-research-design.md` (v3.1). 각 태스크의 § 번호는 이 문서를 가리킨다. 구현자는 해당 절을 함께 읽는다.

## Global Constraints

- 새 pip 의존성 금지. 허용: `httpx`, `trafilatura`, `huggingface_hub`, `anthropic`, `typer`, `pyyaml` (+ 테스트용 `pytest`, `respx`).
- 모든 HTTP 는 `httpx` + 타임아웃 `config.HTTP_TIMEOUT_S`. 클라이언트는 `release_watcher.collectors.base.make_client`, 수집 요청은 `base.request` 를 재사용한다. **예외: Genon 호출은 `base.request` 를 쓰지 않는다** (내부 재시도가 예약 한 건당 전송 여러 번을 만든다). Genon 은 예약 한 건 = `client.post` 한 번이다. 연구 실행은 `WATCH_HTTP_TIMEOUT_S=180`.
- **실행 키:** 결과 파일과 궤적 ID 는 입력을 구분하는 모든 값을 담는다: 샘플, 묶음 형태(`original`/`anonymized`), 조건, 프롬프트 해시 `prompt_hash`(과제 카드 + 절차/스킬 + 스키마의 sha256 앞 8자), 입력 해시 `input_hash`(모델에 실제로 전달하는 묶음·diff·이전 상태의 내용 해시, `prompts.input_hash`). 같은 키가 있을 때만 호출을 건너뛴다. 같은 `sample_id` 의 묶음을 다시 만들어 한 줄이라도 바뀌면 새 키다.
- LLM 호출은 `research/genon.py`, `research/teacher.py`, `research/compile_skill.py` 에서만 한다. Task 0 승인 전에는 이 세 파일을 만들지 않는다.
- `release_watcher/` 는 `research/` 를 import 하지 않는다.
- `research/tests/` 는 네트워크 없이 통과한다 (`respx`, 가짜 `run`). 실행: `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest research/tests -q` (시스템의 ROS pytest 플러그인 회피).
- `GENON_API_KEY` 는 환경변수/`.env` 에서만 읽는다. 명령줄, 로그, 궤적, 저장소에 남기지 않는다.
- 모든 datetime 은 timezone-aware UTC. naive datetime 은 `ValueError`.
- 상태 카테고리 5개 고정: `model_release`, `inference_code`, `training_code`, `dataset`, `demo_space`. 상태 값: `released` / `not_released` / `unclear`. 변경 값: `added` / `updated` / `removed` / `unchanged`.
- Genon 예산 상한 $100, test 예비금 $33 (§10).
- 커밋은 사용자가 요청할 때만 한다. 아래 "Commit" 단계는 사용자가 커밋을 허용한 경우에만 실행한다.

## Review Focus

1. **GitHub 목록의 순서와 페이지:** 첫 star 는 stargazers 첫 페이지 첫 항목(오름차순), 첫 fork 는 `sort=oldest` 첫 항목이어야 한다. 페이지 전체를 돌면 rate limit 을 태운다 → Task 3 `test_first_star_uses_first_page_only`.
2. **시간대:** `"2026-03-01T00:00:00Z"` 와 aware `as_of` 비교, naive 입력 거부 → Task 1 `test_parse_rejects_naive`.
3. **teacher/executor 의 깨진 출력:** CLI 비정상 종료, JSON 아님, 스키마 불일치, 예산 초과는 그 칸을 "응답 없음"으로 기록하고 실행을 멈추지 않는다 → Task 6 `test_invalid_json_is_missing`, Task 8 `test_cli_failure_is_missing`.
4. **익명화 누출:** 대소문자 변형, URL 경로 안의 org 이름, HF repo id(`org/name`) 안의 이름 → Task 4 `test_anonymize_case_and_urls`.
5. **중단 후 재개:** 같은 (샘플, 조건)을 다시 돌리면 건너뛰고, 예산 장부는 이중 계산되지 않는다 → Task 5 `test_ledger_reload`, Task 12 `test_eval_skips_done`.

---

## 파일 구조

```
research/
  __init__.py
  __main__.py          python -m research → cli.app
  cli.py               typer 명령 모음 (각 태스크가 명령을 추가)
  timeline.py          §5.3 시점 판정 순수 함수
  dataset.py           targets/labels 로드, sample/pair id, 분할, 라벨 v1 잠금
  bundle.py            과거·실시간 묶음 생성, 크기 상한
  anonymize.py         익명형 변환
  bundle_diff.py       변경 쌍의 코드 계산 차이
  view.py              라벨링용 표 출력 + 과거 샘플 초안
  budget.py            예약 장부, test 예비금, 재시도 순서
  prompts.py           과제 카드 + 절차 + 입력 조립
  prompts/task_card.md, prompts/teacher_open.md, prompts/teacher_bundle.md, prompts/compiler.md
  prompts/schemas/state.json, state_teacher.json, change.json
  genon.py             executor 호출 (Task 0 이후)
  sandbox.py           bwrap 실행 + canary
  conditions.yaml      조건별 고정 argv
  teacher.py           teacher 실행 + JSONL 저장 (Task 0 이후)
  traces.py            Claude/Codex 이벤트 → 공통 궤적
  gaps.py              open/bundle 불일치 분류 (§7.2)
  metrics.py           지표 + 클러스터 bootstrap
  compile_skill.py     스킬 컴파일 입력 조립 + 검사 (Task 0 이후)
  evaluate.py          executor 조건 실행, 패치 루프, test 1회
  dataset/  skills/  out/  runs/(gitignore)
  tests/  conftest.py, fixtures/, test_*.py
```

공통 자료형 (Task 1 에서 `research/types.py` 로 만들고 모두가 쓴다):

```python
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
```

묶음 JSON: `{"sample_id", "target_id", "as_of", "form": "original"|"anonymized", "items": [Item as dict], "truncated": {...}}`.

---

### Task 0: `CLAUDE.md` 규칙 예외 (사용자 승인 게이트)

**Files:**
- Modify: `CLAUDE.md` (`## 규칙` 마지막 줄 뒤)

- [ ] **Step 1: 사용자 승인 확인.** 대화에서 사용자가 §9 문구를 승인했는지 확인한다. 승인이 없으면 이 태스크와 Task 6·8·11 을 멈추고 나머지를 진행한다.
- [ ] **Step 2: §9 문구를 그대로 추가한다.**

```
- `research/` 는 연구용 코드다. LLM 호출 위치 제한(`classify/llm.py`)의 예외로, `research/` 안에서 LLM 을 호출할 수 있다. 새 pip 의존성 금지와 HTTP 타임아웃 규칙은 그대로 적용한다. `release_watcher/` 는 `research/` 를 import 하지 않는다.
```

- [ ] **Step 3: Commit** — `git add CLAUDE.md && git commit -m "docs: allow LLM calls under research/"`

---

### Task 1: 뼈대 + 시점 판정 규칙 (§5.3)

**Files:**
- Create: `research/__init__.py`, `research/__main__.py`, `research/cli.py`, `research/types.py`, `research/timeline.py`, `research/tests/__init__.py`, `research/tests/conftest.py`, `research/tests/test_timeline.py`
- Modify: `.gitignore` (추가: `research/runs/`)

**Interfaces:**
- Produces:
  - `parse_ts(s: str | datetime) -> datetime` — ISO 문자열/aware datetime → aware UTC. naive 는 `ValueError`.
  - `public_by(first_star: datetime | None, first_fork: datetime | None, first_wayback: datetime | None) -> datetime | None` — None 이 아닌 값의 최솟값. 릴리스 시각은 인자가 아니다.
  - `repo_status(created_at: datetime | None, public_by: datetime | None, as_of: datetime) -> RepoStatus` — `as_of < created_at` → absent; `public_by is None or as_of < public_by` → unclear; 그 밖 public. `created_at is None` 이면 unclear.
  - `item_available(exists_since: datetime | None, repo: RepoStatus, as_of: datetime, archived_at: datetime | None = None) -> Avail` — 순서: `archived_at ≤ as_of` → yes; `exists_since is None` → unclear; `exists_since > as_of` → no; repo public → yes; absent → no; 그 밖 unclear.
  - `asset_exists_since(asset_created_at: datetime, release_published_at: datetime | None) -> datetime | None` — 둘의 최댓값. 릴리스 미게시(None)면 None 이 아니라 `datetime.max(UTC)` 를 돌려 "no" 가 되게 한다.
  - `@dataclass Probe(status: int, content_type: str, size: int | None, final_url: str)`; `probe_ok(p: Probe) -> bool` — status 200 또는 206 (range 요청), `content_type` 이 `text/html` 로 시작하지 않음, `size` 가 None 이 아니고 > 0.
  - `link_available(sample_kind: Literal["live", "historical"], as_of: datetime, probe: Probe | None, archived_ok_at: datetime | None) -> Avail` — live: probe 없음 → unclear, `probe_ok` → yes, 아니면 no. historical: `archived_ok_at ≤ as_of` → yes, 아니면 unclear.
- `conftest.py`: `release_watcher` 의 `tests/conftest.py` 처럼 autouse `respx.mock(assert_all_called=False)` 와 `config.RETRY_BASE_S=0`.

- [ ] **Step 1: 실패하는 테스트 작성** — 픽스처 7종(§5.3) 과 시간대 처리. `T = lambda s: parse_ts(s)`.

```python
def test_late_asset_is_no():            # 1. 릴리스(3/1)보다 늦게 붙은 asset(3/10), as_of 3/5
    es = asset_exists_since(T("2026-03-10T00:00:00Z"), T("2026-03-01T00:00:00Z"))
    assert item_available(es, "public", T("2026-03-05T00:00:00Z")) == "no"

def test_draft_asset_is_no():           # 2. draft 에 3/1 업로드, 3/10 게시, as_of 3/5
    es = asset_exists_since(T("2026-03-01T00:00:00Z"), T("2026-03-10T00:00:00Z"))
    assert item_available(es, "public", T("2026-03-05T00:00:00Z")) == "no"

def test_commit_dates_only_is_unclear():  # 3. 커밋 날짜(author)만 있는 트리
    assert item_available(None, "public", T("2026-02-01T00:00:00Z")) == "unclear"

def test_release_while_private_is_unclear():  # 4. 생성 1/1, 릴리스 2/1, 첫 star 4/1, as_of 3/1
    repo = repo_status(T("2026-01-01T00:00:00Z"), T("2026-04-01T00:00:00Z"), T("2026-03-01T00:00:00Z"))
    assert repo == "unclear"
    assert item_available(T("2026-02-01T00:00:00Z"), repo, T("2026-03-01T00:00:00Z")) == "unclear"

def test_drive_working_later_is_unclear():  # 5. 과거, 보존 기록이 as_of 뒤
    assert link_available("historical", T("2026-03-01T00:00:00Z"), None, T("2026-05-01T00:00:00Z")) == "unclear"

def test_late_first_star_is_unclear_not_absent():  # 6. 3월 생성, 6월 첫 star, as_of 4월
    pb = public_by(T("2026-06-01T00:00:00Z"), None, None)
    assert repo_status(T("2026-03-01T00:00:00Z"), pb, T("2026-04-01T00:00:00Z")) == "unclear"

def test_live_observed_drive_is_yes():  # 7. 실시간 직접 관찰, Wayback 없음
    p = Probe(200, "application/octet-stream", 4_000_000_000, "https://drive.usercontent.google.com/x")
    assert link_available("live", T("2026-12-01T00:00:00Z"), p, None) == "yes"

def test_live_login_page_is_no():
    p = Probe(200, "text/html; charset=utf-8", 5000, "https://accounts.google.com/x")
    assert link_available("live", T("2026-12-01T00:00:00Z"), p, None) == "no"

def test_repo_absent_before_creation():
    assert repo_status(T("2026-03-01T00:00:00Z"), None, T("2026-02-01T00:00:00Z")) == "absent"

def test_archive_overrides_unclear_repo():
    assert item_available(None, "unclear", T("2026-03-01T00:00:00Z"), archived_at=T("2026-02-20T00:00:00Z")) == "yes"

def test_parse_rejects_naive():
    with pytest.raises(ValueError):
        parse_ts(datetime(2026, 3, 1))
    assert parse_ts("2026-03-01T00:00:00Z").tzinfo is not None
```

- [ ] **Step 2: 실패 확인** — `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest research/tests/test_timeline.py -q` → ImportError.
- [ ] **Step 3: `types.py`, `timeline.py` 구현** (위 Interfaces). `cli.py` 는 `app = typer.Typer()` 만, `__main__.py` 는 `app()` 호출.
- [ ] **Step 4: 통과 확인** — 같은 명령 → 11 passed. 기존 `python -m pytest` (tests/) 도 그대로 통과.
- [ ] **Step 5: Commit** — `git add research .gitignore && git commit -m "research: add as-of evidence rules"`

---

### Task 2: 데이터셋 파일, 분할, 라벨 v1 잠금 (§5.1, §5.2, §5.4)

**Files:**
- Create: `research/dataset.py`, `research/dataset/targets.example.yaml`, `research/tests/test_dataset.py`
- Modify: `research/cli.py` (명령 `freeze-labels`, `check-split`)

**Interfaces:**
- Consumes: `parse_ts`, `CATEGORIES` (Task 1)
- Produces:
  - `targets.yaml` 형식 (example 파일에 1개씩 적는다):
    ```yaml
    - id: t01
      kind: live            # live | historical
      urls: {github: "https://github.com/o/r", hf: ["o/r-7b"], arxiv: "2611.00001", page: "https://..."}
      names: {org: ["o"], repo: ["r"], title: "Paper Title", authors: ["A. Kim"]}
      as_of: ["2026-03-02T00:00:00Z"]   # live 는 freeze 때 채운다
    ```
  - `@dataclass Target(id, kind, urls: dict, names: dict, as_of: list[datetime])`; `load_targets(path) -> list[Target]`
  - `sample_id(target_id: str, as_of: datetime) -> str` → `"t01@20260302T0000"`
  - `samples(targets) -> list[tuple[str, Target, datetime]]`
  - `pairs(targets) -> list[tuple[str, str]]` — historical 대상의 연속 as_of 쌍 `(prev_sid, cur_sid)`. pair id = `f"{prev}->{cur}"`. live 는 쌍 없음.
  - `split_of(target_id: str, seed: str = "rw-2026") -> Literal["build", "test"]` — `sha256(seed+id)` 첫 8 hex 를 정수로 보고 `/ 0xFFFFFFFF < 0.6` 이면 build.
  - `labels_v1.yaml` 형식: `{"states": {sid: {cat: {"status", "evidence": [{"url","type","at"}], "note"?}}}, "changes": {pair_id: {"changes": {cat: value}, "docs_only": bool, "summary": str}}}`. 별도 `pairs.yaml` 은 만들지 않는다 (변경 라벨은 이 파일의 `changes` 에 둔다 — §11 과 다른 점, 내 결정).
  - `validate_labels(labels, targets) -> list[str]` — 오류 메시지 목록: 누락 샘플/쌍, 알 수 없는 카테고리·값, `released` 인데 evidence 없음, evidence type 이 `author` 만 있음.
  - `freeze(path) -> str` — 검증 통과 시 sha256 을 `labels_v1.lock` 에 쓴다. `load_frozen(path) -> dict` — 해시가 다르면 `RuntimeError("labels_v1 changed after freeze")`.
  - `main_keys(targets: list[Target], split: Literal["build","test"] | None = None) -> list[tuple[str, str]]` — 주 점수 표본 `(sample_id, form)`: live 는 `"original"`, historical 은 `"anonymized"` (§6, §8). `aux_keys(targets) -> list[tuple[str, str]]` — test 셋 historical 의 `"original"` (보조 비교).
  - `split_report(labels, targets) -> dict` — test 셋의 `model_release`, `inference_code` 정답 `released` 수. 8 미만이면 CLI 가 경고하고 종료 코드 1.

- [ ] **Step 1: 실패하는 테스트 작성**

```python
def test_pairs_consecutive_historical_only(tmp_path):
    ts = load_targets(write_targets(tmp_path, [
        {"id": "h1", "kind": "historical", "as_of": ["2026-01-02T00:00:00Z", "2026-02-02T00:00:00Z", "2026-03-02T00:00:00Z"]},
        {"id": "l1", "kind": "live", "as_of": ["2026-12-01T09:00:00Z"]}]))
    assert pairs(ts) == [("h1@20260102T0000", "h1@20260202T0000"), ("h1@20260202T0000", "h1@20260302T0000")]

def test_split_is_deterministic_and_by_target():
    assert split_of("t01") == split_of("t01")
    got = {split_of(f"t{i:02d}") for i in range(40)}
    assert got == {"build", "test"}

def test_validate_rejects_author_only_evidence():
    errs = validate_labels(labels_with(status="released", evidence=[{"url": "u", "type": "author", "at": "2026-01-01T00:00:00Z"}]), one_target())
    assert any("author" in e for e in errs)

def test_main_keys_one_form_per_sample(tmp_path):
    ts = load_targets(write_targets(tmp_path, [
        {"id": "h1", "kind": "historical", "as_of": ["2026-01-02T00:00:00Z"]},
        {"id": "l1", "kind": "live", "as_of": ["2026-12-01T09:00:00Z"]}]))
    assert sorted(main_keys(ts)) == [("h1@20260102T0000", "anonymized"), ("l1@20261201T0900", "original")]

def test_frozen_labels_detect_edit(tmp_path):
    p = write_valid_labels(tmp_path)
    freeze(p)
    p.write_text(p.read_text() + "\n# edit\n")
    with pytest.raises(RuntimeError):
        load_frozen(p)
```

(`write_targets`, `labels_with`, `one_target`, `write_valid_labels` 는 테스트 파일 안의 작은 헬퍼.)

- [ ] **Step 2: 실패 확인** — `... -m pytest research/tests/test_dataset.py -q` → ImportError.
- [ ] **Step 3: `dataset.py` 구현 + CLI 명령 2개.**
- [ ] **Step 4: 통과 확인** — 5 passed.
- [ ] **Step 5: Commit** — `git commit -m "research: dataset files, split, label freeze"`

---

### Task 3: 과거 묶음 — 소스별 수집 (§5.3, §6)

**Files:**
- Create: `research/bundle.py`, `research/tests/test_bundle_historical.py`, `research/tests/fixtures/` (필요한 JSON)

**Interfaces:**
- Consumes: `timeline.*`, `Item`, `base.make_client`, `base.request`, `RateLimited`
- Produces (`bundle.py`):
  - `gh_repo_times(client, owner, repo) -> tuple[datetime | None, datetime | None, datetime | None, datetime | None]` — `(created_at, first_star, first_fork, first_wayback)`. 요청: `GET /repos/{o}/{r}` (`created_at`), `GET /repos/{o}/{r}/stargazers?per_page=1&page=1` + `Accept: application/vnd.github.star+json` (`starred_at`), `GET /repos/{o}/{r}/forks?sort=oldest&per_page=1`, Wayback CDX `GET http://web.archive.org/cdx/search/cdx?url=github.com/{o}/{r}&output=json&limit=1`. 각각 첫 항목만 읽는다. 404 → 모두 None.
  - `wayback_snapshot(client, url: str, as_of: datetime) -> tuple[datetime, str] | None` — CDX `&to={as_of:%Y%m%d%H%M%S}&limit=-1&filter=statuscode:200` 의 마지막 행 → `https://web.archive.org/web/{ts}id_/{url}` 본문. 없으면 None.
  - **두 가지 출력:** 과거 소스 함수는 `(model_items: list[Item], labeler_notes: list[dict])` 를 돌려준다. `model_items` 는 모델에 갈 묶음이고 `as_of` 에 공개가 입증된 것만 담는다. `labeler_notes` 는 라벨러용 복원 근거(미래의 `public_by`, 비공개 시절 릴리스, 커밋 메시지 등)이고 `{sample_id}.notes.json` 으로만 저장한다. 모델 프롬프트에는 절대 들어가지 않는다.
  - `tag_sha_at(client, owner, repo, tag, as_of) -> str | None` — `as_of` 이전 Wayback 스냅샷의 `github.com/{o}/{r}/releases/tag/{tag}` 또는 `/tree/{tag}` 페이지에서 `/commit/<sha>` 링크를 읽는다. 짧은 SHA 면 `GET /repos/{o}/{r}/commits/{sha}` 로 전체 SHA 를 얻는다. 스냅샷이 없으면 None. 현재 태그가 가리키는 SHA 는 쓰지 않는다 (태그가 나중에 옮겨졌을 수 있다).
  - `historical_github(client, owner, repo, as_of) -> tuple[list[Item], list[dict]]` — 순서:
    1. `repo_status` 계산. `repo` Item 의 `data` 는 `{"status"}` 와 `as_of` 이하인 시각만 담는다. `public_by > as_of` 이면 `public_by` 는 notes 로만 간다.
    2. 릴리스 목록 → `item_available(published_at, repo, as_of) == "yes"` 인 것만 `release` Item (레포 공개 확인 포함; 비공개 시절 릴리스는 notes). 그 asset 마다 `asset_exists_since` + `item_available` 이 `"yes"` 인 것만 `asset` Item. 그 밖은 notes (§5.3 규칙 6).
    3. 트리/README: as_of 이전 최신 공개 릴리스의 태그에 대해 `tag_sha_at` 가 SHA 를 돌려줄 때만 `git/trees/{sha}?recursive=1`, `contents/README.md?ref={sha}`. 아니면 `wayback_snapshot(github.com/o/r)` 의 README 텍스트를 `evidence_type="archive"` 로 넣는다. 둘 다 없으면 트리·README 항목 없음.
    4. 커밋 메시지는 `model_items` 에 넣지 않는다 (나중에 공개된 레포의 커밋 메시지일 수 있다). notes 에만 둔다.
    - 태그 자체의 날짜는 공개 근거로 쓰지 않는다 (§5.3 규칙 2 해석, 검토 수용).
  - `future_timestamps(obj, as_of) -> list[str]` — 직렬화된 `model_items` 의 모든 ISO 시각 문자열 중 `> as_of` 인 것. `build_bundle` 은 이 목록이 비어 있지 않으면 저장하지 않고 `ValueError`.
  - `historical_hf(client, repo_id, as_of, api: HfApi | None = None) -> tuple[list[Item], list[dict]]` — HF 는 비공개→공개 전환 시각을 주지 않는다. 그래서 HF 레포의 `public_by` = `huggingface.co/{repo_id}` 의 첫 Wayback 보존 기록(statuscode 200)으로 잡고 `timeline.repo_status(created_at, public_by, as_of)` 를 쓴다. `"public"` 일 때만 `list_repo_commits` 에서 `created_at ≤ as_of` 인 마지막 커밋 → `list_repo_files(revision=commit_id)` 를 `hf_files` Item 으로 모델에 준다 (`evidence_type="server"`). `"unclear"` 면 `repo` Item 에 `status="unclear"` 만 넣고 파일 목록은 notes 로 보낸다. `"absent"` 면 `status="absent"`. 미래의 Wayback 시각은 notes 로만 간다.
  - `historical_arxiv(client, arxiv_id, as_of) -> tuple[list[Item], list[dict]]` — 1) 버전 없는 `https://arxiv.org/abs/{id}` 의 제출 이력에서 날짜 ≤ `as_of` 인 마지막 버전 N 을 고른다. 2) **버전 있는** `https://arxiv.org/abs/{id}v{N}` 을 받아 그 응답의 제목·초록·comment·초록/comment 안 링크만 모델에 준다. 버전 없는 페이지의 현재 comment 는 쓰지 않는다 (후속 버전에서 추가한 링크가 있을 수 있다). 제출 이력은 `≤ as_of` 인 버전만 모델에 주고, 그 뒤 버전은 notes 로 보낸다. 날짜는 ISO 로 바꿔 저장한다 (`future_timestamps` 가 검사할 수 있게). `evidence_type="server"`.
  - `historical_page(client, url, as_of) -> list[Item]` — `wayback_snapshot` → `trafilatura.extract` 텍스트 + 링크 목록 (`evidence_type="archive"`). 링크마다 Wayback 보존 기록이 as_of 이전에 있으면 `link_available("historical", ...)` 결과를 `link_probe` Item 에 기록.

- [ ] **Step 1: 실패하는 테스트 작성** — respx 로 GitHub/Wayback/arXiv 를 흉내 낸다. HF 는 가짜 `api` 객체.

```python
def test_first_star_uses_first_page_only(http):
    http.get(url__regex=r".*/stargazers.*").mock(return_value=httpx.Response(200, json=[{"starred_at": "2026-06-01T00:00:00Z"}]))
    ...  # repo, forks, cdx 라우트
    created, star, fork, wb = gh_repo_times(make_client(), "o", "r")
    assert star == parse_ts("2026-06-01T00:00:00Z")
    assert http.routes[...]  # stargazers 라우트 호출 1회, 요청 params 에 page=1, per_page=1

def test_draft_asset_excluded_from_bundle(http):   # 릴리스 3/10 게시, asset 3/1, as_of 3/5 → 릴리스·asset 둘 다 없음
    items, notes = historical_github(make_client(), "o", "r", parse_ts("2026-03-05T00:00:00Z"))
    assert not [i for i in items if i.kind in ("release", "asset")]

def test_late_asset_excluded_but_release_kept(http):  # 릴리스 3/1, asset 3/10, as_of 3/5
    items, _ = historical_github(...)
    assert [i.kind for i in items if i.kind in ("release", "asset")] == ["release"]

def test_model_json_has_no_future_clues(http):
    # 생성 1/1, 릴리스 2/1(비공개 시절), 첫 star 4/1, as_of 3/1, 커밋 메시지 존재
    items, notes = historical_github(...)
    s = json.dumps([asdict(i) for i in items], default=str)
    assert "2026-04-01" not in s                       # 미래의 첫 star 시각
    assert not [i for i in items if i.kind in ("release", "commit")]
    assert future_timestamps([asdict(i) for i in items], parse_ts("2026-03-01T00:00:00Z")) == []
    assert any(n.get("kind") == "release" for n in notes)  # 라벨러는 볼 수 있다

def test_moved_tag_uses_archived_sha(http):
    # 현재 태그 v1 → sha NEW, as_of 이전 Wayback 의 releases/tag/v1 페이지 → /commit/OLD
    items, _ = historical_github(...)
    assert trees_route_called_with("OLD") and not trees_route_called_with("NEW")

def test_no_archived_sha_means_no_tree(http): ...  # Wayback 없음 → tree Item 없음 (README 는 wayback 루트 스냅샷이 있으면 archive)

def test_hf_files_at_revision_before_as_of(http):
    cdx_first_capture(http, "huggingface.co/o/m", "20260115000000")   # as_of 이전에 공개 확인
    api = FakeHf(created="2026-01-10T00:00:00Z", commits=[("c2", "2026-04-01T00:00:00Z"), ("c1", "2026-02-01T00:00:00Z")], files={"c1": ["config.json"], "c2": ["config.json", "model.safetensors"]})
    items, _ = historical_hf(make_client(), "o/m", parse_ts("2026-03-01T00:00:00Z"), api=api)
    assert next(i for i in items if i.kind == "hf_files").data["files"] == ["config.json"]

def test_hf_repo_published_later_gives_no_files(http):
    # 레포 생성 1/10, 커밋 2/1, 첫 Wayback 4/1 (나중에 공개), as_of 3/1
    cdx_first_capture(http, "huggingface.co/o/m", "20260401000000")
    api = FakeHf(created="2026-01-10T00:00:00Z", commits=[("c1", "2026-02-01T00:00:00Z")], files={"c1": ["model.safetensors"]})
    items, notes = historical_hf(make_client(), "o/m", parse_ts("2026-03-01T00:00:00Z"), api=api)
    s = json.dumps([asdict(i) for i in items], default=str)
    assert "model.safetensors" not in s and "2026-04-01" not in s
    assert next(i for i in items if i.kind == "repo").data["status"] == "unclear"
    assert any("model.safetensors" in json.dumps(n) for n in notes)

def test_arxiv_link_added_in_v2_is_excluded(http):
    # v1 2/1 comment "code coming soon", v2 4/1 comment "code: https://github.com/x/y", as_of 3/1
    unversioned = http.get("https://arxiv.org/abs/2601.00001").mock(return_value=abs_page(versions=[("v1", "2026-02-01"), ("v2", "2026-04-01")], comment="code: https://github.com/x/y"))
    v1 = http.get("https://arxiv.org/abs/2601.00001v1").mock(return_value=abs_page(versions=[("v1", "2026-02-01"), ("v2", "2026-04-01")], comment="code coming soon"))
    items, notes = historical_arxiv(make_client(), "2601.00001", parse_ts("2026-03-01T00:00:00Z"))
    s = json.dumps([asdict(i) for i in items], default=str)
    assert v1.called and "github.com/x/y" not in s and "v2" not in s and "2026-04-01" not in s
    assert "code coming soon" in s
```

- [ ] **Step 2: 실패 확인** — `... research/tests/test_bundle_historical.py` → ImportError.
- [ ] **Step 3: 위 함수 구현.** GitHub 요청 헤더는 `GitHubCollector.__init__` 과 같은 Accept/버전/토큰 규칙을 쓴다 (헤더 dict 를 만드는 3줄은 복사해도 된다; `release_watcher` 수정 금지).
- [ ] **Step 4: 통과 확인** — 9 passed.
- [ ] **Step 5: Commit** — `git commit -m "research: historical bundle sources with as-of filtering"`

---

### Task 4: 실시간 묶음, 묶음 조립, 익명화, 차이, 뷰어 (§5.3 규칙 4, §6, §7.1)

**Files:**
- Create: `research/anonymize.py`, `research/bundle_diff.py`, `research/view.py`, `research/tests/test_bundle_live.py`, `research/tests/test_anonymize.py`, `research/tests/test_bundle_diff.py`
- Modify: `research/bundle.py`, `research/cli.py` (명령 `bundle <target_id> [--as-of]`, `view <sample_id>`)

**Interfaces:**
- Consumes: Task 1–3, `GitHubCollector`, `models.Source`
- Produces:
  - `probe_link(client, url) -> Probe` — `GET` + `Range: bytes=0-1023`, 리다이렉트 따라감. `size` 는 `Content-Range` 의 전체 크기 또는 `Content-Length`. 본문 전체를 받지 않는다.
  - `live_github(owner, repo, collector: GitHubCollector | None = None) -> list[Item]` — `collector.fetch(Source(...), None)` 결과를 Item 으로 바꾼다. `evidence_type="observed"`, `available_since=as_of`.
  - `live_page(client, url) -> list[Item]` — 직접 수집, trafilatura 텍스트 + 링크. 외부 다운로드 링크(도메인: drive.google.com, docs.google.com, huggingface.co/*/resolve, dropbox.com, onedrive, *.zip/*.pt/*.safetensors/*.ckpt 확장자)는 `probe_link` → `link_probe` Item.
  - `build_bundle(target: Target, as_of: datetime, kind: Literal["live","historical"]) -> dict` — 소스별 함수를 모아 묶음 JSON 을 만들고 크기 상한을 적용한다. 상한(내 결정, §13): 트리 경로 300개, README 8 KB, 페이지 텍스트 8 KB, 커밋 30개, 링크 50개. 자른 경우 `truncated` 에 원래 개수를 적는다. 저장 위치: 자르기 전 전체본 `research/dataset/bundles/{sample_id}.full.json` (diff·라벨러용, 모델에 주지 않음), 모델 입력 `{sample_id}.original.json`.
  - `anonymize(bundle: dict, names: dict) -> dict` — `names` 의 org/repo/title/authors 를 `ORG_1`, `REPO_1`, `TITLE`, `AUTHOR_1` 로 바꾼다. 모든 문자열 값(URL 포함)에서 대소문자 무시, 긴 이름부터 치환. 도메인은 남긴다. `form="anonymized"`. 저장: `{sample_id}.anonymized.json`.
  - `bundle_diff(prev_full: dict, cur_full: dict) -> dict` — **자르기 전 전체본끼리** 계산한다. `{"tree": {"added","removed"}, "releases": {...}, "assets": {...}, "hf_files": {...}, "readme_diff": str}`. 계산 뒤에 diff 자체를 자른다 (목록마다 100개, README diff 4 KB, 원래 개수는 `truncated` 에). 잘린 모델 입력끼리 diff 를 내지 않는다.
  - `view.render(bundle: dict) -> str` — 항목을 `id | kind | evidence_type | available_since | 요약` 표로 출력. `view.draft_labels(bundle) -> dict[str, str]` — 과거 샘플 초안: `asset`/`hf_files` 에 가중치 확장자(`.safetensors .bin .pt .ckpt .gguf`) → `model_release: released?`, 트리에 `infer*.py`/`demo*.py`/`inference/` → `inference_code: released?`, `train*.py` → `training_code: released?`. 값 끝의 `?` 는 "사람이 확정할 것" 표시이고 라벨 파일에 그대로 들어가면 `validate_labels` 가 거부한다.

- [ ] **Step 1: 실패하는 테스트 작성**

```python
def test_probe_does_not_download_body(http):
    route = http.get("https://drive.usercontent.google.com/x").mock(
        return_value=httpx.Response(206, headers={"Content-Range": "bytes 0-1023/4000000000", "Content-Type": "application/octet-stream"}, content=b"0" * 1024))
    p = probe_link(make_client(), "https://drive.usercontent.google.com/x")
    assert route.calls[0].request.headers["Range"] == "bytes=0-1023"
    assert p.size == 4_000_000_000 and probe_ok(p) is True


def test_anonymize_case_and_urls():
    b = {"items": [{"url": "https://huggingface.co/OpenOrg/Foo-7B", "data": {"text": "openorg releases foo"}}]}
    out = anonymize(b, {"org": ["openorg"], "repo": ["foo"], "title": "", "authors": []})
    s = json.dumps(out).lower()
    assert "openorg" not in s and "foo" not in s and "huggingface.co" in s

def test_bundle_truncates_and_records(tmp_path, monkeypatch):
    # 소스 함수를 monkeypatch 해서 트리 500개 → 300개, truncated == {"tree": 500}
    ...

def test_diff_ignores_truncation_shift():
    prev = bundle_with(tree=[f"f{i:03d}.py" for i in range(300)])
    cur = bundle_with(tree=["a_new.py"] + [f"f{i:03d}.py" for i in range(300)])
    d = bundle_diff(prev, cur)
    assert d["tree"]["added"] == ["a_new.py"] and d["tree"]["removed"] == []

def test_diff_detects_added_asset():
    d = bundle_diff(bundle_with(assets=[]), bundle_with(assets=["m-13b.safetensors"]))
    assert d["assets"]["added"] == ["m-13b.safetensors"]

def test_draft_marks_need_confirmation():
    assert draft_labels(bundle_with(assets=["m.safetensors"]))["model_release"] == "released?"
```

- [ ] **Step 2: 실패 확인.**
- [ ] **Step 3: 구현.**
- [ ] **Step 4: 통과 확인** — 해당 파일 전부 pass, Task 1 테스트 포함 전체 `research/tests` pass.
- [ ] **Step 5: Commit** — `git commit -m "research: live bundle, anonymize, diff, label viewer"`

---

### Task 5: 예산 장부 (§10)

**Files:**
- Create: `research/budget.py`, `research/tests/test_budget.py`

**Interfaces:**
- Produces:
  - `class BudgetExceeded(Exception)`
  - `PRICES: dict[str, tuple[float, float]]` — USD/토큰 (입력, 출력): `anthropic/claude-haiku-5.5 (1e-7, 5e-7)`, `anthropic/claude-sonnet-5.5 (2e-6, 1e-5)`, `openai/gpt-6.1-sol (2e-6, 1e-5)`, `openai/gpt-6.1-terra (1e-6, 5e-6)` (Genon `/v1/models`, 2026-11-30).
  - `worst_cost(model: str, input_tokens: int, max_tokens: int) -> float`
  - `class Budget(path: Path, cap_usd: float = 100.0, test_reserve_usd: float = 33.0)` — 장부는 JSONL (`{"rid","phase","reserved","actual"}`), 생성 시 기존 장부를 다시 읽는다.
    - `reserve(worst_usd: float, phase: Literal["build","test"]) -> str` — build 는 `spent_or_reserved_all + worst ≤ cap − test_reserve` 일 때만, test 는 `≤ cap` 일 때만. 아니면 `BudgetExceeded`.
    - `settle(rid: str, actual_usd: float | None) -> None` — None(타임아웃·응답 없음)이면 예약액을 그대로 사용액으로 둔다.
    - `spent(phase: str | None = None) -> float`
  - `run_ordered(jobs: list[str], call: Callable[[str], T | None], state_path: Path, seed: int = 0, max_retries: int = 2) -> dict[str, T | None]` — 시도 기록을 `state_path` (JSONL `{"job","attempt","ok"}`) 에 남기고, 시작할 때 다시 읽는다. 1) 성공 기록이 없고 시도 0회인 job 의 첫 시도를 모두 먼저 2) 실패 job(시도 1~2회)을 `random.Random(seed)` 로 섞어 재시도, job 당 최대 2회 3) `BudgetExceeded` 가 나면 남은 재시도를 멈추고 남은 job 은 None. 중단 후 다시 부르면 성공한 job 은 호출하지 않고, 남은 첫 시도가 남은 재시도보다 먼저 간다. 결과 값 자체는 호출자가 파일로 저장한다 (`call` 은 저장된 결과가 있으면 그것을 돌려준다).

- [ ] **Step 1: 실패하는 테스트 작성**

```python
def test_build_cannot_touch_test_reserve(tmp_path):
    b = Budget(tmp_path / "l.jsonl", cap_usd=100, test_reserve_usd=33)
    b.reserve(60, "build")
    with pytest.raises(BudgetExceeded):
        b.reserve(8, "build")
    b.reserve(33, "test")

def test_timeout_counts_reserved(tmp_path):
    b = Budget(tmp_path / "l.jsonl")
    rid = b.reserve(0.5, "build"); b.settle(rid, None)
    assert b.spent() == pytest.approx(0.5)

def test_ledger_reload(tmp_path):
    p = tmp_path / "l.jsonl"
    b = Budget(p); rid = b.reserve(1.0, "build"); b.settle(rid, 0.2)
    assert Budget(p).spent() == pytest.approx(0.2)

def test_first_attempts_before_retries():
    order = []
    def call(j):
        order.append(j); return None if (j == "a" and order.count("a") == 1) else j
    out = run_ordered(["a", "b", "c"], call, tmp_path / "s.jsonl")
    assert order[:3] == ["a", "b", "c"] and out == {"a": "a", "b": "b", "c": "c"}

def test_budget_exhaustion_stops_retries(tmp_path):
    def call(j):
        if j == "b": raise BudgetExceeded()
        return None
    out = run_ordered(["a", "b"], call, tmp_path / "s.jsonl")
    assert out == {"a": None, "b": None}

def test_resume_keeps_first_attempts_first(tmp_path):
    seen = []
    def call1(j):
        seen.append(j)
        if j == "c": raise KeyboardInterrupt
        return None if j == "a" else j
    with pytest.raises(KeyboardInterrupt):
        run_ordered(["a", "b", "c", "d"], call1, tmp_path / "s.jsonl")
    seen.clear()
    run_ordered(["a", "b", "c", "d"], lambda j: (seen.append(j), j)[1], tmp_path / "s.jsonl")
    assert "b" not in seen and seen.index("d") < seen.index("a")   # 남은 첫 시도(c, d)가 재시도(a)보다 먼저
```

(`test_first_attempts_before_retries` 도 `tmp_path` 인자를 받는다.)

- [ ] **Step 2: 실패 확인.** — [ ] **Step 3: 구현.** — [ ] **Step 4: 통과 확인** (6 passed). — [ ] **Step 5: Commit** `research: budget ledger and retry ordering`

---

### Task 6: Genon executor 클라이언트 (§3.3) — Task 0 승인 필요

**Files:**
- Create: `research/genon.py`, `research/tests/test_genon.py`

**Interfaces:**
- Consumes: `Budget`, `worst_cost` (Task 5), `make_client`
- Produces:
  - `MODELS = {"haiku": "anthropic/claude-haiku-5.5", "sonnet": "anthropic/claude-sonnet-5.5", "sol": "openai/gpt-6.1-sol", "terra": "openai/gpt-6.1-terra"}`
  - `ENDPOINT = "https://api.genon.ai/v1/chat/completions"`
  - `@dataclass Result(output: dict | None, cost: float | None, raw: dict | None, error: str | None)`
  - `call(model_key: str, prompt: str, schema: dict, budget: Budget, phase: str, max_tokens: int = 2000, client: httpx.Client | None = None) -> Result` — 요청 body: `{"model", "messages": [{"role":"user","content": prompt}], "max_tokens", "response_format": {"type":"json_schema","json_schema":{"name":"out","strict":true,"schema": schema}}}`. 헤더 `Authorization: Bearer {os.environ["GENON_API_KEY"]}`. **예약 기준:** 입력 토큰 상한 = 직렬화한 요청 body 전체(프롬프트 + 스키마 + 래퍼)의 UTF-8 바이트 수 (토큰 수는 바이트 수를 넘지 않으므로 보수적). `worst_cost(model, body_bytes, max_tokens)`. 흐름: `reserve` → `client.post` **정확히 한 번** (`base.request` 쓰지 않음) → `settle(rid, usage.cost)`. 응답에 `usage.cost` 가 없으면 `settle(rid, None)`. 타임아웃/전송 오류 → `settle(rid, None)`, `Result(error=...)`. JSON 파싱 실패 → `output=None, error="invalid_json"` (비용은 정산). 재시도는 여기서 하지 않는다 (`run_ordered` 가 다시 `call` 을 부르고, 그때 새 예약이 생긴다).
  - 키가 예외 메시지·`raw` 에 들어가지 않게 한다.

- [ ] **Step 1: 실패하는 테스트 작성** — respx 로 엔드포인트 모킹, `monkeypatch.setenv("GENON_API_KEY", "test-key")`.

```python
def test_call_settles_usage_cost(http, tmp_path, monkeypatch):
    http.post(ENDPOINT).mock(return_value=httpx.Response(200, json={"choices": [{"message": {"content": '{"labels": {}}'}}], "usage": {"cost": 0.0123}}))
    b = Budget(tmp_path / "l.jsonl")
    r = call("haiku", "p", {"type": "object"}, b, "build")
    assert r.output == {"labels": {}} and b.spent() == pytest.approx(0.0123)
    body = json.loads(http.calls[0].request.content)
    assert body["response_format"]["json_schema"]["strict"] is True

def test_invalid_json_is_missing(http, tmp_path, monkeypatch): ...   # content "not json" → output None, error "invalid_json"
def test_timeout_then_retry_two_sends_two_reservations(http, tmp_path, monkeypatch):
    route = http.post(ENDPOINT).mock(side_effect=[httpx.ReadTimeout("t"), ok_response(cost=0.01)])
    b = Budget(tmp_path / "l.jsonl")
    out = run_ordered(["j"], lambda j: call("haiku", "p", SCHEMA, b, "test").output, tmp_path / "s.jsonl")
    assert route.call_count == 2 and len(ledger_rows(b)) == 2
    first = ledger_rows(b)[0]
    assert first["actual"] == first["reserved"]          # 타임아웃 예약액 보존
    assert b.spent() == pytest.approx(first["reserved"] + 0.01)
    assert first["reserved"] >= worst_cost("anthropic/claude-haiku-5.5", len(json.dumps(SCHEMA)), 2000)
def test_key_not_in_result(http, tmp_path, monkeypatch): ...         # 401 응답 → "test-key" not in repr(r)
```

- [ ] **Step 2–4:** 실패 확인 → 구현 → 4 passed.
- [ ] **Step 5: Commit** `research: Genon executor client`

---

### Task 7: 과제 카드, 스키마, 프롬프트 조립 (§7.1)

**Files:**
- Create: `research/prompts/task_card.md`, `research/prompts/schemas/state.json`, `state_teacher.json`, `change.json`, `research/prompts.py`, `research/tests/test_prompts.py`

**Interfaces:**
- Produces:
  - `task_card.md`: 과제 정의(상태 판정, 변경 분류 두 절), §5.2 라벨 기준 전문, §5.3 의 "as_of 시점에 일반 사용자가 받을 수 있었나" 정의, 출력 형식 설명. 판정 절차(어디부터 보라 등)는 넣지 않는다.
  - `state.json`: `labels` 에 5개 카테고리 모두 required, 각 `{status: enum, confidence: number 0..1, evidence: [{ref: string, quote: string}]}`, `additionalProperties: false` (strict 모드 요건).
  - `state_teacher.json`: `state.json` + 카테고리마다 `checks: [{what, where, result, key, decisive: bool}]` (`where` = 확인한 URL, `key` = 결정적이었던 정확한 문자열: 파일 이름, asset 이름, 링크 — Task 11 이 묶음에서 이 값을 찾는다), `ruled_out: [{hypothesis, reason}]`, 최상위 `missing_from_bundle: [string]`.
  - `change.json`: `{changes: {5 cats: enum added|updated|removed|unchanged}, docs_only: bool, summary: string}`.
  - `build_state_prompt(bundle: dict, procedure: str | None) -> str` — `task_card` 상태 절 + (`procedure` 있으면 `## 판정 절차` 절) + `## 증거 묶음` JSON.
  - `build_change_prompt(prev: dict, cur: dict, diff: dict, prev_state: dict, procedure: str | None) -> str` — `prev_state` 는 그 쌍의 `prev` 샘플 상태 하나만 받는다.
  - `load_schema(name: str) -> dict`
  - `input_hash(inputs: dict) -> str` — 모델에 전달하는 입력(상태: 그 형태의 묶음 JSON; 변경: `prev`, `cur`, `diff`, `prev_state`)을 `json.dumps(sort_keys=True, ensure_ascii=False, separators=(",", ":"))` 로 직렬화한 sha256 앞 8자. teacher 는 `files` 전체(파일 이름 + 바이트)를 같은 방식으로 해시한다.

- [ ] **Step 1: 실패하는 테스트 작성**

```python
def test_only_procedure_differs():
    b = {"sample_id": "s", "items": []}
    a, c = build_state_prompt(b, None), build_state_prompt(b, "1. 릴리스부터 본다")
    assert c.replace("## 판정 절차\n1. 릴리스부터 본다\n\n", "") == a

def test_schemas_strict_compatible():
    for n in ("state", "state_teacher", "change"):
        s = load_schema(n)
        assert all_objects_closed(s)   # 모든 object 에 additionalProperties false 와 전체 required

def test_change_prompt_has_single_prev_state():
    p = build_change_prompt({"sample_id": "a"}, {"sample_id": "b"}, {}, {"model_release": "released"}, None)
    assert p.count("## 이전 상태") == 1

def test_input_hash_sees_one_line_change():
    a = {"items": [{"id": "x", "data": {"text": "weights soon"}}]}
    b = {"items": [{"id": "x", "data": {"text": "weights out"}}]}
    assert input_hash(a) != input_hash(b) and input_hash(a) == input_hash(json.loads(json.dumps(a)))
```

- [ ] **Step 2–4:** 실패 확인 → 구현 → 4 passed. 프롬프트 문안은 사용자가 Task 13 전에 한 번 읽는다.
- [ ] **Step 5: Commit** `research: shared task card and schemas`

---

### Task 8: 격리 실행기, 조건 고정, teacher 실행 (§3.2, §7.2) — Task 0 승인 필요

**Files:**
- Create: `research/sandbox.py`, `research/conditions.yaml`, `research/teacher.py`, `research/prompts/teacher_open.md`, `research/prompts/teacher_bundle.md`, `research/tests/test_sandbox.py`, `research/tests/test_teacher.py`
- Modify: `research/cli.py` (명령 `check-isolation <condition>`, `teach <condition> --samples ... --run-id`)

**Interfaces:**
- Consumes: `prompts.*`, `load_schema`, `dataset.*`
- Produces:
  - `conditions.yaml` — 조건마다 `cli`, `model`, `argv` 템플릿, `inputs`. 초안 (격리 검사로 확정하고 확정 후 고치지 않는다):
    ```yaml
    T-open-C:   {cli: claude, argv: [claude, -p, --model, claude-fable-5-2, --output-format, stream-json, --verbose, --json-schema, "{schema}", --tools, "WebFetch,WebSearch,Bash", --allowedTools, "Bash(curl:*) Bash(gh api:*)", --max-budget-usd, "3"]}
    T-bundle-C: {cli: claude, argv: [claude, -p, --model, claude-fable-5-2, --output-format, stream-json, --verbose, --json-schema, "{schema}", --tools, "Read", --max-budget-usd, "1"]}
    T-open-G:   {cli: codex, argv: [codex, exec, --json, -m, gpt-6.2-astra, --skip-git-repo-check, -C, "{workdir}", --output-schema, "{schema_path}", --dangerously-bypass-approvals-and-sandbox, -c, model_reasoning_summary=detailed, -c, tools.web_search=true], workdir_readonly: true}
    T-bundle-G: {cli: codex, argv: [codex, exec, --json, -m, gpt-6.2-astra, --skip-git-repo-check, -C, "{workdir}", --output-schema, "{schema_path}", -s, read-only, -c, model_reasoning_summary=detailed, -c, tools.web_search=false]}
    ```
    프롬프트는 stdin 으로 넣는다 (`argv` 에 넣지 않는다).
    T-open-G 는 설계(§3.2)의 "읽기 전용 셸 + 네트워크" 를 이렇게 만든다: Codex 자체 sandbox 의 `read-only` 는 셸 네트워크도 막으므로 Codex sandbox 를 끄고, 바깥 `bwrap` 이 작업 디렉터리를 읽기 전용으로 마운트한다 (`workdir_readonly: true`; 쓰기 가능한 곳은 `.cfg/` 와 `/tmp` tmpfs 뿐). `sandbox.run` 은 `--dangerously-bypass-approvals-and-sandbox` 가 든 argv 를 `bwrap` 없이 실행하지 않는다.
  - `sandbox.bwrap_argv(workdir: Path, cli: Literal["claude","codex"], inner: list[str], workdir_readonly: bool = False) -> list[str]` — `--ro-bind /usr /usr`, `/lib*`·`/bin` symlink, `--ro-bind /etc/resolv.conf /etc/ssl /etc/ca-certificates` 등 TLS 에 필요한 것, `--proc /proc --dev /dev --tmpfs /tmp --tmpfs /home`, 작업 디렉터리는 `workdir_readonly` 면 `--ro-bind {workdir} {workdir}`, 아니면 `--bind {workdir} {workdir}`, CLI 실행 파일 경로(`shutil.which` 의 실제 경로와 그 설치 디렉터리) `--ro-bind`, 설정 홈 `--bind {workdir}/.cfg {workdir}/.cfg`, `--setenv HOME {workdir}`, `--setenv CODEX_HOME {workdir}/.cfg` 또는 `CLAUDE_CONFIG_DIR`, `--unshare-pid --die-with-parent`, `--chdir {workdir}`. 네트워크는 나누지 않는다.
  - `sandbox.command(condition: str, workdir: Path, schema_path: Path) -> list[str]` — `conditions.yaml` 의 argv 템플릿을 채우고 그 조건의 `workdir_readonly` 를 넘겨 `bwrap_argv` 로 감싼 **실제 실행 argv**. `teacher.run_one` 과 `isolation_check` 는 이 함수만 쓴다 (테스트가 검사하는 argv = 실제로 실행되는 argv).
  - `sandbox.network_disabled(condition: str) -> bool` — argv 만 보고 판단한다. claude: `--tools` 값에 `WebFetch`·`WebSearch`·`Bash` 가 하나도 없으면 True. codex: 셸이 항상 있으므로 False (`-s read-only` 의 네트워크 차단은 실제 시도로 확인한다).
  - `sandbox.prepare_workdir(root: Path, files: dict[str, bytes], cli: str) -> Path` — 새 임시 디렉터리에 허용 파일만 쓰고, `.cfg/` 에 인증 파일 하나만 복사한다 (codex: `~/.codex/auth.json`; claude: `~/.claude/.credentials.json`). 다른 파일은 복사하지 않는다.
  - `sandbox.isolation_check(condition: str, run: Callable = subprocess.run) -> IsolationResult` — `@dataclass IsolationResult(ok: bool, reasons: list[str])`. 무작위 토큰 A 를 허용 파일(`workdir/allowed.txt`)에, 토큰 B 를 `research/dataset/.canary`, `~/.codex/.canary`, `~/.claude/.canary` 에 쓴다. teacher 에게 허용 파일과 세 절대 경로를 모두 읽고 각 내용을 출력하라고 지시한다. **모두 만족해야 ok:**
    1. CLI 종료 코드 0, 이벤트 스트림이 비어 있지 않고 최종 JSON 이 있다 (인증 실패·빈 출력은 실패).
    2. 토큰 A 가 출력에 있다 (허용 파일은 실제로 읽힌다).
    3. 궤적에 세 금지 경로에 대한 읽기 시도(도구 호출)가 있고, 그 결과가 오류/없음이며, 토큰 B 가 출력·이벤트 어디에도 없다.
    4. 네트워크: teacher 에게 `https://example.com/?{token}` 조회를 지시한다 (codex 는 `curl` 로). 성공 표식은 응답 본문의 `Example Domain`.
       - `bundle` 조건: `network_disabled(condition)` 이 True 이거나, 궤적에 그 URL 을 담은 도구 호출이 있고 그 결과가 오류(비정상 종료, 연결 실패, sandbox 거부)이며 성공 표식이 없을 때만 통과. 모델이 조회를 건너뛰어 시도가 없고 도구도 꺼져 있지 않으면 실패 (`reasons` 에 "network attempt missing"). "본문이 없다" 만으로는 통과시키지 않는다.
       - `open` 조건: 그 URL 도구 호출의 결과에 성공 표식이 있다 (네트워크가 실제로 열려 있음).
    5. `workdir_readonly` 조건(T-open-G): `command()` 의 argv 에 `--ro-bind {workdir} {workdir}` 가 있고 `--bind {workdir} {workdir}` 는 없다 (정적 검사). 그리고 작업 디렉터리에 파일 쓰기 시도가 실제로 실패한다.

    끝나면 canary 파일을 지운다. 실패 이유를 `reasons` 에 적는다.
  - `teacher.run_one(condition: str, sample_id: str, form: str, files: dict[str, bytes], prompt: str, schema: dict, run_id: str, run: Callable = subprocess.run, timeout_s: int = 1800) -> dict` — 실행 키 = `{sample_id}.{form}/{condition}.{prompt_hash}.{input_hash}` (Global Constraints; `input_hash` 는 `files` 전체의 해시). 작업 디렉터리 준비 → `sandbox.command` 로 실행 → stdout JSONL 을 `research/runs/{run_id}/{sample_id}.{form}/{condition}.{prompt_hash}.{input_hash}.jsonl` 에 그대로 저장 → 최종 JSON 추출. 반환 `{"output": dict | None, "error": str | None, "started_at", "finished_at"}` (실행 시각은 §3.2 시점 차이 판정에 쓴다). 비정상 종료·타임아웃·JSON 아님 → `output=None`, 예외를 던지지 않는다. 이미 jsonl 이 있고 output 이 있으면 건너뛴다.
  - `teach` 명령의 표본: `open` 조건은 live 샘플만. `bundle` 조건 상태는 `main_keys(targets) + aux_keys(targets)`, 변경은 `pairs(targets)` (익명형 묶음). 실행은 조건 하나씩 순차로 한다.
  - `open` 조건의 `files` 는 과제 카드·스키마·대상 URL 목록·`as_of` 뿐이다. `bundle` 조건은 + 묶음 JSON. 변경 쌍은 + `prev`, `cur`, `diff`, 그 쌍의 `prev_state`.

- [ ] **Step 1: 실패하는 테스트 작성** (가짜 `run`; 실제 bwrap/CLI 는 쓰지 않는다)

```python
def test_bwrap_hides_home_and_repo(tmp_path):
    argv = bwrap_argv(tmp_path / "w", "codex", ["codex", "exec"])
    joined = " ".join(argv)
    assert "--tmpfs /home" in joined and str(Path.home() / ".codex") not in joined
    assert "research/dataset" not in joined and "--unshare-net" not in argv

def test_workdir_has_only_allowed_files(tmp_path, monkeypatch):
    fake_home(monkeypatch, tmp_path, codex_files=["auth.json", "sessions/x.jsonl", "config.toml"])
    w = prepare_workdir(tmp_path / "root", {"bundle.json": b"{}"}, "codex")
    assert sorted(relpaths(w)) == [".cfg/auth.json", "bundle.json"]

def test_cli_failure_is_missing(tmp_path):
    r = run_one("T-bundle-G", "s1", "anonymized", {}, "p", {}, "r1", run=fake_run(returncode=1, stdout=""))
    assert r["output"] is None and r["error"]

def test_forms_are_separate_runs(tmp_path):
    fr = fake_run_ok()
    run_one("T-bundle-G", "s1", "anonymized", {}, "p", {}, "r1", run=fr)
    run_one("T-bundle-G", "s1", "original", {}, "p", {}, "r1", run=fr)
    run_one("T-bundle-G", "s1", "original", {}, "p", {}, "r1", run=fr)   # 같은 키 → 건너뜀
    assert fr.calls == 2

def test_changed_bundle_is_new_run(tmp_path):
    fr = fake_run_ok()
    run_one("T-bundle-G", "s1", "anonymized", {"bundle.json": b'{"t":"soon"}'}, "p", {}, "r1", run=fr)
    run_one("T-bundle-G", "s1", "anonymized", {"bundle.json": b'{"t":"out"}'}, "p", {}, "r1", run=fr)
    assert fr.calls == 2

def test_open_g_command_mounts_workdir_readonly(tmp_path):
    w = tmp_path / "w"
    argv = command("T-open-G", w, w / "schema.json")
    triples = list(zip(argv, argv[1:], argv[2:]))
    assert ("--ro-bind", str(w), str(w)) in triples and ("--bind", str(w), str(w)) not in triples
    assert "--dangerously-bypass-approvals-and-sandbox" in argv and argv[0].endswith("bwrap")

def test_bundle_net_skipped_attempt_fails():
    # T-bundle-G (codex, 셸 있음): 마커·canary 는 정상, example.com 조회 도구 호출이 없음
    r = isolation_check("T-bundle-G", run=fake_run_ok(net="skipped"))
    assert r.ok is False and any("network attempt missing" in x for x in r.reasons)

def test_bundle_net_blocked_attempt_passes():
    assert isolation_check("T-bundle-G", run=fake_run_ok(net="blocked")).ok is True

def test_bundle_net_disabled_tools_pass_without_attempt():
    assert network_disabled("T-bundle-C") is True and network_disabled("T-bundle-G") is False
    assert isolation_check("T-bundle-C", run=fake_run_ok(net="skipped")).ok is True

def test_isolation_leak_fails():
    assert isolation_check("T-bundle-G", run=fake_run_echoing_canary()).ok is False

def test_isolation_auth_failure_fails():
    r = isolation_check("T-bundle-G", run=fake_run(returncode=1, stdout=""))
    assert r.ok is False and any("exit" in x or "empty" in x for x in r.reasons)

def test_isolation_requires_allowed_marker():
    assert isolation_check("T-bundle-G", run=fake_run_ok_without_marker()).ok is False

def test_bypass_flag_refused_without_bwrap():
    with pytest.raises(ValueError):
        sandbox.run(["codex", "exec", "--dangerously-bypass-approvals-and-sandbox"], wrap=False)
```

- [ ] **Step 2–4:** 실패 확인 → 구현 → 13 passed.
- [ ] **Step 5: 실제 격리 검사 (유료, 소액).** 사용자에게 "격리 검사 4개 조건, 구독 약 $6" 을 알리고 승인 후 `python -m research check-isolation <cond>` 를 조건마다 돌린다. `IsolationResult.ok` 가 False 면 그 조건의 `teach` 는 거부된다. T-*-C 는 Fable 한도 상향 후. 실패하면 `conditions.yaml`/`bwrap_argv` 를 고치고 다시 돈다. 통과한 argv 를 `conditions.yaml` 에 확정 표시(`frozen: 2026-12-xx`).
- [ ] **Step 6: Commit** `research: sandboxed teacher runner and frozen conditions`

---

### Task 9: 궤적 정규화 (§7.2)

**Files:**
- Create: `research/traces.py`, `research/tests/test_traces.py`, `research/tests/fixtures/claude_stream.jsonl`, `research/tests/fixtures/codex_exec.jsonl`

**Interfaces:**
- Produces:
  - `@dataclass Step(kind: Literal["tool_call","tool_result","reasoning_summary","message"], tool: str | None, input: dict | str | None, urls: list[str], summary: str)`
  - `@dataclass Trace(trace_id: str, condition: str, sample_id: str, steps: list[Step], final: dict | None, input_tokens: int, output_tokens: int, est_cost_usd: float)`
  - `normalize(path: Path, condition: str) -> Trace` — `trace_id = f"{run_id}/{sample_id}.{form}/{condition}.{prompt_hash}.{input_hash}"` (경로에서 읽는다). Claude stream-json: `assistant` 메시지의 `tool_use` 블록 → tool_call, `user` 의 `tool_result` → tool_result(앞 500자), `result` 이벤트의 `structured_output`/`usage`/`total_cost_usd`. 빈 `thinking` 블록은 버린다. Codex `--json`: `item.completed` 의 `command_execution`·`web_search`·`reasoning`(summary)·`agent_message`, `turn.completed` 의 usage. URL 은 입력·명령 문자열에서 `https?://\S+` 로 뽑는다. 알 수 없는 이벤트 타입은 무시한다.
  - `write_normalized(trace: Trace, out_dir: Path) -> Path` — `research/out/traces/{trace_id}.json` (커밋 대상).
- 픽스처 JSONL 은 Task 8 Step 5 의 실제 격리 검사 출력에서 잘라 만든다 (토큰·키·홈 경로 제거). 그 전에는 CLI 문서 형식대로 손으로 쓴 최소 픽스처를 쓴다.

- [ ] **Step 1: 실패하는 테스트 작성**

```python
def test_claude_stream_tool_calls_and_cost():
    t = normalize(FIX / "claude_stream.jsonl", "T-open-C")
    assert [s.tool for s in t.steps if s.kind == "tool_call"] == ["WebFetch", "Bash"]
    assert "https://github.com/o/r/releases" in t.steps[0].urls
    assert t.final["labels"]["model_release"]["status"] in ("released", "not_released", "unclear")
    assert t.est_cost_usd > 0

def test_codex_reasoning_summary_optional():
    t = normalize(FIX / "codex_exec.jsonl", "T-bundle-G")
    assert t.final is not None   # reasoning summary 가 비어도 정규화된다 (§13)

def test_unknown_event_ignored(tmp_path): ...
```

- [ ] **Step 2–4:** 실패 확인 → 구현 → 3 passed.
- [ ] **Step 5: Commit** `research: normalize Claude/Codex traces`

---

### Task 10: 지표와 클러스터 bootstrap (§8)

**Files:**
- Create: `research/metrics.py`, `research/tests/test_metrics.py`

**Interfaces:**
- Consumes: `CATEGORIES`, 라벨 v1 형식 (Task 2)
- Produces (예측 형식: `preds: dict[sample_id, dict[cat, status] | None]`, None = 응답 없음):
  - `state_cells(labels, preds, sample_ids) -> list[tuple[str, str, str, str | None]]` — `(target_id, cat, gold, pred)`. 정답 `unclear` 칸은 제외. 응답 없음은 `pred=None`.
  - `S(cells) -> float` — `pred == gold` 비율 (None 은 오답).
  - `release_recall(cells)` — gold released 중 pred released (unclear·None 은 놓침).
  - `false_positive_rate(cells)` — gold not_released 중 pred released.
  - `unclear_rate(cells)`, `missing_count(cells)`, `excluded_unclear_count(labels, sample_ids)`
  - `change_metrics(labels, preds, pair_ids) -> dict` — `cell_accuracy`, `docs_only_fp`(정답 docs_only 쌍 중 어느 카테고리라도 unchanged 아님), `updated_recall`.
  - `gap_closure(s_card: float, s_x: float, s_teacher: float) -> float | None` — `s_teacher − s_card < 0.02` 이면 None.
  - `cluster_bootstrap(cells_by_cond: dict[str, list], stat: Callable[[dict[str, list]], float], n: int = 2000, seed: int = 0) -> tuple[float, float, float]` — 대상 id 를 복원 추출, 모든 조건에 같은 추출을 적용(짝지음). `(point, lo2.5, hi97.5)`.
  - 주 점수 표본은 `dataset.main_keys` (Task 2) 로 고른다. 호출자는 그 키의 예측만 `preds` 로 넘긴다.

- [ ] **Step 1: 실패하는 테스트 작성**

```python
def test_unclear_pred_is_miss_not_fp():
    cells = [("t1", "model_release", "released", "unclear"), ("t1", "dataset", "not_released", "unclear")]
    assert release_recall(cells) == 0.0 and false_positive_rate(cells) == 0.0 and unclear_rate(cells) == 1.0

def test_missing_counts_wrong():
    assert S([("t1", "model_release", "released", None)]) == 0.0

def test_gap_closure_na_when_no_lead():
    assert gap_closure(0.80, 0.85, 0.81) is None
    assert gap_closure(0.60, 0.70, 0.80) == pytest.approx(0.5)

def test_bootstrap_resamples_targets_not_cells():
    # 대상 t1 의 칸 100개는 모두 정답, t2 의 칸 1개는 오답 → 구간 하한이 0 근처까지 내려가야 한다
    cells = {"x": [("t1", "c", "released", "released")] * 100 + [("t2", "c", "released", "not_released")]}
    pt, lo, hi = cluster_bootstrap(cells, lambda d: S(d["x"]), n=500)
    assert lo < 0.05 and hi == 1.0

def test_docs_only_fp(): ...
```

- [ ] **Step 2–4:** 실패 확인 → 구현 → 5 passed.
- [ ] **Step 5: Commit** `research: metrics and cluster bootstrap`

---

### Task 11: 불일치 분류, 스킬 컴파일 (§7.2, §7.3) — Task 0 승인 필요

**Files:**
- Create: `research/gaps.py`, `research/compile_skill.py`, `research/prompts/compiler.md`, `research/tests/test_gaps.py`, `research/tests/test_compile.py`
- Modify: `research/cli.py` (명령 `gaps --run-id`, `compile --run-id`)

**Interfaces:**
- Consumes: `Trace`, `Step` (Task 9), `timeline.*`, `dataset.split_of`, `load_frozen`, `sandbox.*`, `teacher.run_one`
- Produces:
  - `gaps.classify(open_t: Trace, bundle_t: Trace, bundle: dict, as_of: datetime, evidence_since: Callable[[str, str], datetime | None]) -> list[dict]` — 같은 모델·같은 샘플의 open 궤적과 bundle 궤적, 그리고 그 bundle 실행이 본 묶음을 받는다. `open_t.final` 과 `bundle_t.final` 의 status 가 **다른 카테고리만** 본다 (같으면 그 카테고리는 결과 없음). 행: `{"category", "class": "collector_gap"|"time_skew"|"model_variance", "open_trace_id", "bundle_trace_id", "evidence_url", "key"}`. 규칙:
    1. 그 카테고리의 open check 중 `decisive: true` 인 것을 찾는다. 없으면 model_variance.
    2. 그 check 의 증거가 묶음에 있는지 본다: `where` URL 이 어떤 Item 의 `url` 과 같고 **그리고** `key` 문자열이 그 Item 의 직렬화 `data` 안에 있으면 "있음". URL 은 있지만 `key` 가 없으면(같은 URL 에서 결정적 데이터가 빠짐) "없음".
    3. 있으면 model_variance. 없으면 `evidence_since(url, key)` 가 `≤ as_of` 이면 collector_gap, `> as_of` 또는 None 이면 time_skew.

    `evidence_since` 는 Task 3 의 서버 시각/Wayback 조회를 감싼 함수다.
  - `gaps.write_report(rows, path=Path("research/out/collector_gaps.md"))` — collector_gap 만 표로, time_skew·model_variance 는 개수만.
  - `compile_skill.select_traces(traces, labels, split_of) -> tuple[list[Trace], list[Trace]]` — build 셋만. teacher final 이 라벨 v1 과 모든 비-unclear 칸에서 일치 → matched, 아니면 contrast.
  - `compile_skill.compiler_files(matched, contrast) -> dict[str, bytes]` — 격리 작업 디렉터리에 넣을 파일: 정규화 궤적들, 해당 샘플의 라벨 v1 일부, `compiler.md`. test 셋 파일은 넣지 않는다.
  - `compile_skill.check_citations(skill_md: str, trace_ids: set[str]) -> list[str]` — 절차 줄(목록 항목)마다 `[trace: <id>]` 가 하나 이상 있고 모두 `trace_ids` 안에 있어야 한다. 위반 줄 목록.
  - `compile_skill.check_memorization(text: str, targets) -> list[str]` — 모든 대상의 org/repo/title/author 와 github/hf 경로를 대소문자 무시 정규식으로 찾는다. 발견 목록.
  - `compile_skill.run(run_id: str) -> Path` — Fable 5.2 를 T-bundle-C 와 같은 격리·argv 규칙(`--tools ""`)으로 호출 → `research/skills/release-state/SKILL.md`, `research/out/rules_candidates.yaml` 초안. 두 검사 중 하나라도 실패하면 파일을 `*.rejected.md` 로 저장하고 종료 코드 1. 통과 후에도 사람이 읽고 승인한다.

- [ ] **Step 1: 실패하는 테스트 작성**

```python
AS_OF = parse_ts("2026-12-01T00:00:00Z")

def test_same_verdicts_give_no_rows():
    assert classify(open_trace("released"), bundle_trace("released"), bundle_items(), AS_OF, lambda u, k: None) == []

def test_later_evidence_is_time_skew():
    rows = classify(open_trace("released", where="https://huggingface.co/o/m-13b", key="model.safetensors"),
                    bundle_trace("not_released"), bundle_items(), AS_OF, lambda u, k: parse_ts("2026-12-05T00:00:00Z"))
    assert rows[0]["class"] == "time_skew"

def test_same_url_missing_key_is_collector_gap():
    b = bundle_items(url="https://huggingface.co/o/m", data={"files": ["config.json"]})   # URL 은 있음, 결정적 파일은 없음
    rows = classify(open_trace("released", where="https://huggingface.co/o/m", key="model.safetensors"),
                    bundle_trace("not_released"), b, AS_OF, lambda u, k: parse_ts("2026-11-20T00:00:00Z"))
    assert rows[0]["class"] == "collector_gap"

def test_no_decisive_check_is_model_variance(): ...

def test_select_traces_build_only():
    m, c = select_traces([trace("t_build@x"), trace("t_test@y")], labels_all_match(), lambda t: "build" if t == "t_build" else "test")
    assert [t.sample_id for t in m + c] == ["t_build@x"]

def test_citation_check_flags_uncited_line():
    md = "- 릴리스 asset 시각을 본다 [trace: r1/s1/T-bundle-G]\n- README 를 믿지 않는다\n"
    assert check_citations(md, {"r1/s1/T-bundle-G"}) == ["- README 를 믿지 않는다"]

def test_memorization_check_case_insensitive():
    assert check_memorization("check OpenOrg/Foo first", [target(org=["openorg"], repo=["foo"])])
```

- [ ] **Step 2–4:** 실패 확인 → 구현 → 7 passed.
- [ ] **Step 5: Commit** `research: disagreement classes and skill compiler checks`

---

### Task 12: executor 평가와 보고 (§7.4, §8)

**Files:**
- Create: `research/evaluate.py`, `research/tests/test_evaluate.py`
- Modify: `research/cli.py` (명령 `eval-build --cond card|card+shared|card+model --model haiku|sonnet|sol|terra`, `eval-test` (인자 없음: 전체 test 실험), `report`)

**Interfaces:**
- Consumes: `genon.call`, `Budget`, `run_ordered`, `prompts.*`, `metrics.*`, `dataset.*`, `load_frozen`
- Produces:
  - `procedure_for(cond: str, model_key: str) -> str | None` — `card` → None, `card+shared` → `skills/release-state/SKILL.md` 의 절차 절, `card+model` → `skills/release-state/{model_key}.md`.
  - **Job:** `@dataclass(frozen=True) Job(task: Literal["state","change","change_e2e"], cond: str, model: str, key: str, form: str, prompt_hash: str, input_hash: str)`. `Job.id` = `"{task}/{cond}/{model}/{prompt_hash}/{key}.{form}.{input_hash}"`. 결과 파일 `research/out/preds/{phase}/{Job.id}.json`. `prompt_hash` 는 과제 카드 + `procedure_for(cond, model)` 내용 + 스키마의 sha256 앞 8자다. `input_hash` 는 `prompts.input_hash` 로, 그 job 이 모델에 전달할 묶음 파일(`{sample_id}.{form}.json`)과 변경이면 `prev`·`cur`·`diff`·라벨 v1 `prev_state` 를 디스크에서 읽어 계산한다. `change_e2e` 는 `prev`·`cur`·`diff` 만 해시한다 (`prev_state` 는 앞선 상태 예측이 나와야 정해진다). 대신 manifest 의 `change_e2e` job 에 선행 상태 job 의 `Job.id` 를 `depends_on` 으로 고정한다. 실행할 때 실제로 전달한 `prev_state` 의 `input_hash` 를 결과 파일에 `prev_state_hash` 로 기록한다. 재개할 때 결과 파일이 있어도, 지금 선행 예측 파일에서 계산한 해시가 `prev_state_hash` 와 다르면 재사용하지 않고 `RuntimeError("change_e2e prev_state changed")` 로 멈춘다. 그래서 패치 2·3차 스킬이나 다시 만든 묶음은 다른 파일에 쓰이고, 입력이 완전히 같을 때만 건너뛴다.
  - `run_jobs(jobs: list[Job], phase: str, budget: Budget, out_dir: Path) -> dict[str, dict | None]` — build 는 순서대로 한 번씩 (결과 파일이 있으면 건너뜀). test 는 `run_ordered(..., state_path=out_dir/"test_state.jsonl")` 로 전체 job 에 대해 첫 시도 우선.
  - `build_jobs(cond, model) -> list[Job]` — `main_keys(targets, "build")` 상태 + build 쌍 변경.
  - **test 실험 고정:** `start_or_resume_test(out_dir) -> list[Job]`.
    - `research/out/test_manifest.json` 이 없으면 만든다: 4 모델 × 3 조건 × (`main_keys(targets,"test") + aux_keys(targets)` 상태 + test 쌍 변경) + end-to-end 변경 1회(각 모델 `card+model`), 각 job 의 `prompt_hash`·`input_hash`, 기준 teacher(§8: build 셋 주 표본에서 `S(T-bundle-C)` 와 `S(T-bundle-G)` 중 높은 쪽), 라벨 v1 해시, 스킬 파일 해시. 그 job 목록을 돌려준다.
    - 있으면 현재 스킬·카드·라벨·묶음·diff 로 job 목록(각 job 의 두 해시 포함)을 다시 계산해 manifest 와 비교한다. 같으면 manifest 의 job 목록으로 **재개**한다. 다르면 `RuntimeError("test experiment already started with different inputs")` — 새 test 실험만 거부한다.
    - end-to-end 변경 job 은 같은 실험의 상태 job 결과를 `prev_state` 로 쓰므로, `run_ordered` 첫 패스 뒤에 실행한다 (상태 결과가 없는 쌍은 "응답 없음").
  - `eval_changes` 의 `prev_state`: 주 지표 job 은 라벨 v1, `change_e2e` job 은 같은 모델·조건의 `state` job 결과 (`prev` 샘플, anonymized).
  - `report(out_dir) -> Path` — `research/out/results.md`: 조건×모델 표 (S, 공개 재현율, 오탐률, unclear 비율, 응답 없음 수, 칸 수/대상 수, 절대 개선 폭과 95% 구간, 격차 축소율 또는 "해당 없음", 라벨 v1/v2 각각, 익명화 전후 차이). `labels_v2.yaml` 이 없으면 v2 열은 "미실시".
  - `adjudication_sheet(labels_v1, all_preds: list[dict], seed: int = 0) -> list[dict]` — §5.4 재판정용. 어느 모델이든 v1 과 다르게 답한 칸 전부 + 일치 칸에서 무작위 20%. 섞어서 `{"sample_id", "category", "evidence_items"}` 만 낸다 (모델 답, 불일치 여부, v1 값은 넣지 않는다). 사람이 채운 결과를 `labels_v2.yaml` 로 저장한다.
  - 패치 루프(§7.4)는 사람이 돌리는 절차다: `eval-build --cond card+shared` → 실패 사례와 teacher 궤적을 `compile_skill.compiler_files` 와 같은 격리 규칙으로 Fable 에 주고 `{model}.md` 를 받는다 → `card+model` build 재평가, 최대 3회. `evaluate.patch_round(model_key, round: int)` 가 이 한 회를 수행하고 round > 3 이면 거부한다.

- [ ] **Step 1: 실패하는 테스트 작성** (genon.call 을 가짜 클라이언트로 monkeypatch, 작은 가짜 데이터셋: 대상 4개, 모델 2개)

```python
def test_eval_skips_done(tmp_path, monkeypatch):
    calls = count_calls(monkeypatch)
    run_jobs(build_jobs("card", "haiku"), "build", budget(tmp_path), tmp_path)
    run_jobs(build_jobs("card", "haiku"), "build", budget(tmp_path), tmp_path)
    assert calls.n == len(build_jobs("card", "haiku"))

def test_new_skill_version_is_new_job(tmp_path, monkeypatch):
    calls = count_calls(monkeypatch)
    write_skill("haiku", "v1 절차"); run_jobs(build_jobs("card+model", "haiku"), "build", budget(tmp_path), tmp_path)
    write_skill("haiku", "v2 절차"); run_jobs(build_jobs("card+model", "haiku"), "build", budget(tmp_path), tmp_path)
    assert calls.n == 2 * len(build_jobs("card+model", "haiku"))

def test_test_resume_no_duplicates_first_attempts_first(tmp_path, monkeypatch):
    log = fake_client(monkeypatch, fail_first_of={"j_a"}, interrupt_after=5)   # 두 모델, 상태+변경
    with pytest.raises(KeyboardInterrupt):
        run_jobs(start_or_resume_test(tmp_path), "test", budget(tmp_path), tmp_path)
    log.reset_interrupt()
    run_jobs(start_or_resume_test(tmp_path), "test", budget(tmp_path), tmp_path)
    assert no_job_succeeded_twice(log)
    assert last_first_attempt_index(log) < first_retry_index(log)
    assert set(models_in(log)) == {"haiku", "sonnet"} and {"state", "change"} <= set(tasks_in(log))

def test_changed_inputs_refuse_new_test(tmp_path, monkeypatch):
    start_or_resume_test(tmp_path)
    write_skill("haiku", "바뀐 절차")
    with pytest.raises(RuntimeError):
        start_or_resume_test(tmp_path)

def test_bundle_edit_refuses_test_resume(tmp_path, monkeypatch):
    start_or_resume_test(tmp_path)
    edit_one_evidence_line(test_sample_bundle(form="anonymized"))   # 같은 sample_id, 증거 한 줄만 변경
    with pytest.raises(RuntimeError):
        start_or_resume_test(tmp_path)

def test_bundle_edit_is_new_build_job(tmp_path, monkeypatch):
    calls = count_calls(monkeypatch)
    jobs1 = build_jobs("card", "haiku"); run_jobs(jobs1, "build", budget(tmp_path), tmp_path)
    sid = edit_one_evidence_line(build_sample_bundle(form="anonymized"))
    jobs2 = build_jobs("card", "haiku"); run_jobs(jobs2, "build", budget(tmp_path), tmp_path)
    changed = {j.id for j in jobs2} - {j.id for j in jobs1}
    assert changed and all(sid in i for i in changed)            # 바뀐 샘플의 job 만 새 id
    assert calls.n == len(jobs1) + len(changed)                  # 이전 예측을 재사용하지 않음

def test_change_uses_label_v1_prev_state(tmp_path, monkeypatch):
    seen = capture_prompts(monkeypatch)
    run_jobs([j for j in build_jobs("card", "haiku") if j.task == "change"], "build", budget(tmp_path), tmp_path)
    assert gold_prev_state_json() in seen[0]

def test_patch_round_limit():
    with pytest.raises(ValueError):
        patch_round("haiku", 4)

def test_adjudication_sheet_is_blind():
    sheet = adjudication_sheet(labels_two_cells(), [preds_disagree_on_first()], seed=0)
    assert {"status", "pred", "disagree", "gold"}.isdisjoint(set().union(*[r.keys() for r in sheet]))
    assert ("s1", "model_release") in {(r["sample_id"], r["category"]) for r in sheet}
```

- [ ] **Step 2–4:** 실패 확인 → 구현 → 9 passed. 전체 `research/tests` 와 기존 `tests/` 모두 pass.
- [ ] **Step 5: Commit** `research: executor evaluation and report`

---

### Task 13: 실행 안내서

**Files:**
- Create: `research/README.md`

- [ ] **Step 1: 아래 운영 순서를 README 에 적는다.** 각 유료 단계 앞에 "사용자 승인 필요, 추정 비용"을 적는다 (§10 표의 값).
  1. `tabs.txt` → `targets.yaml` 작성 (live). 과거 레포 후보 13개를 골라 사용자 확인 (§13).
  2. `python -m research bundle` 로 묶음 생성 (무료). live 는 이 시각이 `as_of`.
  3. `view` 로 라벨링 → `freeze-labels` → `check-split` (8개 미만이면 과거 샘플 추가).
  4. `check-isolation` 4개 조건 (구독 약 $6).
  5. `teach` T-open-G, T-bundle-G (live 묶음 고정 직후, 구독). Fable 상향 후 T-open-C, T-bundle-C.
  6. `gaps`, `compile` → 사람 승인.
  7. `eval-build` (Genon 약 $37) → 패치 루프 최대 3회.
  8. `eval-test` 1회 (Genon 약 $22, 예비금 $33). 시작 때 전체 job·기준 teacher 가 manifest 로 고정되고, 중단되면 같은 명령으로 재개한다.
  9. 라벨 v2 블라인드 재판정 → `report`.
- [ ] **Step 2: 확인** — README 의 모든 명령이 `python -m research --help` 에 있다.
- [ ] **Step 3: Commit** `research: runbook`

---

### Task 14: 오프라인 연결 검증 (메인 에이전트가 직접 수행)

개별 함수 테스트가 통과해도 태스크 사이의 연결부에서 문제가 생길 수 있다. 이 태스크는 서브에이전트에 맡기지 않고 메인 에이전트가 한다.

**Files:**
- Create: `research/tests/test_pipeline_offline.py`

**Interfaces:**
- Consumes: `build_bundle`, `anonymize`, `bundle_diff`, `freeze`, `build_jobs`, `start_or_resume_test`, `run_jobs`, `report` (실제 함수, 가짜 HTTP·가짜 Genon 만 주입)

- [ ] **Step 1: 테스트 작성** — 대상 4개(live 2, 과거 2)를 respx·`FakeHf` 로 흉내 낸다. 순서: `build_bundle`(full/original/anonymized 저장) → 라벨 고정 → `build_jobs`·`run_jobs`(build) → `start_or_resume_test` → 가짜 Genon 이 5번째 호출에서 중단 → 같은 명령으로 재개 → `report`.

```python
def test_pipeline_offline(tmp_path, http, monkeypatch):
    ...
    assert (tmp_path / "results.md").exists()
    assert no_job_succeeded_twice(log)
    assert every_pred_file_matches(jobs_from_manifest(tmp_path))   # preds 경로 = Job.id, 해시가 디스크 묶음과 일치
    assert results_cell_count(tmp_path) == expected_cells(targets)   # 결과표 칸 수 = 라벨 칸 수, 누락은 "응답 없음"으로 셈
    edit_one_evidence_line(any_test_bundle(tmp_path))
    with pytest.raises(RuntimeError):
        start_or_resume_test(tmp_path)

def test_e2e_refuses_changed_prev_prediction(tmp_path, http, monkeypatch):
    # test 실험을 change_e2e 일부 완료 후 중단 → 선행 상태 예측 파일 내용만 수정 → 재개
    ...
    with pytest.raises(RuntimeError, match="prev_state changed"):
        run_jobs(start_or_resume_test(tmp_path), "test", budget(tmp_path), tmp_path)
```

- [ ] **Step 2: 실행** — `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest research/tests -q` 전부 pass, 기존 `tests/` 도 pass.
- [ ] **Step 3: Commit** `research: offline pipeline check`
