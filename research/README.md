# 연구 실행 안내서

이 문서는 스킬 증류 연구를 사람이 실행하는 순서를 적는다.
설계는 `docs/superpowers/specs/2026-11-30-skill-distillation-research-design.md` (이하 "설계서") 에 있다.
코드는 모두 끝났다. 남은 일은 아래 순서대로 명령을 실행하는 것이다.

모든 명령은 저장소 루트에서 `python -m research ...` 로 실행한다.
`python -m research --help` 로 명령 목록을 볼 수 있다.

## 먼저 알아 둘 것

- **유료 단계는 실행 전에 사용자(운영자)가 승인한다.** 각 단계 앞에 추정 비용을 적었다 (설계서 §10).
- **API 키:** Genon 키 `GENON_API_KEY` 는 환경 변수나 저장소 루트의 `.env` 에서 읽는다. `.env` 는 gitignore 대상이다. 키를 명령줄에 쓰지 않는다.
- **결과 위치:** 원본 로그는 `research/runs/` (gitignore). 데이터는 `research/dataset/` (묶음은 `research/dataset/bundles/`). 결과표와 요약은 `research/out/` 아래.
- **HTTP 타임아웃:** `python -m research` 는 `WATCH_HTTP_TIMEOUT_S` 를 180초로 둔다 (Genon 응답이 느리다). 환경 변수에 값이 있으면 그 값을 쓴다. `release_watcher` 의 기본값 10초는 그대로다.
- **Genon 실행은 한 번에 하나:** `eval-build`, `eval-test` 는 예산 장부(`research/out/genon_budget.jsonl`)를 잠근다. 다른 Genon 실행이 돌고 있으면 `another Genon run is active` 로 거부한다.
- **teacher 는 구독, executor 는 Genon 에서 청구된다.** 합계 추정은 구독 약 $320, Genon 약 $77 이다. Genon 예산 상한은 $100 이다.

## 1단계. `targets.yaml` 작성 (무료, 사람이 한다)

`research/dataset/tabs.txt` 에 열어 둔 탭 URL 을 적는다.
이를 바탕으로 `research/dataset/targets.yaml` 을 만든다.
예시는 `research/dataset/targets.example.yaml` 에 있다.

```yaml
- id: t01
  kind: live            # live | historical
  urls: {github: "https://github.com/o/r", hf: ["o/r-7b"], arxiv: "2611.00001", page: "https://example.com/r"}
  names: {org: ["o"], repo: ["r"], title: "Paper Title", authors: ["A. Kim"]}
  as_of: ["2026-03-02T00:00:00Z"]   # historical 만. live 는 2단계에서 사람이 채운다
```

규칙은 다음과 같다.

- `id` 에 실제 이름을 쓰지 않는다. `t01`, `t02` 처럼 쓴다. `id` 에 `names` 의 값(3자 이상, 대소문자 무시)이 들어 있으면 targets.yaml 을 읽을 때 오류가 난다.
- HF id 는 `datasets/` 또는 `spaces/` 접두어를 붙일 수 있다. 예: `datasets/o/r-data`.
- `names` 에는 조직·레포·모델 이름의 모든 형태를 적는다. 붙여 쓴 형태도 적는다. 예: `Qwen2.5`, `QwenLM`.
  - 익명화는 영숫자 경계에서 이름을 찾는다. 목록에 없는 형태는 가려지지 않는다.
- `kind: live` 는 지금 진행 중인 레포다. `kind: historical` 은 과거 시점(`as_of`)의 레포다.
- live 의 `as_of` 는 처음에 비워 둔다. 2단계에서 `bundle` 이 시각을 정하면 사람이 그 값을 적는다.
- 과거 레포 후보 13개는 사용자가 확인한다 (설계서 §13). 확인 전에는 다음 단계로 가지 않는다.

## 2단계. 묶음 생성 (무료)

대상 하나마다 실행한다.

```bash
python -m research bundle t01                       # live: 지금 시각이 as_of 가 된다
python -m research bundle t02                       # historical: targets.yaml 의 as_of 전부
python -m research bundle t02 --as-of 2026-03-02T00:00:00Z   # historical: 한 시각만
```

