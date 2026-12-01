# 스킬 컴파일 지시

작업 디렉터리에 정규화된 teacher 궤적(`traces/matched/**.json`, `traces/contrast/**.json`)과 해당 샘플의 정답 라벨(`labels.json`)이 있다. 이 파일만 읽는다. 외부 조회는 하지 않는다.
- `matched`: 최종 판정이 정답과 일치한 궤적. `contrast`: 틀린 궤적(반례).
- 궤적 ID 는 파일 경로에서 `traces/matched/` 또는 `traces/contrast/` 와 `.json` 을 뺀 값이다.

## 할 일

1. 공개 상태 판정(5개 카테고리)과 변경 분류에 쓰는 **일반 절차**를 `skill_md` 에 쓴다. 맞은 궤적에서 반복되는 확인 순서를 뽑고, 반례 궤적에서 틀리게 만든 습관(예: README 문구를 그대로 믿기)을 경고로 쓴다.
2. 절차의 모든 목록 항목(`-`, `*`, `1.`)에 근거 궤적을 `[trace: <궤적 ID>]` 로 단다. 하나 이상, 실제로 존재하는 ID 만. 근거를 댈 수 없는 항목은 쓰지 않는다.
3. 특정 대상의 이름, 조직, 레포 이름, 논문 제목, 저자, github/huggingface 경로를 쓰지 않는다. 어떤 대상에도 적용되는 문장만 쓴다.
4. 과제 카드 내용(카테고리 정의, 상태 값 정의)은 반복하지 않는다.
5. LLM 없이 판정할 수 있는 결정적 규칙은 `rules_candidates_yaml` 에 YAML 로 쓴다 (규칙마다 `when`, `then`, `evidence_trace` 를 단다). 없으면 `rules: []`.

출력은 스키마(`schema.json`)의 두 문자열 필드 `skill_md`, `rules_candidates_yaml` 이다.