historical 묶음은 만든 뒤 바로 익명화된다.
결과는 `research/dataset/bundles/` 에 저장된다.
live 대상의 동작은 다음과 같다.

- `bundle` 은 `targets.yaml` 의 `as_of` 를 읽지 않는다. 지금 시각(UTC, 분 단위)을 `as_of` 로 쓴다.
- 묶음은 `research/dataset/bundles/<sample_id>.full.json` 등에 저장되고 `sample_id` 가 출력된다. 예: `t01@20261201T0930`.
- **사람이 할 일:** 출력된 시각(`2026-12-01T09:30:00Z`)을 `targets.yaml` 의 그 live 대상 `as_of` 에 적는다. 적지 않으면 `view`, `freeze-labels`, `teach` 가 그 샘플을 찾지 못한다.
- `bundle` 을 다시 실행하면 다른 시각의 새 묶음이 생긴다. live 대상마다 한 번만 실행한다.

**live 묶음은 만든 직후 고정한다.** 5단계의 teacher 를 이 시점 직후에 실행해야 한다.

## 3단계. 라벨링 → 고정 → 분할 확인 (무료, 사람이 한다)

```bash
python -m research view <sample_id>      # 전체본 표와 초안 라벨을 보여 준다
```

1. `view` 의 초안을 참고해 `research/dataset/labels_v1.yaml` 을 직접 쓴다. 형식은 아래와 같다.
   ```yaml
   states:
     t01@20261201T0930:            # sample_id
       model_release:              # 카테고리 5개 모두 필요
         status: released          # released | not_released | unclear
         evidence:                 # released 이면 필수. type 이 author 뿐이면 안 된다
           - {url: "https://huggingface.co/o/r-7b", type: server, at: "2026-11-20T00:00:00Z"}
         note: "선택"
       inference_code: {status: not_released}
       training_code: {status: unclear}
       dataset: {status: not_released}
       demo_space: {status: not_released}
   changes:
     "t02@20260302T0000->t02@20260401T0000":   # "이전 sample_id->이후 sample_id"
       changes:                    # 카테고리 5개 모두 필요
         model_release: added      # added | updated | removed | unchanged
         inference_code: unchanged
         training_code: unchanged
         dataset: unchanged
         demo_space: unchanged
       docs_only: false            # true | false
       summary: "한 줄 요약"       # 비어 있으면 안 된다
   ```
   - 카테고리는 `model_release`, `inference_code`, `training_code`, `dataset`, `demo_space` 다.
   - evidence `type` 은 `server`, `archive`, `observed`, `author` 중 하나다.
   - 변경 라벨은 별도 `pairs.yaml` 이 아니라 이 파일의 `changes` 에 쓴다.
   - 모든 샘플과 모든 쌍이 있어야 한다. 빠지면 `freeze-labels` 가 오류 목록을 낸다.
2. 라벨을 고정한다.
   ```bash
   python -m research freeze-labels
   ```
   고정 뒤에 `labels_v1.yaml` 을 고치면 이후 명령이 거부한다.
3. test 셋 분할을 확인한다.
   ```bash
   python -m research check-split
   ```
   test 셋의 주요 카테고리마다 정답 released 수가 8개 이상이어야 한다.
   8개 미만이면 종료 코드 1 이다. 이 경우 과거 샘플을 더 추가하고 2~3단계를 다시 한다.

## 4단계. 격리 검사 (유료, 사용자 승인 필요, 추정 약 $6, 구독)

teacher CLI 를 실제로 호출한다. 조건마다 수 회 호출한다.
조건은 `research/conditions.yaml` 의 `T-open-C`, `T-bundle-C`, `T-open-G`, `T-bundle-G` 네 개다.

```bash
python -m research check-isolation T-bundle-G
python -m research check-isolation T-bundle-C
python -m research check-isolation T-open-G
python -m research check-isolation T-open-C
```

`claude` 와 `codex` CLI 에 미리 로그인해 둔다. `-G` 조건은 `codex`, `-C` 조건과 `C-compile` 은 `claude` 를 쓴다.
`check-isolation`, `teach`, `compile` 이 이 CLI 를 호출한다. 로그인이 없으면 실패한다.

통과하면 `ok` 가 나온다. 실패하면 이유가 나오고 종료 코드 1 이다.
통과한 조건마다 `research/conditions.yaml` 의 그 조건에 `frozen: YYYY-MM-DD` 를 직접 추가한다.
`frozen` 이 없으면 `teach` 가 거부한다. 추가한 뒤에는 그 조건 설정을 고치지 않는다.

주의할 점은 다음과 같다.

- teacher CLI 가 실행 중에 OAuth 토큰을 갱신하면, 실행이 끝난 뒤 갱신된 인증 파일(`~/.codex/auth.json`, `~/.claude/.credentials.json`)을 홈에 되돌려 쓴다 (권한 0600).
- `T-open-C` 는 `WebFetch`, `WebSearch`, `curl` 만 허용한다. `gh` 는 격리 환경에 로그인이 없어서 쓰지 않는다.
- `T-open-C`, `T-bundle-C` 와 `C-compile` 은 Fable 5.2 를 쓴다. Fable 한도 상향이 먼저 필요하다. 관리자에게 요청할 때 "Fable 5.2 사용량 약 $150" 을 근거로 쓴다.
- `C-compile` 도 `compile` 전에 같은 방식으로 `check-isolation C-compile` 을 하고 `frozen` 을 추가한다.
- **첫 실제 실행에서 문제가 날 수 있다.** CLI 의 이벤트 형식이 예상과 다르거나, 격리 마운트가 실패할 수 있다. 파서는 `research/sandbox.py` 에 있다. 이 경우 파서나 마운트를 고친 뒤 검사를 다시 한다.

## 5단계. teacher 실행 (유료, 사용자 승인 필요)

**먼저 `research/prompts/task_card.md` 를 사용자가 읽고 승인한다.** 승인 전에는 첫 `teach` 를 실행하지 않는다.
이 카드는 설계서 §5.2 의 "note 에 gated" 줄을 뺀 것이다. 스키마에 note 필드가 없기 때문이다.

조건 하나씩, 같은 `--run-id` 로 실행한다. `--run-id` 는 이름이면 된다 (예: `r1`). 6단계의 `gaps` 와 `compile` 도 같은 값을 써야 한다. `--samples` 는 `state`, `change`, `all`(기본) 이다.

```bash
python -m research teach T-open-G   --run-id r1    # Codex. live 묶음 고정 직후에 실행
python -m research teach T-bundle-G --run-id r1
# Fable 한도 상향 후
python -m research teach T-open-C   --run-id r1
python -m research teach T-bundle-C --run-id r1
```

| 실행 | 추정 비용 | 청구처 |
|---|---|---|
| T-open-C, T-open-G (70 호출) | $126 | 구독 |
| T-bundle 상태 (204 호출) | $57 | 구독 |
| T-bundle 변경 (70 호출) | $25 | 구독 |

- 원본 로그는 `research/runs/r1/` 에 쌓인다.
- 호출마다 `--max-budget-usd` 상한이 conditions.yaml 에 있다.
- `T-open-*` 는 live 샘플만 실행한다. live 는 시간이 지나면 바뀌므로 묶음을 만든 직후에 실행한다.

## 6단계. 격차 분석과 스킬 컴파일 (compile 은 유료, 사용자 승인 필요, 약 $30, 구독 Fable)

```bash
python -m research gaps --run-id r1        # 무료
python -m research compile --run-id r1     # 유료
```

- `--run-id` 는 분석할 `teach` 실행의 값(예: 5단계의 `r1`)과 **같아야 한다.** 다르면 `research/runs/<run-id>/` 에 궤적이 없어서 결과가 비거나 실패한다.
- 여러 번 나누어 `teach` 했다면 모두 같은 `--run-id` 로 실행한다.
- `gaps` 는 build 셋에서 같은 모델·샘플의 open/bundle 궤적 차이를 분류한다. `--targets` 로 다른 targets 파일을 줄 수 있다. `research/out/collector_gaps.md` 를 쓴다.
- `gaps` 와 `compile` 은 실패한 궤적(meta 의 `error` 가 있는 것)을 쓰지 않는다. 같은 샘플·조건을 여러 번 돌렸으면 가장 늦게 끝난 궤적 하나만 쓴다.
- `compile` 은 `conditions.yaml` 의 `C-compile` 에 `frozen:` 이 있어야 실행된다 (4단계).
- `compile` 은 build 셋 궤적에서 초안 `research/skills/release-state/SKILL.draft.md` 를 만든다. 규칙 후보는 `research/out/rules_candidates.yaml` 에 쓴다. 검사에 실패하면 종료 코드 1 이고, 초안 대신 `SKILL.rejected.md` 가 생긴다.
- 초안 경로는 `compile` 이 출력한다. 초안은 **사람이 읽고 승인한다.** 승인하면 사람이 `SKILL.draft.md` 를 `research/skills/release-state/SKILL.md` 로 옮긴다. executor 평가(7단계)는 `SKILL.md` 만 읽는다.
- 컴파일과 검토는 여러 번 반복될 수 있다 (약 10 호출).

## 7단계. build 셋 평가 (유료, 사용자 승인 필요, 추정 약 $37, Genon)

조건 `--cond` 는 `card`, `card+shared`, `card+model` 이다. 모델 `--model` 은 `haiku`, `sonnet`, `sol`, `terra` 다.

```bash
python -m research eval-build --cond card        --model haiku
python -m research eval-build --cond card+shared --model haiku
python -m research eval-build --cond card+model  --model haiku
# 나머지 모델도 같은 방식으로 실행한다.
# 패치 루프: 모델별 card+model 만, 최대 3회
python -m research eval-build --cond card+model --model haiku --round 1
```

- 결과는 `research/out/preds/build/` 에, 요약과 실패 사례는 `research/out/build/<cond>.<model>.json` 에 쓰인다.
- 패치 루프(`--round 1` ~ `3`)는 최대 3회다.
- build 예산이 넘으면 `STOPPED` 로 멈추고 요약을 쓰지 않는다. test 예비금($33)은 build 가 쓰지 못한다.
- Genon 이 연속 5회 응답하지 않으면 (전송 오류, HTTP 401, 403, 5xx) `STOPPED: Genon unavailable` 로 멈춘다. 종료 코드는 1 이다. 키와 서비스 상태를 확인하고 같은 명령을 다시 실행하면 이어서 진행한다. `eval-test` 도 같다.

## 8단계. test 셋 평가 (유료, 사용자 승인 필요, 추정 약 $22, 예비금 $33, Genon)

**`eval-test` 는 한 번만 실행한다.**

```bash
python -m research eval-test
```

- 시작할 때 전체 job 과 기준 teacher 가 manifest 로 고정된다.
- 기준 teacher 가 없으면 거부한다. 기준 없이 하려면 `--allow-no-baseline` 을 쓴다. 이때는 격차 축소율이 "해당 없음" 이 된다.
- 입력(묶음, 스킬, 카드 등)이 고정 뒤에 바뀌었으면 거부한다.
- 중간에 끊기면 **같은 명령을 다시 실행**하면 이어서 진행한다.
- 모든 호출의 첫 시도를 먼저 끝내고, 그다음 실패한 호출을 재시도한다. 예비금이 바닥나면 남은 칸은 "응답 없음" 이다.

## 9단계. 라벨 v2 재판정과 보고서 (무료)

```bash
python -m research report
```

- `research/dataset/labels_v2.yaml` 이 없으면 블라인드 재판정 시트를 `research/out/adjudication_sheet.json` 에 쓴다.
- 사람이 시트를 보고 `research/dataset/labels_v2.yaml` 을 작성한다. 형식은 재판정한 칸만 적는다. 나머지는 v1 값을 쓴다.
  ```yaml
  states:
    t01@20261201T0930:
      model_release: {status: released}
  ```
- 작성 뒤 `python -m research report` 를 다시 실행한다.
- 최종 결과표는 `research/out/results.md` 에 쓰인다.

## 비용 요약 (설계서 §10)

| 단계 | 추정 | 청구처 |
|---|---|---|
| 4 격리 검사 | 약 $6 | 구독 |
| 5 teacher | $126 + $57 + $25 | 구독 |
| 6 compile | 약 $30 | 구독 (Fable) |
| 7 eval-build | 약 $37 | Genon |
| 8 eval-test | 약 $22 (예비금 $33) | Genon |
| 합계 (재시도 30% 포함) | 구독 약 $320 + Genon 약 $77 | |
